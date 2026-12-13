PRODUCT STOCK MONITOR

A Python application that monitors different products availability accross miltiple websites and notifies the user when are back in stock.

.\.venv\Scripts\Activate.ps1 --> Run venv

HOW TO USE

All commands are run from the project folder, in PowerShell.

1. Products to watch: edit config/products.json (name, url, CSS selectors and the button texts).
2. Discord alerts: copy .env.example to .env and paste your Discord webhook link in .env.
   Copy-Item .env.example .env
   Check what the monitor sees on each product page (which selector finds the button,
   its text and which phrases match). It saves nothing and sends no messages:
   .\.venv\Scripts\python.exe src\main.py --inspect
3. Check your Discord setup (sends a test message):
   .\.venv\Scripts\python.exe src\main.py --test-notification
4. Check all products once:
   .\.venv\Scripts\python.exe src\main.py
5. Keep checking every 10 minutes (stop with Ctrl+C):
   .\.venv\Scripts\python.exe src\main.py --watch
6. Choose another interval, in minutes (minimum 2):
   .\.venv\Scripts\python.exe src\main.py --watch --interval 15
7. See all options:
   .\.venv\Scripts\python.exe src\main.py --help
8. Run the tests:
   .\.venv\Scripts\python.exe -m pytest

What happened while you were away is saved in logs/stock_monitor.log.
