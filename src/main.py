import argparse
import json
import logging
import os
import re
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

from bs4 import BeautifulSoup
import httpx
from soupsieve import SelectorSyntaxError # the error raised for an invalid CSS selector

IN_STOCK = "IN_STOCK"
OUT_OF_STOCK = "OUT_OF_STOCK"
UNKNOWN = "UNKNOWN"

# How often watch mode checks the shops, in minutes. The minimum protects the shops
# (and you) from too many requests: a restock is rarely missed by waiting a few minutes.
DEFAULT_INTERVAL_MINUTES = 10
MIN_INTERVAL_MINUTES = 2

# After how many problem checks IN A ROW (page not downloaded, or result UNKNOWN) you get
# a Discord warning. With checks every 10 minutes, 5 means about 50 minutes of problems.
# A single problem is often temporary (a slow shop), so we don't warn about that.
PROBLEM_ALERT_AFTER = 5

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
        try:
            found_element = soup.select_one(selector)
        except SelectorSyntaxError:
            # A typo in the selector (e.g. "button[" or "##add") is not valid CSS.
            # Instead of crashing, we warn and try the next selector in the list.
            logger.warning("Invalid CSS selector %r in products.json. Skipping it", selector)
            continue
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

def find_matching_phrases(button_text, in_stock_text, out_of_stock_text):
    """
    Returns two sets: the in-stock phrases and the out-of-stock phrases found in button_text.
    (A set is like a list, but without duplicates and without a fixed order.)
    is_in_stock uses this to decide, and --inspect uses it to SHOW you what matched.
    """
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

    return in_matches, out_matches # a function can return two values at once

def is_in_stock(button_text, in_stock_text, out_of_stock_text):
    if button_text is None:
        return UNKNOWN

    # The two values returned are stored in two variables, in the same order
    in_matches, out_matches = find_matching_phrases(button_text, in_stock_text, out_of_stock_text)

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

def inspect_html(html, selectors, in_stock_text, out_of_stock_text):
    """
    Collects everything the monitor "sees" on a page, to help you fix a product's settings.
    Returns a dictionary (named values) with:
    - "selectors": for EACH selector, whether it was found, not found or invalid, and its text
    - "used_text": the text the real check uses (from the first selector that found something)
    - "in_matches" / "out_matches": which of your phrases matched that text
    - "status": the final answer (IN_STOCK, OUT_OF_STOCK or UNKNOWN)
    """
    soup = BeautifulSoup(html, "html.parser")

    selector_results = []
    for selector in selectors:
        try:
            element = soup.select_one(selector)
        except SelectorSyntaxError:
            selector_results.append({"selector": selector, "result": "invalid", "text": None})
            continue

        if element is None:
            selector_results.append({"selector": selector, "result": "not found", "text": None})
        else:
            selector_results.append({
                "selector": selector,
                "result": "found",
                "text": element.get_text(" ", strip=True),
            })

    # We call the SAME functions the real check uses, so this report can never
    # disagree with what the monitor actually decides
    used_text = extract_element_text(html, selectors)
    if used_text is None:
        in_matches, out_matches = set(), set()
    else:
        in_matches, out_matches = find_matching_phrases(used_text, in_stock_text, out_of_stock_text)

    return {
        "selectors": selector_results,
        "used_text": used_text,
        "in_matches": in_matches,
        "out_matches": out_matches,
        "status": is_in_stock(used_text, in_stock_text, out_of_stock_text),
    }

def format_inspection(name, url, report):
    """
    Turns the report from inspect_html into readable lines of text, with a hint
    when something looks wrong. Returns one text with line breaks ("\\n") in it.
    """
    lines = [f"=== {name} ===", f"URL: {url}", "Selectors (tried in order, the first one found is used):"]

    used_marked = False
    for number, item in enumerate(report["selectors"], start=1):
        if item["result"] == "found":
            text = item["text"]
            if len(text) > 80: # very long texts are shortened so the report stays readable
                text = text[:77] + "..."
            line = f'  {number}. "{item["selector"]}" -> found: "{text}"'
            if not used_marked:
                line += "   <- used"
                used_marked = True
        elif item["result"] == "invalid":
            line = f'  {number}. "{item["selector"]}" -> INVALID selector (typo?)'
        else:
            line = f'  {number}. "{item["selector"]}" -> not found'
        lines.append(line)

    # sorted() puts the phrases in alphabetical order; ", ".join() writes them in one line
    lines.append("Matched in-stock phrases: " + (", ".join(sorted(report["in_matches"])) or "(none)"))
    lines.append("Matched out-of-stock phrases: " + (", ".join(sorted(report["out_matches"])) or "(none)"))
    lines.append(f"Result: {report['status']}")

    # Hints for the three usual problems
    if report["used_text"] is None:
        lines.append(
            "Hint: no selector found anything. Right-click the button > Inspect to check the "
            "selector, and press Ctrl+U to see if the button is in the raw page at all "
            "(if not, the shop adds it with JavaScript and the monitor can't see it)."
        )
    elif report["in_matches"] and report["out_matches"]:
        lines.append("Hint: phrases from BOTH lists matched, so the monitor can't decide.")
    elif report["status"] == UNKNOWN:
        lines.append(
            "Hint: the button was found, but none of your phrases matched its text. "
            "Add part of the text above to in_stock_text or out_of_stock_text."
        )

    return "\n".join(lines) # glue the lines together, one per row

def run_inspect(config_path):
    """
    The --inspect command: downloads each product page once and prints a report.
    It only LOOKS: it doesn't save statuses and never sends Discord messages.

    We use print() here instead of logger: this report is meant for you to read right now,
    while the log is a history of what the monitor did.
    """
    products = load_products(config_path)
    if products is None:
        return

    for position, product in enumerate(products, start=1):
        print() # an empty line between products
        if not is_valid_product(product):
            print(f"=== Product #{position} ===\nInvalid product in products.json (missing or empty field)")
            continue

        try:
            html = fetch_page(product["url"])
        except httpx.HTTPError as error:
            print(f"=== {product['name']} ===\nURL: {product['url']}\nCould not download the page: {error}")
            continue

        report = inspect_html(
            html,
            product["stock_selector"],
            product["in_stock_text"],
            product["out_of_stock_text"],
        )
        print(format_inspection(product["name"], product["url"], report))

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

def track_problem(previous_count, has_problem, threshold=PROBLEM_ALERT_AFTER):
    """
    Keeps count of the problem checks IN A ROW for one product and decides when to warn you.

    Returns two values:
    - the new count
    - what to tell you: "problem" (just reached the threshold), "recovered" (works again
      after a warning) or None (nothing to say)

    We warn only at the exact moment the count REACHES the threshold (==), not every
    round after it, so a broken product sends one warning, not one every 10 minutes.
    """
    if has_problem:
        new_count = previous_count + 1
        if new_count == threshold:
            return new_count, "problem"
        return new_count, None

    # The check worked: the count goes back to 0. We only say "recovered"
    # if you had received a warning before (count had reached the threshold)
    if previous_count >= threshold:
        return 0, "recovered"
    return 0, None

def build_problem_message(name, count, reason):
    return (
        f"⚠️ **{name}** could not be read for {count} checks in a row.\n"
        f"Last problem: {reason}\n"
        f"Run `python src\\main.py --inspect` to see what the monitor sees on the page."
    )

def build_recovered_message(name):
    return f"✅ **{name}** can be read again. Monitoring is back to normal."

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
    
def run_check(config_path, data_path, webhook_url, problems_path):
    """
    ONE round of checking: read the product list, check every product once,
    send alerts for restocks and save the results. In watch mode this function
    is simply called again and again.

    The files are read again in every round, so you can edit products.json
    while the monitor is running and the next round will use your changes.

    problems_path is the file that remembers how many problem checks in a row
    each product has had, so the count survives when you restart the program.
    """
    logger.info("Stock check started")

    products = load_products(config_path)

    if products is None:
        logger.error("Skipping this check: could not load products")
        return

    stock_data = load_stock_data(data_path) # If you load the data after the loop, you won't have the previous statuses available when checking each product. So we load the data before

    if stock_data is None:
        logger.error("Skipping this check: could not load stock data")
        return

    # It's also a dictionary {product name: count}, so the same load function works.
    # If this file is broken, we just start counting again: it's not worth stopping the check.
    problem_counts = load_stock_data(problems_path)
    if problem_counts is None:
        logger.warning("Problem counts could not be read. Starting them again from 0")
        problem_counts = {}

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

        # problem_reason stays None when everything went fine
        problem_reason = None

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
                problem_reason = "the button or its text was not recognized (result UNKNOWN)"
        else:
            # One product failing is not fatal: we log it and move on to the next one
            logger.warning("Check failed for %s: %s", name, result["error"])
            problem_reason = f"the page could not be downloaded ({result['error'][:150]})"

        # Count problems in a row, and warn you (once) if it keeps happening
        count, alert = track_problem(problem_counts.get(name, 0), problem_reason is not None)
        if count > 0:
            problem_counts[name] = count
        else:
            problem_counts.pop(name, None) # remove the product from the counts: no problem now

        if alert == "problem":
            logger.warning("%s has had %d problem checks in a row", name, count)
            if webhook_url:
                send_discord_notification(webhook_url, build_problem_message(name, count, problem_reason))
        elif alert == "recovered":
            logger.info("%s can be read again", name)
            if webhook_url:
                send_discord_notification(webhook_url, build_recovered_message(name))

    if save_stock_data(data_path, stock_data):
        logger.debug("Stock data saved to %s", data_path)
    save_stock_data(problems_path, problem_counts)

    logger.info("Stock check finished")

def run_watch(check_once, interval_seconds, sleep=time.sleep, max_rounds=None):
    """
    Repeats check_once() forever, waiting interval_seconds between rounds.

    - check_once is a function we receive and call. main() passes one that runs run_check.
    - sleep=time.sleep: time.sleep(600) pauses the program for 600 seconds. We receive it
      as a parameter so tests can pass a fake sleep that returns instantly instead of
      really waiting 10 minutes. Normal use never passes it, so the real one is used.
    - max_rounds: only for tests, to stop after a few rounds. None means "never stop".
    """
    rounds = 0
    while True: # "while True" repeats forever, until something inside stops it
        try:
            check_once()
        except Exception:
            # Something unexpected went wrong (a strange page, a bug...). Instead of letting the
            # program die during the night, we write the full error to the log and try again
            # next round. logger.exception also records exactly where in the code it happened.
            logger.exception("Unexpected error during the stock check. Trying again next round")

        rounds += 1
        if max_rounds is not None and rounds >= max_rounds:
            return

        logger.info("Next check in %d minutes", interval_seconds // 60)
        sleep(interval_seconds)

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
    Reads the options you type after "python src/main.py", for example:
        python src/main.py --watch --interval 15

    argparse does the reading for us, and also creates a help page automatically:
        python src/main.py --help
    argv=None means "use what was typed in the terminal". Tests pass their own list instead.
    """
    parser = argparse.ArgumentParser(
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

def main():
    args = parse_args()

    project_root = Path(__file__).resolve().parent.parent # It locates the project's root directory based on where main.py lives. .resolve() turns path into its absolute resolved form

    # Configure logging first, so everything after this point is recorded
    setup_logging(project_root / "logs" / "stock_monitor.log")

    # Read the secret Discord link from the .env file in the project folder
    load_env_file(project_root / ".env")
    webhook_url = os.environ.get("DISCORD_WEBHOOK_URL", "").strip() # "" if it isn't set
    if not webhook_url:
        logger.warning("DISCORD_WEBHOOK_URL is not set: restocks will only appear in the log")

    # Lets you check your Discord setup without waiting for a real restock
    if args.test_notification:
        if webhook_url and send_discord_notification(
            webhook_url, "✅ Test message from Stock monitor: notifications work!"
        ):
            logger.info("Test notification sent. Check your Discord channel")
        else:
            logger.error("Test notification was not sent")
        return

    config_path = project_root / "config" / "products.json"
    data_path = project_root / "data" / "stock_data.json"
    problems_path = project_root / "data" / "problem_counts.json"

    if args.inspect:
        run_inspect(config_path)
        return

    if not args.watch:
        # Without --watch: check once and finish, like before
        run_check(config_path, data_path, webhook_url, problems_path)
        return

    logger.info("Watching products every %d minutes. Press Ctrl+C to stop", args.interval)
    try:
        # lambda creates a tiny function without a name. run_watch calls it every round,
        # and it runs run_check with our four values.
        run_watch(
            lambda: run_check(config_path, data_path, webhook_url, problems_path),
            args.interval * 60, # minutes -> seconds, because time.sleep counts in seconds
        )
    except KeyboardInterrupt:
        # Pressing Ctrl+C in the terminal raises KeyboardInterrupt. We catch it
        # to say goodbye politely instead of printing a long error.
        logger.info("Stopped by user")

if __name__ == "__main__":
    main()
