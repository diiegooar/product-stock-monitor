"""The heart of the monitor: checking products, the watch loop and counting problems."""
import time
from dataclasses import dataclass, field

import httpx

from src import (
    alerts, backoff, config, detection, fetching, heartbeat, history, notify, prices, storage,
    structured_data,
)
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
    Downloads the page ONCE and reads both the stock status and the price.

    - With selectors: the status comes from the button text, and the price from
      price_selectors if given (price_selectors=None means "no price tracking").
    - With selectors=None: AUTOMATIC MODE. Status and price come from the standard product
      data inside the page (structured_data.py). A price_selector, if given, still wins.
    The "=None" is a default value, used when the caller doesn't pass that argument.
    use_browser=True downloads the page with the hidden browser (for JavaScript pages).
    The result's "refused" is the ShopRefusedError when the shop said "slow down"
    (so run_check can pause that website), and None otherwise.
    """
    try:
        html = fetching.get_html(url, use_browser)
    # A tuple (A, B) after "except" catches either kind of error:
    # httpx errors from a normal download, or our own FetchError (page too big, browser problem)
    except (httpx.HTTPError, fetching.FetchError) as error:
        # isinstance checks which KIND of error it is. ShopRefusedError is a FetchError too,
        # so it was caught above; here we just note it separately.
        return {
            "status": None,
            "price": None,
            "error": str(error),
            "refused": error if isinstance(error, fetching.ShopRefusedError) else None,
        }

    if selectors:
        status = detection.detect_stock_from_html(html, selectors, in_stock_text, out_of_stock_text)
        price = prices.extract_price(html, price_selectors) if price_selectors else None
    else:
        data = structured_data.read_structured_data(html, url)
        status = data["status"]
        price = prices.extract_price(html, price_selectors) if price_selectors else data["price"]

    return {
        "status": status,
        "price": price,
        "error": None,
        "refused": None,
    }

def has_price_dropped(previous_price, current_price):
    """
    True only when we know BOTH prices and the new one is lower.
    The first time we see a product there is no previous price, so no alert.
    """
    if previous_price is None or current_price is None:
        return False
    return current_price < previous_price

@dataclass
class Memory:
    """
    Everything the monitor knows during one round, kept together so it can be passed to
    other functions as ONE value instead of ten.

    @dataclass is a shortcut: Python writes the code that creates the object from this list
    of names. field(default_factory=list) means "start with a new empty list".
    """
    webhook_url: str
    profiles: dict          # shop profiles, and what's wrong with the invalid ones
    profile_problems: dict
    stock_data: dict        # {product name: last status}
    problem_counts: dict    # {product name: problem checks in a row}
    price_data: dict        # {product name: last price}
    backoff_data: dict      # {website: {"strikes": ..., "until": ...}} for websites that asked us to slow down
    pending_alerts: list    # alerts Discord hasn't accepted yet (see alerts.py)
    history_rows: list = field(default_factory=list) # this round's changes, written to the history at the end
    seen_names: set = field(default_factory=set)     # to find two products with the same name

def send_alert(memory, message):
    """Sends a Discord message, or keeps it for the next round if Discord can't be reached."""
    alerts.send_or_keep(memory.webhook_url, message, memory.pending_alerts)

def count_problem(memory, name, problem_reason):
    """
    Counts the problem checks in a row of one product, and warns you (once) if it keeps
    happening. problem_reason=None means this check went fine.
    """
    previous_count = memory.problem_counts.get(name, 0)
    if not isinstance(previous_count, int):
        previous_count = 0 # the file was damaged or edited by hand: count again

    count, alert = track_problem(previous_count, problem_reason is not None)
    if count > 0:
        memory.problem_counts[name] = count
    else:
        memory.problem_counts.pop(name, None) # remove the product from the counts: no problem now

    if alert == "problem":
        logger.warning("%s has had %d problem checks in a row", name, count)
        send_alert(memory, notify.build_problem_message(name, count, problem_reason))
    elif alert == "recovered":
        logger.info("%s can be read again", name)
        send_alert(memory, notify.build_recovered_message(name))

def check_one_product(product, position, memory):
    """
    Checks one product from products.json: reads its page, sends its alerts and updates memory.
    position is its place in the file (1, 2, 3...), useful to find a broken entry.
    Returns how it ended (OK, PROBLEM, WAITING... see heartbeat.py), for the daily message.
    """
    problem = config.find_product_problem(product)
    settings = None
    if not problem:
        # The final settings: the product's own, its shop profile, or automatic mode
        settings, problem = config.resolve_product(product, memory.profiles, memory.profile_problems)
    if not problem:
        problem = config.repeated_name_problem(settings, memory.seen_names)
    if problem:
        logger.warning(
            "%s in products.json is invalid: %s. Skipping it",
            config.product_label(product, position), problem,
        )
        return heartbeat.INVALID

    name = settings["name"]
    url = settings["url"]
    automatic = settings["mode"] == "automatic"

    # "enabled": false pauses a product without deleting it. Nothing is downloaded and
    # nothing saved about it changes, so when you turn it back on it continues where it was.
    # .get("enabled", True): a product that doesn't say is enabled.
    if not settings.get("enabled", True):
        logger.info("Skipping %s: paused (\"enabled\": false)", name)
        return heartbeat.PAUSED

    previous_status = memory.stock_data.get(name)

    # Is this website paused because it asked us to slow down? Then we don't visit it.
    # Nothing is changed for the product: its status, price and problem count stay as they were.
    website = backoff.website_of(url)
    pause_end = backoff.paused_until(memory.backoff_data, website, backoff.now_utc())
    if pause_end:
        logger.info(
            "Skipping %s: %s asked us to slow down. Next try after %s",
            name, website, backoff.local_time(pause_end),
        )
        return heartbeat.WAITING

    logger.info("Checking %s", name)
    logger.debug("URL: %s | settings from: %s", url, settings["source"])

    # .get() returns None when a setting isn't there (they are optional)
    price_selectors = settings.get("price_selector")

    result = check_product(
        url,
        settings.get("stock_selector"), # None in automatic mode
        settings.get("in_stock_text"),
        settings.get("out_of_stock_text"),
        price_selectors,
        settings.get("use_browser", False), # False if nothing says otherwise
    )

    # problem_reason stays None when everything went fine
    problem_reason = None

    # The shop said "slow down": pause the whole website, longer each time it happens.
    # Any other answer means the website talked to us normally: forget its strikes.
    refused = result["refused"]
    if refused:
        pause_end = backoff.record_refusal(memory.backoff_data, website, refused.retry_after, backoff.now_utc())
        logger.warning(
            "%s answered %d. Pausing all its products until %s",
            website, refused.status_code, backoff.local_time(pause_end),
        )
    elif result["error"] is None and backoff.record_success(memory.backoff_data, website):
        logger.info("%s answers normally again", website)

    if result["error"] is None:
        current_status = result["status"]

        logger.info("%s: %s", name, current_status)

        if has_restocked(previous_status, current_status):
            logger.info("RESTOCKED: %s", name)
            send_alert(memory, notify.build_restock_message(name, url))
        if current_status in (detection.IN_STOCK, detection.OUT_OF_STOCK):
            memory.stock_data[name] = current_status
        elif automatic:
            problem_reason = (
                "the page has no product data the monitor can read automatically "
                "(add selectors to the product or a shop profile)"
            )
        else:
            problem_reason = "the button or its text was not recognized (result UNKNOWN)"

        # Prices are tracked when you gave a price_selector, and in automatic mode
        # (the page's product data includes the price). If automatic mode found no
        # product data at all, that problem is already reported above: no price warning too.
        # We read the last price BEFORE check_price, because check_price replaces it
        previous_price = memory.price_data.get(name)
        if price_selectors or (automatic and current_status != detection.UNKNOWN):
            check_price(name, url, result["price"], memory, current_status)

        # Anything new since the last check? Then it goes in the history
        event = history.describe_changes(previous_status, current_status, previous_price, result["price"])
        if event:
            memory.history_rows.append(history.make_row(name, memory.stock_data.get(name), result["price"], event))
    else:
        # One product failing is not fatal: we log it and move on to the next one
        logger.warning("Check failed for %s: %s", name, result["error"])
        problem_reason = f"the page could not be downloaded ({result['error'][:150]})"

    count_problem(memory, name, problem_reason)

    if refused:
        return heartbeat.WAITING
    return heartbeat.PROBLEM if problem_reason else heartbeat.OK

def run_check(
    config_path, data_path, webhook_url, problems_path, prices_path,
    shops_path=None, backoff_path=None, history_path=None, pending_path=None, heartbeat_path=None,
):
    """
    ONE round of checking: read the product list, check every product once,
    send alerts for restocks and save the results. In watch mode this function
    is simply called again and again.

    The files are read again in every round, so you can edit products.json (and
    shops.json) while the monitor is running and the next round will use your changes.
    shops_path is the optional file with shop profiles (None = no shop profiles).

    problems_path is the file that remembers how many problem checks in a row
    each product has had, so the count survives when you restart the program.
    prices_path is the file with the last price seen for each product (only products
    that have a price_selector in products.json).
    backoff_path is the file with the websites that asked us to slow down (see backoff.py).
    None = remember them only during this round.
    history_path is the CSV file where every change (restock, sold out, price move) is
    added as a row (see history.py). None = no history.
    pending_path is the file with the alerts Discord hasn't accepted yet (see alerts.py).
    None = an alert that can't be sent is lost.
    heartbeat_path is the file with the date of the last daily "I'm alive" message (see
    heartbeat.py). None = don't send that message.
    """
    logger.info("Stock check started")

    # First of all, the alerts Discord didn't accept last time. This comes before everything
    # else, so a mistake in products.json can't hold back an alert that is already waiting
    pending_data = storage.load_stock_data(pending_path) if pending_path else {}
    if pending_data is None:
        logger.warning("The alerts waiting to be sent could not be read. Starting an empty list")
        pending_data = {}
    pending_alerts = alerts.read_pending(pending_data)
    if pending_alerts:
        alerts.resend_pending(webhook_url, pending_alerts)
        storage.save_stock_data(pending_path, {"alerts": pending_alerts})

    products = config.load_products(config_path)

    if products is None:
        logger.error("Skipping this check: could not load products")
        heartbeat.send_if_due(webhook_url, heartbeat_path, None)
        return

    shops = config.load_shops(shops_path)
    if shops is None:
        logger.error("Skipping this check: could not load shop profiles")
        heartbeat.send_if_due(webhook_url, heartbeat_path, None)
        return
    profiles, profile_problems = shops # a pair of values can be split into two variables

    stock_data, stock_was_damaged = storage.load_or_start_again(data_path) # If you load the data after the loop, you won't have the previous statuses available when checking each product. So we load the data before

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

    # {website: {"strikes": ..., "until": ...}} for websites that asked us to slow down
    backoff_data = storage.load_stock_data(backoff_path) if backoff_path else {}
    if backoff_data is None:
        logger.warning("Saved back-off pauses could not be read. Starting them again")
        backoff_data = {}

    memory = Memory(
        webhook_url, profiles, profile_problems,
        stock_data, problem_counts, price_data, backoff_data, pending_alerts,
    )
    if stock_was_damaged:
        send_alert(memory, notify.build_damaged_data_message())

    outcomes = [] # how each product ended, for the daily message
    # enumerate(..., start=1) gives us a position number together with each product
    for position, product in enumerate(products, start=1):
        try:
            outcomes.append(check_one_product(product, position, memory))
        except Exception as error:
            # Something nobody expected (a very strange page, a bug...). Only THIS product is
            # affected: we write the full error to the log and go on with the next one.
            label = config.product_label(product, position)
            logger.exception("Unexpected error while checking %s. Going on with the next one", label)
            has_name = isinstance(product, dict) and isinstance(product.get("name"), str)
            count_problem(
                memory, product["name"] if has_name else label,
                f"unexpected error ({type(error).__name__}), see logs/stock_monitor.log",
            )
            outcomes.append(heartbeat.PROBLEM)

    # The waiting alerts are saved first. If the program is stopped between these lines,
    # an alert may arrive twice, but it can't be lost
    if pending_path:
        storage.save_stock_data(pending_path, {"alerts": pending_alerts})
    if storage.save_stock_data(data_path, stock_data):
        logger.debug("Stock data saved to %s", data_path)
    storage.save_stock_data(problems_path, problem_counts)
    storage.save_stock_data(prices_path, price_data)
    if backoff_path:
        storage.save_stock_data(backoff_path, backoff_data)
    if history_path:
        history.append_rows(history_path, memory.history_rows)

    # Last of all: the message says the check worked, so the check must be really finished
    heartbeat.send_if_due(webhook_url, heartbeat_path, outcomes)

    logger.info("Stock check finished")

def check_price(name, url, current_price, memory, status=None):
    """
    Handles the price of one product: logs it, compares it with the last one saved,
    sends a Discord alert if it dropped, and remembers the new price.

    memory.price_data is the dictionary {product name: last price}. Changing it here also
    changes it for run_check (it's the same dictionary, not a copy), which saves it at the end.
    status is the stock status of this check, used to decide how worrying a missing price is.
    """
    if current_price is None:
        # The price element wasn't found or had no number. We keep the old price saved,
        # so a temporary problem doesn't make the next real price look like a "drop".
        if status == detection.OUT_OF_STOCK:
            # Many shops show "Agotado" instead of a price while sold out: that's normal,
            # so only a quiet debug line (not shown in the terminal), not a warning every round
            logger.debug("No price shown for %s while it's sold out", name)
        else:
            logger.warning("Price not found for %s. Run --inspect to check price_selector", name)
        return

    previous_price = memory.price_data.get(name)
    logger.info("%s price: %s", name, prices.format_price(current_price))

    if has_price_dropped(previous_price, current_price):
        logger.info(
            "PRICE DROP: %s from %s to %s",
            name, prices.format_price(previous_price), prices.format_price(current_price),
        )
        send_alert(memory, notify.build_price_drop_message(name, previous_price, current_price, url))

    memory.price_data[name] = current_price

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
