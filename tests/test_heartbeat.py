"""
Tests for the daily "I'm alive" message. Two promises matter:
- it comes once a day, so a day without it really means something is wrong
- it's honest: it never says everything is fine when products are not being checked
"""
import json
from datetime import datetime, timedelta

import pytest

from src import main, monitor, storage
from src.fetching import ShopRefusedError

WEBHOOK = "https://discord.example/api/webhooks/123/secret-part"
SOLD_OUT_PAGE = '<button class="buy">Sold out</button>'

def local(day, hour, minute=0):
    """A moment in December 2026 on this computer's own clock, whatever its time zone is."""
    return datetime(2026, 12, day, hour, minute).astimezone()

def product(name, **extra):
    return {
        "name": name, "url": f"https://{name.lower()}.example/box",
        "stock_selector": [".buy"], "in_stock_text": ["Buy"], "out_of_stock_text": ["Sold out"],
        **extra,
    }

class World:
    """Everything around the monitor, faked: the shops' pages, Discord and the clock."""
    def __init__(self, folder):
        self.folder = folder
        self.pages = {} # url -> HTML, or an error to raise
        self.discord_works = True
        self.delivered = []
        self.now = local(28, 10)

    def write(self, name, data):
        text = data if isinstance(data, str) else json.dumps(data)
        (self.folder / name).write_text(text, encoding="utf-8")

    def fetch(self, url):
        page = self.pages.get(url, SOLD_OUT_PAGE)
        if isinstance(page, Exception):
            raise page
        return page

    def send(self, webhook_url, message):
        if self.discord_works:
            self.delivered.append(message)
        return self.discord_works

    def round(self, webhook_url=WEBHOOK, heartbeat=True):
        monitor.run_check(
            self.folder / "products.json", self.folder / "stock.json", webhook_url,
            self.folder / "problems.json", self.folder / "prices.json",
            shops_path=self.folder / "shops.json",
            backoff_path=self.folder / "backoff.json", pending_path=self.folder / "pending.json",
            heartbeat_path=self.folder / "heartbeat.json" if heartbeat else None,
        )

@pytest.fixture
def world(tmp_path, monkeypatch):
    fake = World(tmp_path)
    monkeypatch.setattr("src.fetching.fetch_page", fake.fetch)
    monkeypatch.setattr("src.notify.send_discord_notification", fake.send)
    monkeypatch.setattr("src.backoff.now_utc", lambda: fake.now)
    fake.write("products.json", [product("Box")])
    return fake

# --- When it is sent ---

def test_sent_once_a_day(world):
    for _ in range(4):
        world.round()
        world.now += timedelta(minutes=10)

    assert len(world.delivered) == 1
    assert "is running" in world.delivered[0]
    assert "28 Dec, 10:00" in world.delivered[0]

def test_three_days_of_checks_give_three_messages(world):
    world.now = local(28, 0)
    while world.now < local(31, 0):
        world.round()
        world.now += timedelta(minutes=30)

    assert len(world.delivered) == 3
    for message, day in zip(world.delivered, (28, 29, 30)):
        assert f"{day} Dec, 09:00" in message

def test_not_sent_during_the_night(world):
    world.now = local(28, 8, 59)
    world.round()
    assert world.delivered == []

    world.now = local(28, 9, 0)
    world.round()
    assert len(world.delivered) == 1

def test_computer_turned_on_in_the_evening_still_sends_it(world):
    world.now = local(28, 9)
    world.round()
    world.now = local(29, 21, 30)
    world.round()

    assert len(world.delivered) == 2

def test_tried_again_at_the_next_check_when_discord_is_down(world):
    world.discord_works = False
    world.round()
    world.now += timedelta(minutes=10)
    world.round()
    assert world.delivered == []

    # Only ONE arrives, with fresh information: the failed ones don't pile up
    world.discord_works = True
    world.now += timedelta(minutes=10)
    world.round()
    world.round()
    assert len(world.delivered) == 1
    assert "10:20" in world.delivered[0]
    assert "Delayed" not in world.delivered[0]

def test_nothing_happens_without_discord_or_when_it_is_turned_off(world):
    world.round(webhook_url="")
    world.round(heartbeat=False)

    assert world.delivered == []

@pytest.mark.parametrize("content", ["{ broken", "[]", {"last_sent": 5}, {"last_sent": "2031-01-01"}])
def test_damaged_file_or_wrong_clock_does_not_silence_it(world, content):
    # A date in the future happens if the computer's clock was wrong once
    world.write("heartbeat.json", content)
    world.round()
    world.round()

    assert len(world.delivered) == 1

def test_not_repeated_every_round_when_the_date_cannot_be_saved(world, monkeypatch):
    real_save = storage.save_stock_data
    monkeypatch.setattr(
        "src.storage.save_stock_data",
        lambda path, data: False if path.name == "heartbeat.json" else real_save(path, data),
    )
    world.round()
    world.round()
    world.round()

    # Without the saved date it would be sent at every check, 144 times a day
    assert world.delivered == []

# --- What it says ---

def test_all_fine(world):
    world.write("products.json", [product("A"), product("B")])
    world.round()

    message = world.delivered[0]
    assert message.startswith("💚")
    assert "2 products read correctly" in message
    assert "⚠️" not in message

def test_one_product_is_singular(world):
    world.round()
    assert "1 product read correctly" in world.delivered[0]

def test_every_kind_of_result_is_counted(world):
    world.write("products.json", [
        product("Good"),
        product("Off", enabled=False),
        product("Busy"),
        product("Strange"),
        product("Crash"),
        product("Good", url="https://other.example/box"), # repeated name
        {"name": "No address"},
    ])
    world.pages["https://busy.example/box"] = ShopRefusedError(429)
    world.pages["https://strange.example/box"] = "<p>No button here</p>"
    world.pages["https://crash.example/box"] = RuntimeError("a bug nobody expected")
    world.now = local(28, 8, 55)
    world.round() # before 9:00: nothing sent, and Busy's website gets paused
    world.now = local(28, 9, 0)
    world.round()

    assert len(world.delivered) == 1
    message = world.delivered[0]
    assert not message.startswith("💚")
    assert "1 product read correctly" in message
    assert "1 paused by you" in message
    assert "1 waiting" in message
    assert "2 could not be read" in message
    assert "2 skipped" in message and "products.json" in message

def test_a_shop_refusing_right_now_counts_as_waiting(world):
    world.pages["https://box.example/box"] = ShopRefusedError(429)
    world.round()

    assert not world.delivered[0].startswith("💚") # nothing is being watched right now
    assert "1 waiting" in world.delivered[0]
    assert "0 products read correctly" in world.delivered[0]

@pytest.mark.parametrize("file_name", ["products.json", "shops.json"])
def test_says_so_when_nothing_can_be_checked(world, file_name):
    world.write(file_name, "[ a typo")
    world.round()
    world.round()

    assert len(world.delivered) == 1
    assert not world.delivered[0].startswith("💚")
    assert "can't check any product" in world.delivered[0]

def test_says_so_when_the_product_list_is_empty(world):
    world.write("products.json", [])
    world.round()

    assert not world.delivered[0].startswith("💚")
    assert "no products" in world.delivered[0]

def test_restock_comes_as_its_own_message(world):
    world.write("stock.json", {"Box": "OUT_OF_STOCK"})
    world.pages["https://box.example/box"] = '<button class="buy">Buy</button>'
    world.round()

    assert ["back in stock" in message for message in world.delivered] == [True, False]

# --- Only while watching ---

@pytest.mark.parametrize("options, expected", [(["--watch"], "heartbeat.json"), ([], None)])
def test_only_watch_mode_says_it_is_alive(monkeypatch, options, expected):
    # A single check ends right away: "I'm running" would not be true
    used = []
    monkeypatch.setattr("sys.argv", ["src.main", *options])
    monkeypatch.setattr("src.main.setup_logging", lambda path: None)
    monkeypatch.setattr("src.config.load_env_file", lambda path: None)
    monkeypatch.setattr("src.main.acquire_instance_lock", lambda path: None)
    monkeypatch.setattr("src.monitor.run_check", lambda *paths: used.append(paths[-1]))
    monkeypatch.setattr("src.monitor.run_watch", lambda check_once, seconds: check_once())

    main.main()

    assert len(used) == 1
    assert (used[0].name if used[0] else None) == expected
