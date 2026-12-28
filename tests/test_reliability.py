"""
Tests for the monitor on a BAD day: Discord is down, a saved file is damaged, one product
crashes, or two products have the same name. None of these may lose or invent an alert.
"""
import json
import os
from datetime import datetime, timedelta, timezone

import pytest

from src import monitor
from src.detection import IN_STOCK, OUT_OF_STOCK
from src.inspection import run_inspect
from src.notify import send_discord_notification
from src.storage import load_stock_data, save_stock_data

WEBHOOK = "https://discord.example/api/webhooks/123/secret-part"
IN_STOCK_PAGE = '<button class="buy">Buy</button>'
SOLD_OUT_PAGE = '<button class="buy">Sold out</button>'
START = datetime(2026, 12, 27, 10, 0, tzinfo=timezone.utc)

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
        self.pages = {}        # url -> HTML, or an error to raise
        self.visits = []       # every page downloaded
        self.discord_works = True
        self.attempts = 0      # every message we TRIED to send
        self.delivered = []    # every message Discord accepted
        self.now = START

    def write(self, name, data):
        text = data if isinstance(data, str) else json.dumps(data)
        (self.folder / name).write_text(text, encoding="utf-8")

    def read(self, name):
        return json.loads((self.folder / name).read_text(encoding="utf-8"))

    def fetch(self, url):
        self.visits.append(url)
        page = self.pages.get(url, IN_STOCK_PAGE)
        if isinstance(page, Exception):
            raise page
        return page

    def send(self, webhook_url, message):
        self.attempts += 1
        if self.discord_works:
            self.delivered.append(message)
        return self.discord_works

    def round(self, webhook_url=WEBHOOK):
        monitor.run_check(
            self.folder / "products.json", self.folder / "stock.json", webhook_url,
            self.folder / "problems.json", self.folder / "prices.json",
            pending_path=self.folder / "pending.json",
        )

@pytest.fixture
def world(tmp_path, monkeypatch):
    fake = World(tmp_path)
    monkeypatch.setattr("src.fetching.fetch_page", fake.fetch)
    monkeypatch.setattr("src.notify.send_discord_notification", fake.send)
    monkeypatch.setattr("src.backoff.now_utc", lambda: fake.now)
    return fake

# --- 1. Discord is down when a product restocks ---

def restock_while_discord_is_down(world):
    world.write("products.json", [product("Box")])
    world.write("stock.json", {"Box": OUT_OF_STOCK})
    world.discord_works = False
    world.round()
    assert world.delivered == []

def test_failed_alert_is_sent_when_discord_works_again(world):
    restock_while_discord_is_down(world)

    world.discord_works = True
    world.now += timedelta(minutes=10)
    world.round()

    assert len(world.delivered) == 1
    assert "**Box** is back in stock" in world.delivered[0]
    # You must be able to see that it's old news: the product may be sold out again
    assert "Delayed" in world.delivered[0]

def test_a_delayed_alert_is_sent_only_once(world):
    restock_while_discord_is_down(world)

    world.discord_works = True
    world.round()
    world.round()
    world.round()

    assert len(world.delivered) == 1

def test_alert_waits_through_several_failed_rounds(world):
    restock_while_discord_is_down(world)
    world.round()
    world.round()

    world.discord_works = True
    world.round()

    assert len(world.delivered) == 1

def test_alert_is_given_up_after_a_day(world):
    restock_while_discord_is_down(world)

    world.discord_works = True
    world.now += timedelta(hours=25)
    world.round()

    assert world.delivered == []
    assert world.read("pending.json") == {"alerts": []}

def test_only_one_attempt_per_round_while_discord_is_down(world):
    # Three alerts are waiting. If the first one fails, the others would fail too,
    # and each failed attempt can take 10 seconds
    world.write("products.json", [product("A"), product("B"), product("C")])
    world.write("stock.json", {"A": OUT_OF_STOCK, "B": OUT_OF_STOCK, "C": OUT_OF_STOCK})
    world.discord_works = False
    world.round()
    world.attempts = 0

    world.round()
    assert world.attempts == 1

    world.discord_works = True
    world.round()
    assert len(world.delivered) == 3

def test_waiting_alerts_are_sent_even_if_products_json_is_broken(world):
    restock_while_discord_is_down(world)

    world.write("products.json", "[ broken")
    world.discord_works = True
    world.round()

    assert len(world.delivered) == 1

def test_the_secret_webhook_link_is_never_saved(world):
    restock_while_discord_is_down(world)

    assert "secret-part" not in (world.folder / "pending.json").read_text(encoding="utf-8")

def test_nothing_waits_when_discord_is_not_set_up(world):
    world.write("products.json", [product("Box")])
    world.write("stock.json", {"Box": OUT_OF_STOCK})

    world.round(webhook_url="")

    assert world.attempts == 0
    assert world.read("pending.json") == {"alerts": []}

def test_impossible_webhook_address_is_a_failed_send_not_a_crash(caplog):
    # A typo in .env. httpx refuses this address with InvalidURL, a different kind of error
    assert send_discord_notification("https://discord.example:secret-part/hook", "Hi") is False
    assert "Could not send Discord notification" in caplog.text
    assert "secret-part" not in caplog.text

@pytest.mark.parametrize("content", [
    "{ broken",
    {"alerts": "not a list"},
    {"alerts": ["not a dictionary", {"message": 5, "since": "x"}, {"message": "Hi", "since": "not a date"}]},
])
def test_damaged_waiting_list_does_not_stop_the_check(world, content):
    world.write("products.json", [product("Box")])
    world.write("stock.json", {"Box": OUT_OF_STOCK})
    world.write("pending.json", content)

    world.round()

    assert len(world.delivered) == 1 # the new restock, and nothing invented
    assert "Box" in world.delivered[0]

# --- 2. Damaged or half-written files ---

@pytest.mark.parametrize("damaged", [b'{"Box": "OUT_OF', b"", b"\x00" * 40, b"\xff\xfe\x81", b"[]"])
def test_damaged_status_file_does_not_stop_the_monitor(world, damaged):
    world.write("products.json", [product("Box")])
    (world.folder / "stock.json").write_bytes(damaged)
    world.pages["https://box.example/box"] = SOLD_OUT_PAGE

    world.round()
    # It tells you once, keeps the damaged file for you to look at, and starts again
    assert len(world.delivered) == 1
    assert "damaged" in world.delivered[0]
    assert (world.folder / "stock.broken.json").read_bytes() == damaged
    assert world.read("stock.json") == {"Box": OUT_OF_STOCK}

    # From then on everything works as always, restock alerts included
    world.pages["https://box.example/box"] = IN_STOCK_PAGE
    world.round()
    assert len(world.delivered) == 2
    assert "back in stock" in world.delivered[1]

def test_power_cut_while_saving_keeps_the_old_file(tmp_path, monkeypatch):
    path = tmp_path / "stock.json"
    save_stock_data(path, {"Box": OUT_OF_STOCK})

    # The power goes out when the new data is being written to the disk
    def power_cut(file_number):
        raise KeyboardInterrupt
    monkeypatch.setattr("src.storage.os.fsync", power_cut)
    with pytest.raises(KeyboardInterrupt):
        save_stock_data(path, {"Box": IN_STOCK})

    assert load_stock_data(path) == {"Box": OUT_OF_STOCK}

def test_saving_leaves_no_temporary_file(tmp_path):
    save_stock_data(tmp_path / "stock.json", {"Box": IN_STOCK})
    save_stock_data(tmp_path / "stock.json", {"Box": OUT_OF_STOCK})

    assert [file.name for file in tmp_path.iterdir()] == ["stock.json"]

def fail_replace(monkeypatch, times):
    """Makes the final step of saving fail, like Windows does while an antivirus reads the file."""
    real_replace = os.replace
    tries = []
    def replace(source, target):
        tries.append(target)
        if len(tries) <= times:
            raise PermissionError("the file is being used by another process")
        real_replace(source, target)
    monkeypatch.setattr("src.storage.os.replace", replace)
    monkeypatch.setattr("src.storage.time.sleep", lambda seconds: None)

def test_saving_tries_again_when_the_file_is_briefly_locked(tmp_path, monkeypatch):
    fail_replace(monkeypatch, times=2)

    assert save_stock_data(tmp_path / "stock.json", {"Box": IN_STOCK}) is True
    assert load_stock_data(tmp_path / "stock.json") == {"Box": IN_STOCK}

def test_saving_gives_up_when_the_file_stays_locked(tmp_path, monkeypatch, caplog):
    fail_replace(monkeypatch, times=1000)

    assert save_stock_data(tmp_path / "stock.json", {"Box": IN_STOCK}) is False
    assert "Could not save" in caplog.text

# --- 3. One product crashes ---

def test_crash_in_one_product_does_not_affect_the_others(world):
    world.write("products.json", [product("A"), product("B"), product("C")])
    world.write("stock.json", {"A": OUT_OF_STOCK, "B": OUT_OF_STOCK, "C": OUT_OF_STOCK})
    world.pages["https://b.example/box"] = RuntimeError("a bug nobody expected")

    world.round()
    world.round()
    world.round()

    # A and C: exactly one alert each. B keeps its old status, to detect its restock later
    assert ["**A**" in world.delivered[0], "**C**" in world.delivered[1]] == [True, True]
    assert len(world.delivered) == 2
    assert world.read("stock.json") == {"A": IN_STOCK, "B": OUT_OF_STOCK, "C": IN_STOCK}

def test_a_product_that_keeps_crashing_is_reported_once(world):
    world.write("products.json", [product("B")])
    world.pages["https://b.example/box"] = RuntimeError("a bug nobody expected")

    for _ in range(monitor.PROBLEM_ALERT_AFTER + 3):
        world.round()

    assert len(world.delivered) == 1
    assert "**B** could not be read" in world.delivered[0]

    world.pages["https://b.example/box"] = SOLD_OUT_PAGE
    world.round()
    assert "can be read again" in world.delivered[1]

def test_damaged_problem_count_does_not_stop_the_others(world):
    world.write("products.json", [product("A"), product("B")])
    world.write("problems.json", {"A": "three"})
    world.pages["https://a.example/box"] = RuntimeError("a bug nobody expected")

    world.round()

    assert world.visits == ["https://a.example/box", "https://b.example/box"]
    assert world.read("problems.json") == {"A": 1}

# --- 4. Two products with the same name ---

def test_second_product_with_the_same_name_is_skipped(world, caplog):
    world.write("products.json", [
        product("Box"),
        product("Box", url="https://other.example/box"),
    ])
    world.write("stock.json", {"Box": OUT_OF_STOCK})
    world.pages["https://other.example/box"] = SOLD_OUT_PAGE

    world.round()
    world.round()
    world.round()

    assert len(world.delivered) == 1 # before: one false "restock" in every round
    assert "https://other.example/box" not in world.visits
    assert 'Product #2 ("Box") in products.json is invalid' in caplog.text
    assert "same name" in caplog.text

def test_paused_product_may_share_its_name(world):
    # A paused product is not checked, so it can't mix its status with the active one
    world.write("products.json", [
        product("Box", url="https://old.example/box", enabled=False),
        product("Box"),
    ])

    world.round()

    assert world.visits == ["https://box.example/box"]

def test_inspect_explains_the_repeated_name(world, capsys):
    world.write("products.json", [
        product("Box"),
        product("Box", url="https://other.example/box"),
    ])

    run_inspect(world.folder / "products.json")

    output = capsys.readouterr().out
    assert f"Result: {IN_STOCK}" in output
    assert "same name" in output
