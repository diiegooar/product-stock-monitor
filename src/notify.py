"""Discord messages: the texts we send and the function that sends them."""
import httpx

from src import prices
from src.log_setup import logger

DISCORD_MAX_LENGTH = 2000 # the longest message Discord accepts

def build_restock_message(name, url):
    # The text that will appear in Discord. "\n" is a line break.
    return f"🟢 **{name}** is back in stock!\n{url}"

def build_price_drop_message(name, old_price, new_price, url):
    # How much cheaper, as a percentage: from 40.00 to 30.00 is 25% less.
    # :.0f writes the number with 0 decimals (24.7 -> "25")
    percent = (old_price - new_price) / old_price * 100
    return (
        f"🔻 **{name}** is cheaper: {prices.format_price(old_price)} -> "
        f"{prices.format_price(new_price)} ({percent:.0f}% less)\n{url}"
    )

def build_problem_message(name, count, reason):
    return (
        f"⚠️ **{name}** could not be read for {count} checks in a row.\n"
        f"Last problem: {reason}\n"
        f"Run `python -m src.main --inspect` to see what the monitor sees on the page."
    )

def build_recovered_message(name):
    return f"✅ **{name}** can be read again. Monitoring is back to normal."

def build_delayed_message(message, since):
    """
    An alert that arrives late says so: the product may be sold out again by now.
    astimezone() turns the saved UTC time into your computer's local time ("27 Dec, 10:30").
    """
    when = since.astimezone().strftime("%d %b, %H:%M")
    return f"{message}\n⏰ Delayed: this is from {when}, but Discord could not be reached then."

def build_damaged_data_message():
    return (
        "⚠️ The file with the last status of your products was damaged, so I started a new one.\n"
        "A restock at this exact moment could be missed: have a quick look at your products."
    )

def send_discord_notification(webhook_url, message):
    """
    Sends a message to a Discord channel through a "webhook".

    A webhook is a special secret link Discord gives you. Sending data to it
    (an HTTP POST request, the same kind a browser sends when you submit a form)
    makes the message appear in your channel.

    - json=payload: Discord expects the text under the name "content"
    - returns True if Discord accepted it, False if something went wrong.
      A failed notification must never stop the stock check, so we log it instead of crashing.
    """
    # Discord refuses messages over 2000 characters; we shorten instead of losing the alert
    if len(message) > DISCORD_MAX_LENGTH:
        message = message[:DISCORD_MAX_LENGTH - 3] + "..."

    payload = {
        "content": message,
        # "allowed_mentions" with an empty "parse" list = never notify anyone, even if the
        # text contains "@everyone", "@here" or a user/role mention. Parts of our messages
        # can come from outside (product names, error texts from a shop), so this stops
        # anyone from using the monitor to ping everybody in your server.
        "allowed_mentions": {"parse": []},
    }
    try:
        response = httpx.post(webhook_url, json=payload, timeout=10)
        response.raise_for_status()
        return True
    except httpx.HTTPStatusError as error:
        # Discord answered, but with an error code (e.g. 404 = the webhook was deleted).
        # We log only the code: the full error text contains the secret webhook link,
        # and we don't want that written into the log file.
        logger.warning(
            "Could not send Discord notification: Discord answered %s",
            error.response.status_code,
        )
        return False
    except (httpx.HTTPError, httpx.InvalidURL) as error:
        # We never reached Discord (no internet, timeout...), or the link in .env has a typo
        # that makes it an impossible address (InvalidURL). Again, no link in the log.
        logger.warning("Could not send Discord notification: %s", type(error).__name__)
        return False
