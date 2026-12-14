"""Where log messages go: the console and the log file."""
import logging
from logging.handlers import RotatingFileHandler

# One logger for the whole app. Every file uses this same logger (they import it from here).
# We use a fixed name instead of __name__ so all files share it.
logger = logging.getLogger("stock_monitor")

def setup_logging(log_path, level=logging.INFO):
    """
    Sends log messages to two places (each place is a "handler"):
    - the console: short format, so the terminal stays readable
    - a log file: with date and time, so you can see what happened while you weren't watching
    RotatingFileHandler starts a new file when the current one reaches maxBytes and keeps
    backupCount old ones (stock_monitor.log.1, .2, .3), so the log never grows forever.
    encoding="utf-8" is needed on Windows, otherwise "Añadir" or "€" could fail to be written.
    """
    log_path.parent.mkdir(parents=True, exist_ok=True)

    # Remove handlers from a previous call, so calling this twice doesn't print every line twice
    for handler in logger.handlers[:]:
        logger.removeHandler(handler)
        handler.close()

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(logging.Formatter("%(levelname)-8s %(message)s"))

    file_handler = RotatingFileHandler(
        log_path,
        maxBytes=1_000_000,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)-8s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    ))

    logger.setLevel(level) # Messages below this level (e.g. DEBUG when level is INFO) are ignored
    logger.addHandler(console_handler)
    logger.addHandler(file_handler)
