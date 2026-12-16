"""Tests for the "enabled" switch: pausing a product, or a whole shop, without deleting it (feature E)."""
import json
import logging

import pytest

from src.config import find_product_problem, load_shops, resolve_product
from src.detection import IN_STOCK, OUT_OF_STOCK
from src.inspection import run_inspect
from src.monitor import run_check

BUY_PAGE = '<button class="buy">Buy</button>'

def product(name="Box", url="https://shop.example/box", **extra):
    """A valid product with selectors. **extra adds any other fields, like enabled=False."""
    return {
        "name": name, "url": url,
        "stock_selector": [".buy"], "in_stock_text": ["Buy"], "out_of_stock_text": ["Sold out"],
        **extra,
    }

# --- Checking the field ---

@pytest.mark.parametrize("value", [True, False])
def test_enabled_true_or_false_is_valid(value):
    assert find_product_problem(product(enabled=value)) is None

@pytest.mark.parametrize("value", ["false", "no", 0, None])
def test_enabled_must_be_a_real_true_or_false(value):
    # "false" in quotes is a TEXT, and Python treats any non-empty text as "yes"!
    # Accepting it would keep checking a product you think is paused.
    assert find_product_problem(product(enabled=value)) == '"enabled" must be true or false, without quotes'

def test_typo_suggests_enabled():
    assert find_product_problem(product(enable=False)) == 'unknown field "enable". Did you mean "enabled"?'

def test_enabled_in_a_shop_profile_must_be_true_or_false(tmp_path):
    path = tmp_path / "shops.json"
    path.write_text(json.dumps({"shop.example": {"enabled": "false"}}), encoding="utf-8")

    profiles, problems = load_shops(path)

    assert problems == {"shop.example": '"enabled" must be true or false, without quotes'}

# --- Product and shop profile together ---

@pytest.mark.parametrize("product_value, profile_value, expected", [
    (None, None, True),    # nobody says: enabled
    (False, None, False),  # the product is paused
    (None, False, False),  # the whole shop is paused
    (True, False, True),   # one product of a paused shop stays on: the product wins
    (False, True, False),
])
def test_who_decides(product_value, profile_value, expected):
    item = product() if product_value is None else product(enabled=product_value)
    profile = {} if profile_value is None else {"enabled": profile_value}

    settings, problem = resolve_product(item, {"shop.example": profile}, {})

    assert problem is None
    assert settings.get("enabled", True) is expected

# --- A whole round ---

def write_json(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    return path

@pytest.fixture
def visits(monkeypatch):
    """Records every page the monitor downloads."""
    seen = []
    def fake_fetch(url):
        seen.append(url)
        return BUY_PAGE
    monkeypatch.setattr("src.fetching.fetch_page", fake_fetch)
    return seen

def run_round(tmp_path, shops_path=None):
    run_check(
        tmp_path / "products.json", tmp_path / "stock.json", "", tmp_path / "problems.json",
        tmp_path / "prices.json", shops_path,
    )

def saved(tmp_path, name):
    return json.loads((tmp_path / name).read_text(encoding="utf-8"))

def test_paused_product_is_not_downloaded_and_keeps_its_data(tmp_path, visits, caplog):
    caplog.set_level(logging.INFO)
    write_json(tmp_path / "products.json", [
        product("Paused box", "https://shop.example/paused", enabled=False),
        product("Active box", "https://shop.example/active"),
    ])
    # What the monitor remembered from before the product was paused
    write_json(tmp_path / "stock.json", {"Paused box": OUT_OF_STOCK})
    write_json(tmp_path / "problems.json", {"Paused box": 3})
    write_json(tmp_path / "prices.json", {"Paused box": 59.99})

    run_round(tmp_path)

    assert visits == ["https://shop.example/active"]
    # Nothing about the paused product changed, so turning it on again continues where it was
    assert saved(tmp_path, "stock.json") == {"Paused box": OUT_OF_STOCK, "Active box": IN_STOCK}
    assert saved(tmp_path, "problems.json") == {"Paused box": 3}
    assert saved(tmp_path, "prices.json") == {"Paused box": 59.99}
    assert 'Skipping Paused box: paused ("enabled": false)' in caplog.text

def test_turning_it_back_on_detects_the_restock(tmp_path, visits, monkeypatch):
    # Paused while sold out, and back in stock when turned on again: that's still a restock
    write_json(tmp_path / "products.json", [product(enabled=True)])
    write_json(tmp_path / "stock.json", {"Box": OUT_OF_STOCK})
    sent = []
    monkeypatch.setattr("src.notify.send_discord_notification", lambda webhook, message: sent.append(message))

    run_check(
        tmp_path / "products.json", tmp_path / "stock.json", "https://discord.example/hook",
        tmp_path / "problems.json", tmp_path / "prices.json",
    )

    assert len(sent) == 1
    assert "Box" in sent[0]

def test_paused_shop_pauses_all_its_products(tmp_path, visits):
    write_json(tmp_path / "products.json", [
        product("A1", "https://shop.example/a1"),
        product("A2", "https://www.shop.example/a2"),
        product("A3 (kept on)", "https://shop.example/a3", enabled=True),
        product("B", "https://other.example/b"),
    ])
    shops_path = write_json(tmp_path / "shops.json", {"shop.example": {"enabled": False}})

    run_round(tmp_path, shops_path)

    assert visits == ["https://shop.example/a3", "https://other.example/b"]

def test_inspect_still_shows_a_paused_product(tmp_path, visits, capsys):
    write_json(tmp_path / "products.json", [product(enabled=False)])

    run_inspect(tmp_path / "products.json")

    output = capsys.readouterr().out
    assert visits == ["https://shop.example/box"] # inspected, so you can set it up before turning it on
    assert f"Result: {IN_STOCK}" in output
    assert 'Paused: "enabled" is false, so the monitor skips this product for now.' in output
