"""
The start of the program: reads the command-line options and runs the right part.

Run it from the project folder with:
    python -m src.main             check all products once
    python -m src.main --help      see all options

"-m src.main" means "run the module main inside the package src". Running it this way
(instead of "python src/main.py") lets the files in src import each other.
"""
import argparse
import os
import sys
from pathlib import Path

# __package__ is empty when the file was started as "python src/main.py". Started that way,
# Python can't find the other files in src, so we explain the right command instead of
# showing a confusing "No module named 'src'" error.
if not __package__:
    sys.exit("Please start the program from the project folder with:  python -m src.main")

from src import config, inspection, monitor, notify, single_instance
from src.log_setup import logger, setup_logging

# How often watch mode checks the shops, in minutes. The minimum protects the shops
# (and you) from too many requests: a restock is rarely missed by waiting a few minutes.
DEFAULT_INTERVAL_MINUTES = 10
MIN_INTERVAL_MINUTES = 2

def interval_minutes(text):
    """
    Turns what you typed after --interval (always text, like "15") into a whole number,
    and refuses values that are too small. Checking a shop every few seconds would
    put needless load on their website and could get you blocked.
    """
    try:
        minutes = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"'{text}' is not a whole number of minutes")

    if minutes < MIN_INTERVAL_MINUTES:
        raise argparse.ArgumentTypeError(
            f"must be at least {MIN_INTERVAL_MINUTES} minutes, so we don't overload the shops"
        )
    return minutes

def parse_args(argv=None):
    """
    Reads the options you type after "python -m src.main", for example:
        python -m src.main --watch --interval 15

    argparse does the reading for us, and also creates a help page automatically:
        python -m src.main --help
    argv=None means "use what was typed in the terminal". Tests pass their own list instead.
    """
    parser = argparse.ArgumentParser(
        prog="python -m src.main", # the program name shown on the help page
        description="Check product pages and send a Discord message when one is restocked.",
    )
    parser.add_argument(
        "--watch",
        action="store_true", # a simple on/off switch: True if you type it, False if not
        help="keep running and check again after every interval (stop with Ctrl+C)",
    )
    parser.add_argument(
        "--interval",
        type=interval_minutes,
        default=DEFAULT_INTERVAL_MINUTES,
        help=f"minutes between checks in watch mode (default {DEFAULT_INTERVAL_MINUTES}, "
             f"minimum {MIN_INTERVAL_MINUTES})",
    )
    parser.add_argument(
        "--inspect",
        action="store_true",
        help="show what each selector finds on the product pages and which phrases match "
             "(only looks: saves nothing and sends no messages)",
    )
    parser.add_argument(
        "--test-notification",
        action="store_true",
        help="only send a test message to Discord, to check your setup",
    )
    # argparse turns "--test-notification" into args.test_notification ("-" becomes "_")
    return parser.parse_args(argv)

def acquire_instance_lock(lock_path):
    """
    Takes the "only one monitor" lock, or ends the program with a clear message if another
    monitor already has it. sys.exit(1) stops the program with exit code 1, the usual way
    to say "this did not work" (0 means success).
    """
    try:
        return single_instance.acquire(lock_path)
    except single_instance.AlreadyRunningError:
        logger.error(
            "Another monitor is already running (perhaps the one that starts with Windows). "
            "Only one can run at a time. To look at your products meanwhile, use --inspect"
        )
        sys.exit(1)

def main():
    args = parse_args()

    project_root = Path(__file__).resolve().parent.parent # It locates the project's root directory based on where main.py lives. .resolve() turns path into its absolute resolved form

    # Configure logging first, so everything after this point is recorded
    setup_logging(project_root / "logs" / "stock_monitor.log")

    # Read the secret Discord link from the .env file in the project folder
    config.load_env_file(project_root / ".env")
    webhook_url = os.environ.get("DISCORD_WEBHOOK_URL", "").strip() # "" if it isn't set
    if not webhook_url:
        logger.warning("DISCORD_WEBHOOK_URL is not set: restocks will only appear in the log")

    # Lets you check your Discord setup without waiting for a real restock
    if args.test_notification:
        if webhook_url and notify.send_discord_notification(
            webhook_url, "✅ Test message from Stock monitor: notifications work!"
        ):
            logger.info("Test notification sent. Check your Discord channel")
        else:
            logger.error("Test notification was not sent")
        return

    config_path = project_root / "config" / "products.json"
    shops_path = project_root / "config" / "shops.json" # optional: shop profiles
    data_path = project_root / "data" / "stock_data.json"
    problems_path = project_root / "data" / "problem_counts.json"
    prices_path = project_root / "data" / "prices.json"
    backoff_path = project_root / "data" / "backoff.json" # websites that asked us to slow down
    history_path = project_root / "data" / "history.csv" # every restock and price change, for you to open
    pending_path = project_root / "data" / "pending_alerts.json" # alerts Discord hasn't accepted yet
    # The daily "I'm alive" message is only for watch mode: a single check ends right away,
    # so "I'm running" would not be true. None = don't send it
    heartbeat_path = project_root / "data" / "heartbeat.json" if args.watch else None

    if args.inspect:
        inspection.run_inspect(config_path, shops_path)
        return

    # From here on the monitor WRITES data files, so only one copy may run (see single_instance.py).
    # --inspect and --test-notification are above this line: they only look, so they can always run.
    # The variable must stay alive until the end of main(): the lock lasts as long as it does.
    instance_lock = acquire_instance_lock(project_root / "data" / "monitor.lock")

    # A function inside a function: it remembers all the paths above, so running one round
    # is just check_once(). Both ways of running (once, or watching) use the same one.
    def check_once():
        monitor.run_check(
            config_path, data_path, webhook_url, problems_path, prices_path,
            shops_path, backoff_path, history_path, pending_path, heartbeat_path,
        )

    if not args.watch:
        # Without --watch: check once and finish
        check_once()
        return

    logger.info("Watching products every %d minutes. Press Ctrl+C to stop", args.interval)
    try:
        # check_once WITHOUT parentheses: we hand over the function itself, and run_watch
        # calls it every round
        monitor.run_watch(check_once, args.interval * 60) # minutes -> seconds
    except KeyboardInterrupt:
        # Pressing Ctrl+C in the terminal raises KeyboardInterrupt. We catch it
        # to say goodbye politely instead of printing a long error.
        logger.info("Stopped by user")

# This is True only when this file is the one you started (python -m src.main),
# not when another file or a test imports it
if __name__ == "__main__":
    main()
