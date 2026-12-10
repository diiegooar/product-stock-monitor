import json
import logging
import os
import re
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from bs4 import BeautifulSoup
import httpx

IN_STOCK = "IN_STOCK"
OUT_OF_STOCK = "OUT_OF_STOCK"
UNKNOWN = "UNKNOWN"

# One logger for the whole app. We use a fixed name instead of __name__ because
# __name__ is "__main__" when you run "python src/main.py" but "src.main" in the tests.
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

# HTTP headers sent with every request so the shop sees a normal browser, not a script.
# - User-Agent: identifies the "browser". httpx's default ("python-httpx/x.y") is often blocked.
# - Accept: says we want an HTML page.
# - Accept-Language: asks for Spanish first, so shops show "Añadir al carrito" / "Agotado"
#   consistently and our in_stock_text / out_of_stock_text phrases keep matching.
DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/143.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
}

def extract_element_text(html, selectors):
    soup = BeautifulSoup(html, "html.parser")

    for selector in selectors:
        found_element = soup.select_one(selector)
        if not found_element:
            continue
        # " " is the separator between the texts of nested tags. Without it,
        # <button>Añadir al carrito<span>29,99 €</span></button> becomes
        # "Añadir al carrito29,99 €" and the words get glued together
        return found_element.get_text(" ", strip=True)

    return None

def normalize_text(text):
    """
    Makes two texts comparable:
    - text.split() with no arguments splits on ANY whitespace (spaces, tabs, newlines,
      non-breaking spaces "\\xa0" that shops love to use) and drops the empty pieces
    - " ".join(...) glues the words back with exactly one space between them
    - casefold() is a stronger lower(): made for case-insensitive comparisons
    """
    return " ".join(text.split()).casefold()

def contains_phrase(text, phrase):
    """
    True if phrase appears in text as whole words.
    - re.escape(phrase) treats characters like "." or "+" literally, not as regex symbols
    - (?<!\\w) means "not preceded by a letter/digit", (?!\\w) "not followed by one",
      so "disponible" matches "disponible ahora" but NOT "indisponible"
    """
    pattern = r"(?<!\w)" + re.escape(phrase) + r"(?!\w)"
    return re.search(pattern, text) is not None

def is_in_stock(button_text, in_stock_text, out_of_stock_text):
    if button_text is None:
        return UNKNOWN

    text = normalize_text(button_text)

    # Which phrases of each list appear inside the button text?
    in_matches = {
        normalize_text(phrase)
        for phrase in in_stock_text
        if contains_phrase(text, normalize_text(phrase))
    }
    out_matches = {
        normalize_text(phrase)
        for phrase in out_of_stock_text
        if contains_phrase(text, normalize_text(phrase))
    }

    # A match that is only part of a longer match doesn't count:
    # in "no disponible", the in-stock phrase "disponible" is just a piece of
    # the out-of-stock phrase "no disponible", so the longer, more specific one wins.
    all_matches = in_matches | out_matches

    def is_part_of_longer_match(phrase):
        return any(
            other != phrase and contains_phrase(other, phrase)
            for other in all_matches
        )

    in_matches = {phrase for phrase in in_matches if not is_part_of_longer_match(phrase)}
    out_matches = {phrase for phrase in out_matches if not is_part_of_longer_match(phrase)}

    # Signals from both lists (or the same phrase in both) -> we can't be sure
    if in_matches and out_matches:
        return UNKNOWN
    if in_matches:
        return IN_STOCK
    if out_matches:
        return OUT_OF_STOCK
    return UNKNOWN


def detect_stock_from_html(html, selectors, in_stock_text, out_of_stock_text):
    extracted_element_text = extract_element_text(html, selectors)

    return is_in_stock(extracted_element_text, in_stock_text, out_of_stock_text)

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

def has_restocked(previous_status, current_status):
    return previous_status == OUT_OF_STOCK and current_status == IN_STOCK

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

    return True

def check_product(url, selectors, in_stock_text, out_of_stock_text):
    try:
        html = fetch_page(url)
    except httpx.HTTPError as error:
        return {
            "status": None,
            "error": str(error),
        }

    return {
        "status": detect_stock_from_html(html, selectors, in_stock_text, out_of_stock_text),
        "error": None,
    }

""" 
- url is the webpage address we want to retrieve 
- httpx.get() sends an HTTP GET request
- headers=DEFAULT_HEADERS makes the request look like it comes from a normal browser
- follow_redirects=True: httpx does NOT follow redirects by default (unlike requests),
  so without it a 301/302 redirect would be treated as a failure
- raise_for_status() raises an HTTP error if the server returns an unsuccessful status
- return response.text gives the downloaded HTML back to the caller
"""
def fetch_page(url):
    response = httpx.get(
        url,
        headers=DEFAULT_HEADERS,
        timeout=10,
        follow_redirects=True,
    )
    response.raise_for_status()
    return response.text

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

def build_restock_message(name, url):
    # The text that will appear in Discord. "\n" is a line break.
    return f"🟢 **{name}** is back in stock!\n{url}"

def send_discord_notification(webhook_url, message):
    """
    Sends a message to a Discord channel through a "webhook".

    A webhook is a special secret link Discord gives you. Sending data to it
    (an HTTP POST request, the same kind a browser sends when you submit a form)
    makes the message appear in your channel.

    - json={"content": message}: Discord expects the text under the name "content"
    - returns True if Discord accepted it, False if something went wrong.
      A failed notification must never stop the stock check, so we log it instead of crashing.
    """
    try:
        response = httpx.post(webhook_url, json={"content": message}, timeout=10)
        response.raise_for_status()
        return True
    except httpx.HTTPStatusError as error:
        # Discord answered, but with an error code (e.g. 404 = the webhook was deleted).
        # We log only the code: the full error text contains the secret webhook link,
        # and we don't want that written into the log file.
        logger.warning(
            "Could not send Discord notification: Discord answered %s",
            error.response.status_code,
        )
        return False
    except httpx.HTTPError as error:
        # We never reached Discord (no internet, timeout...). Again, no link in the log.
        logger.warning("Could not send Discord notification: %s", type(error).__name__)
        return False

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
    
def main():
    project_root = Path(__file__).resolve().parent.parent # It locates the project's root directory based on where main.py lives. .resolve() turns path into its absolute resolved form

    # Configure logging first, so everything after this point is recorded
    setup_logging(project_root / "logs" / "stock_monitor.log")

    # Read the secret Discord link from the .env file in the project folder
    load_env_file(project_root / ".env")
    webhook_url = os.environ.get("DISCORD_WEBHOOK_URL", "").strip() # "" if it isn't set
    if not webhook_url:
        logger.warning("DISCORD_WEBHOOK_URL is not set: restocks will only appear in the log")

    # sys.argv is the list of words typed after "python": ["src/main.py", "--test-notification"]
    # This lets you check your Discord setup without waiting for a real restock
    if "--test-notification" in sys.argv[1:]:
        if webhook_url and send_discord_notification(
            webhook_url, "✅ Test message from Stock monitor: notifications work!"
        ):
            logger.info("Test notification sent. Check your Discord channel")
        else:
            logger.error("Test notification was not sent")
        return

    logger.info("Stock check started")

    config_path = project_root / "config" / "products.json"

    products = load_products(config_path)

    if products is None:
        logger.error("Stopping: could not load products")
        return

    data_path = project_root / "data" / "stock_data.json"

    stock_data = load_stock_data(data_path) # If you load the data after the loop, you won't have the previous statuses available when checking each product. So we load the data before

    if stock_data is None:
        logger.error("Stopping: could not load stock data")
        return

    # enumerate(..., start=1) gives us a position number, useful to find a broken entry in products.json
    for position, product in enumerate(products, start=1):
        if not is_valid_product(product):
            logger.warning("Product #%d in products.json is invalid. Skipping", position)
            continue
        
        name = product["name"]
        url = product["url"]
        selectors = product["stock_selector"]

        in_stock_text = product["in_stock_text"]
        out_of_stock_text = product["out_of_stock_text"]

        previous_status = stock_data.get(name)

        logger.info("Checking %s", name)
        logger.debug("URL: %s", url)

        result = check_product(url, selectors, in_stock_text, out_of_stock_text)

        if result["error"] is None:
            current_status = result["status"]

            logger.info("%s: %s", name, current_status)

            if has_restocked(previous_status, current_status):
                logger.info("RESTOCKED: %s", name)
                if webhook_url:
                    send_discord_notification(webhook_url, build_restock_message(name, url))
            if current_status in (IN_STOCK, OUT_OF_STOCK):
                stock_data[name] = current_status
        else:
            # One product failing is not fatal: we log it and move on to the next one
            logger.warning("Check failed for %s: %s", name, result["error"])

    if save_stock_data(data_path, stock_data):
        logger.debug("Stock data saved to %s", data_path)

    logger.info("Stock check finished")

if __name__ == "__main__":
    main()