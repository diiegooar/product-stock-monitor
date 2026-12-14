"""Reading your settings: the product list (products.json) and secrets (.env)."""
import json
import os

from src.log_setup import logger

# This function reads the JSON file and converts it into Python data. The result is a list of dictionaries
def load_products(config_path):
    try:
        with open(config_path, "r", encoding="utf-8") as file: # This statement opens the file and automatically closes it when the block finishes
            products = json.load(file) # Parses the JSON content into Python objects
            if not isinstance(products, list):
                logger.error("%s must contain a list", config_path)
                return None

            return products

    except FileNotFoundError:
        logger.error("Product config not found: %s", config_path)
        return None
    except json.JSONDecodeError as error:
        logger.error("%s contains invalid JSON: %s", config_path, error)
        return None

def is_valid_product(product):

    if not isinstance(product, dict):
        return False

    name = product.get("name")
    url = product.get("url")
    stock_selector = product.get("stock_selector")
    in_stock_text = product.get("in_stock_text")
    out_of_stock_text = product.get("out_of_stock_text")

    if not (isinstance(name, str) and name.strip() != ""):
        return False

    if not (isinstance(url, str) and url.strip() != ""):
        return False

    if not (isinstance(stock_selector, list) and len(stock_selector) > 0):
        return False

    if not (isinstance(in_stock_text, list) and len(in_stock_text) > 0):
        return False

    if not (isinstance(out_of_stock_text, list) and len(out_of_stock_text) > 0):
        return False

    if not all(
        isinstance(selector, str) and selector.strip() != ""
        for selector in stock_selector
    ):
        return False

    if not all(
        isinstance(stock_text, str) and stock_text.strip() != ""
        for stock_text in in_stock_text
    ):
        return False

    if not all(
        isinstance(out_stock_text, str) and out_stock_text.strip() != ""
        for out_stock_text in out_of_stock_text
    ):
        return False

    # price_selector is OPTIONAL: a product without it simply has no price tracking.
    # But if you do write it, it must be a non-empty list of non-empty texts, like stock_selector.
    if "price_selector" in product:
        price_selector = product["price_selector"]
        if not (isinstance(price_selector, list) and len(price_selector) > 0):
            return False
        if not all(isinstance(selector, str) and selector.strip() != "" for selector in price_selector):
            return False

    return True

def load_env_file(env_path):
    """
    Reads secret settings from a ".env" file and stores them as environment variables.

    A .env file is a plain text file with one setting per line, like:
        DISCORD_WEBHOOK_URL=https://discord.com/api/webhooks/...
    Lines that are empty or start with # are ignored.

    Environment variables are named values that every program on the computer can read,
    with os.environ.get("NAME"). Keeping secrets there (instead of in the code or in
    products.json) means they never end up on GitHub: .env is listed in .gitignore.

    A variable that already exists is NOT replaced, so a value set in Windows wins over .env.
    """
    if not env_path.exists():
        return

    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line == "" or line.startswith("#") or "=" not in line:
            continue

        # partition splits at the FIRST "=" only: "KEY=a=b" -> ("KEY", "=", "a=b")
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'") # allow KEY="value" with quotes

        if key not in os.environ:
            os.environ[key] = value
