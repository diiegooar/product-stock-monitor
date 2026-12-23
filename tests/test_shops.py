"""Tests for shop profiles (config/shops.json): settings written once for a whole website."""
import json
from pathlib import Path

import pytest

from src.config import find_product_problem, find_shop, load_products, load_shops, resolve_product
from src.detection import IN_STOCK, OUT_OF_STOCK
from src.inspection import run_inspect
from src.monitor import run_check

PROJECT = Path(__file__).parent.parent

PROFILE = {
    "stock_selector": ["button.vp[data-vv='{variant}'] .pp2"],
    "in_stock_text": ["€"],
    "out_of_stock_text": ["Agotado"],
    "price_selector": ["button.vp[data-vv='{variant}'] .pp2"],
}

# A page like the real shop: one button per language, each with its status or price
SHOP_PAGE = """
<button class="vp" data-vv="espanol"><span class="pp2">Agotado</span></button>
<button class="vp" data-vv="ingles"><span class="pp2"><del>199,99 €</del> 129,99 €</span></button>
"""

def write_json(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    return path

# --- Reading shops.json ---

def test_no_shops_file_means_no_profiles(tmp_path):
    assert load_shops(tmp_path / "shops.json") == ({}, {})
    assert load_shops(None) == ({}, {})

def test_valid_profiles_are_loaded(tmp_path):
    path = write_json(tmp_path / "shops.json", {"Shop.Example": PROFILE, "js.example": {"use_browser": True}})

    profiles, problems = load_shops(path)

    assert set(profiles) == {"shop.example", "js.example"} # names are compared in lowercase
    assert problems == {}

def test_broken_json_stops_the_round(tmp_path, caplog):
    (tmp_path / "shops.json").write_text("{ not json", encoding="utf-8")

    assert load_shops(tmp_path / "shops.json") is None
    assert "contains invalid JSON" in caplog.text

def test_a_list_instead_of_websites_stops_the_round(tmp_path):
    assert load_shops(write_json(tmp_path / "shops.json", [PROFILE])) is None

@pytest.mark.parametrize("website, settings, expected", [
    ("https://shop.example", PROFILE, "the name must be a website"),
    ("shop.example/products", PROFILE, "the name must be a website"),
    ("shop", PROFILE, "the name must be a website"),
    ("shop.example", ["not", "settings"], "between { and }"),
    ("shop.example", {"stock_selecter": [".x"]}, 'Did you mean "stock_selector"?'),
    ("shop.example", {"name": "Box"}, 'unknown field "name"'), # name/url/variant belong to products
    ("shop.example", {"stock_selector": [".x"]}, "go together"),
    ("shop.example", {"use_browser": "yes"}, "must be true or false"),
    ("shop.example", {"price_selector": []}, "is an empty list"),
])
def test_invalid_profile_is_described(tmp_path, caplog, website, settings, expected):
    path = write_json(tmp_path / "shops.json", {website: settings, "good.example": PROFILE})

    profiles, problems = load_shops(path)

    assert list(profiles) == ["good.example"] # the good one is still usable
    assert expected in list(problems.values())[0]
    assert expected in caplog.text

# --- Which profile belongs to a URL ---

@pytest.mark.parametrize("url, expected", [
    ("https://shop.example/box", "shop.example"),
    ("https://www.shop.example/box", "shop.example"),
    ("https://SHOP.example/box", "shop.example"),
    ("https://fr.shop.example/box", "shop.example"), # a sub-site is covered by its main site
    ("https://evilshop.example/box", None), # a lookalike name must NOT match
    ("https://shop.example.evil.test/box", None),
    ("https://other.example/box", None),
    ("https://deep.es.shop.example/box", "es.shop.example"), # the most specific one wins
])
def test_find_shop(url, expected):
    assert find_shop(url, ["shop.example", "es.shop.example"]) == expected

# --- Final settings of a product ---

def test_profile_fills_in_the_variant():
    product = {"name": "Box ES", "url": "https://shop.example/box", "variant": "espanol"}

    settings, problem = resolve_product(product, {"shop.example": PROFILE}, {})

    assert problem is None
    assert settings["mode"] == "selectors"
    assert settings["stock_selector"] == ["button.vp[data-vv='espanol'] .pp2"]
    assert settings["price_selector"] == ["button.vp[data-vv='espanol'] .pp2"]
    assert settings["out_of_stock_text"] == ["Agotado"]
    assert settings["source"] == 'shop profile "shop.example" with variant "espanol"'
    assert PROFILE["stock_selector"] == ["button.vp[data-vv='{variant}'] .pp2"] # the profile isn't changed

def test_product_selectors_win_over_the_profile():
    product = {
        "name": "Box", "url": "https://shop.example/box",
        "stock_selector": [".buy"], "in_stock_text": ["Buy"], "out_of_stock_text": ["None left"],
    }
    profile = dict(PROFILE, use_browser=True)
    profile["price_selector"] = [".price"] # without {variant}, so no variant is needed

    settings, problem = resolve_product(product, {"shop.example": profile}, {})

    assert problem is None
    assert settings["stock_selector"] == [".buy"]
    assert settings["in_stock_text"] == ["Buy"] # the three are taken together, never mixed
    assert settings["price_selector"] == [".price"] # not in the product, so it comes from the profile
    assert settings["use_browser"] is True
    assert settings["source"] == 'products.json (shop profile "shop.example" for the rest)'

def test_product_switch_wins_over_the_profile():
    product = {"name": "Box", "url": "https://js.example/box", "use_browser": False}

    settings, _ = resolve_product(product, {"js.example": {"use_browser": True}}, {})

    assert settings["use_browser"] is False
    assert settings["mode"] == "automatic"

def test_profile_with_only_use_browser_keeps_automatic_mode():
    settings, problem = resolve_product(
        {"name": "Box", "url": "https://js.example/box"}, {"js.example": {"use_browser": True}}, {},
    )

    assert problem is None
    assert (settings["mode"], settings["use_browser"]) == ("automatic", True)

def test_no_profile_means_automatic_mode():
    settings, problem = resolve_product({"name": "Box", "url": "https://other.example/box"}, {"shop.example": PROFILE}, {})

    assert problem is None
    assert settings["mode"] == "automatic"
    assert "stock_selector" not in settings
    assert settings["source"] == "automatic mode (the page's product data)"

def test_missing_variant_is_explained():
    _, problem = resolve_product({"name": "Box", "url": "https://shop.example/box"}, {"shop.example": PROFILE}, {})

    assert 'needs a "variant"' in problem

def test_unused_variant_is_explained():
    # Probably a mistake: the user expects the variant to matter, but nothing uses it
    _, problem = resolve_product(
        {"name": "Box", "url": "https://other.example/box", "variant": "espanol"}, {"shop.example": PROFILE}, {},
    )

    assert '"variant" is set, but no selector' in problem

def test_broken_profile_skips_its_products_instead_of_guessing():
    _, problem = resolve_product(
        {"name": "Box", "url": "https://www.shop.example/box"}, {}, {"shop.example": "something is wrong"},
    )

    assert problem == 'the shop profile "shop.example" in shops.json is invalid: something is wrong'

# --- Shops where some products have versions and others don't ---

# The second selector of each list is for pages WITHOUT version buttons
MIXED_PROFILE = {
    "stock_selector": ["button.vp[data-vv='{variant}'] .pp2", "body:not(:has(button.vp)) button.buy"],
    "in_stock_text": ["€"],
    "out_of_stock_text": ["Agotado", "Avísame"],
    "price_selector": ["button.vp[data-vv='{variant}'] .pp2", "body:not(:has(button.vp)) .price"],
}

SINGLE_PAGE = '<body><span class="price">59,99 €</span><button class="buy">Avísame</button></body>'
# A page with versions also has a main button and price, showing whichever version is selected
VERSIONS_PAGE = (
    "<body>" + SHOP_PAGE + '<span class="price">129,99 €</span>'
    '<button class="buy">Añadir al carrito · 129,99 €</button></body>'
)

def resolve(**extra):
    product = {"name": "Box", "url": "https://shop.example/box", **extra}
    return resolve_product(product, {"shop.example": MIXED_PROFILE}, {})

def test_without_variant_only_the_other_selectors_are_used():
    settings, problem = resolve()

    assert problem is None
    assert settings["stock_selector"] == ["body:not(:has(button.vp)) button.buy"]
    assert settings["price_selector"] == ["body:not(:has(button.vp)) .price"]

def test_with_variant_only_the_variant_selectors_are_used():
    # No fallback: with a misspelled variant, the monitor must not quietly read another button
    settings, problem = resolve(variant="ingles")

    assert problem is None
    assert settings["stock_selector"] == ["button.vp[data-vv='ingles'] .pp2"]
    assert settings["price_selector"] == ["button.vp[data-vv='ingles'] .pp2"]

def test_a_price_selector_without_placeholder_is_kept_with_a_variant():
    profile = dict(MIXED_PROFILE, price_selector=[".price"])
    product = {"name": "Box", "url": "https://shop.example/box", "variant": "ingles"}

    settings, problem = resolve_product(product, {"shop.example": profile}, {})

    assert problem is None
    assert settings["price_selector"] == [".price"]

def test_price_tracking_is_off_when_every_price_selector_needs_a_variant():
    profile = dict(MIXED_PROFILE, price_selector=["button.vp[data-vv='{variant}'] .pp2"])

    settings, problem = resolve_product(
        {"name": "Box", "url": "https://shop.example/box"}, {"shop.example": profile}, {},
    )

    assert problem is None
    assert "price_selector" not in settings

@pytest.mark.parametrize("page, extra, expected_status, expected_price", [
    (SINGLE_PAGE, {}, OUT_OF_STOCK, 59.99),
    (VERSIONS_PAGE, {"variant": "ingles"}, IN_STOCK, 129.99),
    (VERSIONS_PAGE, {"variant": "espanol"}, OUT_OF_STOCK, None),
    # Mistakes must be noticed, not guessed:
    (VERSIONS_PAGE, {}, None, None),                      # forgot the variant
    (SINGLE_PAGE, {"variant": "japones"}, None, None),    # a variant the page doesn't have
    (VERSIONS_PAGE, {"variant": "ingels"}, None, None),   # misspelled
])
def test_mixed_shop_round(tmp_path, monkeypatch, page, extra, expected_status, expected_price):
    config_path = write_json(tmp_path / "products.json", [
        {"name": "Box", "url": "https://shop.example/box", **extra},
    ])
    shops_path = write_json(tmp_path / "shops.json", {"shop.example": MIXED_PROFILE})
    monkeypatch.setattr("src.fetching.fetch_page", lambda url: page)

    run_check(
        config_path, tmp_path / "stock.json", "", tmp_path / "problems.json", tmp_path / "prices.json", shops_path,
    )

    stock = json.loads((tmp_path / "stock.json").read_text(encoding="utf-8"))
    saved_prices = json.loads((tmp_path / "prices.json").read_text(encoding="utf-8"))
    assert stock.get("Box") == expected_status # None = UNKNOWN is never saved
    assert saved_prices.get("Box") == expected_price

# --- The whole thing together ---

def test_run_check_with_shop_profile(tmp_path, monkeypatch):
    config_path = write_json(tmp_path / "products.json", [
        {"name": "Box ES", "url": "https://shop.example/box", "variant": "espanol"},
        {"name": "Box EN", "url": "https://shop.example/box", "variant": "ingles"},
    ])
    shops_path = write_json(tmp_path / "shops.json", {"shop.example": PROFILE})
    monkeypatch.setattr("src.fetching.fetch_page", lambda url: SHOP_PAGE)

    run_check(
        config_path, tmp_path / "stock.json", "", tmp_path / "problems.json", tmp_path / "prices.json", shops_path,
    )

    stock = json.loads((tmp_path / "stock.json").read_text(encoding="utf-8"))
    saved_prices = json.loads((tmp_path / "prices.json").read_text(encoding="utf-8"))
    assert stock == {"Box ES": OUT_OF_STOCK, "Box EN": IN_STOCK}
    assert saved_prices == {"Box EN": 129.99} # the crossed-out 199,99 is ignored

def test_run_check_stops_when_shops_file_is_broken(tmp_path, monkeypatch, caplog):
    config_path = write_json(tmp_path / "products.json", [{"name": "Box", "url": "https://shop.example/box"}])
    (tmp_path / "shops.json").write_text("{ broken", encoding="utf-8")
    monkeypatch.setattr("src.fetching.fetch_page", lambda url: pytest.fail("nothing should be downloaded"))

    run_check(
        config_path, tmp_path / "stock.json", "", tmp_path / "problems.json", tmp_path / "prices.json",
        tmp_path / "shops.json",
    )

    assert "Skipping this check: could not load shop profiles" in caplog.text

def test_inspect_shows_where_settings_come_from(tmp_path, monkeypatch, capsys):
    config_path = write_json(tmp_path / "products.json", [
        {"name": "Box EN", "url": "https://shop.example/box", "variant": "ingles"},
    ])
    shops_path = write_json(tmp_path / "shops.json", {"shop.example": PROFILE})
    monkeypatch.setattr("src.fetching.fetch_page", lambda url: SHOP_PAGE)

    run_inspect(config_path, shops_path)

    output = capsys.readouterr().out
    assert 'Settings from: shop profile "shop.example" with variant "ingles"' in output
    assert "button.vp[data-vv='ingles'] .pp2" in output
    assert '"129,99 €" -> 129.99' in output
    assert "Automatic mode would say: none" in output

# --- The templates everyone copies must work together ---

def test_example_shops_file_is_valid():
    profiles, problems = load_shops(PROJECT / "config" / "shops.example.json")

    assert profiles and problems == {}

def test_example_products_work_with_example_shops():
    profiles, problems = load_shops(PROJECT / "config" / "shops.example.json")
    modes = []
    for product in load_products(PROJECT / "config" / "products.example.json"):
        assert find_product_problem(product) is None
        settings, problem = resolve_product(product, profiles, problems)
        assert problem is None, product["name"]
        modes.append(settings["mode"])

    assert modes == ["automatic", "selectors", "selectors"] # one example of each way
