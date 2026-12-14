"""
Shared test helpers. pytest reads a file called conftest.py automatically, and every
test file in this folder can use its fixtures just by naming them as a parameter.

local_site starts a tiny real web server on this computer (127.0.0.1, which only this
computer can reach) while a test runs. It lets us test the REAL download code and the
REAL browser against pages we control, without depending on the internet.
"""
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

class LocalSite:
    """The pages the server can send, and a list of every address that was requested."""
    def __init__(self):
        self.pages = {}    # path -> (status code, headers dictionary, body bytes)
        self.requests = [] # every path asked for, in order
        self.base_url = ""

    def add_page(self, path, body, status=200, headers=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        all_headers = {"Content-Type": "text/html; charset=utf-8"}
        all_headers.update(headers or {})
        self.pages[path] = (status, all_headers, body)

    def url(self, path):
        return self.base_url + path

@pytest.fixture
def local_site():
    site = LocalSite()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            site.requests.append(self.path)
            status, headers, body = site.pages.get(self.path, (404, {}, b"Not found"))
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass # keep the test output clean (the server would print every request)

    # Port 0 = "pick any free port"; the server tells us which one it got
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    site.base_url = f"http://127.0.0.1:{server.server_address[1]}"

    # A thread lets the server answer requests at the same time as the test runs
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield site # the test runs here
    server.shutdown()
    server.server_close()
