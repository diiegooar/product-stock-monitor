"""
The history: a CSV file (data/history.csv) with one row every time something CHANGES.

    time,product,status,price,event
    2026-12-17 10:00:03,ETB Dominio Delta,OUT_OF_STOCK,64.99,first check
    2026-12-17 18:40:11,ETB Dominio Delta,IN_STOCK,64.99,restock
    2026-12-18 09:10:45,ETB Dominio Delta,IN_STOCK,59.99,price drop

CSV ("comma separated values") is the simplest table format there is: one line per row,
cells separated by commas. Excel, Google Sheets and LibreOffice all open it, and so does
any programming language.

Why only changes? One check every 10 minutes is 144 rows a day for each product, nearly
all identical. A row per change is small and tells the story: when it restocked, when the
price moved. The file is only ever added to at the end; nothing is rewritten or deleted.
"""
import csv # part of Python: writes values with the quotes and commas handled correctly
from datetime import datetime

from src import detection
from src.log_setup import logger

COLUMNS = ["time", "product", "status", "price", "event"]

# A cell that starts with one of these is treated by Excel as a FORMULA to run, not as text.
# That's called "CSV injection": "=HYPERLINK(...)" in a cell could do things when opened.
# Our product names come from your own file, so the risk is small, but a single quote in
# front makes every spreadsheet show the text exactly as it is.
FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")

def now_local():
    """
    The current time as YOU read it: your computer's clock, "2026-12-17 18:40:11".
    (The pauses in backoff.json use UTC because a program reads them; this file is
    for people, and Excel understands this format as a date.)
    Tests replace this function with a fake clock.
    """
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

def csv_safe(text):
    """Makes a text safe to put in a spreadsheet cell (see FORMULA_STARTS)."""
    text = str(text)
    if text.startswith(FORMULA_STARTS):
        return "'" + text
    return text

def describe_changes(previous_status, status, previous_price, price):
    """
    What changed since the last check, in words. Returns "" when nothing did, and then
    no row is written.

    - previous_*: what we knew before this check (None = nothing yet)
    - status: IN_STOCK or OUT_OF_STOCK (an UNKNOWN check is never recorded as a status)
    - price: the price now, or None if this check found none
    Several things can change at once, so we collect them and join them with " + ".
    """
    events = []
    known = status in (detection.IN_STOCK, detection.OUT_OF_STOCK)

    if known:
        if previous_status is None:
            events.append("first check")
        elif previous_status == detection.OUT_OF_STOCK and status == detection.IN_STOCK:
            events.append("restock")
        elif previous_status == detection.IN_STOCK and status == detection.OUT_OF_STOCK:
            events.append("sold out")

    if price is not None:
        if previous_price is None:
            if not events: # on a "first check" the price is already in the row
                events.append("price first seen")
        elif price < previous_price:
            events.append("price drop")
        elif price > previous_price:
            events.append("price rise")

    return " + ".join(events)

def make_row(product, status, price, event):
    """One row, as a list of cells in the order of COLUMNS. A missing price is an empty cell."""
    return [
        now_local(),
        csv_safe(product),
        status or "",
        "" if price is None else price,
        event,
    ]

def append_rows(history_path, rows):
    """
    Adds rows at the end of the history file, creating it (with its header line) the first time.
    Returns True if it worked. It NEVER raises: the history is a bonus, and a problem
    writing it must not stop the monitor from checking your products.

    The most likely problem on Windows: you have history.csv open in Excel, which locks the
    file so nothing else can write to it. We say so in the log and carry on; the rows of that
    round are lost (the file is a log of what happened, and the next change will be added).
    """
    if not rows:
        return True
    try:
        history_path.parent.mkdir(parents=True, exist_ok=True)
        is_new = not history_path.exists() or history_path.stat().st_size == 0

        # "utf-8-sig" starts the file with an invisible mark (a "BOM") that tells Excel the
        # file is UTF-8, so names like "Español" and "Pokémon" show correctly. It must be at
        # the very START of the file, so only the first write uses it; later ones just add.
        # newline="" is what the csv module asks for: it handles line endings itself, and
        # without it Windows would put a blank line between rows.
        with open(history_path, "a", encoding="utf-8-sig" if is_new else "utf-8", newline="") as file:
            writer = csv.writer(file)
            if is_new:
                writer.writerow(COLUMNS)
            writer.writerows(rows)
        return True
    except OSError as error:
        logger.warning(
            "Could not write the history to %s (%s). If you have it open in Excel, close it. "
            "%d change(s) from this round were not recorded",
            history_path, error, len(rows),
        )
        return False
