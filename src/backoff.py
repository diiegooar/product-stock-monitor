"""
Slowing down when a shop asks us to ("back-off").

Shops answer with special codes when they don't want more visits for now:
- 429 "Too Many Requests": slow down
- 403 "Forbidden": access refused, often bot protection deciding we look like a robot
- 503 "Service Unavailable": the shop is overloaded or closed for maintenance

Asking again and again makes it worse: the shop can block us for longer, or for good.
So after one of these answers we pause the WHOLE WEBSITE (all its products), and each
new refusal doubles the pause: 15 minutes, 30, 60, 120... up to 4 hours.
One successful visit and the website is back to normal.

A shop can also say exactly how long to wait, with a "Retry-After" header: either a
number of seconds ("120") or a date ("Wed, 16 Dec 2026 14:30:00 GMT"). We wait at least that.

What we remember is saved in data/backoff.json, so a restart doesn't forget the pause:
    {"shop.example": {"strikes": 2, "until": "2026-12-16T14:30:00+00:00"}}
"strikes" counts refusals in a row; "until" is when we may try again (in UTC time).
"""
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime # part of Python: reads dates in web format
from urllib.parse import urlsplit

# The answer codes that mean "leave us alone for a while"
SLOW_DOWN_CODES = {
    403: "access refused, maybe bot protection",
    429: "too many requests",
    503: "shop overloaded or unavailable",
}

FIRST_WAIT = timedelta(minutes=15)
LONGEST_WAIT = timedelta(hours=4)

def now_utc():
    """
    The current time, in UTC (the world's reference time, with no summer time changes).
    Saving UTC avoids surprises when the clocks change; we convert to your local time
    only when showing it to you.
    """
    return datetime.now(timezone.utc)

def website_of(url):
    """"https://www.Shop.example/box" -> "shop.example": products of the same website share one pause."""
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")

def local_time(moment):
    """A moment shown as your computer's local clock time, like "14:30"."""
    return moment.astimezone().strftime("%H:%M")

def parse_retry_after(value, now):
    """
    Reads the shop's "Retry-After" header. Returns how long to wait (a timedelta), or None
    if the shop didn't say or wrote something we can't understand.

    The header comes from the shop, so it's untrusted: a huge number is limited to
    LONGEST_WAIT, so a shop can't make the monitor stop watching it for years.
    """
    if not isinstance(value, str) or not value.strip():
        return None
    value = value.strip()
    if value.isdigit(): # a number of seconds
        if len(value) > 9: # more than 31 years: just use the longest wait
            return LONGEST_WAIT
        return min(timedelta(seconds=int(value)), LONGEST_WAIT)
    try:
        when = parsedate_to_datetime(value) # a date, like "Wed, 16 Dec 2026 14:30:00 GMT"
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc) # web dates are in UTC (GMT)
    return min(max(when - now, timedelta(0)), LONGEST_WAIT) # a date in the past means "now"

def wait_time(strikes, retry_after=None):
    """
    How long to pause after the shop refused us `strikes` times in a row.
    2 ** (strikes - 1) doubles the wait each time: 1, 2, 4, 8... times FIRST_WAIT.
    min(..., 10) keeps the number small, so the multiplication can't grow out of control.
    """
    wait = FIRST_WAIT * 2 ** min(strikes - 1, 10)
    if retry_after is not None:
        wait = max(wait, retry_after) # the shop asked for longer: respect that
    return min(wait, LONGEST_WAIT)

def read_entry(entry, now):
    """
    Reads one saved website entry. Returns (strikes, until), or None if it's missing or
    damaged (for example edited by hand). A damaged entry is simply forgotten: the worst
    case is one extra visit to the shop, which is better than never checking it again.
    """
    if not isinstance(entry, dict):
        return None
    try:
        strikes = int(entry["strikes"])
        until = datetime.fromisoformat(entry["until"])
    except (KeyError, TypeError, ValueError):
        return None
    if until.tzinfo is None:
        until = until.replace(tzinfo=timezone.utc)
    if strikes < 1 or until > now + LONGEST_WAIT: # impossible values: not written by us
        return None
    return strikes, until

def paused_until(backoff_data, website, now):
    """If this website is paused right now, returns until when; otherwise None."""
    entry = read_entry(backoff_data.get(website), now)
    if entry is not None and now < entry[1]:
        return entry[1]
    return None

def record_refusal(backoff_data, website, retry_after_header, now):
    """
    The shop refused us again: one more strike, and a new (longer) pause.
    Changes backoff_data (run_check saves it at the end) and returns until when we wait.
    """
    entry = read_entry(backoff_data.get(website), now)
    strikes = (entry[0] if entry else 0) + 1
    until = now + wait_time(strikes, parse_retry_after(retry_after_header, now))
    backoff_data[website] = {"strikes": strikes, "until": until.isoformat(timespec="seconds")}
    return until

def record_success(backoff_data, website):
    """
    A page from this website downloaded fine: forget its strikes.
    Returns True if the website had been paused, so the caller can say it's back to normal.
    pop(website, None) removes the entry, or does nothing if there wasn't one.
    """
    return backoff_data.pop(website, None) is not None
