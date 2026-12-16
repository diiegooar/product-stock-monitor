"""Tests for reading JavaScript pages with the hidden browser (feature J)."""
import logging
import os

import pytest

from src import fetching
from src.browser import block_reason, fetch_page_with_browser
from src.fetching import is_local_address
from src.config import find_product_problem
from src.detection import IN_STOCK, UNKNOWN, detect_stock_from_html
from src.monitor import check_product
from src.prices import extract_price

# A shop page like the ones J is for: the buy button and the price do NOT exist in the
# HTML the server sends. JavaScript adds them a moment later.
# The page also tries two things we must block: loading an image, and sending a request
# to a device on the home network (192.168.1.1 is a typical router address).
JS_SHOP_PAGE = """<!doctype html>
<html><body>
<div id="shop">Loading...</div>
<img src="/picture.png">
<script>
  fetch("http://192.168.1.1/admin").catch(function () {});
  setTimeout(function () {
    document.getElementById("shop").innerHTML =
      '<button class="buy-button">Añadir al carrito</button><span class="price">29,99 €</span>';
  }, 300);
</script>
</body></html>"""

# --- The blocking rules (no browser needed) ---

@pytest.mark.parametrize("host, expected", [
    ("localhost", True),
    ("127.0.0.1", True),
    ("192.168.1.1", True),
    ("10.0.0.5", True),
    ("172.16.3.4", True),
    ("169.254.169.254", True),  # link-local: used by cloud servers for their secret settings
    ("[::1]", True),            # this computer, written in IPv6
    ("printer.local", True),
    ("router.lan", True),
    ("shop.example", False),
    ("93.184.215.14", False),   # a normal public internet address
    ("", False),
    (None, False),
])
def test_is_local_address(host, expected):
    assert is_local_address(host) is expected

@pytest.mark.parametrize("url, resource_type, page_host, blocked", [
    ("https://shop.example/app.js", "script", "shop.example", False),
    ("https://cdn.example/style.css", "stylesheet", "shop.example", False),
    ("https://shop.example/photo.jpg", "image", "shop.example", True),
    ("https://shop.example/video.mp4", "media", "shop.example", True),
    ("https://shop.example/font.woff2", "font", "shop.example", True),
    ("file:///C:/Users/secret.txt", "document", "shop.example", True),
    ("ftp://files.example/x", "document", "shop.example", True),
    ("http://192.168.1.1/admin", "fetch", "shop.example", True),  # the home router
    ("http://localhost:8080/", "xhr", "shop.example", True),
    ("http://127.0.0.1:5000/page", "document", "127.0.0.1", False), # the product page itself is local (tests)
])
def test_block_reason(url, resource_type, page_host, blocked):
    assert (block_reason(url, resource_type, page_host) is not None) is blocked

# --- use_browser in products.json ---

def make_product(**extra):
    product = {
        "name": "Pokemon Box",
        "url": "https://shop.example/box",
        "stock_selector": [".buy-button"],
        "in_stock_text": ["Añadir al carrito"],
        "out_of_stock_text": ["Agotado"],
    }
    product.update(extra)
    return product

def test_use_browser_true_or_false_is_valid():
    assert find_product_problem(make_product(use_browser=True)) is None
    assert find_product_problem(make_product(use_browser=False)) is None

@pytest.mark.parametrize("bad_value", ["true", "false", 1, None])
def test_use_browser_must_be_true_or_false(bad_value):
    assert find_product_problem(make_product(use_browser=bad_value)) == (
        '"use_browser" must be true or false, without quotes'
    )

# --- Choosing the download method ---

def test_get_html_uses_normal_download_by_default(monkeypatch):
    monkeypatch.setattr("src.fetching.fetch_page", lambda url: "normal")
    monkeypatch.setattr("src.browser.fetch_page_with_browser", lambda url: "browser")

    assert fetching.get_html("https://shop.example") == "normal"
    assert fetching.get_html("https://shop.example", use_browser=True) == "browser"

def test_browser_problem_becomes_an_error_result(monkeypatch):
    def broken_browser(url):
        raise fetching.BrowserFetchError("the browser is not installed")
    monkeypatch.setattr("src.browser.fetch_page_with_browser", broken_browser)

    result = check_product(
        "https://shop.example", [".buy-button"], ["Añadir al carrito"], ["Agotado"], use_browser=True
    )

    assert result["status"] is None
    assert "not installed" in result["error"]

# --- The real browser, against the local test website ---

@pytest.fixture(scope="module")
def real_browser():
    """
    Skips these tests if the browser can't start on this computer (for example right
    after cloning, before "playwright install"). scope="module" means we only try once.

    On GitHub Actions the variable REQUIRE_BROWSER_TESTS is set: there, a browser that
    can't start is a FAILURE, so the browser tests can never be silently skipped.
    """
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as playwright:
            playwright.chromium.launch(headless=True, chromium_sandbox=True).close()
    except Exception as error:
        reason = f"browser not available: {str(error).strip().splitlines()[0]}"
        if os.environ.get("REQUIRE_BROWSER_TESTS"):
            pytest.fail(reason)
        pytest.skip(reason)

def test_browser_sees_what_javascript_adds(real_browser, local_site):
    local_site.add_page("/box", JS_SHOP_PAGE)
    selectors, in_text, out_text = [".buy-button"], ["Añadir al carrito"], ["Agotado"]

    plain_html = fetching.fetch_page(local_site.url("/box"))
    browser_html = fetch_page_with_browser(local_site.url("/box"))

    # The normal download can't see the button; the browser can
    assert detect_stock_from_html(plain_html, selectors, in_text, out_text) == UNKNOWN
    assert detect_stock_from_html(browser_html, selectors, in_text, out_text) == IN_STOCK
    assert extract_price(browser_html, [".price"]) == 29.99

def test_browser_blocks_images_and_local_network(real_browser, local_site, caplog):
    caplog.set_level(logging.DEBUG, logger="stock_monitor")
    local_site.add_page("/box", JS_SHOP_PAGE)

    fetch_page_with_browser(local_site.url("/box"))

    assert "/box" in local_site.requests
    assert "/picture.png" not in local_site.requests # the image was never requested
    assert "192.168.1.1" in caplog.text               # the router request was blocked
    assert "local network" in caplog.text

def test_browser_reports_error_pages(real_browser, local_site):
    with pytest.raises(fetching.BrowserFetchError, match="404"):
        fetch_page_with_browser(local_site.url("/does-not-exist"))

def test_browser_reports_slow_down_answers(real_browser, local_site):
    # A shop that says "too many requests" in the browser must pause its website too
    local_site.add_page("/busy", b"Too many requests", status=429, headers={"Retry-After": "120"})

    with pytest.raises(fetching.ShopRefusedError) as caught:
        fetch_page_with_browser(local_site.url("/busy"))
    assert (caught.value.status_code, caught.value.retry_after) == (429, "120")

def test_browser_refuses_downloads(real_browser, local_site):
    # A page that is really a file download ("attachment") must not be saved anywhere
    local_site.add_page(
        "/file", b"MZ fake program", headers={
            "Content-Type": "application/octet-stream",
            "Content-Disposition": 'attachment; filename="setup.exe"',
        },
    )

    with pytest.raises(fetching.BrowserFetchError):
        fetch_page_with_browser(local_site.url("/file"))

def test_browser_refuses_huge_pages(real_browser, local_site):
    # The page is tiny, but its JavaScript makes it grow to 6 MB
    local_site.add_page(
        "/huge", '<body><script>document.body.textContent = "x".repeat(6 * 1024 * 1024);</script></body>'
    )

    with pytest.raises(fetching.PageTooLargeError):
        fetch_page_with_browser(local_site.url("/huge"))

def test_browser_follows_safe_redirects(real_browser, local_site):
    local_site.add_page("/old", b"", status=301, headers={"Location": "/box"})
    local_site.add_page("/box", JS_SHOP_PAGE)

    html = fetch_page_with_browser(local_site.url("/old"))

    assert "buy-button" in html

def test_browser_blocks_redirect_to_local_network(real_browser, local_site):
    # The product page is on 127.0.0.1 and redirects to "localhost", a DIFFERENT local
    # name, just like a public shop redirecting to your router would
    port = local_site.base_url.rsplit(":", 1)[1]
    local_site.add_page("/trap", b"", status=302, headers={"Location": f"http://localhost:{port}/box"})
    local_site.add_page("/box", JS_SHOP_PAGE)

    with pytest.raises(fetching.UnsafeAddressError, match="local network"):
        fetch_page_with_browser(local_site.url("/trap"))
    assert "/box" not in local_site.requests # the redirect target was never contacted

def test_browser_blocks_redirect_inside_the_page(real_browser, local_site, caplog):
    # Not the page itself, but a script it loads, is redirected to the local network
    caplog.set_level(logging.DEBUG, logger="stock_monitor")
    local_site.add_page("/app.js", b"", status=302, headers={"Location": "http://192.168.1.1/evil.js"})
    local_site.add_page("/box", '<body><script src="/app.js"></script><p>ok</p></body>')

    html = fetch_page_with_browser(local_site.url("/box"))

    assert "ok" in html # the page itself still works
    assert "redirect: requests to your local network are not allowed" in caplog.text

def test_check_product_with_browser_end_to_end(real_browser, local_site):
    local_site.add_page("/box", JS_SHOP_PAGE)

    result = check_product(
        local_site.url("/box"), [".buy-button"], ["Añadir al carrito"], ["Agotado"],
        [".price"], use_browser=True,
    )

    assert result == {"status": IN_STOCK, "price": 29.99, "error": None, "refused": None}
