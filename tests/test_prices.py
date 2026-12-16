"""Tests for price tracking (feature D)."""
import json
import logging

import pytest

from src.config import is_valid_product
from src.detection import IN_STOCK, extract_element_text
from src.inspection import inspect_html, format_inspection
from src.monitor import check_product, has_price_dropped, run_check
from src.notify import build_price_drop_message
from src.prices import parse_price, extract_price, format_price

FAKE_WEBHOOK = "https://discord.com/api/webhooks/123/secret-token"

# --- Turning price texts into numbers ---

# parametrize runs the SAME test once for every pair in the list: (text, expected number).
# It's a shortcut for writing many almost identical tests. If one pair fails,
# pytest tells you exactly which one.
@pytest.mark.parametrize("text, expected", [
    ("29,99 €", 29.99),          # Spanish style
    ("€29.99", 29.99),           # English style
    ("1.299,99 €", 1299.99),     # point for thousands, comma for decimals
    ("$1,299.99", 1299.99),      # comma for thousands, point for decimals
    ("1.299 €", 1299.0),         # 3 digits after the point: thousands
    ("1,299", 1299.0),
    ("1.299.999,00 €", 1299999.0),
    ("29.9", 29.9),              # 1 digit after the point: decimals
    ("45 €", 45.0),              # no separator at all
    ("Precio: 19,95 € IVA incluido", 19.95), # the words around it are ignored
    ("  29,99\xa0€  ", 29.99),   # \xa0 is the "non-breaking space" shops often use
])
def test_parse_price(text, expected):
    assert parse_price(text) == expected

def test_parse_price_without_number():
    assert parse_price("Consultar precio") is None
    assert parse_price("") is None
    assert parse_price(None) is None

def test_format_price_always_two_decimals():
    assert format_price(29.9) == "29.90"
    assert format_price(1299.0) == "1299.00"

def test_extract_price_uses_first_selector_found():
    html = '<div><span class="price">34,95 €</span></div>'

    assert extract_price(html, [".wrong", ".price"]) == 34.95
    assert extract_price(html, [".wrong"]) is None

# --- Crossed-out old prices ---

@pytest.mark.parametrize("html", [
    '<span class="price"><del>199,99 €</del> 129,99 €</span>',
    '<span class="price"><s>199,99 €</s> 129,99 €</span>',
    '<span class="price"><strike>199,99 €</strike> 129,99 €</span>',
    '<span class="price">129,99 € <del>199,99 €</del></span>', # old price written after
    '<span class="price"><del>199,99 €</del> <ins>129,99 €</ins></span>', # WooCommerce style
])
def test_crossed_out_old_price_is_ignored(html):
    assert extract_price(html, [".price"]) == 129.99

def test_price_without_discount_still_works():
    assert extract_price('<span class="price">35,99 €</span>', [".price"]) == 35.99

def test_only_old_price_means_no_price():
    # If the ONLY number is crossed out, there is no current price to read
    assert extract_price('<span class="price"><del>199,99 €</del> Agotado</span>', [".price"]) is None

def test_shop_language_box():
    # The real structure of the shop's language buttons (in stock and sold out)
    html = """
    <button class="vp on" data-vv="ingles"><span class="nm">Inglés</span>
      <span class="pp2 num"><del>199,99 €</del> 129,99 €</span></button>
    <button class="vp off" data-vv="espanol" disabled><span class="nm">Español</span>
      <span class="pp2 num">Agotado</span></button>
    """

    assert extract_price(html, ["button.vp[data-vv='ingles'] .pp2"]) == 129.99
    assert extract_price(html, ["button.vp[data-vv='espanol'] .pp2"]) is None

def test_ignoring_old_prices_doesnt_change_stock_text():
    # The stock check reads the whole text, crossed-out parts included, exactly as before
    html = '<button class="buy"><del>Agotado</del> Añadir al carrito</button>'
    assert extract_element_text(html, [".buy"]) == "Agotado Añadir al carrito"

# --- price_selector in products.json ---

def make_product(**extra):
    # **extra collects any named values we pass (like price_selector=[...]) into a
    # dictionary, which we then add to the basic product with .update()
    product = {
        "name": "Booster Box",
        "url": "https://example.com",
        "stock_selector": [".buy-button"],
        "in_stock_text": ["Add to cart"],
        "out_of_stock_text": ["Sold out"],
    }
    product.update(extra)
    return product

def test_product_without_price_selector_is_still_valid():
    assert is_valid_product(make_product()) is True

def test_product_with_price_selector_is_valid():
    assert is_valid_product(make_product(price_selector=[".price"])) is True

@pytest.mark.parametrize("bad_value", [[], ".price", [""], ["   "], [123]])
def test_bad_price_selector_makes_product_invalid(bad_value):
    assert is_valid_product(make_product(price_selector=bad_value)) is False

# --- check_product and the "did it drop?" rule ---

def test_check_product_returns_price(monkeypatch):
    html = '<button class="buy-button">Add to cart</button><span class="price">29,99 €</span>'
    monkeypatch.setattr("src.fetching.fetch_page", lambda url: html)

    result = check_product("https://example.com", [".buy-button"], ["Add to cart"], ["Sold out"], [".price"])

    assert result == {"status": IN_STOCK, "price": 29.99, "error": None, "refused": None}

@pytest.mark.parametrize("previous, current, expected", [
    (40.0, 30.0, True),    # cheaper: alert
    (30.0, 40.0, False),   # more expensive: no alert
    (30.0, 30.0, False),   # same price: no alert
    (None, 30.0, False),   # first time we see it: nothing to compare with
    (30.0, None, False),   # price not found this time
])
def test_has_price_dropped(previous, current, expected):
    assert has_price_dropped(previous, current) is expected

def test_price_drop_message():
    message = build_price_drop_message("Pokemon Box", 40.0, 30.0, "https://shop.example/box")

    assert "Pokemon Box" in message
    assert "40.00 -> 30.00" in message
    assert "25% less" in message
    assert "https://shop.example/box" in message

# --- A full round with run_check ---

def write_price_setup(tmp_path, previous_prices, with_price_selector=True):
    """Creates products.json, stock_data.json and prices.json in a temporary folder."""
    product = {
        "name": "Pokemon Box",
        "url": "https://shop.example/box",
        "stock_selector": [".buy-button"],
        "in_stock_text": ["Añadir al carrito"],
        "out_of_stock_text": ["Agotado"],
    }
    if with_price_selector:
        product["price_selector"] = [".price"]

    config_path = tmp_path / "products.json"
    config_path.write_text(json.dumps([product]), encoding="utf-8")

    data_path = tmp_path / "stock_data.json"
    data_path.write_text(json.dumps({"Pokemon Box": IN_STOCK}), encoding="utf-8")

    prices_path = tmp_path / "prices.json"
    prices_path.write_text(json.dumps(previous_prices), encoding="utf-8")

    return config_path, data_path, prices_path

def run_one_round(tmp_path, monkeypatch, previous_prices, page, with_price_selector=True, webhook=FAKE_WEBHOOK):
    """Runs run_check once with a fake page and returns (messages sent, prices saved)."""
    config_path, data_path, prices_path = write_price_setup(tmp_path, previous_prices, with_price_selector)
    monkeypatch.setattr("src.fetching.fetch_page", lambda url: page)
    sent = []
    monkeypatch.setattr(
        "src.notify.send_discord_notification",
        lambda webhook_url, message: sent.append(message),
    )

    run_check(config_path, data_path, webhook, tmp_path / "problems.json", prices_path)

    return sent, json.loads(prices_path.read_text(encoding="utf-8"))

def page_with_price(price_text):
    return f'<button class="buy-button">Añadir al carrito</button><span class="price">{price_text}</span>'

def test_first_price_is_saved_without_alert(tmp_path, monkeypatch):
    sent, saved = run_one_round(tmp_path, monkeypatch, {}, page_with_price("39,99 €"))

    assert sent == []
    assert saved == {"Pokemon Box": 39.99}

def test_price_drop_sends_alert(tmp_path, monkeypatch):
    sent, saved = run_one_round(tmp_path, monkeypatch, {"Pokemon Box": 39.99}, page_with_price("29,99 €"))

    assert len(sent) == 1
    assert "cheaper" in sent[0]
    assert saved == {"Pokemon Box": 29.99} # the new, lower price is remembered

def test_price_rise_sends_nothing(tmp_path, monkeypatch):
    sent, saved = run_one_round(tmp_path, monkeypatch, {"Pokemon Box": 29.99}, page_with_price("39,99 €"))

    assert sent == []
    assert saved == {"Pokemon Box": 39.99}

def test_price_drop_without_webhook_sends_nothing(tmp_path, monkeypatch):
    sent, _ = run_one_round(
        tmp_path, monkeypatch, {"Pokemon Box": 39.99}, page_with_price("29,99 €"), webhook=""
    )

    assert sent == []

def test_missing_price_while_sold_out_is_not_a_warning(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG, logger="stock_monitor")
    page = '<button class="buy-button">Agotado</button><span class="price">Agotado</span>'

    sent, saved = run_one_round(tmp_path, monkeypatch, {"Pokemon Box": 39.99}, page)

    assert saved == {"Pokemon Box": 39.99} # the last real price is kept
    assert "No price shown for Pokemon Box while it's sold out" in caplog.text
    # No WARNING-level message about the price
    assert not any(
        record.levelno >= logging.WARNING and "Price" in record.getMessage()
        for record in caplog.records
    )

def test_missing_price_keeps_old_price(tmp_path, monkeypatch, caplog):
    page = '<button class="buy-button">Añadir al carrito</button>' # no price on the page
    sent, saved = run_one_round(tmp_path, monkeypatch, {"Pokemon Box": 39.99}, page)

    assert sent == []
    assert saved == {"Pokemon Box": 39.99} # not forgotten, so the next real price compares with it
    assert "Price not found" in caplog.text

def test_product_without_price_selector_saves_no_price(tmp_path, monkeypatch):
    sent, saved = run_one_round(
        tmp_path, monkeypatch, {}, page_with_price("29,99 €"), with_price_selector=False
    )

    assert sent == []
    assert saved == {}

def test_broken_prices_file_does_not_stop_the_check(tmp_path, monkeypatch, caplog):
    config_path, data_path, prices_path = write_price_setup(tmp_path, {})
    prices_path.write_text("{ broken", encoding="utf-8")
    monkeypatch.setattr("src.fetching.fetch_page", lambda url: page_with_price("29,99 €"))
    monkeypatch.setattr("src.notify.send_discord_notification", lambda webhook_url, message: None)

    run_check(config_path, data_path, FAKE_WEBHOOK, tmp_path / "problems.json", prices_path)

    assert "Saved prices could not be read" in caplog.text
    assert json.loads(prices_path.read_text(encoding="utf-8")) == {"Pokemon Box": 29.99} # repaired

# --- The --inspect report ---

def test_inspect_shows_price():
    report = inspect_html(
        page_with_price("1.299,99 €"), [".buy-button"], ["Añadir al carrito"], ["Agotado"], [".price"]
    )

    assert report["price_text"] == "1.299,99 €"
    assert report["price"] == 1299.99
    assert 'Price: "1.299,99 €" -> 1299.99' in format_inspection("Box", "https://x", report)

def test_inspect_shows_price_without_old_price():
    html = '<button class="buy-button">Añadir al carrito</button><span class="price"><del>199,99 €</del> 129,99 €</span>'
    report = inspect_html(html, [".buy-button"], ["Añadir al carrito"], ["Agotado"], [".price"])

    assert 'Price: "129,99 €" -> 129.99' in format_inspection("Box", "https://x", report)

def test_inspect_price_not_found():
    report = inspect_html(page_with_price("29,99 €"), [".buy-button"], ["Añadir al carrito"], ["Agotado"], [".nope"])

    assert "Price: no price_selector found anything" in format_inspection("Box", "https://x", report)

def test_inspect_price_without_number():
    report = inspect_html(page_with_price("Consultar"), [".buy-button"], ["Añadir al carrito"], ["Agotado"], [".price"])

    assert "contains no number" in format_inspection("Box", "https://x", report)

def test_inspect_without_price_selector_has_no_price_line():
    report = inspect_html(page_with_price("29,99 €"), [".buy-button"], ["Añadir al carrito"], ["Agotado"])

    assert "Price:" not in format_inspection("Box", "https://x", report)
