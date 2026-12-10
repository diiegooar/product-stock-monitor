import json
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
        return found_element.get_text(strip=True)

    return None

def is_in_stock(button_text, in_stock_text, out_of_stock_text):
    if button_text is None:
        return UNKNOWN

    button_text = button_text.strip().lower()

    normalized_in_stock_text = [
        phrase.strip().lower()
        for phrase in in_stock_text
        ]

    normalized_out_of_stock_text = [
        phrase.strip().lower()
        for phrase in out_of_stock_text
    ]

    if button_text in normalized_in_stock_text and button_text in normalized_out_of_stock_text:
        return UNKNOWN
    if button_text in normalized_in_stock_text:
        return IN_STOCK
    elif button_text in normalized_out_of_stock_text:
        return OUT_OF_STOCK
    else:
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