"""Tests for the CSV history of changes (feature I)."""
import csv
import json
import logging

import pytest

from src.detection import IN_STOCK, OUT_OF_STOCK, UNKNOWN
from src.history import COLUMNS, append_rows, csv_safe, describe_changes, make_row
from src.monitor import run_check

# --- What counts as a change ---

@pytest.mark.parametrize("previous_status, status, previous_price, price, expected", [
    (None, OUT_OF_STOCK, None, 64.99, "first check"),
    (None, IN_STOCK, None, None, "first check"),
    (OUT_OF_STOCK, IN_STOCK, 64.99, 64.99, "restock"),
    (IN_STOCK, OUT_OF_STOCK, 64.99, 64.99, "sold out"),
    (IN_STOCK, IN_STOCK, 64.99, 59.99, "price drop"),
    (IN_STOCK, IN_STOCK, 64.99, 69.99, "price rise"),
    (OUT_OF_STOCK, IN_STOCK, 64.99, 59.99, "restock + price drop"), # both at once: one row
    (IN_STOCK, IN_STOCK, None, 64.99, "price first seen"),          # the price appeared later
    # Nothing new: no row
    (IN_STOCK, IN_STOCK, 64.99, 64.99, ""),
    (OUT_OF_STOCK, OUT_OF_STOCK, 64.99, None, ""),   # sold out and the shop shows no price
    (IN_STOCK, UNKNOWN, 64.99, 64.99, ""),           # an unreadable page is not a change
    (None, UNKNOWN, None, None, ""),
])
def test_describe_changes(previous_status, status, previous_price, price, expected):
    assert describe_changes(previous_status, status, previous_price, price) == expected

# --- Spreadsheet safety ---

@pytest.mark.parametrize("text, expected", [
    ("Pokemon Box", "Pokemon Box"),
    ("=HYPERLINK(\"http://evil.example\")", "'=HYPERLINK(\"http://evil.example\")"),
    ("+34 600", "'+34 600"),
    ("-5 off", "'-5 off"),
    ("@cmd", "'@cmd"),
    ("Box = good", "Box = good"), # only the START matters
])
def test_formula_like_text_is_defused(text, expected):
    assert csv_safe(text) == expected

# --- The file ---

@pytest.fixture
def fake_clock(monkeypatch):
    clock = {"now": "2026-12-17 10:00:00"}
    monkeypatch.setattr("src.history.now_local", lambda: clock["now"])
    return clock

def read_rows(path):
    # "utf-8-sig" reads the file the way Excel does: skipping the invisible start mark
    with open(path, encoding="utf-8-sig", newline="") as file:
        return list(csv.reader(file))

def test_first_write_creates_the_file_with_a_header(tmp_path, fake_clock):
    path = tmp_path / "data" / "history.csv" # the data folder doesn't exist yet

    assert append_rows(path, [make_row("Box", OUT_OF_STOCK, 64.99, "first check")]) is True

    assert read_rows(path) == [
        COLUMNS,
        ["2026-12-17 10:00:00", "Box", "OUT_OF_STOCK", "64.99", "first check"],
    ]

def test_later_writes_only_add_rows(tmp_path, fake_clock):
    path = tmp_path / "history.csv"
    append_rows(path, [make_row("Box", OUT_OF_STOCK, 64.99, "first check")])
    fake_clock["now"] = "2026-12-17 18:00:00"
    append_rows(path, [make_row("Box", IN_STOCK, 64.99, "restock")])

    rows = read_rows(path)

    assert [row[4] for row in rows] == ["event", "first check", "restock"] # one header only
    raw = path.read_bytes()
    assert raw.count(b"\xef\xbb\xbf") == 1 # the Excel mark is only at the very start
    assert raw.startswith(b"\xef\xbb\xbf")

def test_accents_survive_and_there_are_no_blank_lines(tmp_path, fake_clock):
    path = tmp_path / "history.csv"
    append_rows(path, [make_row("Pokémon – Español, edición", IN_STOCK, 129.99, "restock")])
    append_rows(path, [make_row("Otra caja", IN_STOCK, None, "restock")])

    rows = read_rows(path)

    assert rows[1][1] == "Pokémon – Español, edición" # the comma inside the name is handled too
    assert rows[2][3] == "" # no price: an empty cell
    assert b"\r\r\n" not in path.read_bytes() # the Windows blank-line trap
    assert len(rows) == 3

def test_nothing_to_write_creates_no_file(tmp_path):
    assert append_rows(tmp_path / "history.csv", []) is True
    assert not (tmp_path / "history.csv").exists()

def test_a_file_that_cannot_be_written_is_reported_not_raised(tmp_path, caplog):
    # A folder with the file's name: opening it for writing fails, like Excel's lock does
    (tmp_path / "history.csv").mkdir()

    assert append_rows(tmp_path / "history.csv", [make_row("Box", IN_STOCK, 1.0, "restock")]) is False
    assert "Could not write the history" in caplog.text
    assert "close it" in caplog.text

# --- A real sequence of rounds ---

def page(availability, price):
    data = {"@type": "Product", "name": "Box", "url": "https://shop.example/box", "offers": {
        "@type": "Offer", "price": str(price), "availability": f"https://schema.org/{availability}"}}
    return f'<script type="application/ld+json">{json.dumps(data)}</script>'

@pytest.fixture
def setup(tmp_path, monkeypatch, fake_clock):
    """A product watched in automatic mode, whose page the test can change between rounds."""
    state = {"html": page("OutOfStock", 64.99)}
    monkeypatch.setattr("src.fetching.fetch_page", lambda url: state["html"])
    (tmp_path / "products.json").write_text(
        json.dumps([{"name": "Box", "url": "https://shop.example/box"}]), encoding="utf-8",
    )

    def run_round(history_path="default"):
        run_check(
            tmp_path / "products.json", tmp_path / "stock.json", "", tmp_path / "problems.json",
            tmp_path / "prices.json", None, None,
            tmp_path / "history.csv" if history_path == "default" else history_path,
        )
    return state, fake_clock, run_round, tmp_path / "history.csv"

def test_history_records_only_the_changes(setup):
    state, clock, run_round, path = setup

    run_round() # 10:00 first time we see it
    clock["now"] = "2026-12-17 10:10:00"
    run_round() # nothing changed: no row
    clock["now"] = "2026-12-17 10:20:00"
    state["html"] = page("InStock", 59.99)
    run_round() # restock AND cheaper
    clock["now"] = "2026-12-17 10:30:00"
    state["html"] = page("InStock", 59.99)
    run_round() # same again: no row
    clock["now"] = "2026-12-17 10:40:00"
    state["html"] = page("OutOfStock", 59.99)
    run_round() # sold out

    assert read_rows(path) == [
        COLUMNS,
        ["2026-12-17 10:00:00", "Box", "OUT_OF_STOCK", "64.99", "first check"],
        ["2026-12-17 10:20:00", "Box", "IN_STOCK", "59.99", "restock + price drop"],
        ["2026-12-17 10:40:00", "Box", "OUT_OF_STOCK", "59.99", "sold out"],
    ]

def test_an_unreadable_page_adds_nothing(setup):
    state, clock, run_round, path = setup
    run_round()
    state["html"] = "<html>the shop is being redesigned</html>"

    run_round() # UNKNOWN: not a change, and the last real status is kept

    assert len(read_rows(path)) == 2 # header + the first check

def test_no_history_path_means_no_file(setup):
    state, clock, run_round, path = setup

    run_round(history_path=None)

    assert not path.exists()

def test_a_locked_history_file_doesnt_stop_the_round(setup, tmp_path, caplog):
    state, clock, run_round, path = setup
    path.mkdir() # as if Excel had it locked

    run_round()

    assert json.loads((tmp_path / "stock.json").read_text(encoding="utf-8")) == {"Box": OUT_OF_STOCK}
    assert "Could not write the history" in caplog.text

def test_paused_product_adds_nothing(setup, tmp_path):
    state, clock, run_round, path = setup
    (tmp_path / "products.json").write_text(
        json.dumps([{"name": "Box", "url": "https://shop.example/box", "enabled": False}]), encoding="utf-8",
    )

    run_round()

    assert not path.exists()
