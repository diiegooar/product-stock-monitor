import json
import re
from pathlib import Path

from bs4 import BeautifulSoup
import httpx

IN_STOCK = "IN_STOCK"
OUT_OF_STOCK = "OUT_OF_STOCK"
UNKNOWN = "UNKNOWN"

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
        print("Error: stock_data.json must contain a dictionary")
        return False
    
    try:
        data_path.parent.mkdir(parents=True, exist_ok=True) # exist_ok=True means don't fail if the folder is already there
        with open(data_path, 'w', encoding='utf-8') as file:
            json.dump(stock_data, file, indent=4)
            return True

    except OSError as error:
        print(f"Error: saving stock data: {error}")
        return False

def load_stock_data(data_path):
    try:
        with open(data_path, 'r', encoding='utf-8') as file:
            stock_data = json.load(file)
            if not isinstance(stock_data, dict):
                    print("Error: stock_data.json must contain a dictionary")
                    return None
    
        return stock_data
            
    except FileNotFoundError:
        return {}
    except json.JSONDecodeError:
        print("Error: stock_data.json contains invalid JSON")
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

# This function reads the JSON file and converts it into Python data. The result is a list of dictionaries
def load_products(config_path):
    try:
        with open(config_path, "r", encoding="utf-8") as file: # This statement opens the file and automatically closes it when the block finishes
            products = json.load(file) # Parses the JSON content into Python objects
            if not isinstance(products, list):
                print("Error: products.json must contain a list")
                return None

            return products
        
    except FileNotFoundError:
            print("File couldn't be found")
            return None   
    except json.JSONDecodeError:
        print("Error: products.json contains invalid JSON")
        return None
    
def main():
    project_root = Path(__file__).resolve().parent.parent # It locates the project's root directory based on where main.py lives. .resolve() turns path into its absolute resolved form
    config_path = project_root / "config" / "products.json"

    products = load_products(config_path)

    if products is None:
        print("Error: Couldn't load products")
        return

    data_path = project_root / "data" / "stock_data.json"

    stock_data = load_stock_data(data_path) # If you load the data after the loop, you won't have the previous statuses available when checking each product. So we load the data before

    if stock_data is None:
        print("Error: Couldn't load stock data")
        return

    for product in products:
        if not is_valid_product(product):
            print("Invalid product configuration. Skipping")
            continue
        
        name = product["name"]
        url = product["url"]
        selectors = product["stock_selector"]

        in_stock_text = product["in_stock_text"]
        out_of_stock_text = product["out_of_stock_text"]

        previous_status = stock_data.get(name)

        print(f"\nChecking: {name}")
        print(f"URL: {url}")

        result = check_product(url, selectors, in_stock_text, out_of_stock_text)

        if result["error"] is None:
            current_status = result["status"]

            print(f"Availability: {current_status}")

            if has_restocked(previous_status, current_status):
                print(f"RESTOCKED: {name}")
            if current_status in (IN_STOCK, OUT_OF_STOCK):
                stock_data[name] = current_status
        else:
            print(f"Check failed: {result['error']}")

    if save_stock_data(data_path, stock_data):
        print("File saved succesfully")
    else: 
        print("Error: File couldn't be saved")



if __name__ == "__main__":
    main()