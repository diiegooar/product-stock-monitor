"""The --inspect report: shows what the monitor "sees" on each product page."""
import httpx
from bs4 import BeautifulSoup
from soupsieve import SelectorSyntaxError

# "from src import fetching" lets us write fetching.fetch_page(...): you can see
# which file each function comes from, and tests can swap fetch_page in ONE place.
from src import config, detection, fetching, prices, structured_data

def inspect_html(html, selectors, in_stock_text, out_of_stock_text, price_selectors=None):
    """
    Collects everything the monitor "sees" on a page, to help you fix a product's settings.
    Returns a dictionary (named values) with:
    - "selectors": for EACH selector, whether it was found, not found or invalid, and its text
    - "used_text": the text the real check uses (from the first selector that found something)
    - "in_matches" / "out_matches": which of your phrases matched that text
    - "status": the final answer (IN_STOCK, OUT_OF_STOCK or UNKNOWN)
    - "price_text" / "price": only if the product has a price_selector. The text found
      by the price selector and the number read from it (None when not found)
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

    report = {
        "selectors": selector_results,
        "used_text": used_text,
        "in_matches": in_matches,
        "out_matches": out_matches,
        "status": detection.is_in_stock(used_text, in_stock_text, out_of_stock_text),
    }

    if price_selectors:
        # Again the same functions the real check uses
        price_text = prices.extract_price_text(html, price_selectors)
        report["price_text"] = price_text
        report["price"] = prices.parse_price(price_text)

    return report

def format_inspection(name, url, report, used_browser=False):
    """
    Turns the report from inspect_html into readable lines of text, with a hint
    when something looks wrong. Returns one text with line breaks ("\\n") in it.
    used_browser says whether the page was read with the hidden browser (use_browser).
    """
    method = "hidden browser (use_browser)" if used_browser else "normal download"
    lines = [
        f"=== {name} ===",
        f"URL: {url}",
        f"Read with: {method}",
        "Selectors (tried in order, the first one found is used):",
    ]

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

    # "in report" asks whether the dictionary HAS that key: only products with a price_selector
    if "price_text" in report:
        if report["price_text"] is None:
            lines.append("Price: no price_selector found anything")
        elif report["price"] is None:
            lines.append(f'Price: found "{report["price_text"]}", but it contains no number')
        else:
            lines.append(f'Price: "{report["price_text"]}" -> {prices.format_price(report["price"])}')

    # Hints for the three usual problems
    if report["used_text"] is None:
        hint = (
            "Hint: no selector found anything. Right-click the button > Inspect to check the "
            "selector."
        )
        if not used_browser:
            hint += (
                " If the selector is right, the shop probably adds the button with JavaScript: "
                'add "use_browser": true to this product in products.json.'
            )
        lines.append(hint)
    elif report["in_matches"] and report["out_matches"]:
        lines.append("Hint: phrases from BOTH lists matched, so the monitor can't decide.")
    elif report["status"] == detection.UNKNOWN:
        lines.append(
            "Hint: the button was found, but none of your phrases matched its text. "
            "Add part of the text above to in_stock_text or out_of_stock_text."
        )

    return "\n".join(lines) # glue the lines together, one per row

def describe_structured_data(data):
    """A one-line summary of what automatic mode reads on a page."""
    if data["source"] is None:
        return "none"
    price = prices.format_price(data["price"]) if data["price"] is not None else "no price"
    return f"{data['status']}, {price} (from the page's {data['source']} product data)"

def format_automatic_inspection(name, url, data, used_browser=False, source="", price_report=None):
    """
    The report for a product in AUTOMATIC MODE: what product data the page contains
    (each offer, its availability and price) and what the monitor concludes from it.
    price_report: (price text, price) when a price_selector is used instead of the data's price.
    """
    method = "hidden browser (use_browser)" if used_browser else "normal download"
    lines = [f"=== {name} ===", f"URL: {url}", f"Read with: {method}", f"Settings from: {source}"]

    if data["source"] is None:
        lines.append("Product data found: none")
        lines.append(f"Result: {detection.UNKNOWN}")
        hint = (
            "Hint: this page has no standard product data, so automatic mode can't read it. "
            "Add stock_selector, in_stock_text and out_of_stock_text to this product "
            "(or a shop profile for this website in shops.json)."
        )
        if not used_browser:
            hint += ' If the shop builds the page with JavaScript, try "use_browser": true first.'
        lines.append(hint)
        return "\n".join(lines)

    lines.append(f"Product data found: {data['source']}, {len(data['offers'])} offer(s)")
    for number, offer in enumerate(data["offers"][:10], start=1): # [:10] = at most 10 lines
        price = prices.format_price(offer["price"]) if offer["price"] is not None else "no price"
        availability = offer["availability"] or "(not given)"
        lines.append(f'  {number}. availability "{availability}" -> {offer["status"]}, price {price}')
    lines.append(f"Result: {data['status']}")

    if price_report is not None:
        price_text, price = price_report
        shown = prices.format_price(price) if price is not None else "not found"
        lines.append(f'Price (from price_selector): "{price_text}" -> {shown}')
    elif data["price"] is not None:
        lines.append(f"Price: {prices.format_price(data['price'])}")

    if data["status"] == detection.UNKNOWN:
        lines.append(
            "Hint: the product data doesn't say clearly whether it can be bought. "
            "Add selectors to this product (or a shop profile) to read the button instead."
        )
    return "\n".join(lines)

def run_inspect(config_path, shops_path=None):
    """
    The --inspect command: downloads each product page once and prints a report.
    It only LOOKS: it doesn't save statuses and never sends Discord messages.

    We use print() here instead of logger: this report is meant for you to read right now,
    while the log is a history of what the monitor did.
    """
    products = config.load_products(config_path)
    if products is None:
        return
    shops = config.load_shops(shops_path)
    if shops is None:
        return
    profiles, profile_problems = shops

    seen_names = set() # to find two products with the same name
    for position, product in enumerate(products, start=1):
        print() # an empty line between products
        problem = config.find_product_problem(product)
        settings = None
        if not problem:
            settings, problem = config.resolve_product(product, profiles, profile_problems)
        if not problem:
            problem = config.repeated_name_problem(settings, seen_names)
        if problem:
            print(f"=== {config.product_label(product, position)} ===\nInvalid in products.json: {problem}")
            continue

        name, url = settings["name"], settings["url"]
        use_browser = settings.get("use_browser", False)
        try:
            html = fetching.get_html(url, use_browser)
        except (httpx.HTTPError, fetching.FetchError) as error:
            print(f"=== {name} ===\nURL: {url}\nCould not download the page: {error}")
            continue

        data = structured_data.read_structured_data(html, url)
        price_selectors = settings.get("price_selector")

        if settings["mode"] == "automatic":
            price_report = None
            if price_selectors:
                price_text = prices.extract_price_text(html, price_selectors)
                price_report = (price_text, prices.parse_price(price_text))
            text = format_automatic_inspection(name, url, data, use_browser, settings["source"], price_report)
        else:
            report = inspect_html(
                html,
                settings["stock_selector"],
                settings["in_stock_text"],
                settings["out_of_stock_text"],
                price_selectors, # None if there is no price_selector
            )
            text = format_inspection(name, url, report, use_browser)
            # Two extra lines after "Read with:": where the settings came from, and what
            # automatic mode would say (to spot products that could be made simpler)
            lines = text.split("\n")
            lines.insert(3, f"Settings from: {settings['source']}")
            lines.append(f"Automatic mode would say: {describe_structured_data(data)}")
            text = "\n".join(lines)

        # A paused product is still inspected, so you can set it up before turning it on
        if not settings.get("enabled", True):
            text += '\nPaused: "enabled" is false, so the monitor skips this product for now.'
        print(text)
