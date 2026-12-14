"""Tests for the security limits: page size and safe Discord messages."""
from pathlib import Path

import httpx
import pytest

from src import fetching
from src.monitor import check_product
from src.notify import DISCORD_MAX_LENGTH, send_discord_notification

FAKE_WEBHOOK = "https://discord.com/api/webhooks/123/secret-token"
TOO_BIG = fetching.MAX_PAGE_BYTES + 1

# --- Page size limit, with real downloads from the local test website ---

def test_normal_page_downloads(local_site):
    local_site.add_page("/box", "<p>Añadir al carrito</p>")

    assert fetching.fetch_page(local_site.url("/box")) == "<p>Añadir al carrito</p>"

def test_page_announced_too_big_is_refused(local_site):
    # The server says the page is 6 MB before sending it: we stop before reading
    local_site.add_page("/big", b"x" * TOO_BIG, headers={"Content-Length": str(TOO_BIG)})

    with pytest.raises(fetching.PageTooLargeError):
        fetching.fetch_page(local_site.url("/big"))

def test_page_too_big_without_announcing_is_refused(local_site):
    # No size announced: we only find out while reading, and stop there
    local_site.add_page("/sneaky", b"x" * TOO_BIG)

    with pytest.raises(fetching.PageTooLargeError):
        fetching.fetch_page(local_site.url("/sneaky"))

def test_too_big_page_is_a_normal_error_result(local_site):
    # The monitor treats it like any failed download: the other products keep going
    local_site.add_page("/sneaky", b"x" * TOO_BIG)

    result = check_product(local_site.url("/sneaky"), [".buy-button"], ["Add"], ["Sold out"])

    assert result["status"] is None
    assert "larger than" in result["error"]

# --- Redirects in normal downloads ---

def test_safe_redirect_is_followed(local_site):
    local_site.add_page("/old", b"", status=301, headers={"Location": "/new"})
    local_site.add_page("/new", "<p>moved here</p>")

    assert fetching.fetch_page(local_site.url("/old")) == "<p>moved here</p>"

def test_redirect_to_local_network_is_blocked(local_site):
    # 127.0.0.1 redirecting to "localhost" stands in for a shop redirecting to your router
    port = local_site.base_url.rsplit(":", 1)[1]
    local_site.add_page("/trap", b"", status=302, headers={"Location": f"http://localhost:{port}/new"})

    with pytest.raises(fetching.UnsafeAddressError):
        fetching.fetch_page(local_site.url("/trap"))
    assert local_site.requests == ["/trap"] # the local address was never contacted

def test_endless_redirects_are_stopped(local_site):
    local_site.add_page("/loop", b"", status=302, headers={"Location": "/loop"})

    with pytest.raises(fetching.FetchError, match="redirected more than"):
        fetching.fetch_page(local_site.url("/loop"))
    assert len(local_site.requests) == fetching.MAX_REDIRECTS + 1

@pytest.mark.parametrize("original, new, allowed", [
    ("https://shop.example/a", "https://www.shop.example/b", True),
    ("https://shop.example/a", "http://192.168.1.1/admin", False),
    ("https://shop.example/a", "http://localhost/", False),
    ("http://127.0.0.1:5000/a", "http://127.0.0.1:5000/b", True), # same local host (tests)
])
def test_check_redirect_is_safe(original, new, allowed):
    if allowed:
        fetching.check_redirect_is_safe(original, new) # no error means allowed
    else:
        with pytest.raises(fetching.UnsafeAddressError):
            fetching.check_redirect_is_safe(original, new)

# --- requirements.txt ---

def test_requirements_file_is_plain_utf8():
    """
    requirements.txt must be plain UTF-8 text. In Windows PowerShell 5.1,
    "pip freeze > requirements.txt" saves it as UTF-16 instead. pip still reads that,
    but Dependabot and the security audit can't, so they would silently stop checking
    your libraries for updates and known vulnerabilities.
    """
    raw = (Path(__file__).parent.parent / "requirements.txt").read_bytes()

    assert not raw.startswith((b"\xff\xfe", b"\xfe\xff")), (
        "requirements.txt is saved as UTF-16. Re-save it as UTF-8, for example with: "
        "python -m pip freeze | Set-Content -Encoding ascii requirements.txt"
    )
    assert b"\x00" not in raw
    raw.decode("utf-8") # raises an error if it isn't valid UTF-8

# --- Discord messages ---

def capture_posts(monkeypatch):
    calls = []
    def fake_post(url, **kwargs):
        calls.append(kwargs["json"])
        return httpx.Response(204, request=httpx.Request("POST", url))
    monkeypatch.setattr("src.notify.httpx.post", fake_post)
    return calls

def test_discord_messages_never_ping_anyone(monkeypatch):
    calls = capture_posts(monkeypatch)

    send_discord_notification(FAKE_WEBHOOK, "@everyone **Box** is back in stock!")

    # The text is sent as it is, but Discord is told not to turn anything into a ping
    assert calls[0]["allowed_mentions"] == {"parse": []}

def test_long_discord_message_is_shortened(monkeypatch):
    calls = capture_posts(monkeypatch)

    send_discord_notification(FAKE_WEBHOOK, "x" * 5000)

    assert len(calls[0]["content"]) == DISCORD_MAX_LENGTH
    assert calls[0]["content"].endswith("...")
