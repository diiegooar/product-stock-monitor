"""
Making sure an alert is not lost when Discord can't be reached.

A restock is only noticed ONCE, at the moment the status changes. If Discord or your internet
is down right then, the message has to wait somewhere. So an alert that could not be sent is
kept in a waiting list, and tried again at the start of every check until Discord accepts it.

The list is saved in data/pending_alerts.json, so a restart doesn't forget it:
    {"alerts": [{"message": "...", "since": "2026-12-27T10:00:00+00:00"}]}
"since" is when the alert was first tried (in UTC time). The secret webhook link is never saved.
"""
from datetime import datetime, timedelta, timezone

from src import backoff, notify
from src.log_setup import logger

# After this long an alert is thrown away: yesterday's restock is not useful any more
LONGEST_DELAY = timedelta(hours=24)

def read_pending(data):
    """
    Turns what was in the file into a list of waiting alerts. Damaged entries (for example
    edited by hand) are left out, so one bad entry can't stop the others from being sent.
    """
    entries = data.get("alerts")
    if not isinstance(entries, list):
        return []

    pending = []
    for entry in entries:
        try:
            since = datetime.fromisoformat(entry["since"])
            message = entry["message"]
        except (KeyError, TypeError, ValueError):
            continue
        if not isinstance(message, str):
            continue
        if since.tzinfo is None:
            since = since.replace(tzinfo=timezone.utc)
        pending.append({"message": message, "since": since.isoformat()})
    return pending

def send_or_keep(webhook_url, message, pending):
    """
    Sends an alert now. If it can't be delivered, adds it to the waiting list (pending).
    Without a webhook you chose not to use Discord, so nothing is sent and nothing waits.
    """
    if not webhook_url:
        return
    if notify.send_discord_notification(webhook_url, message):
        return
    since = backoff.now_utc().isoformat(timespec="seconds")
    pending.append({"message": message, "since": since})
    logger.warning("The alert was kept. It will be sent again at the start of the next check")

def resend_pending(webhook_url, pending):
    """
    Tries to send the alerts that are waiting, oldest first, and removes the delivered ones.

    It stops at the first failure: if Discord didn't answer for one, it won't for the rest,
    and every failed attempt can take 10 seconds.
    """
    if not webhook_url:
        return
    # list(pending) makes a copy to walk through, because we remove items from the original:
    # removing from a list while looping over that same list makes Python skip items
    for alert in list(pending):
        since = datetime.fromisoformat(alert["since"])
        if backoff.now_utc() - since > LONGEST_DELAY:
            logger.warning("Giving up on an alert that waited more than a day: %s", alert["message"])
            pending.remove(alert)
            continue
        if not notify.send_discord_notification(webhook_url, notify.build_delayed_message(alert["message"], since)):
            return
        logger.info("A delayed alert was delivered")
        pending.remove(alert)
