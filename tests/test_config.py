"""Tests for the clear reasons given for invalid products (feature C)."""
import json
from pathlib import Path

import pytest

from src.config import find_product_problem, is_valid_product, load_products, product_label
from src.inspection import run_inspect
from src.monitor import run_check

def make_product(**changes):
    """
    A valid product, with optional changes. Passing a field with the value None
    REMOVES that field, so we can test "missing" fields too.
    """
    product = {
        "name": "Pokemon Box",
        "url": "https://shop.example/box",
        "stock_selector": [".buy-button"],
        "in_stock_text": ["Add to cart"],
        "out_of_stock_text": ["Sold out"],
    }
    for field, value in changes.items():
        if value is None:
            product.pop(field, None)
        else:
            product[field] = value
    return product

def test_valid_product_has_no_problem():
    assert find_product_problem(make_product()) is None
    assert find_product_problem(make_product(price_selector=[".price"])) is None

def test_name_and_url_alone_is_valid():
    # Automatic mode: no selector fields at all is allowed
    product = make_product(stock_selector=None, in_stock_text=None, out_of_stock_text=None)

    assert product == {"name": "Pokemon Box", "url": "https://shop.example/box"}
    assert find_product_problem(product) is None

def test_variant_can_use_letters_from_any_language():
    assert find_product_problem(make_product(variant="español-2 edición_b")) is None

# Each row: the change that breaks the product, and a piece of the message we expect.
@pytest.mark.parametrize("changes, expected", [
    ({"name": None}, '"name" is missing'),
    ({"name": "   "}, '"name" is empty'),
    ({"name": 42}, '"name" must be a text in quotes'),
    ({"url": None}, '"url" is missing'),
    ({"url": "www.shop.com/box"}, '"url" must start with http:// or https://'),
    # The three selector fields go together: removing only one of them is a mistake
    ({"stock_selector": None}, 'go together. Add "stock_selector" (for example "stock_selector": [".buy-button"])'),
    ({"in_stock_text": None, "out_of_stock_text": None}, 'Add "in_stock_text"'),
    ({"variant": ""}, '"variant" is empty'),
    ({"variant": "es'] button"}, '"variant" may only contain letters, numbers'),
    ({"use_browser": "true"}, '"use_browser" must be true or false, without quotes'),
    ({"stock_selector": ".buy-button"}, '"stock_selector" must be a list in square brackets'),
    ({"in_stock_text": []}, '"in_stock_text" is an empty list'),
    ({"out_of_stock_text": ["Sold out", ""]}, 'item 2 of "out_of_stock_text" is empty'),
    ({"out_of_stock_text": ["Sold out", 5]}, 'item 2 of "out_of_stock_text" must be a text in quotes'),
    ({"price_selector": []}, '"price_selector" is an empty list'),
])
def test_problem_is_described(changes, expected):
    problem = find_product_problem(make_product(**changes))

    assert expected in problem
    assert is_valid_product(make_product(**changes)) is False

def test_typo_in_field_name_suggests_the_right_one():
    product = make_product(price_selecter=[".price"]) # "selecter" instead of "selector"

    assert find_product_problem(product) == 'unknown field "price_selecter". Did you mean "price_selector"?'

def test_unknown_field_lists_valid_fields():
    problem = find_product_problem(make_product(notes="buy two"))

    assert 'unknown field "notes"' in problem
    assert "stock_selector" in problem # the list of valid names is shown

def test_product_that_is_not_a_dictionary():
    assert "between { and }" in find_product_problem("Pokemon Box")

def test_product_label():
    assert product_label(make_product(), 2) == 'Product #2 ("Pokemon Box")'
    assert product_label(make_product(name=None), 2) == "Product #2" # no name to show
    assert product_label("not a product", 3) == "Product #3"

def test_missing_products_file_points_to_the_example(tmp_path, caplog):
    assert load_products(tmp_path / "products.json") is None
    assert "Copy config/products.example.json to config/products.json" in caplog.text

def test_example_products_file_is_valid():
    # The template everyone copies must always pass validation. Path(__file__).parent.parent
    # is the project folder (this test file is in tests/, one level down).
    example_path = Path(__file__).parent.parent / "config" / "products.example.json"
    products = load_products(example_path)

    assert products # not None and not empty
    for product in products:
        assert find_product_problem(product) is None

def write_config(tmp_path, products):
    config_path = tmp_path / "products.json"
    config_path.write_text(json.dumps(products), encoding="utf-8")
    return config_path

def test_check_logs_the_reason(tmp_path, monkeypatch, caplog):
    config_path = write_config(tmp_path, [make_product(in_stock_text=None)])
    monkeypatch.setattr("src.fetching.fetch_page", lambda url: "<p>never used</p>")

    run_check(config_path, tmp_path / "stock.json", "", tmp_path / "problems.json", tmp_path / "prices.json")

    assert 'Product #1 ("Pokemon Box") in products.json is invalid: "stock_selector", "in_stock_text"' in caplog.text
    assert 'Add "in_stock_text"' in caplog.text

def test_inspect_prints_the_reason(tmp_path, capsys):
    config_path = write_config(tmp_path, [make_product(url="shop.example/box")])

    run_inspect(config_path)

    output = capsys.readouterr().out # everything print() wrote
    assert '=== Product #1 ("Pokemon Box") ===' in output
    assert '"url" must start with http:// or https://' in output
