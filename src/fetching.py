"""Downloading product pages from the shops."""
import httpx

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
