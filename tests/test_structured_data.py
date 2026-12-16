"""Tests for automatic mode: reading the standard schema.org product data in a page."""
import json
import logging

import pytest

from src.detection import IN_STOCK, OUT_OF_STOCK, UNKNOWN
from src.inspection import run_inspect
from src.monitor import check_product, run_check
from src.structured_data import availability_to_status, read_structured_data, to_price

PAGE_URL = "https://shop.example/producto/box/"

def page_with_json_ld(*blocks):
    """A page with one <script type="application/ld+json"> per block (dicts become JSON)."""
    scripts = "".join(
        f'<script type="application/ld+json">{b if isinstance(b, str) else json.dumps(b)}</script>'
        for b in blocks
    )
    return f"<html><head>{scripts}</head><body><h1>Box</h1></body></html>"

def product(availability="https://schema.org/InStock", price="64.99", url=PAGE_URL, name="Box"):
    return {
        "@context": "https://schema.org",
        "@type": "Product",
        "name": name,
        "url": url,
        "offers": {"@type": "Offer", "price": price, "priceCurrency": "EUR", "availability": availability},
    }

# Every way shops write "in stock" or "sold out" must be understood
@pytest.mark.parametrize("value, expected", [
    ("https://schema.org/InStock", IN_STOCK),
    ("http://schema.org/InStock", IN_STOCK),
    ("https://schema.org/InStock/", IN_STOCK),
    ("schema:InStock", IN_STOCK),
    ("InStock", IN_STOCK),
    ("instock", IN_STOCK),
    ("https://schema.org/PreOrder", IN_STOCK),
    ("https://schema.org/LimitedAvailability", IN_STOCK),
    ("https://schema.org/OutOfStock", OUT_OF_STOCK),
    ("https://schema.org/SoldOut", OUT_OF_STOCK),
    ("https://schema.org/Discontinued", OUT_OF_STOCK),
    ({"@id": "https://schema.org/OutOfStock"}, OUT_OF_STOCK),
    ("https://schema.org/SomethingNew", UNKNOWN),
    ("", UNKNOWN),
    (None, UNKNOWN),
    (42, UNKNOWN),
])
def test_availability_values(value, expected):
    assert availability_to_status(value) == expected

@pytest.mark.parametrize("value, expected", [
    ("64.99", 64.99),
    (64.99, 64.99),
    (65, 65.0),
    ("64,99 €", 64.99),
    ("1.299,99", 1299.99),
    ("free", None),
    (True, None), # True is technically a number in Python, but it's not a price
    (None, None),
])
def test_prices_in_product_data(value, expected):
    assert to_price(value) == expected

def test_in_stock_product():
    data = read_structured_data(page_with_json_ld(product()), PAGE_URL)

    assert data["source"] == "JSON-LD"
    assert data["status"] == IN_STOCK
    assert data["price"] == 64.99

def test_sold_out_product():
    data = read_structured_data(page_with_json_ld(product("https://schema.org/OutOfStock")), PAGE_URL)

    assert data["status"] == OUT_OF_STOCK
    assert data["price"] == 64.99

def test_page_without_product_data():
    data = read_structured_data("<html><body><button>Buy</button></body></html>", PAGE_URL)

    assert data == {"source": None, "offers": [], "status": UNKNOWN, "price": None}

def test_product_inside_a_graph():
    # Many shops (WooCommerce with SEO plugins) put everything in one "@graph" list
    graph = {"@context": "https://schema.org", "@graph": [
        {"@type": "WebSite", "name": "Shop"},
        {"@type": "BreadcrumbList", "itemListElement": []},
        product("https://schema.org/OutOfStock", "30.00"),
    ]}
    data = read_structured_data(page_with_json_ld(graph), PAGE_URL)

    assert (data["status"], data["price"]) == (OUT_OF_STOCK, 30.0)

def test_type_written_as_a_list():
    item = product()
    item["@type"] = ["Product", "Thing"]

    assert read_structured_data(page_with_json_ld(item), PAGE_URL)["status"] == IN_STOCK

def test_main_product_is_chosen_over_related_products():
    # The page also describes a "related product" that is in stock: it must not count
    related = product("https://schema.org/InStock", "10.00", "https://shop.example/producto/other/", "Other")
    main = product("https://schema.org/OutOfStock", "64.99", "https://www.shop.example/producto/box", "Box")
    data = read_structured_data(page_with_json_ld(related, main), PAGE_URL)

    assert (data["status"], data["price"]) == (OUT_OF_STOCK, 64.99)

def test_several_offers_any_in_stock_counts():
    item = product()
    item["offers"] = [
        {"@type": "Offer", "price": "50.00", "availability": "https://schema.org/OutOfStock"},
        {"@type": "Offer", "price": "70.00", "availability": "https://schema.org/InStock"},
        {"@type": "Offer", "price": "60.00", "availability": "https://schema.org/InStock"},
    ]
    data = read_structured_data(page_with_json_ld(item), PAGE_URL)

    assert data["status"] == IN_STOCK
    assert data["price"] == 60.0 # the cheapest you can actually buy, not the sold-out 50
    assert len(data["offers"]) == 3

def test_all_offers_sold_out_gives_the_lowest_price():
    item = product()
    item["offers"] = [
        {"@type": "Offer", "price": "50.00", "availability": "https://schema.org/OutOfStock"},
        {"@type": "Offer", "price": "70.00", "availability": "https://schema.org/OutOfStock"},
    ]
    data = read_structured_data(page_with_json_ld(item), PAGE_URL)

    assert (data["status"], data["price"]) == (OUT_OF_STOCK, 50.0)

def test_unclear_offers_give_unknown():
    item = product()
    item["offers"] = [
        {"@type": "Offer", "price": "50.00", "availability": "https://schema.org/OutOfStock"},
        {"@type": "Offer", "price": "70.00"}, # this one doesn't say
    ]

    assert read_structured_data(page_with_json_ld(item), PAGE_URL)["status"] == UNKNOWN

def test_aggregate_offer_uses_low_price():
    item = product()
    item["offers"] = {
        "@type": "AggregateOffer", "lowPrice": "19.95", "highPrice": "29.95",
        "availability": "https://schema.org/InStock",
    }
    data = read_structured_data(page_with_json_ld(item), PAGE_URL)

    assert (data["status"], data["price"]) == (IN_STOCK, 19.95)

def test_price_inside_price_specification():
    item = product()
    item["offers"] = {
        "@type": "Offer", "availability": "https://schema.org/InStock",
        "priceSpecification": {"@type": "UnitPriceSpecification", "price": 12.5},
    }

    assert read_structured_data(page_with_json_ld(item), PAGE_URL)["price"] == 12.5

def test_product_group_with_variants():
    group = {
        "@type": "ProductGroup", "name": "Box", "url": PAGE_URL,
        "hasVariant": [
            {"@type": "Product", "name": "Box ES", "offers": {"price": "60", "availability": "OutOfStock"}},
            {"@type": "Product", "name": "Box EN", "offers": {"price": "65", "availability": "InStock"}},
        ],
    }
    data = read_structured_data(page_with_json_ld(group), PAGE_URL)

    assert (data["status"], data["price"]) == (IN_STOCK, 65.0)

def test_broken_block_is_skipped_and_the_next_one_is_used():
    html = page_with_json_ld('{"@type": "Product", "name": "broken', product())

    assert read_structured_data(html, PAGE_URL)["status"] == IN_STOCK

def test_absurdly_nested_json_does_not_crash():
    # SECURITY: a hostile page could nest data thousands of levels deep
    deep_list = "[" * 100_000 + "]" * 100_000
    deep_dicts = product()
    for _ in range(200): # a product hidden 200 levels deep is ignored, not searched forever
        deep_dicts = {"inside": deep_dicts}
    html = page_with_json_ld(deep_list, deep_dicts)

    assert read_structured_data(html, PAGE_URL)["source"] is None

def test_microdata():
    html = """
    <div itemscope itemtype="https://schema.org/Product">
      <h1 itemprop="name">Box</h1>
      <div itemprop="offers" itemscope itemtype="https://schema.org/Offer">
        <meta itemprop="price" content="64.99">
        <link itemprop="availability" href="https://schema.org/OutOfStock">
      </div>
    </div>
    """
    data = read_structured_data(html, PAGE_URL)

    assert data["source"] == "microdata"
    assert (data["status"], data["price"]) == (OUT_OF_STOCK, 64.99)

def test_check_product_in_automatic_mode(monkeypatch):
    monkeypatch.setattr("src.fetching.fetch_page", lambda url: page_with_json_ld(product()))

    result = check_product(PAGE_URL, None, None, None)

    assert result == {"status": IN_STOCK, "price": 64.99, "error": None, "refused": None}

def test_price_selector_wins_over_product_data(monkeypatch):
    html = page_with_json_ld(product()).replace("<h1>Box</h1>", '<span class="price">59,99 €</span>')
    monkeypatch.setattr("src.fetching.fetch_page", lambda url: html)

    result = check_product(PAGE_URL, None, None, None, [".price"])

    assert (result["status"], result["price"]) == (IN_STOCK, 59.99)

def write_products(tmp_path, products):
    path = tmp_path / "products.json"
    path.write_text(json.dumps(products), encoding="utf-8")
    return path

def test_run_check_with_only_name_and_url(tmp_path, monkeypatch):
    config_path = write_products(tmp_path, [{"name": "Box", "url": PAGE_URL}])
    pages = iter([
        page_with_json_ld(product("https://schema.org/OutOfStock", "64.99")),
        page_with_json_ld(product("https://schema.org/InStock", "59.99")),
    ])
    monkeypatch.setattr("src.fetching.fetch_page", lambda url: next(pages))
    sent = []
    monkeypatch.setattr("src.notify.send_discord_notification", lambda webhook, message: sent.append(message))
    paths = (tmp_path / "stock.json", "https://discord.example/hook", tmp_path / "problems.json", tmp_path / "prices.json")

    run_check(config_path, *paths) # round 1: sold out at 64.99
    run_check(config_path, *paths) # round 2: back in stock AND cheaper

    assert json.loads((tmp_path / "stock.json").read_text(encoding="utf-8")) == {"Box": IN_STOCK}
    assert json.loads((tmp_path / "prices.json").read_text(encoding="utf-8")) == {"Box": 59.99}
    assert len(sent) == 2 # one restock message and one price drop message

def test_run_check_counts_a_page_without_product_data_as_a_problem(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO) # also capture INFO lines, not only warnings
    config_path = write_products(tmp_path, [{"name": "Box", "url": PAGE_URL}])
    monkeypatch.setattr("src.fetching.fetch_page", lambda url: "<html><body>no data</body></html>")

    run_check(config_path, tmp_path / "stock.json", "", tmp_path / "problems.json", tmp_path / "prices.json")

    assert json.loads((tmp_path / "problems.json").read_text(encoding="utf-8")) == {"Box": 1}
    assert "Box: UNKNOWN" in caplog.text
    assert "Price not found" not in caplog.text # the real problem is the missing product data

def test_inspect_in_automatic_mode(tmp_path, monkeypatch, capsys):
    config_path = write_products(tmp_path, [{"name": "Box", "url": PAGE_URL}])
    monkeypatch.setattr("src.fetching.fetch_page", lambda url: page_with_json_ld(product()))

    run_inspect(config_path)

    output = capsys.readouterr().out
    assert "Settings from: automatic mode" in output
    assert "Product data found: JSON-LD, 1 offer(s)" in output
    assert 'availability "https://schema.org/InStock" -> IN_STOCK, price 64.99' in output
    assert f"Result: {IN_STOCK}" in output

def test_inspect_explains_a_page_without_product_data(tmp_path, monkeypatch, capsys):
    config_path = write_products(tmp_path, [{"name": "Box", "url": PAGE_URL}])
    monkeypatch.setattr("src.fetching.fetch_page", lambda url: "<html><body>no data</body></html>")

    run_inspect(config_path)

    output = capsys.readouterr().out
    assert "Product data found: none" in output
    assert "Add stock_selector, in_stock_text and out_of_stock_text" in output
    assert '"use_browser": true' in output
