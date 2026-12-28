"""
Reading your settings: the product list (products.json), shop profiles (shops.json)
and secrets (.env).

How a product's settings are decided, from strongest to weakest:
1. what the product itself says in products.json
2. the shop profile for its website in shops.json (if there is one)
3. automatic mode: the standard product data the page contains (see structured_data.py)
"""
import difflib # part of Python: compares texts and finds similar ones
import json
import os
import re
from urllib.parse import urlsplit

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

# The fields a product must have. Text fields hold one text.
REQUIRED_TEXT_FIELDS = ["name", "url"]
# "Selector mode": where the button is and what its text means. These three go TOGETHER:
# all three, or none (then the product uses a shop profile or automatic mode).
# Each has an example to show in error messages. List fields hold texts in [square brackets].
SELECTOR_FIELDS = {
    "stock_selector": '[".buy-button"]',
    "in_stock_text": '["Add to cart"]',
    "out_of_stock_text": '["Sold out"]',
}
# Fields you MAY add. Without them, that feature is simply not used.
OPTIONAL_LIST_FIELDS = {
    "price_selector": '[".price"]',
}
# Optional on/off switches. In JSON they are written true or false, WITHOUT quotes.
# - use_browser: read the page with the hidden browser (default false)
# - enabled: false pauses the product (or every product of a shop) without deleting it (default true)
OPTIONAL_SWITCH_FIELDS = ["use_browser", "enabled"]

# The settings a shop profile can give (everything except name, url and variant)
SHOP_FIELDS = list(SELECTOR_FIELDS) + list(OPTIONAL_LIST_FIELDS) + OPTIONAL_SWITCH_FIELDS
ALL_FIELDS = REQUIRED_TEXT_FIELDS + SHOP_FIELDS + ["variant"]

# In a shop profile, "{variant}" inside a selector is replaced with the product's "variant".
VARIANT_PLACEHOLDER = "{variant}"
# A variant is pasted INTO a CSS selector, so it may only contain simple characters:
# letters (any language), numbers, spaces, "-" and "_". A quote or bracket would break the selector.
VARIANT_PATTERN = re.compile(r"^[\w\- ]+$")
# A shop profile name is a website name, like "shinyhit.com" (no https://, no "/" path)
DOMAIN_PATTERN = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)+$")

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

def unknown_field_problem(settings, allowed_fields):
    """
    Unknown field names are usually typos. Without this check, a typo in an OPTIONAL
    field ("price_selecter") would be silently ignored and price tracking would just
    never happen. get_close_matches finds the known name that looks most like it.
    """
    for field in settings:
        if field not in allowed_fields:
            suggestion = difflib.get_close_matches(field, allowed_fields, n=1)
            if suggestion:
                return f'unknown field "{field}". Did you mean "{suggestion[0]}"?'
            return f'unknown field "{field}". Valid fields: {", ".join(allowed_fields)}'
    return None

def settings_problem(settings):
    """
    Checks the settings a product and a shop profile have in common: the selector fields,
    price_selector and use_browser. Returns what's wrong, or None if everything is fine.
    """
    # The three selector fields go together: all three or none
    present = [field for field in SELECTOR_FIELDS if field in settings]
    if 0 < len(present) < len(SELECTOR_FIELDS):
        missing = [field for field in SELECTOR_FIELDS if field not in settings]
        first_missing = missing[0]
        return (
            f'"stock_selector", "in_stock_text" and "out_of_stock_text" go together. '
            f'Add "{first_missing}" (for example "{first_missing}": {SELECTOR_FIELDS[first_missing]}), '
            f"or remove all three to use automatic mode"
        )

    # .items() gives each name together with its value: ("stock_selector", '[".buy-button"]')...
    for field, example in list(SELECTOR_FIELDS.items()) + list(OPTIONAL_LIST_FIELDS.items()):
        if field in settings:
            problem = list_field_problem(settings, field, example)
            if problem:
                return problem

    # isinstance(value, bool) is only True for real true/false. "true" in quotes is a
    # TEXT, and any non-empty text counts as "yes" in Python, even "false"! So we refuse it.
    for field in OPTIONAL_SWITCH_FIELDS:
        if field in settings and not isinstance(settings[field], bool):
            return f'"{field}" must be true or false, without quotes'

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

    problem = unknown_field_problem(product, ALL_FIELDS)
    if problem:
        return problem

    # The required fields, in the order they are usually written
    for field in REQUIRED_TEXT_FIELDS:
        problem = text_field_problem(product, field)
        if problem:
            return problem

    # A URL without "https://" can't be downloaded: better to say so now, clearly
    if not product["url"].strip().startswith(("http://", "https://")):
        return '"url" must start with http:// or https://'

    problem = settings_problem(product)
    if problem:
        return problem

    if "variant" in product:
        problem = text_field_problem(product, "variant")
        if problem:
            return problem
        if not VARIANT_PATTERN.match(product["variant"]):
            return '"variant" may only contain letters, numbers, spaces, "-" and "_"'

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

def repeated_name_problem(settings, seen_names):
    """
    The monitor remembers each product by its name. Two products with the same name would
    overwrite each other's status and cause false restock alerts, so only the first is used.

    seen_names is a set with the names found so far; this function adds the new one.
    Paused products don't count: they are not checked, so they can't mix anything up.
    """
    if not settings.get("enabled", True):
        return None
    if settings["name"] in seen_names:
        return "another product above has the same name. Give each product its own name"
    seen_names.add(settings["name"])
    return None

# --- Shop profiles (config/shops.json) ---

def load_shops(shops_path):
    """
    Reads shops.json: settings shared by every product of one website, written once.

        {
            "shop.example": {
                "stock_selector": ["button.vp[data-vv='{variant}'] .status"],
                "in_stock_text": ["€"],
                "out_of_stock_text": ["Agotado"]
            }
        }

    Returns two dictionaries: (profiles, problems)
    - profiles: {website: settings} for every correct profile
    - problems: {website: what's wrong} for every broken one, so products of that website
      can say exactly why they're skipped instead of silently using automatic mode
    Returns None if the file exists but can't be read at all (the check round then stops,
    like with a broken products.json). The file is optional: no file means no profiles.
    """
    if shops_path is None or not shops_path.exists():
        return {}, {}
    try:
        data = json.loads(shops_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        logger.error("%s contains invalid JSON: %s", shops_path, error)
        return None
    if not isinstance(data, dict):
        logger.error('%s must contain {"website": {settings}, ...} between { and }', shops_path)
        return None

    profiles, problems = {}, {}
    for website, settings in data.items():
        domain = website.strip().lower()
        if not DOMAIN_PATTERN.match(domain):
            problem = 'the name must be a website like "shop.example", without https:// or /'
        elif not isinstance(settings, dict):
            problem = "its settings must be written between { and }"
        else:
            problem = unknown_field_problem(settings, SHOP_FIELDS) or settings_problem(settings)
        if problem:
            logger.error('Shop profile "%s" in %s is invalid: %s', website, shops_path.name, problem)
            problems[domain] = problem
        else:
            profiles[domain] = settings
    return profiles, problems

def find_shop(url, websites):
    """
    Which shop profile applies to this URL? "www.shop.example" and "shop.example" are
    the same shop. A profile for "shop.example" also covers "es.shop.example".
    If several match, the longest (most specific) name wins.
    """
    host = (urlsplit(url).hostname or "").lower().removeprefix("www.")
    matches = [w for w in websites if host == w or host.endswith("." + w)]
    return max(matches, key=len) if matches else None

def resolve_product(product, profiles, profile_problems):
    """
    Decides the final settings of one (already valid) product. Returns (settings, problem).

    settings is a dictionary with: name, url, mode ("selectors" or "automatic"),
    source (where the settings came from, shown by --inspect), and the selector fields,
    price_selector, use_browser and enabled when they apply.
    """
    website = find_shop(product["url"], list(profiles) + list(profile_problems))
    if website in profile_problems:
        return None, f'the shop profile "{website}" in shops.json is invalid: {profile_problems[website]}'
    profile = profiles.get(website, {})

    settings = {"name": product["name"], "url": product["url"]}
    # The three selector fields are taken as a group: the product's own, else the profile's
    if "stock_selector" in product:
        selector_source = product
        settings["source"] = "products.json"
    elif "stock_selector" in profile:
        selector_source = profile
        settings["source"] = f'shop profile "{website}"'
    else:
        selector_source = {}
        settings["source"] = "automatic mode (the page's product data)"
    for field in SELECTOR_FIELDS:
        if field in selector_source:
            settings[field] = selector_source[field]

    # price_selector and the switches: the product's own value wins, else the profile's
    for field in ["price_selector"] + OPTIONAL_SWITCH_FIELDS:
        if field in product:
            settings[field] = product[field]
        elif field in profile:
            settings[field] = profile[field]

    settings["mode"] = "selectors" if "stock_selector" in settings else "automatic"
    if website and settings["source"] == "products.json" and profile:
        settings["source"] += f' (shop profile "{website}" for the rest)'

    # {variant} in selectors. A shop can have products with versions (languages) and without:
    # - product WITH a variant: only the selectors containing {variant} are used, filled in.
    #   No fallback, so a misspelled variant gives UNKNOWN instead of reading something else.
    # - product WITHOUT a variant: only the selectors that don't contain {variant} are used.
    # A list with no {variant} at all is used as it is in both cases.
    variant = product.get("variant")
    uses_variant = False
    for field in ["stock_selector", "price_selector"]:
        selectors = settings.get(field, [])
        with_placeholder = [s for s in selectors if VARIANT_PLACEHOLDER in s]
        if not with_placeholder:
            continue
        uses_variant = True

        if variant is not None:
            settings[field] = [s.replace(VARIANT_PLACEHOLDER, variant) for s in with_placeholder]
            continue

        without_placeholder = [s for s in selectors if VARIANT_PLACEHOLDER not in s]
        if without_placeholder:
            settings[field] = without_placeholder
        elif field == "price_selector":
            del settings[field] # no price selector for single-version pages: no price tracking
        else:
            return None, (
                f'the shop profile "{website}" needs a "variant" for each product '
                f'(all its stock selectors use {VARIANT_PLACEHOLDER}), for example "variant": "espanol"'
            )

    if variant is not None:
        if not uses_variant:
            return None, '"variant" is set, but no selector for this product uses {variant}, so it would be ignored'
        settings["source"] += f' with variant "{variant}"'

    return settings, None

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
