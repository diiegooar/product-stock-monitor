"""Finding the buy button on a page and deciding IN_STOCK, OUT_OF_STOCK or UNKNOWN."""
import re

from bs4 import BeautifulSoup
from soupsieve import SelectorSyntaxError # the error raised for an invalid CSS selector

from src.log_setup import logger

IN_STOCK = "IN_STOCK"
OUT_OF_STOCK = "OUT_OF_STOCK"
UNKNOWN = "UNKNOWN"

def extract_element_text(html, selectors, ignore_tags=()):
    """
    Returns the text of the first element found by one of the selectors, or None.

    ignore_tags: tags INSIDE that element whose text should be left out. Reading prices
    uses it to skip crossed-out old prices. The default () is an empty tuple: skip nothing.
    """
    soup = BeautifulSoup(html, "html.parser")

    for selector in selectors:
        try:
            found_element = soup.select_one(selector)
        except SelectorSyntaxError:
            # A typo in the selector (e.g. "button[" or "##add") is not valid CSS.
            # Instead of crashing, we warn and try the next selector in the list.
            logger.warning("Invalid CSS selector %r in products.json. Skipping it", selector)
            continue
        if not found_element:
            continue
        # find_all(["del", "s"]) finds every tag with one of those names inside the element.
        # decompose() removes a tag and everything in it. This only changes our own copy of
        # the page (made by BeautifulSoup above), never the real website.
        if ignore_tags:
            for tag in found_element.find_all(list(ignore_tags)):
                tag.decompose()
        # " " is the separator between the texts of nested tags. Without it,
        # <button>Añadir al carrito<span>29,99 €</span></button> becomes
        # "Añadir al carrito29,99 €" and the words get glued together
        return found_element.get_text(" ", strip=True)

    return None

def normalize_text(text):
    """
    Makes two texts comparable:
    - text.split() with no arguments splits on ANY whitespace (spaces, tabs, newlines,
      non-breaking spaces "\\xa0" that shops love to use) and drops the empty pieces
    - " ".join(...) glues the words back with exactly one space between them
    - casefold() is a stronger lower(): made for case-insensitive comparisons
    """
    return " ".join(text.split()).casefold()

def contains_phrase(text, phrase):
    """
    True if phrase appears in text as whole words.
    - re.escape(phrase) treats characters like "." or "+" literally, not as regex symbols
    - (?<!\\w) means "not preceded by a letter/digit", (?!\\w) "not followed by one",
      so "disponible" matches "disponible ahora" but NOT "indisponible"
    """
    pattern = r"(?<!\w)" + re.escape(phrase) + r"(?!\w)"
    return re.search(pattern, text) is not None

def find_matching_phrases(button_text, in_stock_text, out_of_stock_text):
    """
    Returns two sets: the in-stock phrases and the out-of-stock phrases found in button_text.
    (A set is like a list, but without duplicates and without a fixed order.)
    is_in_stock uses this to decide, and --inspect uses it to SHOW you what matched.
    """
    text = normalize_text(button_text)

    # Which phrases of each list appear inside the button text?
    in_matches = {
        normalize_text(phrase)
        for phrase in in_stock_text
        if contains_phrase(text, normalize_text(phrase))
    }
    out_matches = {
        normalize_text(phrase)
        for phrase in out_of_stock_text
        if contains_phrase(text, normalize_text(phrase))
    }

    # A match that is only part of a longer match doesn't count:
    # in "no disponible", the in-stock phrase "disponible" is just a piece of
    # the out-of-stock phrase "no disponible", so the longer, more specific one wins.
    all_matches = in_matches | out_matches

    def is_part_of_longer_match(phrase):
        return any(
            other != phrase and contains_phrase(other, phrase)
            for other in all_matches
        )

    in_matches = {phrase for phrase in in_matches if not is_part_of_longer_match(phrase)}
    out_matches = {phrase for phrase in out_matches if not is_part_of_longer_match(phrase)}

    return in_matches, out_matches # a function can return two values at once

def is_in_stock(button_text, in_stock_text, out_of_stock_text):
    if button_text is None:
        return UNKNOWN

    # The two values returned are stored in two variables, in the same order
    in_matches, out_matches = find_matching_phrases(button_text, in_stock_text, out_of_stock_text)

    # Signals from both lists (or the same phrase in both) -> we can't be sure
    if in_matches and out_matches:
        return UNKNOWN
    if in_matches:
        return IN_STOCK
    if out_matches:
        return OUT_OF_STOCK
    return UNKNOWN


def detect_stock_from_html(html, selectors, in_stock_text, out_of_stock_text):
    extracted_element_text = extract_element_text(html, selectors)

    return is_in_stock(extracted_element_text, in_stock_text, out_of_stock_text)
