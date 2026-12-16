"""Downloading product pages from the shops."""
import ipaddress
from urllib.parse import urlsplit

import httpx

from src import backoff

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

# The biggest page we accept: 5 MB. Normal product pages are far smaller (usually under 1 MB).
# Without a limit, a broken or malicious server could send an endless page and fill
# the computer's memory until the program (or the whole PC) slows down or crashes.
MAX_PAGE_BYTES = 5 * 1024 * 1024

# How many times in a row a page may say "I moved, go there instead" (a redirect).
# Real shops use one or two; an endless chain is a broken or hostile server.
MAX_REDIRECTS = 5

# Names that always mean "a device on this computer or this home network"
LOCAL_HOST_NAMES = {"localhost"}
LOCAL_HOST_ENDINGS = (".localhost", ".local", ".lan", ".internal", ".home.arpa")

class FetchError(Exception):
    """
    Our own kind of error for "the page could not be downloaded", for problems that are
    not httpx errors (a page too big, a browser problem...).

    "class FetchError(Exception)" creates a new error type based on Python's general
    Exception. The code that checks products can then catch exactly these errors with
    "except FetchError", and any OTHER unexpected error still shows up as a real bug.
    """

class PageTooLargeError(FetchError):
    """The page is bigger than MAX_PAGE_BYTES. It's a FetchError too, so it's caught the same way."""

class BrowserFetchError(FetchError):
    """The hidden browser could not load the page (see browser.py)."""

class UnsafeAddressError(FetchError):
    """A page tried to send us to a device on your local network."""

class ShopRefusedError(FetchError):
    """
    The shop answered "slow down" or "go away" (429, 403 or 503, see backoff.py).
    It remembers the code and the shop's Retry-After header, so the monitor can decide
    how long to leave that website alone.

    __init__ runs when the error is created: ShopRefusedError(429, "120").
    super().__init__(message) passes the readable message to Exception, so str(error)
    still gives a normal sentence, like every other error.
    """
    def __init__(self, status_code, retry_after=None):
        meaning = backoff.SLOW_DOWN_CODES.get(status_code, "refused")
        super().__init__(f"the shop answered {status_code} ({meaning})")
        self.status_code = status_code
        self.retry_after = retry_after # the header's text, or None

def is_local_address(host):
    """
    True if host points to this computer or to the local network: "localhost",
    "192.168.1.1", "10.0.0.5", "printer.local"...

    ipaddress.ip_address("192.168.1.1") understands IP addresses and knows which ranges
    are private. A normal name like "shop.example" is not an IP address, so it raises
    ValueError, and we only check its ending.
    """
    if not host:
        return False
    host = host.lower().strip("[]") # IPv6 addresses come in brackets: [::1]
    if host in LOCAL_HOST_NAMES or host.endswith(LOCAL_HOST_ENDINGS):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_private or address.is_loopback or address.is_link_local or address.is_unspecified

def check_redirect_is_safe(original_url, new_url):
    """
    Stops a known trick: a hostile website answers "this page moved to http://192.168.1.1/..."
    so that YOUR computer sends a request to your router or printer, which trust anything
    coming from inside your home. Being redirected to a local address is only allowed if
    the product URL itself was that same local address (which only happens in tests).
    """
    original_host = urlsplit(original_url).hostname
    new_host = urlsplit(new_url).hostname
    if is_local_address(new_host) and new_host != original_host:
        raise UnsafeAddressError("the page tried to redirect to your local network")

def fetch_page(url):
    """
    Downloads a page and returns its HTML text.

    - Redirects ("this page moved, go there") are followed by us, one at a time, so we can
      check every new address before going there (see check_redirect_is_safe).
    - raise_for_status() raises an HTTP error if the server answered with an error code
    """
    current_url = url
    for _ in range(MAX_REDIRECTS + 1): # "_" because we don't need the round number
        html, next_url = download_once(current_url)
        if next_url is None:
            return html
        check_redirect_is_safe(url, next_url)
        current_url = next_url
    raise FetchError(f"the page redirected more than {MAX_REDIRECTS} times")

def download_once(url):
    """
    One request. Returns (html, None) for a normal page, or (None, next_url) for a redirect.

    - httpx.stream(...) opens the connection but does NOT read the whole page at once.
      We read it in small pieces ("chunks") and stop as soon as it gets too big.
      "with" makes sure the connection is closed at the end, even after an error.
    """
    with httpx.stream(
        "GET",
        url,
        headers=DEFAULT_HEADERS,
        timeout=10,
        follow_redirects=False, # we follow them ourselves, after checking them
    ) as response:
        if response.is_redirect:
            # next_request is the request httpx WOULD send next. It already turns a short
            # "Location: /new-page" into a full address, using the current page's address.
            return None, str(response.next_request.url)

        # "Slow down" answers get their own error, so the monitor can pause this website
        if response.status_code in backoff.SLOW_DOWN_CODES:
            raise ShopRefusedError(response.status_code, response.headers.get("Retry-After"))

        response.raise_for_status()

        # Many servers announce the size first (the Content-Length header). If it's already
        # too big, we don't even start reading.
        announced_size = response.headers.get("Content-Length", "")
        if announced_size.isdigit() and int(announced_size) > MAX_PAGE_BYTES:
            raise PageTooLargeError(f"the page is larger than {MAX_PAGE_BYTES // (1024 * 1024)} MB")

        # The announced size can be missing or false, so we also count while reading
        chunks = []
        total_size = 0
        for chunk in response.iter_bytes():
            total_size += len(chunk)
            if total_size > MAX_PAGE_BYTES:
                raise PageTooLargeError(f"the page is larger than {MAX_PAGE_BYTES // (1024 * 1024)} MB")
            chunks.append(chunk)

        # The pieces are bytes (raw data). decode() turns them into text using the page's
        # character encoding (usually UTF-8). errors="replace" puts a "?" symbol in place of
        # any broken character instead of crashing.
        return b"".join(chunks).decode(response.encoding or "utf-8", errors="replace"), None

def get_html(url, use_browser=False):
    """
    The one function the rest of the program uses to get a page's HTML.
    use_browser=True means "this shop builds its page with JavaScript": use the hidden browser.
    """
    if use_browser:
        # Imported here, inside the function, on purpose: browser.py itself imports this file,
        # and two files importing each other at the very top can break Python's loading order.
        from src import browser
        return browser.fetch_page_with_browser(url)
    return fetch_page(url)
