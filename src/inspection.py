"""The --inspect report: shows what the monitor "sees" on each product page."""
import httpx
from bs4 import BeautifulSoup
from soupsieve import SelectorSyntaxError

# "from src import fetching" lets us write fetching.fetch_page(...): you can see
# which file each function comes from, and tests can swap fetch_page in ONE place.
from src import config, detection, fetching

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
    used_text = detection.extract_element_text(html, selectors)
    if used_text is None:
        in_matches, out_matches = set(), set()
    else:
        in_matches, out_matches = detection.find_matching_phrases(
            used_text, in_stock_text, out_of_stock_text
        )

    return {
        "selectors": selector_results,
        "used_text": used_text,
        "in_matches": in_matches,
        "out_matches": out_matches,
        "status": detection.is_in_stock(used_text, in_stock_text, out_of_stock_text),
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
    elif report["status"] == detection.UNKNOWN:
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
    products = config.load_products(config_path)
    if products is None:
        return

    for position, product in enumerate(products, start=1):
        print() # an empty line between products
        if not config.is_valid_product(product):
            print(f"=== Product #{position} ===\nInvalid product in products.json (missing or empty field)")
            continue

        try:
            html = fetching.fetch_page(product["url"])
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
