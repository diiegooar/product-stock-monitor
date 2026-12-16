import contextlib
import json
import logging
import os

# Each function is imported from the file it now lives in
from src.config import is_valid_product, load_products, load_env_file
from src.detection import (
    extract_element_text,
    is_in_stock,
    detect_stock_from_html,
    normalize_text,
    contains_phrase,
    find_matching_phrases,
    IN_STOCK,
    OUT_OF_STOCK,
    UNKNOWN,
)
from src.fetching import fetch_page, DEFAULT_HEADERS, ShopRefusedError
from src.inspection import inspect_html, format_inspection, run_inspect
from src.log_setup import setup_logging, logger
from src.main import parse_args, DEFAULT_INTERVAL_MINUTES
from src.monitor import (
    check_product,
    has_restocked,
    run_check,
    run_watch,
    track_problem,
    PROBLEM_ALERT_AFTER,
)
from src.notify import (
    build_restock_message,
    build_problem_message,
    build_recovered_message,
    send_discord_notification,
)
from src.storage import load_stock_data, save_stock_data
from pathlib import Path
import httpx
import pytest

"""
- (__file__) refers to the current Python file, test_stock_detector.py
- Path(__file__).parent represents the directory containing that file
- We append fixtures and the filename to build the path to the sample HTML

This is better than just assuming the terminal is always runnin from a particular directory
"""

FIXTURES_DIR = Path(__file__).parent / "fixtures"

def load_html(filename):
    file_path = FIXTURES_DIR / filename
    return file_path.read_text(encoding="utf-8")

def test_check_product_returns_stock_status(monkeypatch):
    html = '<p class="stock in-stock">En stock</p>'

    monkeypatch.setattr(
        "src.fetching.fetch_page",
        lambda url: html,
    )

    url = "https://example.com"
    in_stock_text = ["En stock"]
    out_of_stock_text = ["Sold out"]

    result = check_product(url, [".stock"], in_stock_text, out_of_stock_text)

    assert result == {
        "status": IN_STOCK,
        "price": None, # no price_selector given, so no price
        "error": None,
        "refused": None, # the shop didn't ask us to slow down
    }

def test_check_product_handles_http_failure(monkeypatch):
    def fail_fetch(url):
        raise httpx.ConnectError("Connection failed")

    monkeypatch.setattr(
        "src.fetching.fetch_page",
        fail_fetch,
    )

    url = "https://example.com"
    in_stock_text = ["Available"]
    out_of_stock_text = ["Sold out"]

    result = check_product(url, [".stock"], in_stock_text, out_of_stock_text)

    assert result["status"] is None
    assert "Connection failed" in result["error"]

def test_check_product_uses_fallback_selector(monkeypatch):
    html = '<button class="buy-button">Add to cart</button>'

    monkeypatch.setattr(
        "src.fetching.fetch_page",
        lambda url: html,
    )

    result = check_product(
        "https://example.com",
        [".wrong-selector", ".buy-button"],
        ["Add to cart"],
        ["Sold out"],
    )

    assert result == {
        "status": IN_STOCK,
        "price": None,
        "error": None,
        "refused": None,
    }

def test_valid_product():
    product = {
        "name": "Booster Box",
        "url": "https://example.com",
        "stock_selector": [
            ".stock",
            "button.btn.y",
            "#add-to-cart"
        ],
        "in_stock_text": [
            "Add to cart",
            "Add to basket",
            "Buy now",
            "Añadir al carrito",
            "Disponible"
        ],
        "out_of_stock_text": [
            "Sold out",
            "Out of stock",
            "Currently unavailable",
            "No disponible",
            "Fuera de stock",
            "Agotado"
        ]
    }

    assert is_valid_product(product) is True

def test_is_missing_url():
    product = {
        "name": "Booster Box"
    }

    assert is_valid_product(product) is False

def test_product_is_a_dictionary():
    product = "Booster Box"
    assert is_valid_product(product) is False

def test_load_products_file_not_found(tmp_path):
    missing_file = tmp_path / "missing_products.json"

    result = load_products(missing_file)

    assert result is None

def test_load_products_invalid_json(tmp_path):
    invalid_file = tmp_path / "invalid_products.json"

    invalid_data = {
        "name" : "Booster Box",
        "url" : "https://example.com"
    }

    invalid_file.write_text(
        json.dumps(invalid_data),
        encoding="utf-8"
    )

    result = load_products(invalid_file)

    assert result is None

def test_load_products_invalid_list(tmp_path):
    invalid_file = tmp_path / "invalid_list.json"

    invalid_file.write_text(
        '{' \
        '"name": "Booster Box",' \
        ' "url": "https://example.com"' \
        '}',
        encoding="utf-8"
    )

    result = load_products(invalid_file)

    assert result is None

def test_change_of_stock():
    result = has_restocked(OUT_OF_STOCK, IN_STOCK)

    assert result is True

def test_still_out_of_stock():
    result = has_restocked(OUT_OF_STOCK, OUT_OF_STOCK)

    assert result is False

def test_still_in_stock():
    result = has_restocked(IN_STOCK, IN_STOCK)

    assert result is False

def test_unknown_to_in_stock_is_not_restock():
    result = has_restocked(UNKNOWN, IN_STOCK)

    assert result is False

def test_valid_json_dictionary(tmp_path):
    stock_file = tmp_path / "stock_data.json"

    stock_file.write_text(
        '{"Booster Box": "OUT_OF_STOCK"}',
        encoding="utf-8"
    )

    result = load_stock_data(stock_file)

    assert result == {"Booster Box": OUT_OF_STOCK}

def test_load_stock_data_missing_file(tmp_path):
    missing_file = tmp_path / "missing_stock_data_file.json"

    result = load_stock_data(missing_file)

    assert result == {}

def test_invalid_json(tmp_path):
    invalid_json_file = tmp_path / "invalid_json_file.json"

    invalid_json_file.write_text(
        '{"Booster Box": "OUT_OF_STOCK"',
        encoding="utf-8"
    )

    result = load_stock_data(invalid_json_file)

    assert result is None

def test_save_stock_data_success(tmp_path):
    data_path = tmp_path / "invalid_stock_data.json"

    stock_data = {
        "Booster Box": OUT_OF_STOCK,
        "Booster Bundle": IN_STOCK
    }

    result = save_stock_data(data_path, stock_data)

    assert result is True

    saved_data = json.loads(data_path.read_text(encoding="utf-8"))

    assert saved_data == stock_data

def test_save_stock_data_creates_missing_folder(tmp_path):
    data_path = tmp_path / "data" / "stock_data.json" # Data doesn't exist yet

    assert save_stock_data(data_path, {"Booster Box": IN_STOCK}) is True
    assert data_path.exists()

def test_extract_element_text():
    html = '<button class="buy-button">Add to cart</button>'

    result = extract_element_text(html, [".buy-button"])

    assert result == "Add to cart"

def test_extract_element_missing_element():
    html = '<div class="product">Pokemon Box</div>'

    result = extract_element_text(html, [".buy-button"])

    assert result is None

def test_extract_element_text_empty_element():
    html = '<button class="buy-button"></button>'

    result = extract_element_text(html, [".buy-button"])

    assert result == ""

def test_extract_element_text_fallback_selector():
    html = '<button class="buy-button">Add to cart</button>'

    result = extract_element_text(html, [".wrong-selector", ".buy-button"])

    assert result == "Add to cart"

def test_is_in_stock():
    assert is_in_stock(
        "Add to cart",
        ["Add to cart"],
        ["Sold out"]
        ) == IN_STOCK


def test_is_out_of_stock():
    assert is_in_stock(
        "Sold out",
        ["Add to cart"],
        ["Sold out"]
    ) == OUT_OF_STOCK


def test_is_unknown_stock():
    assert is_in_stock(
        "Add to wishlist",
        ["Add to cart"],
        ["Sold out"]
        ) == UNKNOWN


def test_is_none_stock():
    assert is_in_stock(
        None,
        ["Add to cart"],
        ["Sold out"]
        ) == UNKNOWN

def test_detect_stock_from_html():
    html = '<button class="buy-button">Add to cart</button>'

    result = detect_stock_from_html(
        html, 
        [".buy-button"],
        ["Add to cart"],
        ["Sold out"]
        )

    assert result == IN_STOCK


def test_detect_stock_from_html_missing_element():
    html = '<div class="product">Pokemon Box</div>'

    result = detect_stock_from_html(
        html,
        [".buy-button"],
        ["Add to cart"],
        ["Sold out"]
        )

    assert result == UNKNOWN

def test_conflicting_stock_phrases():
    result = is_in_stock(
        "Available",
        ["Available"],
        ["Available"]
    )

    assert result == UNKNOWN

def test_empty_stock_selectors():
    product = {
            "name": "Booster Box",
            "url": "https://example.com",
            "stock_selector": [],
            "in_stock_text": [
                "Add to cart",
                "Add to basket",
                "Buy now",
                "Añadir al carrito",
                "Disponible"
            ],
            "out_of_stock_text": [
                "Sold out",
                "Out of stock",
                "Currently unavailable",
                "No disponible",
                "Fuera de stock",
                "Agotado"
            ]
        }

    assert is_valid_product(product) is False

def test_invalid_stock_selector_type():
    product = {
                "name": "Booster Box",
                "url": "https://example.com",
                "stock_selector": [
                    "button.btn.y", 
                    123,
                    ".buy-button"
                ],
                "in_stock_text": [
                    "Add to cart",
                    "Add to basket",
                    "Buy now",
                    "Añadir al carrito",
                    "Disponible"
                ],
                "out_of_stock_text": [
                    "Sold out",
                    "Out of stock",
                    "Currently unavailable",
                    "No disponible",
                    "Fuera de stock",
                    "Agotado"
                ]
            }
    
    assert is_valid_product(product) is False

def test_empty_string_stock_selector():
    product = {
                "name": "Booster Box",
                "url": "https://example.com",
                "stock_selector": [
                    "button.btn.y", 
                    "   ",
                    ".buy-button"
                ],
                "in_stock_text": [
                    "Add to cart",
                    "Add to basket",
                    "Buy now",
                    "Añadir al carrito",
                    "Disponible"
                ],
                "out_of_stock_text": [
                    "Sold out",
                    "Out of stock",
                    "Currently unavailable",
                    "No disponible",
                    "Fuera de stock",
                    "Agotado"
                ]
            }
    
    assert is_valid_product(product) is False

def test_empty_in_stock_text():
    product = {
                "name": "Booster Box",
                "url": "https://example.com",
                "stock_selector": [
                    ".stock",
                    "button.btn.y",
                    "#add-to-cart"
                ],
                "in_stock_text": [],
                "out_of_stock_text": [
                    "Sold out",
                    "Out of stock",
                    "Currently unavailable",
                    "No disponible",
                    "Fuera de stock",
                    "Agotado"
                ]    
            }

    assert is_valid_product(product) is False

def test_empty_out_of_stock_text(): 
    product = {
                "name": "Booster Box",
                "url": "https://example.com",
                "stock_selector": [
                    ".stock",
                    "button.btn.y",
                    "#add-to-cart"
                    ],
                "in_stock_text": [
                    "Add to cart",
                    "Add to basket",
                    "Buy now",
                    "Añadir al carrito",
                    "Disponible"
                ],
                "out_of_stock_text": []
            }

    assert is_valid_product(product) is False

def test_invalid_in_stock_text():
    product = {
                "name": "Booster Box",
                "url": "https://example.com",
                "stock_selector": [
                    ".stock",
                    "button.btn.y",
                    "#add-to-cart"
                ],
                "in_stock_text": [
                    "Add to cart",
                    123,
                    "Buy now",
                    "Añadir al carrito",
                    "Disponible"
                ],
                "out_of_stock_text": [
                    "Sold out",
                    "Out of stock",
                    "Currently unavailable",
                    "No disponible",
                    "Fuera de stock",
                    "Agotado"
                ]
            }

    assert is_valid_product(product) is False

def test_invalid_out_of_stock_text():
    product = {
                "name": "Booster Box",
                "url": "https://example.com",
                "stock_selector": [
                    ".stock",
                    "button.btn.y",
                    "#add-to-cart"
                ],
                "in_stock_text": [
                    "Add to cart",
                    "Add to basket",
                    "Buy now",
                    "Añadir al carrito",
                    "Disponible"
                ],
                "out_of_stock_text": [
                    "Sold out",
                    123,
                    "Currently unavailable",
                    "No disponible",
                    "Fuera de stock",
                    "Agotado"
                ]
            }

    assert is_valid_product(product) is False

def test_empty_string_in_stock_text():
    product = {
            "name": "Booster Box",
            "url": "https://example.com",
            "stock_selector": [
                ".stock",
                "button.btn.y",
                "#add-to-cart"
            ],
            "in_stock_text": [
                "Add to cart",
                "   ",
                "Buy now",
                "Añadir al carrito",
                "Disponible"
            ],
            "out_of_stock_text": [
                "Sold out",
                "Out of stock",
                "Currently unavailable",
                "No disponible",
                "Fuera de stock",
                "Agotado"
            ]
        }
    assert is_valid_product(product) is False

def test_empty_string_out_of_stock_text():
    product = {
            "name": "Booster Box",
            "url": "https://example.com",
            "stock_selector": [
                ".stock",
                "button.btn.y",
                "#add-to-cart"
            ],
            "in_stock_text": [
                "Add to cart",
                "Add to basket",
                "Buy now",
                "Añadir al carrito",
                "Disponible"
            ],
            "out_of_stock_text": [
                "Sold out",
                "  ",
                "Currently unavailable",
                "No disponible",
                "Fuera de stock",
                "Agotado"
            ]
        }

    assert is_valid_product(product) is False

"""
fetch_page tests: instead of going to the internet, we replace httpx.get with a fake
function. The fake remembers the arguments it was called with (so we can check the
headers and options we send) and returns a ready-made httpx.Response.
A Response needs a Request attached, otherwise raise_for_status() can't build its error.
"""
def make_fake_get(status_code, text, calls):
    """
    A fake for httpx.stream, the function fetch_page uses to download.
    httpx.stream is used with "with ... as response", so the fake must work with "with" too:
    @contextlib.contextmanager turns a function with "yield" into something "with" accepts.
    Whatever is yielded becomes "response" inside the with block.
    """
    @contextlib.contextmanager
    def fake_stream(method, url, **kwargs):
        calls.append({"method": method, "url": url, **kwargs})
        yield httpx.Response(
            status_code,
            text=text,
            request=httpx.Request(method, url),
        )
    return fake_stream

def test_fetch_page_sends_browser_headers(monkeypatch):
    calls = []
    monkeypatch.setattr("src.fetching.httpx.stream", make_fake_get(200, "<html></html>", calls))

    fetch_page("https://example.com")

    sent_headers = calls[0]["headers"]
    assert sent_headers == DEFAULT_HEADERS
    assert "python-httpx" not in sent_headers["User-Agent"]
    assert sent_headers["User-Agent"].startswith("Mozilla/5.0")

def test_fetch_page_checks_redirects_itself_and_uses_timeout(monkeypatch):
    calls = []
    monkeypatch.setattr("src.fetching.httpx.stream", make_fake_get(200, "<html></html>", calls))

    fetch_page("https://example.com")

    # httpx must NOT follow redirects on its own: fetch_page follows them after checking
    # each new address (see the redirect tests in test_security.py)
    assert calls[0]["follow_redirects"] is False
    assert calls[0]["timeout"] == 10

def test_fetch_page_returns_html(monkeypatch):
    html = '<button class="buy-button">Add to cart</button>'
    monkeypatch.setattr("src.fetching.httpx.stream", make_fake_get(200, html, []))

    assert fetch_page("https://example.com") == html

def test_fetch_page_raises_on_error_page(monkeypatch):
    monkeypatch.setattr("src.fetching.httpx.stream", make_fake_get(404, "Not found", []))

    with pytest.raises(httpx.HTTPStatusError):
        fetch_page("https://example.com")

def test_fetch_page_raises_shop_refused_on_blocked_request(monkeypatch):
    # 403 means "go away": it gets its own error so the monitor can pause the website
    monkeypatch.setattr("src.fetching.httpx.stream", make_fake_get(403, "Forbidden", []))

    with pytest.raises(ShopRefusedError) as caught:
        fetch_page("https://example.com")
    assert caught.value.status_code == 403

def test_check_product_reports_blocked_request(monkeypatch):
    # End to end: a 403 from the shop becomes an error result, not a crash
    monkeypatch.setattr("src.fetching.httpx.stream", make_fake_get(403, "Forbidden", []))

    result = check_product("https://example.com", [".buy-button"], ["Add to cart"], ["Sold out"])

    assert result["status"] is None
    assert "403" in result["error"]

# --- Flexible text matching (step 8) ---

SPANISH_IN_STOCK = ["Añadir al carrito", "Disponible"]
SPANISH_OUT_OF_STOCK = ["No disponible", "Agotado"]

def test_normalize_text_collapses_whitespace_and_case():
    # "\xa0" is a non-breaking space, very common in shop HTML
    assert normalize_text("  Añadir\n  al\xa0CARRITO ") == "añadir al carrito"

def test_contains_phrase_matches_whole_words_only():
    assert contains_phrase("disponible ahora", "disponible") is True
    assert contains_phrase("indisponible", "disponible") is False

def test_phrase_with_extra_text_is_in_stock():
    assert is_in_stock(
        "Añadir al carrito – 29,99 €",
        SPANISH_IN_STOCK,
        SPANISH_OUT_OF_STOCK,
    ) == IN_STOCK

def test_phrase_with_extra_text_is_out_of_stock():
    assert is_in_stock(
        "Agotado temporalmente",
        SPANISH_IN_STOCK,
        SPANISH_OUT_OF_STOCK,
    ) == OUT_OF_STOCK

def test_longer_phrase_wins_over_phrase_inside_it():
    # "Disponible" (in stock) is inside "No disponible" (out of stock)
    assert is_in_stock(
        "No disponible",
        SPANISH_IN_STOCK,
        SPANISH_OUT_OF_STOCK,
    ) == OUT_OF_STOCK

def test_matching_ignores_case_and_whitespace():
    assert is_in_stock(
        "  AÑADIR\n   al carrito ",
        SPANISH_IN_STOCK,
        SPANISH_OUT_OF_STOCK,
    ) == IN_STOCK

def test_part_of_a_word_does_not_match():
    assert is_in_stock(
        "Indisponible",
        SPANISH_IN_STOCK,
        ["Sold out"],
    ) == UNKNOWN

def test_signals_from_both_lists_return_unknown():
    assert is_in_stock(
        "Añadir al carrito (Agotado en tienda)",
        SPANISH_IN_STOCK,
        SPANISH_OUT_OF_STOCK,
    ) == UNKNOWN

def test_extract_element_text_separates_nested_tags():
    html = '<button class="buy-button">Añadir al carrito<span>29,99 €</span></button>'

    assert extract_element_text(html, [".buy-button"]) == "Añadir al carrito 29,99 €"

def test_detect_stock_from_html_button_with_price():
    html = '<button class="buy-button">Añadir al carrito<span>29,99 €</span></button>'

    assert detect_stock_from_html(
        html,
        [".buy-button"],
        SPANISH_IN_STOCK,
        SPANISH_OUT_OF_STOCK,
    ) == IN_STOCK

# --- Logging (step 11) ---
"""
caplog is a pytest fixture that captures log messages during a test.
Each captured message is a "record" with .levelno (logging.ERROR, ...) and .getMessage().
"""

def test_load_products_missing_file_logs_error(tmp_path, caplog):
    load_products(tmp_path / "missing.json")

    assert any(
        record.levelno == logging.ERROR and "not found" in record.getMessage()
        for record in caplog.records
    )

def test_load_stock_data_invalid_json_logs_error(tmp_path, caplog):
    broken_file = tmp_path / "stock_data.json"
    broken_file.write_text('{"Booster Box": ', encoding="utf-8")

    load_stock_data(broken_file)

    assert any(
        record.levelno == logging.ERROR and "invalid JSON" in record.getMessage()
        for record in caplog.records
    )

def test_load_stock_data_first_run_is_not_a_problem(tmp_path, caplog):
    # A missing stock file is normal the first time, so nothing at WARNING or above
    load_stock_data(tmp_path / "missing.json")

    assert not any(record.levelno >= logging.WARNING for record in caplog.records)

def test_save_stock_data_wrong_type_logs_error(tmp_path, caplog):
    save_stock_data(tmp_path / "stock_data.json", ["not", "a", "dict"])

    assert any(record.levelno == logging.ERROR for record in caplog.records)

"""
setup_logging changes the shared "stock_monitor" logger. This fixture undoes that
after each test (the code after "yield" runs at the end), so other tests aren't affected.
Closing the file handler also releases the log file, which Windows would otherwise keep locked.
"""
@pytest.fixture
def clean_logger():
    yield logger
    for handler in logger.handlers[:]:
        logger.removeHandler(handler)
        handler.close()
    logger.setLevel(logging.NOTSET)

def test_setup_logging_writes_to_file(tmp_path, clean_logger):
    log_path = tmp_path / "logs" / "stock_monitor.log"

    setup_logging(log_path)
    logger.info("Añadir al carrito - 29,99 €")
    logger.debug("hidden detail")
    for handler in logger.handlers:
        handler.flush()

    content = log_path.read_text(encoding="utf-8")
    assert "INFO" in content
    assert "Añadir al carrito - 29,99 €" in content # utf-8 keeps accents and €
    assert "hidden detail" not in content # DEBUG is below the INFO level

def test_setup_logging_twice_does_not_duplicate_handlers(tmp_path, clean_logger):
    log_path = tmp_path / "stock_monitor.log"

    setup_logging(log_path)
    setup_logging(log_path)

    assert len(logger.handlers) == 2 # one console + one file, not four

# --- Discord notifications (step 9) ---
"""
None of these tests talk to the real Discord. Like the fetch_page tests, we replace
httpx.post with a fake function that writes down what it was asked to send and
answers with whatever status code we choose.
"""
FAKE_WEBHOOK = "https://discord.com/api/webhooks/123/secret-token"

def make_fake_post(status_code, calls):
    def fake_post(url, **kwargs):
        calls.append({"url": url, **kwargs})
        return httpx.Response(status_code, request=httpx.Request("POST", url))
    return fake_post

def test_build_restock_message_has_name_and_url():
    message = build_restock_message("Pokemon Box", "https://shop.example/box")

    assert "Pokemon Box" in message
    assert "https://shop.example/box" in message

def test_send_discord_notification_posts_message(monkeypatch):
    calls = []
    monkeypatch.setattr("src.notify.httpx.post", make_fake_post(204, calls))

    result = send_discord_notification(FAKE_WEBHOOK, "Back in stock!")

    assert result is True
    assert calls[0]["url"] == FAKE_WEBHOOK
    assert calls[0]["json"]["content"] == "Back in stock!"

def test_send_discord_notification_failure_returns_false(monkeypatch, caplog):
    monkeypatch.setattr("src.notify.httpx.post", make_fake_post(404, []))

    result = send_discord_notification(FAKE_WEBHOOK, "Back in stock!")

    assert result is False
    assert any(record.levelno == logging.WARNING for record in caplog.records)

def test_send_discord_notification_never_logs_the_secret_link(monkeypatch, caplog):
    monkeypatch.setattr("src.notify.httpx.post", make_fake_post(404, []))

    send_discord_notification(FAKE_WEBHOOK, "Back in stock!")

    assert "secret-token" not in caplog.text

def test_send_discord_notification_handles_no_connection(monkeypatch):
    def fail_post(url, **kwargs):
        raise httpx.ConnectError("No internet")
    monkeypatch.setattr("src.notify.httpx.post", fail_post)

    assert send_discord_notification(FAKE_WEBHOOK, "Back in stock!") is False

def test_load_env_file_reads_values(tmp_path, monkeypatch):
    # Give this test an empty, pretend set of environment variables.
    # monkeypatch puts the real one back when the test ends, so nothing leaks into other tests.
    monkeypatch.setattr(os, "environ", {})
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# a comment\n"
        "\n"
        "STOCK_TEST_URL=https://example.com/a=b\n"
        'STOCK_TEST_QUOTED="hello"\n',
        encoding="utf-8",
    )

    load_env_file(env_file)

    assert os.environ["STOCK_TEST_URL"] == "https://example.com/a=b" # only the first "=" splits
    assert os.environ["STOCK_TEST_QUOTED"] == "hello" # quotes removed

def test_load_env_file_does_not_replace_existing_values(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "environ", {"STOCK_TEST_URL": "from-windows"})
    env_file = tmp_path / ".env"
    env_file.write_text("STOCK_TEST_URL=from-file\n", encoding="utf-8")

    load_env_file(env_file)

    assert os.environ["STOCK_TEST_URL"] == "from-windows"

def test_load_env_file_missing_file_is_fine(tmp_path):
    load_env_file(tmp_path / "no_such_file.env") # must not raise an error

# --- Watch mode and options (step 10) ---

def test_run_watch_repeats_and_waits_between_rounds():
    checks = []
    waits = []

    run_watch(
        lambda: checks.append("checked"), # pretend check: just writes down that it ran
        interval_seconds=600,
        sleep=waits.append,               # pretend sleep: writes down the seconds, no real waiting
        max_rounds=3,
    )

    assert len(checks) == 3
    assert waits == [600, 600] # waits BETWEEN rounds: 3 checks -> 2 waits

def test_run_watch_keeps_going_after_an_error(caplog):
    checks = []

    def check_that_fails_first_time():
        checks.append("checked")
        if len(checks) == 1:
            raise RuntimeError("strange page")

    run_watch(check_that_fails_first_time, 600, sleep=lambda seconds: None, max_rounds=2)

    assert len(checks) == 2 # the second round still happened
    assert "strange page" in caplog.text # and the error was logged

def test_parse_args_defaults():
    args = parse_args([]) # as if you typed only "python src/main.py"

    assert args.watch is False
    assert args.interval == DEFAULT_INTERVAL_MINUTES
    assert args.test_notification is False

def test_parse_args_watch_with_interval():
    args = parse_args(["--watch", "--interval", "15"])

    assert args.watch is True
    assert args.interval == 15 # turned from the text "15" into the number 15

def test_parse_args_rejects_too_small_interval():
    # argparse shows an error message and stops the program with SystemExit
    with pytest.raises(SystemExit):
        parse_args(["--watch", "--interval", "1"])

def test_parse_args_rejects_non_number_interval():
    with pytest.raises(SystemExit):
        parse_args(["--interval", "ten"])

"""
The next tests run one complete round (run_check) with real files in a temporary
folder. Only the internet parts are fake: the shop page and the Discord message.
"""
def write_test_setup(tmp_path, previous_status):
    config_path = tmp_path / "products.json"
    config_path.write_text(json.dumps([{
        "name": "Pokemon Box",
        "url": "https://shop.example/box",
        "stock_selector": [".buy-button"],
        "in_stock_text": ["Añadir al carrito"],
        "out_of_stock_text": ["Agotado"],
    }]), encoding="utf-8")

    data_path = tmp_path / "stock_data.json"
    data_path.write_text(json.dumps({"Pokemon Box": previous_status}), encoding="utf-8")

    return config_path, data_path

def test_run_check_sends_notification_on_restock(tmp_path, monkeypatch):
    config_path, data_path = write_test_setup(tmp_path, OUT_OF_STOCK)
    monkeypatch.setattr(
        "src.fetching.fetch_page",
        lambda url: '<button class="buy-button">Añadir al carrito</button>',
    )
    sent = []
    monkeypatch.setattr(
        "src.notify.send_discord_notification",
        lambda webhook_url, message: sent.append(message),
    )

    run_check(config_path, data_path, FAKE_WEBHOOK, tmp_path / "problems.json", tmp_path / "prices.json")

    assert len(sent) == 1
    assert "Pokemon Box" in sent[0]
    saved = json.loads(data_path.read_text(encoding="utf-8"))
    assert saved == {"Pokemon Box": IN_STOCK} # the new status was remembered

def test_run_check_no_notification_when_still_out_of_stock(tmp_path, monkeypatch):
    config_path, data_path = write_test_setup(tmp_path, OUT_OF_STOCK)
    monkeypatch.setattr(
        "src.fetching.fetch_page",
        lambda url: '<button class="buy-button">Agotado</button>',
    )
    sent = []
    monkeypatch.setattr(
        "src.notify.send_discord_notification",
        lambda webhook_url, message: sent.append(message),
    )

    run_check(config_path, data_path, FAKE_WEBHOOK, tmp_path / "problems.json", tmp_path / "prices.json")

    assert sent == []

def test_run_check_without_webhook_does_not_send(tmp_path, monkeypatch):
    config_path, data_path = write_test_setup(tmp_path, OUT_OF_STOCK)
    monkeypatch.setattr(
        "src.fetching.fetch_page",
        lambda url: '<button class="buy-button">Añadir al carrito</button>',
    )
    sent = []
    monkeypatch.setattr(
        "src.notify.send_discord_notification",
        lambda webhook_url, message: sent.append(message),
    )

    run_check(config_path, data_path, "", tmp_path / "problems.json", tmp_path / "prices.json") # "" = no webhook configured

    assert sent == []

# --- Inspect command (feature A) ---

BUTTON_WITH_PRICE = '<button class="buy-button">Añadir al carrito<span>29,99 €</span></button>'

def test_find_matching_phrases_returns_both_lists():
    in_matches, out_matches = find_matching_phrases(
        "No disponible", SPANISH_IN_STOCK, SPANISH_OUT_OF_STOCK
    )

    assert in_matches == set() # "disponible" was dropped: it's part of "no disponible"
    assert out_matches == {"no disponible"}

def test_invalid_selector_is_skipped_not_a_crash(caplog):
    html = '<button class="buy-button">Comprar</button>'

    # "button[" is a typo (not valid CSS); the next selector must still be tried
    assert extract_element_text(html, ["button[", ".buy-button"]) == "Comprar"
    assert "Invalid CSS selector" in caplog.text

def test_inspect_html_reports_every_selector():
    report = inspect_html(
        BUTTON_WITH_PRICE,
        [".missing", ".buy-button", "button["],
        SPANISH_IN_STOCK,
        SPANISH_OUT_OF_STOCK,
    )

    assert [item["result"] for item in report["selectors"]] == ["not found", "found", "invalid"]
    assert report["used_text"] == "Añadir al carrito 29,99 €"
    assert report["in_matches"] == {"añadir al carrito"}
    assert report["out_matches"] == set()
    assert report["status"] == IN_STOCK

def test_inspect_html_nothing_found():
    report = inspect_html("<p>Hello</p>", [".buy-button"], SPANISH_IN_STOCK, SPANISH_OUT_OF_STOCK)

    assert report["used_text"] is None
    assert report["status"] == UNKNOWN

def test_format_inspection_marks_used_selector():
    report = inspect_html(
        BUTTON_WITH_PRICE, [".missing", ".buy-button"], SPANISH_IN_STOCK, SPANISH_OUT_OF_STOCK
    )

    text = format_inspection("Pokemon Box", "https://shop.example/box", report)

    assert "=== Pokemon Box ===" in text
    assert '"Añadir al carrito 29,99 €"   <- used' in text
    assert '".missing" -> not found' in text
    assert "Result: IN_STOCK" in text
    assert "Hint" not in text # everything is fine, so no hint

def test_format_inspection_hint_when_nothing_found():
    report = inspect_html("<p>Hello</p>", [".buy-button"], SPANISH_IN_STOCK, SPANISH_OUT_OF_STOCK)

    text = format_inspection("Pokemon Box", "https://shop.example/box", report)

    assert "Hint: no selector found anything" in text

def test_format_inspection_hint_when_text_not_in_lists():
    report = inspect_html(
        '<button class="buy-button">Reservar</button>',
        [".buy-button"],
        SPANISH_IN_STOCK,
        SPANISH_OUT_OF_STOCK,
    )

    text = format_inspection("Pokemon Box", "https://shop.example/box", report)

    assert "Result: UNKNOWN" in text
    assert "none of your phrases matched" in text

def test_run_inspect_prints_report_and_changes_nothing(tmp_path, monkeypatch, capsys):
    config_path, data_path = write_test_setup(tmp_path, OUT_OF_STOCK)
    monkeypatch.setattr("src.fetching.fetch_page", lambda url: BUTTON_WITH_PRICE)
    sent = []
    monkeypatch.setattr(
        "src.notify.send_discord_notification",
        lambda webhook_url, message: sent.append(message),
    )

    run_inspect(config_path)

    # capsys.readouterr().out is everything print() wrote during the test
    printed = capsys.readouterr().out
    assert "=== Pokemon Box ===" in printed
    assert "Result: IN_STOCK" in printed
    # It only looks: no message sent and the saved status is untouched
    assert sent == []
    assert json.loads(data_path.read_text(encoding="utf-8")) == {"Pokemon Box": OUT_OF_STOCK}

def test_run_inspect_reports_download_failure(tmp_path, monkeypatch, capsys):
    config_path, _ = write_test_setup(tmp_path, OUT_OF_STOCK) # "_" = a value we don't need

    def fail_fetch(url):
        raise httpx.ConnectError("No internet")
    monkeypatch.setattr("src.fetching.fetch_page", fail_fetch)

    run_inspect(config_path)

    assert "Could not download the page" in capsys.readouterr().out

def test_parse_args_inspect():
    assert parse_args(["--inspect"]).inspect is True

# --- Warning when a product keeps failing (feature B) ---

def test_track_problem_counts_up():
    assert track_problem(0, True, threshold=5) == (1, None)
    assert track_problem(3, True, threshold=5) == (4, None)

def test_track_problem_warns_exactly_at_threshold():
    assert track_problem(4, True, threshold=5) == (5, "problem")

def test_track_problem_warns_only_once():
    # The 6th, 7th... problems in a row don't send another warning
    assert track_problem(5, True, threshold=5) == (6, None)

def test_track_problem_success_resets_count():
    assert track_problem(3, False, threshold=5) == (0, None) # never warned, so nothing to say

def test_track_problem_recovered_after_warning():
    assert track_problem(7, False, threshold=5) == (0, "recovered")

def test_problem_and_recovered_messages():
    problem = build_problem_message("Pokemon Box", 5, "result UNKNOWN")
    assert "Pokemon Box" in problem
    assert "5 checks in a row" in problem
    assert "result UNKNOWN" in problem
    assert "--inspect" in problem

    assert "Pokemon Box" in build_recovered_message("Pokemon Box")

"""
The next tests run run_check several times in a row, like watch mode does, and look
at the Discord messages that would have been sent. "Reservar" is a button text that
is in neither phrase list, so every check gives UNKNOWN: a problem.
"""
def run_rounds(tmp_path, monkeypatch, page, rounds, sent):
    config_path, data_path = write_test_setup(tmp_path, OUT_OF_STOCK)
    problems_path = tmp_path / "problems.json"
    monkeypatch.setattr("src.fetching.fetch_page", lambda url: page)
    monkeypatch.setattr(
        "src.notify.send_discord_notification",
        lambda webhook_url, message: sent.append(message),
    )
    for _ in range(rounds): # "_" because we don't need the round number
        run_check(config_path, data_path, FAKE_WEBHOOK, problems_path, tmp_path / "prices.json")
    return problems_path

def test_warning_sent_once_after_repeated_unknown(tmp_path, monkeypatch):
    sent = []
    unknown_page = '<button class="buy-button">Reservar</button>'

    run_rounds(tmp_path, monkeypatch, unknown_page, PROBLEM_ALERT_AFTER + 2, sent)

    assert len(sent) == 1 # one warning, not one per round
    assert "could not be read" in sent[0]

def test_no_warning_before_threshold(tmp_path, monkeypatch):
    sent = []
    unknown_page = '<button class="buy-button">Reservar</button>'

    problems_path = run_rounds(tmp_path, monkeypatch, unknown_page, PROBLEM_ALERT_AFTER - 1, sent)

    assert sent == []
    # The count is remembered in the file, ready for the next run
    saved = json.loads(problems_path.read_text(encoding="utf-8"))
    assert saved == {"Pokemon Box": PROBLEM_ALERT_AFTER - 1}

def test_recovered_message_after_fix(tmp_path, monkeypatch):
    sent = []
    unknown_page = '<button class="buy-button">Reservar</button>'
    problems_path = run_rounds(tmp_path, monkeypatch, unknown_page, PROBLEM_ALERT_AFTER, sent)

    # The page is readable again (still sold out, so no restock message)
    run_rounds(tmp_path, monkeypatch, '<button class="buy-button">Agotado</button>', 1, sent)

    assert len(sent) == 2
    assert "can be read again" in sent[1]
    assert json.loads(problems_path.read_text(encoding="utf-8")) == {} # count cleared

def test_download_failures_count_as_problems(tmp_path, monkeypatch):
    config_path, data_path = write_test_setup(tmp_path, OUT_OF_STOCK)
    problems_path = tmp_path / "problems.json"

    def fail_fetch(url):
        raise httpx.ConnectError("No internet")
    monkeypatch.setattr("src.fetching.fetch_page", fail_fetch)
    sent = []
    monkeypatch.setattr(
        "src.notify.send_discord_notification",
        lambda webhook_url, message: sent.append(message),
    )

    for _ in range(PROBLEM_ALERT_AFTER):
        run_check(config_path, data_path, FAKE_WEBHOOK, problems_path, tmp_path / "prices.json")

    assert len(sent) == 1
    assert "could not be downloaded" in sent[0]

def test_broken_problem_file_does_not_stop_the_check(tmp_path, monkeypatch):
    config_path, data_path = write_test_setup(tmp_path, OUT_OF_STOCK)
    problems_path = tmp_path / "problems.json"
    problems_path.write_text("{ broken", encoding="utf-8")
    monkeypatch.setattr(
        "src.fetching.fetch_page",
        lambda url: '<button class="buy-button">Añadir al carrito</button>',
    )
    sent = []
    monkeypatch.setattr(
        "src.notify.send_discord_notification",
        lambda webhook_url, message: sent.append(message),
    )

    run_check(config_path, data_path, FAKE_WEBHOOK, problems_path, tmp_path / "prices.json")

    assert len(sent) == 1 # the restock was still detected and announced
    assert json.loads(problems_path.read_text(encoding="utf-8")) == {} # file repaired