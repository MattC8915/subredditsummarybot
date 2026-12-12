"""Durable PM sender policy; importing this module never loads credentials.

Enablement controls initial random recipient assignment, send eligibility, and
claim-time routing of unlocked work away from a disabled saved sender.
Stored choices change only on a clean whitelist rejection, never on acceptance.
"""
import os
import random
import re


def redditPmRecipientKey(recipient):
    """Validate the bare destination before case folding; never repair payloads."""
    if not isinstance(recipient, str) or re.fullmatch(r"[A-Za-z0-9_-]{3,20}", recipient) is None:
        raise ValueError("A bare Reddit username is required")
    return recipient.lower()


def invalidRedditPmRecipientReason(recipient):
    """Classify only deterministic destination errors, never runtime failures."""
    if isinstance(recipient, str) and "@" in recipient:
        return "routing_mismatch"
    try:
        redditPmRecipientKey(recipient)
    except ValueError:
        return "invalid_recipient"
    return None


def chooseRedditPmRecipientSender(senders):
    """Randomness is used only when first inserting durable recipient state."""
    return random.choice(_validatedSenders(senders))


# These are persisted account identities, not credential aliases. Historical SQL
# constrains these exact values. Renaming requires a separately reviewed schema
# and data migration; environment credentials must never relabel queued work.
REDDIT_PM_SENDERS = ("subredditsummarybot", "summarybot-delivery")


def _validatedSenders(senders):
    values = tuple(senders)
    if (not values or any(value not in REDDIT_PM_SENDERS for value in values)
            or len(set(values)) != len(values)):
        raise ValueError("Unsupported or duplicate Reddit PM sender")
    return tuple(sender for sender in REDDIT_PM_SENDERS if sender in values)


def getRedditPmSenderCredentials(senderKey, environ=None):
    _validatedSenders((senderKey,))
    environ = os.environ if environ is None else environ
    fields = {"clientId": "CLIENT_ID", "clientSecret": "CLIENT_SECRET",
              "username": "USERNAME", "password": "PASSWORD", "userAgent": "USER_AGENT"}
    if senderKey == REDDIT_PM_SENDERS[0]:
        from util import Const
        credentials = {"clientId": Const.SUMMARYBOT_CLIENT_ID,
                       "clientSecret": Const.SUMMARYBOT_CLIENT_SECRET,
                       "username": Const.SUMMARY_BOT_USERNAME,
                       "password": Const.SUMMARY_BOT_PASSWORD,
                       "userAgent": Const.SUMMARYBOT_USER_AGENT}
    else:
        credentials = {key: environ.get("SUMMARYBOT_DELIVERY_" + suffix)
                       for key, suffix in fields.items()}
    if any(not isinstance(value, str) or not value.strip() for value in credentials.values()):
        raise ValueError("Incomplete Reddit PM sender credentials")
    if credentials["username"] != senderKey:
        raise ValueError("Reddit PM sender username does not match sender key")
    return credentials


def getEnabledRedditPmSenders(environ=None):
    environ = os.environ if environ is None else environ
    value = environ.get("REDDIT_PM_ENABLED_SENDERS", REDDIT_PM_SENDERS[0])
    return _validatedSenders(part.strip() for part in value.split(","))
