"""
The daily "I'm alive" message (programmers call it a "heartbeat").

A program that has stopped can't tell you that it stopped. So we turn it around: while the
monitor is running it sends one message a day, and the day that message does NOT arrive,
you know something is wrong (the monitor stopped, no internet, the computer is off...).

It's sent at the first check after SEND_FROM_HOUR. The date of the last one is saved in
data/heartbeat.json, so a restart doesn't send it twice:
    {"last_sent": "2026-12-28"}
"""
from src import backoff, notify, storage
from src.log_setup import logger

# From this hour on (your computer's clock, 0 to 23), the first check sends the message
SEND_FROM_HOUR = 9

# How the check of one product can end. check_one_product returns one of these, and the
# daily message counts them.
OK = "ok"             # the page was read
PROBLEM = "problem"   # the page could not be downloaded or understood
WAITING = "waiting"   # its website asked us to slow down
PAUSED = "paused"     # "enabled": false
INVALID = "invalid"   # a mistake in products.json or shops.json

def is_due(last_sent, now):
    """
    Is it time for today's message? last_sent is the saved date as text ("2026-12-28").
    We ask "is it a DIFFERENT date from today", not "is it an older one": if the clock was
    wrong once and saved a date in the future, the message would stay silent until then.
    """
    return now.hour >= SEND_FROM_HOUR and last_sent != now.date().isoformat()

def build_message(now, outcomes):
    """
    The text of the daily message, with a summary of the last check.
    It must be honest: green only if every product you didn't pause could be checked.

    outcomes is a list like ["ok", "ok", "paused"], or None if no product could be checked.
    """
    when = now.strftime("%d %b, %H:%M")
    if outcomes is None:
        return (
            f"⚠️ **Stock monitor is running** ({when}), but it can't check any product: "
            "products.json or shops.json is missing or has a mistake.\n"
            "Look at the last lines of logs/stock_monitor.log to see where."
        )
    if not outcomes:
        return f"⚠️ **Stock monitor is running** ({when}), but there are no products in products.json."

    # .count(x) says how many times x is in the list
    fine = outcomes.count(OK)
    paused = outcomes.count(PAUSED)
    waiting = outcomes.count(WAITING)
    problems = outcomes.count(PROBLEM)
    invalid = outcomes.count(INVALID)

    icon = "⚠️" if waiting or problems or invalid else "💚"
    lines = [
        f"{icon} **Stock monitor is running** ({when})",
        f"Last check: {fine} {'product' if fine == 1 else 'products'} read correctly",
    ]
    # Only the lines that have something to say
    if paused:
        lines.append(f"- {paused} paused by you")
    if waiting:
        lines.append(f"- {waiting} waiting, because the shop asked us to slow down")
    if problems:
        lines.append(f"- {problems} could not be read")
    if invalid:
        lines.append(f"- {invalid} skipped because of a mistake in products.json or shops.json")
    if problems or invalid:
        lines.append("Run `python -m src.main --inspect` to see why.")
    return "\n".join(lines)

def send_if_due(webhook_url, heartbeat_path, outcomes):
    """
    Sends today's message if it's time and it hasn't been sent yet.

    outcomes is the list with how each product ended in this check, or None if the check
    could not even start because of a mistake in products.json or shops.json.
    heartbeat_path=None turns the message off.

    If Discord can't be reached, the date is not saved, so the next check tries again with
    fresh information. That's why this message never goes to the waiting list of alerts.py.
    """
    if not webhook_url or not heartbeat_path:
        return

    data = storage.load_stock_data(heartbeat_path) or {} # "or {}": a damaged file (None) means start again
    now = backoff.now_utc().astimezone() # the same moment, on your computer's clock
    if not is_due(data.get("last_sent"), now):
        return

    # Can we write the file at all? If not, we would forget that the message was sent and
    # repeat it at every check, so we find out BEFORE sending (the error goes to the log)
    if not storage.save_stock_data(heartbeat_path, data):
        return

    if notify.send_discord_notification(webhook_url, build_message(now, outcomes)):
        logger.info("Daily \"I'm alive\" message sent")
        storage.save_stock_data(heartbeat_path, {"last_sent": now.date().isoformat()})
