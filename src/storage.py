"""Saving and loading the JSON data files in data/ (stock statuses and problem counts)."""
import json

from src.log_setup import logger

def save_stock_data(data_path, stock_data):
    if not isinstance(stock_data, dict):
        logger.error("Stock data must be a dictionary, got %s", type(stock_data).__name__)
        return False

    try:
        data_path.parent.mkdir(parents=True, exist_ok=True) # exist_ok=True means don't fail if the folder is already there
        with open(data_path, 'w', encoding='utf-8') as file:
            json.dump(stock_data, file, indent=4)
            return True

    except OSError as error:
        logger.error("Could not save stock data to %s: %s", data_path, error)
        return False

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
    except json.JSONDecodeError as error:
        logger.error("%s contains invalid JSON: %s", data_path, error)
        return None
