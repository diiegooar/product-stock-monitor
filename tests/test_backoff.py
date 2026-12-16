"""Tests for slowing down when a shop answers 429, 403 or 503 (feature F)."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from src import backoff
from src.backoff import (
    FIRST_WAIT,
    LONGEST_WAIT,
    parse_retry_after,
    paused_until,
    record_refusal,
    record_success,
    wait_time,
    website_of,
)
from src.detection import IN_STOCK
from src.fetching import ShopRefusedError, fetch_page
from src.monitor import check_product, run_check

# A fixed moment, so the tests never depend on the real clock
NOW = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)

# --- Reading the shop's "Retry-After" header ---

@pytest.mark.parametrize("value, expected", [
    ("120", timedelta(seconds=120)),
    (" 60 ", timedelta(seconds=60)),
    ("0", timedelta(0)),
    ("Wed, 16 Dec 2026 12:30:00 GMT", timedelta(minutes=30)), # a date: 30 minutes after NOW
    ("Wed, 16 Dec 2026 11:00:00 GMT", timedelta(0)),          # a date already past: no wait
    ("99999999", LONGEST_WAIT),                               # over 3 years: limited
    ("9" * 5000, LONGEST_WAIT),                               # absurdly long: limited, no crash
    ("Wed, 16 Dec 2099 12:00:00 GMT", LONGEST_WAIT),          # far future date: limited
    ("soon", None),
    ("-5", None),
    ("", None),
    (None, None),
])
def test_parse_retry_after(value, expected):
    assert parse_retry_after(value, NOW) == expected

# --- How long to wait ---

def test_wait_doubles_each_time_up_to_the_longest():
    waits = [wait_time(strikes) for strikes in range(1, 8)]

    assert waits == [
        timedelta(minutes=15), timedelta(minutes=30), timedelta(hours=1),
        timedelta(hours=2), LONGEST_WAIT, LONGEST_WAIT, LONGEST_WAIT,
    ]
    assert wait_time(10_000) == LONGEST_WAIT # a huge count doesn't crash

def test_shop_asking_for_longer_wins():
    assert wait_time(1, timedelta(hours=1)) == timedelta(hours=1)

def test_shop_asking_for_less_still_waits_our_minimum():
    assert wait_time(1, timedelta(seconds=30)) == FIRST_WAIT

@pytest.mark.parametrize("url, expected", [
    ("https://shop.example/box", "shop.example"),
    ("https://www.Shop.Example/other?x=1", "shop.example"),
    ("https://es.shop.example/box", "es.shop.example"),
])
def test_website_of(url, expected):
    assert website_of(url) == expected

# --- Remembering pauses ---

def test_refusal_pauses_the_website():
    data = {}

    until = record_refusal(data, "shop.example", None, NOW)

    assert until == NOW + FIRST_WAIT
    assert data == {"shop.example": {"strikes": 1, "until": "2026-12-16T12:15:00+00:00"}}
    assert paused_until(data, "shop.example", NOW + timedelta(minutes=14)) == until
    assert paused_until(data, "shop.example", NOW + timedelta(minutes=15)) is None # time's up
    assert paused_until(data, "other.example", NOW) is None # other websites aren't affected

def test_refusing_again_after_the_pause_doubles_it():
    data = {}
    record_refusal(data, "shop.example", None, NOW)
    later = NOW + timedelta(minutes=15) # the pause ended, we tried again, refused again

    until = record_refusal(data, "shop.example", "60", later)

    assert data["shop.example"]["strikes"] == 2
    assert until == later + timedelta(minutes=30)

def test_success_forgets_the_strikes():
    data = {}
    record_refusal(data, "shop.example", None, NOW)

    assert record_success(data, "shop.example") is True
    assert data == {}
    assert record_success(data, "shop.example") is False # nothing to forget

@pytest.mark.parametrize("entry", [
    "not a dictionary",
    {"strikes": 1},                                           # "until" missing
    {"strikes": "many", "until": "2026-12-16T12:15:00+00:00"},
    {"strikes": 1, "until": "tomorrow"},
    {"strikes": 0, "until": "2026-12-16T12:15:00+00:00"},
    {"strikes": 1, "until": "2099-01-01T00:00:00+00:00"},     # a pause for decades: not ours
])
def test_damaged_saved_entry_is_ignored(entry):
    # Better one extra visit to the shop than never checking it again
    assert paused_until({"shop.example": entry}, "shop.example", NOW) is None
    data = {"shop.example": entry}
    assert record_refusal(data, "shop.example", None, NOW) == NOW + FIRST_WAIT # starts again at 1

# --- Downloading ---

@pytest.mark.parametrize("status", [403, 429, 503])
def test_fetch_page_reports_slow_down_answers(local_site, status):
    local_site.add_page("/box", b"Go away", status=status, headers={"Retry-After": "300"})

    with pytest.raises(ShopRefusedError) as caught:
        fetch_page(local_site.url("/box"))

    assert caught.value.status_code == status
    assert caught.value.retry_after == "300"
    assert str(caught.value).startswith(f"the shop answered {status} (")

def test_check_product_passes_the_refusal_on(local_site):
    local_site.add_page("/box", b"Slow down", status=429)

    result = check_product(local_site.url("/box"), [".buy"], ["Buy"], ["Sold out"])

    assert result["status"] is None
    assert result["error"] == "the shop answered 429 (too many requests)"
    assert isinstance(result["refused"], ShopRefusedError)
    assert result["refused"].retry_after is None # this shop didn't say how long

def test_other_errors_are_not_refusals(local_site):
    result = check_product(local_site.url("/does-not-exist"), [".buy"], ["Buy"], ["Sold out"])

    assert "404" in result["error"]
    assert result["refused"] is None # a missing page doesn't pause the whole website

# --- A whole round ---

BUY_PAGE = '<button class="buy">Buy</button>'

def product(name, url):
    return {"name": name, "url": url, "stock_selector": [".buy"], "in_stock_text": ["Buy"], "out_of_stock_text": ["Sold out"]}

class FakeShops:
    """
    Fake downloads: answers depend on the website, and every visit is recorded,
    so the tests can check which shops were (and weren't) visited.
    """
    def __init__(self):
        self.refusing = set()
        self.visits = []

    def fetch(self, url):
        self.visits.append(url)
        if website_of(url) in self.refusing:
            raise ShopRefusedError(429, None)
        return BUY_PAGE

@pytest.fixture
def round_setup(tmp_path, monkeypatch):
    """Everything a run_check round needs, with a fake clock and fake shops."""
    shops = FakeShops()
    clock = {"now": NOW}
    monkeypatch.setattr("src.fetching.fetch_page", shops.fetch)
    monkeypatch.setattr("src.backoff.now_utc", lambda: clock["now"])
    config_path = tmp_path / "products.json"
    config_path.write_text(json.dumps([
        product("Box A1", "https://busy.example/a1"),
        product("Box A2", "https://www.busy.example/a2"),
        product("Box B", "https://calm.example/b"),
    ]), encoding="utf-8")

    def run_round():
        run_check(
            config_path, tmp_path / "stock.json", "", tmp_path / "problems.json",
            tmp_path / "prices.json", None, tmp_path / "backoff.json",
        )

    def saved(name):
        return json.loads((tmp_path / name).read_text(encoding="utf-8"))

    return shops, clock, run_round, saved

def test_refusal_pauses_every_product_of_that_website(round_setup, caplog):
    shops, clock, run_round, saved = round_setup
    shops.refusing.add("busy.example")

    run_round()

    # A1 was refused, so A2 (same website) wasn't even asked. B, another website, was.
    assert shops.visits == ["https://busy.example/a1", "https://calm.example/b"]
    assert saved("backoff.json") == {"busy.example": {"strikes": 1, "until": "2026-12-16T12:15:00+00:00"}}
    assert saved("stock.json") == {"Box B": IN_STOCK}
    assert saved("problems.json") == {"Box A1": 1} # the refusal counts as a problem, the skip doesn't
    assert "busy.example answered 429. Pausing all its products until" in caplog.text

def test_paused_website_is_skipped_until_the_pause_ends(round_setup, caplog):
    shops, clock, run_round, saved = round_setup
    shops.refusing.add("busy.example")
    run_round()
    shops.visits.clear()

    clock["now"] = NOW + timedelta(minutes=10) # next round: still paused
    run_round()
    assert shops.visits == ["https://calm.example/b"]
    assert saved("problems.json") == {"Box A1": 1} # skipped rounds change nothing

    shops.refusing.clear() # the shop is happy again
    clock["now"] = NOW + timedelta(minutes=16) # pause over
    shops.visits.clear()
    caplog.set_level("INFO")
    run_round()

    assert len(shops.visits) == 3
    assert saved("backoff.json") == {} # forgotten after a good visit
    assert saved("stock.json") == {"Box A1": IN_STOCK, "Box A2": IN_STOCK, "Box B": IN_STOCK}
    assert "busy.example answers normally again" in caplog.text

def test_pause_survives_a_restart(round_setup):
    shops, clock, run_round, saved = round_setup
    shops.refusing.add("busy.example")
    run_round()
    shops.visits.clear()

    # A restart reads backoff.json again: the program doesn't "forget" and hammer the shop
    run_round()

    assert shops.visits == ["https://calm.example/b"]

def test_damaged_backoff_file_doesnt_stop_the_round(round_setup, tmp_path, caplog):
    shops, clock, run_round, saved = round_setup
    (tmp_path / "backoff.json").write_text("{ broken", encoding="utf-8")

    run_round()

    assert len(shops.visits) == 3
    assert "Saved back-off pauses could not be read" in caplog.text

def test_without_a_backoff_file_the_pause_still_works_within_the_round(tmp_path, monkeypatch):
    shops = FakeShops()
    shops.refusing.add("busy.example")
    monkeypatch.setattr("src.fetching.fetch_page", shops.fetch)
    config_path = tmp_path / "products.json"
    config_path.write_text(json.dumps([
        product("Box A1", "https://busy.example/a1"), product("Box A2", "https://busy.example/a2"),
    ]), encoding="utf-8")

    run_check(config_path, tmp_path / "stock.json", "", tmp_path / "problems.json", tmp_path / "prices.json")

    assert shops.visits == ["https://busy.example/a1"]
    assert not (tmp_path / "backoff.json").exists()

def test_backoff_module_uses_utc():
    assert backoff.now_utc().tzinfo is not None
