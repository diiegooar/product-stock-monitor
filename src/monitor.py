"""The heart of the monitor: checking products, the watch loop and counting problems."""
import time

import httpx

from src import config, detection, fetching, notify, prices, storage
from src.log_setup import logger

# After how many problem checks IN A ROW (page not downloaded, or result UNKNOWN) you get
# a Discord warning. With checks every 10 minutes, 5 means about 50 minutes of problems.
# A single problem is often temporary (a slow shop), so we don't warn about that.
PROBLEM_ALERT_AFTER = 5

def has_restocked(previous_status, current_status):
    return previous_status == detection.OUT_OF_STOCK and current_status == detection.IN_STOCK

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

def check_product(url, selectors, in_stock_text, out_of_stock_text, price_selectors=None, use_browser=False):
    """
    Downloads the page ONCE and reads both the stock status and (if you asked for it) the price.

    price_selectors=None means "this product has no price_selector": the price is then None.
    The "=None" is a default value, used when the caller doesn't pass that argument.
    use_browser=True downloads the page with the hidden browser (for JavaScript pages).
    """
    try:
        html = fetching.get_html(url, use_browser)
    # A tuple (A, B) after "except" catches either kind of error:
    # httpx errors from a normal download, or our own FetchError (page too big, browser problem)
    except (httpx.HTTPError, fetching.FetchError) as error:
        return {
            "status": None,
            "price": None,
            "error": str(error),
        }

    price = None
    if price_selectors:
        price = prices.extract_price(html, price_selectors)

    return {
        "status": detection.detect_stock_from_html(html, selectors, in_stock_text, out_of_stock_text),
        "price": price,
        "error": None,
    }

def has_price_dropped(previous_price, current_price):
    """
    True only when we know BOTH prices and the new one is lower.
    The first time we see a product there is no previous price, so no alert.
    """
    if previous_price is None or current_price is None:
        return False
    return current_price < previous_price

def run_check(config_path, data_path, webhook_url, problems_path, prices_path):
    """
    ONE round of checking: read the product list, check every product once,
    send alerts for restocks and save the results. In watch mode this function
    is simply called again and again.

    The files are read again in every round, so you can edit products.json
    while the monitor is running and the next round will use your changes.

    problems_path is the file that remembers how many problem checks in a row
    each product has had, so the count survives when you restart the program.
    prices_path is the file with the last price seen for each product (only products
    that have a price_selector in products.json).
    """
    logger.info("Stock check started")

    products = config.load_products(config_path)

    if products is None:
        logger.error("Skipping this check: could not load products")
        return

    stock_data = storage.load_stock_data(data_path) # If you load the data after the loop, you won't have the previous statuses available when checking each product. So we load the data before

    if stock_data is None:
        logger.error("Skipping this check: could not load stock data")
        return

    # It's also a dictionary {product name: count}, so the same load function works.
    # If this file is broken, we just start counting again: it's not worth stopping the check.
    problem_counts = storage.load_stock_data(problems_path)
    if problem_counts is None:
        logger.warning("Problem counts could not be read. Starting them again from 0")
        problem_counts = {}

    # Same idea for prices: {product name: last price}. If the file is broken we start
    # again, the only cost is that the next round can't compare (so no price alert once).
    price_data = storage.load_stock_data(prices_path)
    if price_data is None:
        logger.warning("Saved prices could not be read. Starting them again")
        price_data = {}

    # enumerate(..., start=1) gives us a position number, useful to find a broken entry in products.json
    for position, product in enumerate(products, start=1):
        problem = config.find_product_problem(product)
        if problem:
            logger.warning(
                "%s in products.json is invalid: %s. Skipping it",
                config.product_label(product, position), problem,
            )
            continue

        name = product["name"]
        url = product["url"]
        selectors = product["stock_selector"]

        in_stock_text = product["in_stock_text"]
        out_of_stock_text = product["out_of_stock_text"]

        previous_status = stock_data.get(name)

        logger.info("Checking %s", name)
        logger.debug("URL: %s", url)

        # .get() returns None when the product has no "price_selector" (it's optional)
        price_selectors = product.get("price_selector")

        result = check_product(
            url, selectors, in_stock_text, out_of_stock_text, price_selectors,
            product.get("use_browser", False), # False if the product doesn't say
        )

        # problem_reason stays None when everything went fine
        problem_reason = None

        if result["error"] is None:
            current_status = result["status"]

            logger.info("%s: %s", name, current_status)

            if has_restocked(previous_status, current_status):
                logger.info("RESTOCKED: %s", name)
                if webhook_url:
                    notify.send_discord_notification(webhook_url, notify.build_restock_message(name, url))
            if current_status in (detection.IN_STOCK, detection.OUT_OF_STOCK):
                stock_data[name] = current_status
            else:
                problem_reason = "the button or its text was not recognized (result UNKNOWN)"

            if price_selectors:
                check_price(name, url, result["price"], price_data, webhook_url)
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
                notify.send_discord_notification(
                    webhook_url, notify.build_problem_message(name, count, problem_reason)
                )
        elif alert == "recovered":
            logger.info("%s can be read again", name)
            if webhook_url:
                notify.send_discord_notification(webhook_url, notify.build_recovered_message(name))

    if storage.save_stock_data(data_path, stock_data):
        logger.debug("Stock data saved to %s", data_path)
    storage.save_stock_data(problems_path, problem_counts)
    storage.save_stock_data(prices_path, price_data)

    logger.info("Stock check finished")

def check_price(name, url, current_price, price_data, webhook_url):
    """
    Handles the price of one product: logs it, compares it with the last one saved,
    sends a Discord alert if it dropped, and remembers the new price.

    price_data is the dictionary {product name: last price}. Changing it here also
    changes it for run_check (it's the same dictionary, not a copy), which saves it at the end.
    """
    if current_price is None:
        # The price element wasn't found or had no number. We keep the old price saved,
        # so a temporary problem doesn't make the next real price look like a "drop".
        logger.warning("Price not found for %s. Run --inspect to check price_selector", name)
        return

    previous_price = price_data.get(name)
    logger.info("%s price: %s", name, prices.format_price(current_price))

    if has_price_dropped(previous_price, current_price):
        logger.info(
            "PRICE DROP: %s from %s to %s",
            name, prices.format_price(previous_price), prices.format_price(current_price),
        )
        if webhook_url:
            notify.send_discord_notification(
                webhook_url,
                notify.build_price_drop_message(name, previous_price, current_price, url),
            )

    price_data[name] = current_price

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
