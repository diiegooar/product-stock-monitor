"""Reading prices: finding the price on a page and turning its text into a number."""
import re

from src import detection

# A "number-looking" piece of text: digits, optionally followed by groups of
# ". or ," + more digits. It matches "29,99", "1.299,99", "1,299.99" or "29".
# \d means "one digit", + means "one or more", (?: ... )* means "this group, zero or more times".
NUMBER_PATTERN = re.compile(r"\d+(?:[.,]\d+)*")

# HTML tags shops use to draw a line through an OLD price: <del>69,95 €</del> 64,99 €.
# Their text is skipped, so the price we read is the current one.
OLD_PRICE_TAGS = ("del", "s", "strike")

def parse_price(text):
    """
    Turns a price text into a number (a float, Python's type for numbers with decimals).
    Returns None if the text contains no number at all.

        "29,99 €"      -> 29.99     (Spanish style: comma for decimals)
        "€29.99"       -> 29.99     (English style: point for decimals)
        "1.299,99 €"   -> 1299.99   (point = thousands, comma = decimals)
        "$1,299.99"    -> 1299.99   (comma = thousands, point = decimals)
        "1.299 €"      -> 1299.0    (one separator followed by 3 digits = thousands)
        "Precio: 45 €" -> 45.0      (the words around the number are ignored)

    The tricky part is that "." and "," mean opposite things in different countries,
    so we look at WHERE they are to guess their meaning.
    """
    if text is None:
        return None

    match = NUMBER_PATTERN.search(text) # search finds the FIRST number-looking piece
    if match is None:
        return None
    number = match.group() # the matched text, e.g. "1.299,99"

    if "." in number and "," in number:
        # Both appear: the one that comes LAST separates the decimals.
        # rfind gives the position of the last occurrence (r = from the right).
        if number.rfind(",") > number.rfind("."):
            number = number.replace(".", "").replace(",", ".") # 1.299,99 -> 1299.99
        else:
            number = number.replace(",", "") # 1,299.99 -> 1299.99
    elif "." in number or "," in number:
        separator = "." if "." in number else ","
        digits_after = len(number) - number.rfind(separator) - 1

        if number.count(separator) > 1 or digits_after == 3:
            # "1.299.999" or "1.299": thousands separator, just remove it
            number = number.replace(separator, "")
        else:
            # "29,99" or "29.9": decimal separator. Python only understands ".", so we use that
            number = number.replace(separator, ".")

    return float(number) # float("1299.99") -> the number 1299.99

def extract_price_text(html, price_selectors):
    """
    The text of the price element, WITHOUT crossed-out old prices.
    It reuses extract_element_text from detection.py: finding "the first selector
    that matches and its text" is exactly the same job as for the buy button.
    """
    return detection.extract_element_text(html, price_selectors, ignore_tags=OLD_PRICE_TAGS)

def extract_price(html, price_selectors):
    """
    Finds the price element on the page and returns its current price as a number,
    or None if no selector found anything or the text had no number.
    """
    return parse_price(extract_price_text(html, price_selectors))

def format_price(price):
    """29.9 -> "29.90": always two decimals, the way prices are usually written."""
    return f"{price:.2f}"
