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

> 💚 **Stock monitor is running** (28 Dec, 09:04)
> Last check: 4 products read correctly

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

- **Automatic mode**: for most shops a product needs only a name and a URL. The monitor reads
  the standard product data (schema.org) that shops add to their pages for Google.
- **Shop profiles**: for shops that need selectors, write them once per website in
  `shops.json`, with a `{variant}` placeholder for products with versions (languages, sizes).
- **History**: every restock, sold-out and price change is added as a row to
  `data/history.csv`, which opens in any spreadsheet. See [History](#history).
- **Pause without deleting**: `"enabled": false` pauses a product, or a whole shop.
- **Restock alerts**: a Discord message when a product goes from sold out to available.
- **Price drop alerts**: optional, per product. Prices in Spanish (`1.299,99 €`) and
  English (`$1,299.99`) formats are both understood, and crossed-out old prices
  (`<del>199,99 €</del> 129,99 €`) are ignored, so the current price is the one tracked.
- **JavaScript pages**: for shops that add the buy button with JavaScript, the monitor can
  read the page with a hidden, locked-down Chromium browser (Playwright). See [Security](#security).
- **Watch mode**: checks again every N minutes (10 by default, at least 2) until you stop it.
- **`--inspect` command**: shows what the monitor sees on each page (which selector found
  the button, its text, which phrases matched, the price) with hints when something is
  wrong. It never saves anything or sends messages, so it's safe for setting up products.
- **Flexible text matching**: ignores capital letters and extra spaces, matches whole words
  only, and lets the more specific phrase win (`No disponible` beats `Disponible`).
- **Polite back-off**: when a shop answers "too many requests" (429), "access refused" (403)
  or "unavailable" (503), all its products are paused for 15 minutes, doubling each time it
  happens again (up to 4 hours), and longer if the shop asks for it (`Retry-After`).
- **Problem alerts**: if a product can't be read several checks in a row (the page changed,
  the shop is down...), you get one warning, and a second message when it works again.
- **Clear configuration errors**: a mistake in `products.json` is explained in words, for
  example `unknown field "price_selecter". Did you mean "price_selector"?`
- **No lost alerts**: if Discord or your internet is down, the alert waits in
  `data/pending_alerts.json` and is sent at the next check that reaches Discord, marked as
  delayed. After 24 hours it is dropped, because the news is too old to be useful.
- **Daily "I'm alive" message**: a stopped program can't tell you that it stopped, so in
  watch mode the monitor says once a day that it's running and how the last check went.
  A day without that message means something is wrong. See [Daily message](#daily-message).
- **Robust**: one product failing, even with an unexpected error, never stops the others.
  Files are saved in one step, so a power cut can't leave them half-written. If the saved
  statuses are damaged anyway, the monitor tells you on Discord, keeps the damaged file as
  `data/stock_data.broken.json` and starts again.
- **Secure by design**: the webhook link stays in a git-ignored `.env` file and never
  reaches the logs, pages can't reach your home network, page size is limited, and
  dependencies are audited automatically. See [Security](#security).

## How it works

For every product in `config/products.json`, one check does this:

1. **Decide the settings**: the product's own selectors if it has them, else the shop
   profile for its website in `config/shops.json`, else automatic mode.
2. **Skip it** if its website asked us to slow down recently (see `data/backoff.json`).
3. **Download** the page with browser-like headers (`httpx`), or, with
   `"use_browser": true`, open it in a hidden browser and let its JavaScript run (Playwright).
   If the shop answers "slow down" (429, 403, 503), pause every product of that website.
4. **Read the status**: `IN_STOCK`, `OUT_OF_STOCK`, or `UNKNOWN` when it can't tell.
   - *Automatic mode*: from the page's schema.org product data (`"availability": "https://schema.org/InStock"`).
   - *Selectors*: find the buy button with the first CSS selector that matches
     (`BeautifulSoup`) and compare its text with your phrases.
5. **Compare with the last check** (saved in `data/`). `OUT_OF_STOCK` → `IN_STOCK` means
   a restock, so a Discord message is sent.
6. **Read the price** (from the product data, or a `price_selector`) and alert if it went down.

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

# Install the hidden browser (only needed for products with "use_browser": true)
python -m playwright install --only-shell chromium
```

### 1. Add the products to watch

Create your own product list from the template, then edit it:

```powershell
Copy-Item config\products.example.json config\products.json
```

`config/products.json` is ignored by git, so the products you watch stay private.
It holds a list of products, each one between `{ }`. Most of the time, a name and a URL
are enough (**automatic mode**):

```json
[
    {
        "name": "Pokemon Box",
        "url": "https://shop.example/pokemon-box"
    }
]
```

Then check that the monitor reads the page the way you expect:

```powershell
python -m src.main --inspect
```

`--inspect` shows the product data it found and the result. If it says
`Product data found: none`, that shop needs selectors (next section). If the shop builds
its pages with JavaScript, try `"use_browser": true` first.

#### When a shop needs selectors

Some shops have no product data, or describe the whole product when you want one version
(one language, one size). Then you tell the monitor where the buy button is: in your
browser, right-click the button > **Inspect**, and look at its `class` or `id`
(`class="buy-button"` becomes `.buy-button`, `id="add-to-cart"` becomes `#add-to-cart`).

For one product, write the selectors in the product itself:

```json
{
    "name": "Pokemon Box",
    "url": "https://shop.example/pokemon-box",
    "stock_selector": [".buy-button", "#add-to-cart"],
    "in_stock_text": ["Add to cart", "Añadir al carrito"],
    "out_of_stock_text": ["Sold out", "Agotado", "No disponible"],
    "price_selector": [".product-price"]
}
```

For **every product of a website**, write them once in a shop profile instead. Copy
`config/shops.example.json` to `config/shops.json` (also private) and add the website:

```json
{
    "shop.example": {
        "stock_selector": ["button.version[data-version='{variant}'] .status"],
        "in_stock_text": ["€"],
        "out_of_stock_text": ["Agotado"],
        "price_selector": ["button.version[data-version='{variant}'] .status"]
    }
}
```

`{variant}` is replaced with each product's `"variant"`, so one profile covers every
version.

**Shops where only some products have versions:** add a second selector without
`{variant}` to each list. A product with a `variant` uses only the selectors that have the
placeholder; a product without one uses only the others:

```json
"stock_selector": [
    "button.version[data-version='{variant}'] .status",
    "body:not(:has(button.version)) .buy-button"
]
```

`body:not(:has(button.version))` means "only on pages that have no version buttons". With
it, forgetting the `variant` on a product that does have versions gives `UNKNOWN`
instead of silently watching whichever version the page shows.

Each product of that shop is then just:

```json
{ "name": "Pokemon Box (Spanish)", "url": "https://shop.example/pokemon-box", "variant": "spanish" }
```

The profile covers `www.shop.example` and sub-sites like `es.shop.example` too. A product's
own fields always win over its shop profile.

| Field | Where | What it is |
|---|---|---|
| `name` | product (required) | Any name, different for each product. Used in messages and to remember the product's status, so a second active product with the same name is skipped (`--inspect` tells you). |
| `url` | product (required) | The product page, starting with `http://` or `https://`. |
| `variant` | product | Which version to watch, filled into `{variant}` in its shop profile. Letters, numbers, spaces, `-` and `_`. |
| `stock_selector` | product or profile | CSS selectors for the buy button. Tried in order, the first one found is used. |
| `in_stock_text` | product or profile | Button texts that mean "you can buy it". |
| `out_of_stock_text` | product or profile | Button texts that mean "sold out". |
| `price_selector` | product or profile | CSS selectors for the price. Optional with selectors; in automatic mode it replaces the product data's price. |
| `use_browser` | product or profile | `true` to read the page with the hidden browser, for shops that build pages with JavaScript. Slower (a few seconds per product), so only use it where needed. |
| `enabled` | product or profile | `false` pauses the product (or, in a profile, every product of that shop) without deleting it. Nothing it remembers is lost, so a restock while it was paused is still detected when you turn it back on. `--inspect` still shows paused products. |

`stock_selector`, `in_stock_text` and `out_of_stock_text` go together: all three or none.
`true` and `false` are written without quotes: `"false"` in quotes is refused, because
it would look paused but not be.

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

`products.json` and `shops.json` are read again on every check, so in watch mode you can
edit them without restarting.

### Start with Windows

To have the monitor running whenever you are logged in, without keeping a terminal open,
use the script in `scripts/`. It creates one Windows scheduled task named "Stock monitor"
that runs `python -m src.main --watch` in the background, with no window and **without
administrator rights**. Look first at what it would do, then install it:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\startup.ps1 -DryRun   # only shows it
powershell -ExecutionPolicy Bypass -File scripts\startup.ps1           # installs it
powershell -ExecutionPolicy Bypass -File scripts\startup.ps1 -Remove   # uninstalls it
```

`-Interval 15` sets the minutes between checks (default 10). `-ExecutionPolicy Bypass`
only applies to that one run: your computer's setting is not changed.

The task starts a minute after you log in (so the network is ready), keeps running on
battery, restarts up to 3 times if it stops with an error, and has **no time limit**
(Windows would otherwise stop a task after 72 hours). It has no window, so look at
`logs/stock_monitor.log` to see what it is doing.

**Only one monitor can run at a time.** A second one (for example if you start it by hand
while the background one is running) stops with a message instead of sending every alert
twice and writing the same files at once. `--inspect` and `--test-notification` always work.
The "lock" is held by Windows itself, so a crash or a power cut can't leave it stuck.

### Daily message

In watch mode, the first check after 9:00 (your computer's clock) sends one Discord message
that says the monitor is running and how that check went:

| You see | It means |
|---|---|
| 💚 | Every product was read correctly (apart from the ones you paused). |
| ⚠️ | It's running, but some products can't be checked. The message says how many and why. |
| No message that day | The monitor isn't running, or it has no internet. Start it again and look at `logs/stock_monitor.log`. |

If the computer is off or asleep at 9:00, the message comes at the first check after that.
If Discord can't be reached, it is tried again at the next check. To change the hour, edit
`SEND_FROM_HOUR` in `src/heartbeat.py`.

### History

Every time something changes, one row is added to `data/history.csv`:

```text
time,product,status,price,event
2026-12-17 10:00:03,ETB Dominio Delta,OUT_OF_STOCK,64.99,first check
2026-12-17 18:40:11,ETB Dominio Delta,IN_STOCK,64.99,restock
2026-12-18 09:10:45,ETB Dominio Delta,IN_STOCK,59.99,price drop
```

- **Only changes are recorded**, not every check, so the file stays small and readable.
  The `event` is `first check`, `restock`, `sold out`, `price drop`, `price rise` or
  `price first seen` (joined with `+` when several happen at once).
- **The time is your computer's clock.** The file is git-ignored and is only ever added to.
- **Open it in Google Sheets or LibreOffice** and it just works. In Excel with Spanish
  settings, use *Datos > Desde texto/CSV*: it asks for the separator, while a double click
  can put everything in one column.
- **Close it in Excel before the next check.** Excel locks the file while it's open, so
  the monitor can't add rows (it warns in the log and keeps working, but those rows are lost).

## Project structure

```text
src/
├── main.py         start of the program: command-line options
├── monitor.py      one round of checks, the watch loop, problem counting
├── fetching.py     downloading pages (size limit, safe redirects)
├── browser.py      reading JavaScript pages with a locked-down hidden browser
├── detection.py    finding the button and deciding IN_STOCK / OUT_OF_STOCK / UNKNOWN
├── structured_data.py  automatic mode: reading the page's schema.org product data
├── backoff.py      pausing a website that asks us to slow down
├── history.py      the CSV history of changes
├── single_instance.py  makes sure only one monitor runs at a time
├── prices.py       reading prices ("1.299,99 €" -> 1299.99)
├── inspection.py   the --inspect report
├── notify.py       Discord messages
├── alerts.py       keeping alerts that could not be sent, and sending them later
├── heartbeat.py    the daily "I'm alive" message
├── config.py       reading and validating products.json, shops.json and .env
├── storage.py      saving and loading the JSON files in data/
└── log_setup.py    logging to the terminal and to logs/stock_monitor.log
tests/              automated tests (pytest)
scripts/            startup.ps1: start the monitor with Windows
config/             templates (*.example.json) and your private products.json and shops.json
data/               what the monitor remembers between checks (created automatically)
logs/               log files (created automatically)
```

## Tests

The project has automated tests for every module. They never use the internet: Discord is
replaced with a fake, and web pages come either from fakes or from a tiny web server the
tests start on your own computer. The browser tests open real pages in the real hidden
browser, including hostile ones (redirects to your router, huge pages, downloads).

```powershell
python -m pytest
```

GitHub Actions also runs them on Linux and Windows on every push to `main` (that's the
badge at the top of this page). A second workflow checks the dependencies for known
vulnerabilities on every push and every week.

## Design decisions

- **Automatic mode first, selectors when needed**: schema.org product data looks the same
  on every shop, so most products need no setup. But it describes the product as a whole,
  so selectors (per product or per shop) are kept for versions and for shops without it.
- **Mistakes are refused, not guessed**: a product of a shop whose profile needs a
  `variant` but has none is skipped with a clear message, instead of quietly watching
  the wrong thing.
- **Plain HTTP requests by default, a browser only when asked**: a normal download takes
  a fraction of a second, while a browser takes a few seconds and runs code from the
  website. So the browser is opt-in, per product, with `use_browser`.
- **A fresh browser for every page**: slower than reusing one, but nothing (cookies,
  logins, scripts) can carry over from one site to another.
- **Alerts only on changes**: a restock is a change from `OUT_OF_STOCK` to `IN_STOCK`,
  so you get one message per restock, not one per check. Problem warnings are sent once,
  when a problem reaches 5 checks in a row.
- **An alert twice is better than never**: when it's unclear whether Discord got a message
  (for example a timeout), it is sent again. A repeated alert is a small nuisance; a missed
  restock is the one thing this program must avoid.
- **Silence is the alarm**: a crash or a computer that is off can't send a warning, so the
  monitor reports that it's fine once a day and you notice when it doesn't. The message is
  sent after the check is finished, and shows ⚠️ if something could not be checked.
- **`UNKNOWN` is never saved as a status**: if the page can't be read for a while, the last
  real status is kept, so a restock during that time is still detected afterwards.
- **A missing price keeps the last known price**, so a temporary glitch can't hide a real
  price drop later.
- **JSON files for storage**: a database would be more than this project needs, and
  JSON files can be opened and read by anyone.

## Security

Web pages are treated as potentially hostile, especially with `use_browser`, where their
JavaScript runs. In short:

- Chromium runs with its **sandbox on**, in a **new empty profile** for every page, with
  downloads, permissions, pop-ups and service workers refused.
- Pages **can't reach your home network** (router, printer...), not even through redirects.
- **Size and time limits** on every download, and HTTPS certificates are always checked.
- Discord messages **can't ping** `@everyone`, and the webhook link never reaches the logs.
- Dependencies are **pinned, audited** (pip-audit) and **updated** (Dependabot);
  GitHub Actions are pinned to exact commits with read-only access.

The full list, what you should do yourself, and the known limitations are in [SECURITY.md](SECURITY.md).

## Limitations and responsible use

- **Some JavaScript pages still can't be read**: pages that need a login, a cookie banner
  click, or scrolling before showing the button are not supported.
- **Bot protection**: some shops block automated requests (for example with Cloudflare).
  The monitor does not try to get around these protections.
- **Be gentle with shops**: the minimum interval is 2 minutes on purpose, and a shop that
  says "slow down" is left alone for a while. Only monitor sites that allow it, and check
  their terms of use.
