# Product Stock Monitor

[![Tests](https://github.com/diiegooar/product-stock-monitor/actions/workflows/tests.yml/badge.svg)](https://github.com/diiegooar/product-stock-monitor/actions/workflows/tests.yml)

A Python command-line tool that watches product pages in online shops and sends a
**Discord message** when a product is **back in stock** or **gets cheaper**.

You describe each product once in a JSON file (its page, where the buy button is, and
which button texts mean "in stock" or "sold out"). The monitor then checks every product
on a schedule, remembers what it saw, and alerts you only when something changes.

## What you get

Discord messages like these:

> 🟢 **Pokemon Box** is back in stock!
> https://shop.example/pokemon-box

> 🔻 **Pokemon Box** is cheaper: 39.99 -> 29.99 (25% less)
> https://shop.example/pokemon-box

> ⚠️ **Pokemon Box** could not be read for 5 checks in a row.
> Last problem: the button or its text was not recognized (result UNKNOWN)

And a log of every check, in the terminal and in `logs/stock_monitor.log`:

```text
INFO     Watching products every 10 minutes. Press Ctrl+C to stop
INFO     Stock check started
INFO     Checking Pokemon Box
INFO     Pokemon Box: IN_STOCK
INFO     RESTOCKED: Pokemon Box
INFO     Pokemon Box price: 29.99
INFO     Stock check finished
INFO     Next check in 10 minutes
```

## Features

- **Restock alerts**: a Discord message when a product goes from sold out to available.
- **Price drop alerts**: optional, per product. Prices in Spanish (`1.299,99 €`) and
  English (`$1,299.99`) formats are both understood.
- **Watch mode**: checks again every N minutes (10 by default, at least 2) until you stop it.
- **`--inspect` command**: shows what the monitor sees on each page (which selector found
  the button, its text, which phrases matched, the price) with hints when something is
  wrong. It never saves anything or sends messages, so it's safe for setting up products.
- **Flexible text matching**: ignores capital letters and extra spaces, matches whole words
  only, and lets the more specific phrase win (`No disponible` beats `Disponible`).
- **Problem alerts**: if a product can't be read several checks in a row (the page changed,
  the shop is down...), you get one warning, and a second message when it works again.
- **Clear configuration errors**: a mistake in `products.json` is explained in words, for
  example `unknown field "price_selecter". Did you mean "price_selector"?`
- **Robust**: one product failing never stops the others, a damaged file is reported in
  the log instead of crashing the program, and an unexpected error in watch mode is logged
  and retried on the next round.
- **Secrets stay private**: the Discord webhook link lives in a `.env` file that git
  ignores, and it is never written to the logs.

## How it works

For every product in `config/products.json`, one check does this:

1. **Download** the page with browser-like headers (`httpx`).
2. **Find the buy button** with the first CSS selector that matches (`BeautifulSoup`).
3. **Read its text** and compare it with your phrases: `IN_STOCK`, `OUT_OF_STOCK`,
   or `UNKNOWN` when it can't tell.
4. **Compare with the last check** (saved in `data/`). `OUT_OF_STOCK` → `IN_STOCK` means
   a restock, so a Discord message is sent.
5. If the product has a `price_selector`, **read the price** and alert if it went down.

## Getting started

You need [Python 3.12](https://www.python.org/downloads/) or newer and git.
The commands below are for Windows PowerShell. On macOS or Linux, activate the virtual
environment with `source .venv/bin/activate` instead.

```powershell
git clone https://github.com/diiegooar/product-stock-monitor.git
cd product-stock-monitor

# Create a virtual environment (a private Python for this project) and activate it
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# Install the libraries
python -m pip install -r requirements.txt
```

### 1. Add the products to watch

Edit `config/products.json`. It holds a list of products, each one between `{ }`:

```json
[
    {
        "name": "Pokemon Box",
        "url": "https://shop.example/pokemon-box",
        "stock_selector": [".buy-button", "#add-to-cart"],
        "in_stock_text": ["Add to cart", "Añadir al carrito"],
        "out_of_stock_text": ["Sold out", "Agotado", "No disponible"],
        "price_selector": [".product-price"]
    }
]
```

| Field | Required | What it is |
|---|---|---|
| `name` | yes | Any name. Used in messages and to remember the product's status. |
| `url` | yes | The product page, starting with `http://` or `https://`. |
| `stock_selector` | yes | CSS selectors for the buy button. Tried in order, the first one found is used. |
| `in_stock_text` | yes | Button texts that mean "you can buy it". |
| `out_of_stock_text` | yes | Button texts that mean "sold out". |
| `price_selector` | no | CSS selectors for the price. Add it to get price drop alerts. |

To find a selector: in your browser, right-click the button > **Inspect**, and look at its
`class` or `id` (`class="buy-button"` becomes `.buy-button`, `id="add-to-cart"` becomes `#add-to-cart`).

Then check that the monitor reads the page the way you expect:

```powershell
python -m src.main --inspect
```

### 2. Connect Discord

In Discord: channel settings > **Integrations** > **Webhooks** > **New Webhook** >
**Copy Webhook URL**. Then:

```powershell
Copy-Item .env.example .env   # then paste your webhook link into .env
python -m src.main --test-notification
```

Without a webhook the monitor still works, and alerts only appear in the log.

### 3. Run it

| Command | What it does |
|---|---|
| `python -m src.main` | Check all products once. |
| `python -m src.main --watch` | Keep checking every 10 minutes. Stop with `Ctrl+C`. |
| `python -m src.main --watch --interval 15` | Same, every 15 minutes (minimum 2). |
| `python -m src.main --inspect` | Show what the monitor sees on each page. Saves and sends nothing. |
| `python -m src.main --test-notification` | Send a test message to Discord. |
| `python -m src.main --help` | List all options. |

`products.json` is read again on every check, so in watch mode you can edit it without
restarting.

## Project structure

```text
src/
├── main.py         start of the program: command-line options
├── monitor.py      one round of checks, the watch loop, problem counting
├── fetching.py     downloading pages
├── detection.py    finding the button and deciding IN_STOCK / OUT_OF_STOCK / UNKNOWN
├── prices.py       reading prices ("1.299,99 €" -> 1299.99)
├── inspection.py   the --inspect report
├── notify.py       Discord messages
├── config.py       reading and validating products.json and .env
├── storage.py      saving and loading the JSON files in data/
└── log_setup.py    logging to the terminal and to logs/stock_monitor.log
tests/              automated tests (pytest)
config/             products.json, your product list
data/               what the monitor remembers between checks (created automatically)
logs/               log files (created automatically)
```

## Tests

The project has automated tests for every module. They never use the internet: web pages
and Discord are replaced with fakes, so the tests are fast and always give the same result.

```powershell
python -m pytest
```

GitHub Actions also runs them on Linux and Windows on every push to `main`. That's the
badge at the top of this page.

## Design decisions

- **Plain HTTP requests instead of a real browser**: fast, light and easy to test. The
  downside is that pages built by JavaScript can't be read (see Limitations).
- **Alerts only on changes**: a restock is a change from `OUT_OF_STOCK` to `IN_STOCK`,
  so you get one message per restock, not one per check. Problem warnings are sent once,
  when a problem reaches 5 checks in a row.
- **`UNKNOWN` is never saved as a status**: if the page can't be read for a while, the last
  real status is kept, so a restock during that time is still detected afterwards.
- **A missing price keeps the last known price**, so a temporary glitch can't hide a real
  price drop later.
- **JSON files for storage**: a database would be more than this project needs, and
  JSON files can be opened and read by anyone.

## Limitations and responsible use

- **JavaScript pages**: if the buy button is added by JavaScript after the page loads,
  the monitor can't see it. `--inspect` helps you notice this.
- **Bot protection**: some shops block automated requests (for example with Cloudflare).
  The monitor does not try to get around these protections.
- **Be gentle with shops**: the minimum interval is 2 minutes on purpose. Only monitor
  sites that allow it, and check their terms of use.

## Possible next steps

- Read JavaScript-built pages with a headless browser (Playwright)
- Keep a CSV history of prices and stock, to see changes over time
- Wait longer when a shop answers "too many requests" (HTTP 429)
- An `"enabled"` flag to pause a product without deleting it
- Start automatically with Windows (Task Scheduler)
