"""
Downloading pages with a real, hidden browser (Playwright + Chromium), for shops that
build their page with JavaScript.

A normal download (fetching.py) gets the page's HTML exactly as the server sends it.
Many shops send an almost empty page plus JavaScript code that adds the buy button
afterwards, inside your browser. Only a real browser runs that code, so here we start one
without a window ("headless"), let the page build itself, and read the finished HTML.

SECURITY: running JavaScript from websites means running code written by strangers.
A real browser is built for exactly that, but we still lock it down as much as we can:
    - Chromium's sandbox is ON: page code runs in a "locked room" with no access to your files
    - a brand-new, empty browser for every page: no cookies, logins or history are kept or shared
    - downloads, service workers and permissions (camera, location...) are refused
    - HTTPS certificates are checked (a fake shop can't pretend to be the real one)
    - pages can't reach devices on your home network (router, printer...), see block_reason
    - pop-up windows are closed, and pages have a time limit and a size limit
    - we only READ the finished HTML; nothing from the page is ever run by our Python code
"""
from urllib.parse import urljoin, urlsplit

from src import backoff, fetching
from src.log_setup import logger

# Time limits, in milliseconds (Playwright counts in ms: 30_000 ms = 30 seconds).
# The "_" inside numbers is only there to make them easier to read: 30_000 == 30000.
PAGE_TIMEOUT_MS = 30_000   # the page must start showing within this time
SETTLE_TIMEOUT_MS = 10_000 # extra time we give the JavaScript to finish building the page

# Things a page loads that we never need to read a button or a price. Blocking them
# makes the check faster and gives a hostile page fewer ways to attack (images, videos
# and fonts are classic places where browser security bugs were found).
BLOCKED_RESOURCE_TYPES = {"image", "media", "font"}

def block_reason(request_url, resource_type, page_host):
    """
    Decides whether the browser may make one request. Returns why it's blocked, or None
    to let it through. It's a separate function so tests can check every rule without
    starting a browser.

    - page_host is the host of the product page itself (from products.json)
    - Only http and https are allowed: no "file://" (your files), "ftp://" and so on.
    - The local network rule protects you from a known attack: a web page's JavaScript
      asks YOUR browser to send requests to your router or printer (which trust anything
      coming from inside your home). The only exception is when the product page itself
      is local, which only happens in our tests.
    """
    parts = urlsplit(request_url)
    if parts.scheme not in ("http", "https"):
        return f"{parts.scheme}: addresses are not allowed"
    if resource_type in BLOCKED_RESOURCE_TYPES:
        return f"{resource_type} files are not needed"
    if fetching.is_local_address(parts.hostname) and parts.hostname != page_host:
        return "requests to your local network are not allowed"
    return None

def fetch_page_with_browser(url):
    """
    Opens url in a fresh hidden browser, waits for the JavaScript to build the page and
    returns the finished HTML. Any problem is raised as fetching.BrowserFetchError, so the
    rest of the program handles it exactly like a failed normal download.
    """
    # Imported here so the rest of the monitor still works if Playwright isn't installed
    try:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise fetching.BrowserFetchError(
            "Playwright is not installed. Run: python -m pip install -r requirements.txt"
        )

    page_host = urlsplit(url).hostname
    blocked_count = 0
    page_block_reason = None # set if the product page ITSELF had to be blocked

    def block(request, blocked_url, reason):
        # nonlocal lets this inner function change the variables of the function around it
        nonlocal blocked_count, page_block_reason
        blocked_count += 1
        logger.debug("Browser blocked %s (%s)", blocked_url[:100], reason)
        if request.is_navigation_request() and request.frame.parent_frame is None:
            page_block_reason = reason # the main page, not a piece inside it

    def handle_request(route):
        """
        The browser asks us about EVERY request the page makes, before sending it.

        Why we download it ourselves instead of just saying "go ahead": if the answer is a
        redirect ("moved, go to http://192.168.1.1/"), the browser follows it WITHOUT
        asking us again (we tested this). So we follow redirects ourselves, one at a
        time with max_redirects=0, check every new address, and give the browser only
        the final answer with route.fulfill(...).
        """
        request = route.request
        reason = block_reason(request.url, request.resource_type, page_host)
        if reason:
            block(request, request.url, reason)
            route.abort()
            return

        try:
            url = request.url
            # The first step repeats the browser's request exactly (method, headers, form data)
            response = route.fetch(max_redirects=0)
            for _ in range(fetching.MAX_REDIRECTS):
                location = response.headers.get("location")
                if not (300 <= response.status < 400 and location):
                    break # not a redirect: this is the real answer
                # urljoin turns a short "/new-page" into a full address based on the current one
                url = urljoin(url, location)
                reason = block_reason(url, request.resource_type, page_host)
                if reason:
                    block(request, url, f"redirect: {reason}")
                    route.abort()
                    return
                # Following a redirect is always a plain GET; context.request shares the
                # browser's cookies, so the shop sees one consistent visitor
                response = context.request.get(url, max_redirects=0)
            else:
                # "else" on a for loop runs when the loop finished WITHOUT "break":
                # here, that means still redirecting after MAX_REDIRECTS steps
                block(request, url, "too many redirects")
                route.abort()
                return
            route.fulfill(response=response)
        except PlaywrightError as error:
            # The request failed (no connection, timeout...): the page just misses that piece
            logger.debug("Browser request failed: %s", str(error).splitlines()[0][:150])
            route.abort()

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                headless=True,         # no window
                chromium_sandbox=True, # Playwright turns the sandbox OFF by default; we want it ON
            )
            try: # "finally" below closes the browser whatever happens
                context = browser.new_context( # a brand-new, empty browser profile
                    user_agent=fetching.DEFAULT_HEADERS["User-Agent"],
                    locale="es-ES", # Spanish texts, like the normal download asks for
                    accept_downloads=False,
                    service_workers="block", # background scripts that could stay installed
                    permissions=[],          # no camera, microphone, location, notifications...
                    ignore_https_errors=False, # check certificates (this is the default; written for clarity)
                )
                context.route("**/*", handle_request) # "**/*" = every request

                page = context.new_page()
                page.on("popup", lambda popup: popup.close()) # close any pop-up window right away

                response = page.goto(url, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT_MS)
                if response is None:
                    raise fetching.BrowserFetchError("the browser received no page")
                if response.status in backoff.SLOW_DOWN_CODES:
                    # Playwright gives header names in lowercase
                    raise fetching.ShopRefusedError(response.status, response.headers.get("retry-after"))
                if response.status >= 400:
                    raise fetching.BrowserFetchError(f"the shop answered with error {response.status}")

                # "networkidle" = no network activity for a moment, usually meaning the
                # JavaScript has finished. Some pages never go quiet (live chats, trackers),
                # so after SETTLE_TIMEOUT_MS we just read what's there.
                try:
                    page.wait_for_load_state("networkidle", timeout=SETTLE_TIMEOUT_MS)
                except PlaywrightTimeoutError:
                    logger.debug("Page kept loading; reading it as it is now")

                html = page.content() # the finished HTML, after the JavaScript ran
            finally:
                browser.close()
    except PlaywrightError as error:
        if page_block_reason:
            # We blocked the page itself; say why instead of the browser's vague "ERR_FAILED"
            raise fetching.UnsafeAddressError(f"the page was blocked: {page_block_reason}") from error
        details = str(error)
        if "Executable doesn't exist" in details:
            raise fetching.BrowserFetchError(
                "the browser is not installed. Run: python -m playwright install --only-shell chromium"
            ) from error
        # Playwright errors can be many lines long; the first line says what happened
        raise fetching.BrowserFetchError(details.strip().splitlines()[0][:200]) from error

    if blocked_count:
        logger.debug("Browser blocked %d requests on %s", blocked_count, url)

    if len(html.encode("utf-8")) > fetching.MAX_PAGE_BYTES:
        raise fetching.PageTooLargeError(
            f"the page is larger than {fetching.MAX_PAGE_BYTES // (1024 * 1024)} MB"
        )
    return html
