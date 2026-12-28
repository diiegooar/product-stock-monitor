"""Saving and loading the JSON data files in data/ (statuses, prices, problem counts...)."""
import json
import os
import time

from src.log_setup import logger

# Putting the new file in place can fail for a moment on Windows, while an antivirus or
# another program is reading the old one. So we try a few times before giving up.
REPLACE_TRIES = 5
REPLACE_WAIT_SECONDS = 0.2

def save_stock_data(data_path, stock_data):
    """
    Saves a dictionary as JSON, in a way that a power cut can't leave a half-written file:

    1. write everything to a temporary file next to the real one ("stock_data.json.tmp")
    2. swap it with the real file in a single step (os.replace)

    If the computer turns off during step 1, the real file has not been touched yet.
    Returns True if it worked.
    """
    if not isinstance(stock_data, dict):
        logger.error("Stock data must be a dictionary, got %s", type(stock_data).__name__)
        return False

    temporary_path = data_path.with_name(data_path.name + ".tmp")
    try:
        data_path.parent.mkdir(parents=True, exist_ok=True) # exist_ok=True means don't fail if the folder is already there
        with open(temporary_path, 'w', encoding='utf-8') as file:
            json.dump(stock_data, file, indent=4)
            # Windows keeps new data in memory for a while before writing it to the disk.
            # flush + fsync mean "write it to the disk NOW", so the swap never comes first.
            file.flush()
            os.fsync(file.fileno())
        replace_file(temporary_path, data_path)
        return True

    except OSError as error:
        logger.error("Could not save stock data to %s: %s", data_path, error)
        return False

def replace_file(source, target):
    """Puts source in the place of target, trying again if target is locked for a moment."""
    for attempt in range(1, REPLACE_TRIES + 1):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == REPLACE_TRIES:
                raise # still locked: let save_stock_data report it
            time.sleep(REPLACE_WAIT_SECONDS)

def load_stock_data(data_path):
    try:
        with open(data_path, 'r', encoding='utf-8') as file:
            stock_data = json.load(file)
            if not isinstance(stock_data, dict):
                    logger.error("%s must contain a dictionary", data_path)
                    return None

        return stock_data

    except FileNotFoundError:
        # Normal on the first run: there is no saved data yet
        logger.debug("No stock data at %s yet, starting empty", data_path)
        return {}
    except ValueError as error:
        # ValueError covers both kinds of damage: text that isn't JSON (JSONDecodeError)
        # and bytes that aren't even text (UnicodeDecodeError)
        logger.error("%s contains invalid JSON: %s", data_path, error)
        return None

def load_or_start_again(data_path):
    """
    Loads a data file. If it's damaged, moves it aside and starts with empty data, so one
    bad file can't stop the monitor forever. Returns (data, was_damaged).

    The damaged file is kept as "stock_data.broken.json", in case you want to look at it.
    """
    data = load_stock_data(data_path)
    if data is not None:
        return data, False

    broken_path = data_path.with_name(f"{data_path.stem}.broken{data_path.suffix}")
    try:
        replace_file(data_path, broken_path)
        logger.warning("Starting with empty data. The damaged file was kept as %s", broken_path)
    except OSError as error:
        logger.warning("Starting with empty data. The damaged file could not be moved: %s", error)
    return {}, True
