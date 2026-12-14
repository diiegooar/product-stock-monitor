PRODUCT STOCK MONITOR

A Python application that monitors different products availability accross miltiple websites and notifies the user when are back in stock.

.\.venv\Scripts\Activate.ps1 --> Run venv

HOW TO USE

All commands are run from the project folder, in PowerShell.

1. Products to watch: edit config/products.json (name, url, CSS selectors and the button texts).
   Optional: add "price_selector" to also watch the price. You get a Discord message
   when it goes down. It works like stock_selector (a list, the first one found is used):
       "price_selector": [".product-price", "span.price"]
2. Check what the monitor sees on each product page (which selector finds the button,
   its text and which phrases match). It saves nothing and sends no messages:
   .\.venv\Scripts\python.exe -m src.main --inspect
3. Discord alerts: copy .env.example to .env and paste your Discord webhook link in .env.
   Copy-Item .env.example .env
4. Check your Discord setup (sends a test message):
   .\.venv\Scripts\python.exe -m src.main --test-notification
5. Check all products once:
   .\.venv\Scripts\python.exe -m src.main
6. Keep checking every 10 minutes (stop with Ctrl+C):
   .\.venv\Scripts\python.exe -m src.main --watch
7. Choose another interval, in minutes (minimum 2):
   .\.venv\Scripts\python.exe -m src.main --watch --interval 15
8. See all options:
   .\.venv\Scripts\python.exe -m src.main --help
9. Run the tests:
   .\.venv\Scripts\python.exe -m pytest

What happened while you were away is saved in logs/stock_monitor.log.

PROJECT STRUCTURE

src/main.py         start of the program: command-line options and main()
src/monitor.py      one round of checking all products, the watch loop, problem counting
src/fetching.py     downloading product pages
src/detection.py    finding the buy button and deciding IN_STOCK / OUT_OF_STOCK / UNKNOWN
src/prices.py       reading the price on a page and turning "1.299,99 €" into 1299.99
src/inspection.py   the --inspect report
src/notify.py       Discord messages
src/config.py       reading config/products.json and .env
src/storage.py      saving and loading the JSON files in data/
src/log_setup.py    where log messages go (console and logs/stock_monitor.log)
tests/              automatic tests for all of the above
