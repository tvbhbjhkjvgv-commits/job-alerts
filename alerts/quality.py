"""Conservative posting checks. Never change the experience parser."""

from datetime import datetime, timedelta, timezone
from functools import lru_cache
import re

CLOSED = re.compile(
    r"\b(?:no longer accepting applications|applications (?:are |have )?closed|this (?:job|position|vacancy|role|opening) (?:is (?:now )?closed|has been filled|is no longer available)|job posting (?:expired|removed))\b",
    re.I,
)
FEE = re.compile(
    r"\b(?:pay|deposit|submit)\s+(?:a\s+|an\s+)?(?:non[- ]?refundable\s+|refundable\s+)?(?:registration|application|interview|security|training|processing)\s+(?:fees?|deposit)\b",
    re.I,
)
DISCLAIMER = re.compile(
    r"\b(?:no|not|never|avoid|without|don't|won't|do not|beware)\b", re.I
)


def blocked(data):
    text = str(data.get("description") or "")
    if (
        CLOSED.search(text)
        or data.get("closed") is True
        or data.get("isActive") is False
    ):
        return True
    for match in FEE.finditer(text):
        if not DISCLAIMER.search(text[max(0, match.start() - 64) : match.start()]):
            return True
    return False


@lru_cache(maxsize=4096)
def posted(value):
    if not value:
        return None
    try:
        d = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        pass
    for fmt in ("%d %b %Y", "%d %B %Y", "%b %d, %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(value, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return None


def fresh(job, rules, now):
    age = rules.get("age_hours")
    if age and job.found < now - timedelta(hours=age):
        return False
    cutoff = rules.get("max_posted_days")
    stamp = str(job.data.get("posted_at") or job.data.get("posted_time") or "").strip()
    d = posted(stamp)
    if d and d > now + timedelta(days=1):
        return False
    expiry = posted(str(job.data.get("validThrough") or ""))
    if expiry and expiry < now:
        return False
    if job.owner_id and job.found < now - timedelta(days=30):
        return False
    if not cutoff:
        return True
    if not d:
        match = re.fullmatch(r"(\d{1,3})\s*(hour|day|week)s?\s+ago", stamp, re.I)
        if match:
            d = job.found - timedelta(**{match[2].lower() + "s": int(match[1])})
    return d is not None and d.date() >= (now - timedelta(days=cutoff)).date()
