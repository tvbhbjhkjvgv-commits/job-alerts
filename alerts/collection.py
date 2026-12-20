"""Collect a shared snapshot, without any recipient information."""

from datetime import timedelta
from urllib.parse import urlsplit
from threading import Lock
from django.db.models import Q
import logging
from django.db import transaction
from django.utils import timezone
from .locations import COUNTRIES
import company_portals as cp
from .models import Feed, Job, Scan, Search

log = logging.getLogger(__name__)
# The existing employer readers use a process-wide list of cities.
_reader_lock = Lock()
COMPLETE_BOARDS = {
    k for k, _, system, _ in cp.BOARDS if system in ("greenhouse", "lever", "ashby")
}


def board_place(place, country=""):
    text = " ".join(str(place or "").split())
    country = str(country or "").strip()
    name = COUNTRIES.get(country.upper(), country)
    if name and name.casefold() not in text.casefold():
        return f"{text}, {name}" if text else name
    return text


def read_source(key):
    if key not in cp.PORTALS:
        raise ValueError("Unrecognized source")
    searches = Search.objects.filter(
        Q(user__profile__trial_until=None)
        | Q(user__profile__trial_until__gt=timezone.now()),
        enabled=True,
        user__is_active=True,
        user__profile__verified=True,
    ).values_list("rules", "user__profile__experience_years")
    prefs = [
        (r, y)
        for r, y in searches
        if y is not None and (not r.get("companies") or key in r["companies"])
    ]
    if not prefs:
        return None, False
    roles = sorted({role for rules, _ in prefs for role in rules["roles"]})
    cities = sorted({city for rules, _ in prefs for city in rules["cities"]})
    years = sorted({y for _, y in prefs})
    site = cp.Site(roles, years[0])
    site.candidate_years = years
    # Only the web application opts into multi-country board readers.
    if any(r.get("regions") for r, _ in prefs):
        site.board_place = board_place
    with _reader_lock:
        previous = cp.SEARCH_CITIES
        try:
            cp._use_places(cities)
            listing = cp.PORTALS[key][1](site)
            partial = False
            previous_jobs = {
                j.native_id: j for j in Job.objects.filter(feed_id=key, active=True)
            }
            site.more_time(cp.SITE_BUDGET_SECONDS)
            for item in listing:
                detail = item.pop("_detail", None)
                if detail and not item.get("description"):
                    stored = previous_jobs.get(item["job_id"])
                    if (
                        stored
                        and stored.data.get("detail_fetched")
                        and stored.data["detail_fetched"]
                        > (timezone.now() - timedelta(days=1)).isoformat()
                        and stored.title == item["title"]
                    ):
                        item.update(
                            description=stored.data["description"],
                            detail_fetched=stored.data["detail_fetched"],
                            job_url=stored.url,
                            apply_url=stored.url,
                        )
                    elif site.out_of_time():
                        partial = True
                    else:
                        try:
                            detail(site, item)
                            item["detail_fetched"] = timezone.now().isoformat()
                        except cp.PortalError:
                            partial = True
            return listing, partial
        finally:
            cp._use_places(previous)
            site.session.close()


def normalize(item):
    row = {k: v for k, v in item.items() if not k.startswith("_")}
    try:
        url = urlsplit(row.get("job_url") or "")
        if url.port not in (None, 443):
            return
    except (TypeError, ValueError, AttributeError):
        return
    if url.scheme != "https" or not url.hostname or url.username or url.password:
        return
    if not all(
        str(row.get(k) or "").strip()
        for k in ("job_id", "title", "location", "company", "description")
    ):
        return
    if any(
        len(str(row[k])) > n
        for k, n in [
            ("job_id", 300),
            ("title", 400),
            ("company", 220),
            ("location", 400),
            ("job_url", 2048),
        ]
    ):
        return
    return row


def synchronize(key, reader=None):
    now = timezone.now()
    with transaction.atomic():
        feed = Feed.objects.select_for_update().filter(pk=key, enabled=True).first()
        if not feed or (feed.lease and feed.lease > now):
            return
        feed.lease = now + timedelta(minutes=15)
        feed.save(update_fields=["lease"])
        scan = Scan.objects.create(feed=feed)
    try:
        rows, partial = (reader or read_source)(key)
        if rows is None:
            scan.outcome = "No active searches"
        else:
            valid = {}
            for item in rows:
                data = normalize(item)
                if data:
                    valid[data["job_id"]] = data
                else:
                    partial = True
            if not valid:
                raise ValueError("Empty or malformed response")
            # Enrich each changed public posting once, even across matching accounts.
            old = {
                j.native_id: j
                for j in Job.objects.filter(feed=feed, native_id__in=valid)
            }
            changed = []
            for ident, row in valid.items():
                if (
                    ident in old
                    and {k: v for k, v in old[ident].data.items() if k != "brain"}
                    == row
                ):
                    if old[ident].data.get("brain"):
                        row["brain"] = old[ident].data["brain"]
                else:
                    changed.append(row)
            if changed and cp.core.brain.available():
                cp.core.brain.start_run()
                cp.core.brain.read_postings(changed)
            with transaction.atomic():
                active = Feed.objects.select_for_update().get(pk=key)
                if not active.enabled or active.lease != feed.lease:
                    scan.outcome = "Interrupted"
                    return
                for ident, row in valid.items():
                    prev = old.get(ident)
                    if not prev or not prev.active or prev.data != row:
                        Job.objects.update_or_create(
                            feed=feed,
                            native_id=ident,
                            defaults=dict(
                                title=row["title"],
                                company=row["company"],
                                location=row["location"],
                                url=row["job_url"],
                                data=row,
                                active=True,
                                updated=timezone.now(),
                                revision=prev.revision + 1 if prev else 1,
                            ),
                        )
                Job.objects.filter(feed=feed, native_id__in=valid).update(last_seen=now)
                if not partial and key in COMPLETE_BOARDS:
                    Job.objects.filter(
                        feed=feed, active=True, last_seen__lt=now - timedelta(days=2)
                    ).update(active=False, updated=now)
                scan.count = len(valid)
                scan.outcome = "Partial" if partial else "OK"
    except Exception as exc:
        scan.outcome = "Error / " + type(exc).__name__
        log.warning("Source %s failed (%s)", key, type(exc).__name__)
    finally:
        scan.ended = timezone.now()
        scan.save()
        updates = dict(
            status=scan.outcome,
            lease=None,
            next_scan=scan.ended + timedelta(minutes=max(1, feed.interval_minutes)),
        )
        if scan.outcome == "OK":
            updates.update(last_ok=scan.ended)
        Feed.objects.filter(pk=key, lease=feed.lease).update(**updates)
    return scan.outcome
