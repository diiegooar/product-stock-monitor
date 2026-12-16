"""
Automatic mode: reading stock and price from the standard product data many shops hide
in their pages, without any selectors.

Shops add this data so Google can show "In stock · 64,99 €" in search results. It follows
a public standard called schema.org, so it looks the same on every shop. It comes in two
forms, and we read both:

- JSON-LD: a block of JSON inside <script type="application/ld+json"> ... </script>
      {"@type": "Product", "name": "...",
       "offers": {"@type": "Offer", "price": "64.99", "availability": "https://schema.org/OutOfStock"}}
- Microdata: attributes on normal HTML tags
      <link itemprop="availability" href="https://schema.org/InStock">

SECURITY: this data comes from the shop's page, so it's treated as untrusted. Broken JSON
is skipped, and data nested absurdly deep is ignored instead of crashing the program.
"""
import json
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from src import detection, prices

# How deep we follow nested data. Real product data is a few levels deep; a page with
# thousands of levels is broken or hostile, and could make Python run out of memory.
MAX_DEPTH = 25

# schema.org availability values, grouped by what they mean for you:
# can you buy it right now (or reserve it)?
AVAILABLE = {"instock", "limitedavailability", "onlineonly", "preorder", "presale", "backorder"}
UNAVAILABLE = {"outofstock", "soldout", "discontinued", "instoreonly"}

PRODUCT_TYPES = {"Product", "ProductGroup", "IndividualProduct", "ProductModel"}

def availability_to_status(value):
    """
    "https://schema.org/InStock", "http://schema.org/InStock", "schema:InStock" and "InStock"
    all mean the same, so we keep only the last word and compare it in lowercase.
    """
    if isinstance(value, dict): # sometimes written as {"@id": "https://schema.org/InStock"}
        value = value.get("@id")
    if not isinstance(value, str) or not value.strip():
        return detection.UNKNOWN
    word = value.strip().rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1].lower()
    if word in AVAILABLE:
        return detection.IN_STOCK
    if word in UNAVAILABLE:
        return detection.OUT_OF_STOCK
    return detection.UNKNOWN

def to_price(value):
    """schema.org prices are usually "64.99" or 64.99, but some shops write "64,99 €"."""
    if isinstance(value, bool): # True/False are technically numbers in Python; not prices
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return prices.parse_price(value)
    return None

def has_type(item, wanted):
    """"@type" can be one name ("Product") or a list of names (["Product", "Thing"])."""
    kind = item.get("@type")
    kinds = kind if isinstance(kind, list) else [kind]
    return any(k in wanted for k in kinds if isinstance(k, str))

def find_products(data, depth=0):
    """
    Walks through the JSON (dictionaries inside lists inside dictionaries...) and yields
    every product found. "yield" hands back one result at a time, like a list built on the go.
    """
    if depth > MAX_DEPTH:
        return
    if isinstance(data, list):
        for item in data:
            yield from find_products(item, depth + 1)
    elif isinstance(data, dict):
        if has_type(data, PRODUCT_TYPES):
            yield data
            return # its variants are read through its offers, not as separate products
        for value in data.values():
            if isinstance(value, (list, dict)):
                yield from find_products(value, depth + 1)

def find_offers(product, depth=0):
    """
    Yields every offer of a product. An offer is one way to buy it: one price, one availability.
    Products with versions (languages, sizes) can have several offers, or several variants
    ("hasVariant") that each have their own offers.
    """
    if depth > MAX_DEPTH or not isinstance(product, dict):
        return
    offers = product.get("offers")
    for offer in offers if isinstance(offers, list) else [offers]:
        if not isinstance(offer, dict):
            continue
        # An AggregateOffer is a summary ("from 10 € to 20 €"), sometimes with the real offers inside
        if has_type(offer, {"AggregateOffer"}) and offer.get("offers"):
            yield from find_offers({"offers": offer["offers"]}, depth + 1)
        else:
            yield offer
    variants = product.get("hasVariant")
    for variant in variants if isinstance(variants, list) else [variants]:
        if isinstance(variant, dict):
            yield from find_offers(variant, depth + 1)

def offer_price(offer):
    for key in ("price", "lowPrice"):
        if key in offer:
            return to_price(offer[key])
    specification = offer.get("priceSpecification")
    if isinstance(specification, dict):
        return to_price(specification.get("price"))
    return None

def same_page(url_a, url_b):
    """True if two addresses point at the same page (ignoring http/https, "www." and a final "/")."""
    if not isinstance(url_a, str) or not isinstance(url_b, str):
        return False
    a, b = urlsplit(url_a), urlsplit(url_b)
    host_a = (a.hostname or "").removeprefix("www.")
    host_b = (b.hostname or "").removeprefix("www.")
    return host_a == host_b and a.path.rstrip("/") == b.path.rstrip("/")

def pick_product(products, page_url):
    """
    Pages often describe SEVERAL products (the main one plus "related products").
    We prefer the one whose address is this page; otherwise the first one, which is
    almost always the main product.
    """
    if not products:
        return None
    for product in products:
        offers = list(find_offers(product))
        urls = [product.get("url")] + [offer.get("url") for offer in offers]
        if any(same_page(url, page_url) for url in urls):
            return product
    return products[0]

def read_json_ld(soup, page_url):
    products = []
    for block in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(block.get_text())
        except (ValueError, RecursionError):
            continue # broken or absurdly nested JSON: skip this block, try the others
        products.extend(find_products(data))

    product = pick_product(products, page_url)
    if product is None:
        return None
    return [
        {"availability": str(offer.get("availability", "")), "price": offer_price(offer)}
        for offer in find_offers(product)
    ]

def read_microdata(soup):
    """The older form: itemprop="availability" / itemprop="price" attributes on HTML tags."""
    product = soup.select_one('[itemtype*="schema.org/Product"]')
    if product is None:
        return None
    availability = product.select_one('[itemprop="availability"]')
    price = product.select_one('[itemprop="price"]')
    if availability is None and price is None:
        return None

    def value_of(tag):
        if tag is None:
            return ""
        return tag.get("href") or tag.get("content") or tag.get_text(" ", strip=True)

    return [{"availability": value_of(availability), "price": to_price(value_of(price))}]

def read_structured_data(html, page_url=""):
    """
    Reads the page's product data. Returns a dictionary:
    - "source": "JSON-LD", "microdata" or None (no product data on this page)
    - "offers": every offer found, each with its "availability" text, "status" and "price"
    - "status": IN_STOCK if ANY offer can be bought, OUT_OF_STOCK if all can't, else UNKNOWN
    - "price": the lowest price you can buy it for now (or the lowest price at all if sold out)
    """
    soup = BeautifulSoup(html, "html.parser")
    source = "JSON-LD"
    offers = read_json_ld(soup, page_url)
    if not offers:
        source = "microdata"
        offers = read_microdata(soup)
    if not offers:
        return {"source": None, "offers": [], "status": detection.UNKNOWN, "price": None}

    for offer in offers:
        offer["status"] = availability_to_status(offer["availability"])
    statuses = {offer["status"] for offer in offers}

    if detection.IN_STOCK in statuses:
        status = detection.IN_STOCK
    elif statuses == {detection.OUT_OF_STOCK}:
        status = detection.OUT_OF_STOCK
    else:
        status = detection.UNKNOWN

    buyable = [o["price"] for o in offers if o["status"] == detection.IN_STOCK and o["price"] is not None]
    every_price = [o["price"] for o in offers if o["price"] is not None]
    price = min(buyable or every_price) if every_price else None

    return {"source": source, "offers": offers, "status": status, "price": price}
