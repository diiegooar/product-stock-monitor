"""
Stock monitor: checks product pages and sends a Discord message when one is restocked
(or, for products with a price_selector, when its price goes down).

This file marks the "src" folder as a Python package: a folder of code files that
can import each other, for example "from src import detection".

How the files are organized (one topic per file):
- main.py        the start of the program: command-line options and main()
- monitor.py     one round of checking all products, the watch loop, problem counting
- fetching.py    downloading product pages (size limit, safe redirects)
- browser.py     reading JavaScript pages with a locked-down hidden browser
- detection.py   finding the buy button and deciding IN_STOCK / OUT_OF_STOCK / UNKNOWN
- prices.py      reading the price on a page and turning its text into a number
- inspection.py  the --inspect report
- notify.py      Discord messages
- config.py      reading products.json and the .env file
- storage.py     saving and loading the JSON data files in data/
- log_setup.py   where log messages go (console and log file)

Run the program from the project folder with:  python -m src.main
"""
