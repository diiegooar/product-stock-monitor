"""Reading your settings: the product list (products.json) and secrets (.env)."""
import difflib # part of Python: compares texts and finds similar ones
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
        # Your real products.json is private (git ignores it), so a fresh copy of the
        # project doesn't have one yet. We point to the template instead of just failing.
        logger.error(
            "Product config not found: %s. Copy config/products.example.json to "
            "config/products.json and put your products in it",
            config_path,
        )
        return None
    except json.JSONDecodeError as error:
        logger.error("%s contains invalid JSON: %s", config_path, error)
        return None

# The fields a product must have, with an example of each to show in error messages.
# Text fields hold one text; list fields hold several texts in [square brackets].
REQUIRED_TEXT_FIELDS = ["name", "url"]
REQUIRED_LIST_FIELDS = {
    "stock_selector": '[".buy-button"]',
    "in_stock_text": '["Add to cart"]',
    "out_of_stock_text": '["Sold out"]',
}
# Fields you MAY add. A product without them simply doesn't use that feature.
OPTIONAL_LIST_FIELDS = {
    "price_selector": '[".price"]',
}
# Optional on/off switches. In JSON they are written true or false, WITHOUT quotes.
OPTIONAL_SWITCH_FIELDS = ["use_browser"]
ALL_FIELDS = (
    REQUIRED_TEXT_FIELDS + list(REQUIRED_LIST_FIELDS) + list(OPTIONAL_LIST_FIELDS) + OPTIONAL_SWITCH_FIELDS
)

def text_field_problem(product, field):
    """Checks one text field, like "name". Returns what's wrong, or None if it's fine."""
    if field not in product:
        return f'"{field}" is missing'
    value = product[field]
    if not isinstance(value, str):
        return f'"{field}" must be a text in quotes, like "..."'
    if value.strip() == "":
        return f'"{field}" is empty'
    return None

def list_field_problem(product, field, example):
    """Checks one list field, like "stock_selector". Returns what's wrong, or None if it's fine."""
    if field not in product:
        return f'"{field}" is missing. Add it, for example: "{field}": {example}'
    value = product[field]
    if not isinstance(value, list):
        return f'"{field}" must be a list in square brackets, like {example}'
    if len(value) == 0:
        return f'"{field}" is an empty list. Add at least one item, like {example}'
    # We also say WHICH item is wrong: "item 2" is easier to find than "some item"
    for number, item in enumerate(value, start=1):
        if not isinstance(item, str):
            return f'item {number} of "{field}" must be a text in quotes'
        if item.strip() == "":
            return f'item {number} of "{field}" is empty'
    return None

def find_product_problem(product):
    """
    Looks for the FIRST thing wrong with one product from products.json and describes it
    in words, so you know exactly what to fix. Returns None if the product is fine.

    Returning None for "no problem" lets us write:  problem = find_product_problem(product)
    and then  if problem: ...  (a text is "true", None is "false").
    """
    if not isinstance(product, dict):
        return "each product must be written between { and }, with its fields inside"

    # 1. Unknown field names are usually typos. Without this check, a typo in an OPTIONAL
    #    field ("price_selecter") would be silently ignored and price tracking would just
    #    never happen. get_close_matches finds the known name that looks most like it.
    for field in product:
        if field not in ALL_FIELDS:
            suggestion = difflib.get_close_matches(field, ALL_FIELDS, n=1)
            if suggestion:
                return f'unknown field "{field}". Did you mean "{suggestion[0]}"?'
            return f'unknown field "{field}". Valid fields: {", ".join(ALL_FIELDS)}'

    # 2. The required fields, in the order they are usually written
    for field in REQUIRED_TEXT_FIELDS:
        problem = text_field_problem(product, field)
        if problem:
            return problem

    # A URL without "https://" can't be downloaded: better to say so now, clearly
    if not product["url"].strip().startswith(("http://", "https://")):
        return '"url" must start with http:// or https://'

    # .items() gives each name together with its value: ("stock_selector", '[".buy-button"]')...
    for field, example in REQUIRED_LIST_FIELDS.items():
        problem = list_field_problem(product, field, example)
        if problem:
            return problem

    # 3. Optional fields are only checked if you wrote them
    for field, example in OPTIONAL_LIST_FIELDS.items():
        if field in product:
            problem = list_field_problem(product, field, example)
            if problem:
                return problem

    # isinstance(value, bool) is only True for real true/false. "true" in quotes is a
    # TEXT, and any non-empty text counts as "yes" in Python, even "false"! So we refuse it.
    for field in OPTIONAL_SWITCH_FIELDS:
        if field in product and not isinstance(product[field], bool):
            return f'"{field}" must be true or false, without quotes'

    return None

def is_valid_product(product):
    """The short yes/no version: True when find_product_problem finds nothing wrong."""
    return find_product_problem(product) is None

def product_label(product, position):
    """
    How we name a product in messages: 'Product #2 ("Pokemon Box")', or just
    'Product #2' if it has no usable name (maybe the name is what's broken).
    """
    if isinstance(product, dict) and isinstance(product.get("name"), str) and product["name"].strip():
        return f'Product #{position} ("{product["name"]}")'
    return f"Product #{position}"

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
