"""Bridge the legacy rule engine to concurrent web and worker processes."""

from datetime import timedelta
import importlib.util
import json
from collections import defaultdict
from functools import lru_cache
from django.db.models import Q
from .locations import accepts
from .quality import fresh, blocked
from zoneinfo import ZoneInfo
from django.db import transaction
from django.utils import timezone
import job_match_runner as original
from .models import Alert, Job, Match, Observation, Search


def context(profile, rules):
    # The CLI stores rule settings in module globals. Each distinct rule set gets an isolated
    # namespace. Never put identities, destinations or request state in a cached engine.
    spec = importlib.util.spec_from_file_location("isolated_rules", original.__file__)
    engine = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(engine)
    scope = rules.get("regions")
    engine.apply_profile(
        {
            **rules,
            # The original CLI requires a city or remote toggle. Global searches
            # use their own location predicate in this isolated module only.
            **({"remote_india": True} if scope else {}),
            "skills": profile.skills,
            "experience_years": profile.experience_years,
            "emails": ["unused@example.invalid"],
            "id": "web",
        },
        configure_delivery=False,
    )
    # A Python stack preference must not broaden the user's chosen titles.
    engine.ALLOWED_TITLE_PATTERNS = tuple(
        filter(None, map(engine.role_title_pattern, rules["roles"]))
    )
    if scope:
        engine.location_is_eligible = lambda record: accepts(
            record, rules, engine.work_mode_label(record)
        )
    return engine


def evaluate(engine, job, rules, years):
    if rules.get("companies") and job.feed_id not in rules["companies"]:
        return
    if blocked(job.data) or not fresh(job, rules, timezone.now()):
        return
    return score(engine, job.feed_id, dict(job.data), rules, years)


def score(engine, feed, record, rules, years):
    if (
        rules.get("mode")
        and rules["mode"] not in engine.work_mode_label(record).lower()
    ):
        return
    # Preserve both the listing-level and full-text experience checks unchanged.
    if record.get("experience"):
        listing = {"title": record["title"], "experience": record["experience"]}
        if engine.experience_is_stated(listing) and not engine.experience_is_eligible(
            listing, years
        ):
            return
    if engine.rejection_reason(record, candidate_yoe=years):
        return
    text = record["title"] + "\n" + record["description"]
    if engine.MUST_HAVE:
        test = all if rules.get("must_mode") == "all" else any
        if not test(p.search(text) for _, p in engine.MUST_HAVE):
            return
    engine.score_job(record, coverage=True)
    score = record["skill_match_pct"]
    if (
        score is None
        or score < rules["min_match"]
        or record["required_groups"] < rules.get("min_evidence", 1)
    ):
        return
    return score, {
        **{
            k: record[k]
            for k in (
                "matched_skills",
                "missing_skills",
                "optional_skills",
                "required_groups",
            )
        },
        "experience": engine.experience_label(record),
    }


def due_time(profile, frequency, now):
    local = now.astimezone(ZoneInfo(profile.zone))
    if frequency == "instant":
        return now
    hour = local.replace(minute=0, second=0, microsecond=0)
    if frequency == "hourly":
        return hour + timedelta(hours=1)
    morning = hour.replace(hour=8)
    return morning if morning > local else morning + timedelta(days=1)


def live_matches(user):
    from django.db.models import F

    return Match.objects.filter(
        Q(job__owner=None) | Q(job__owner=user),
        search__user=user,
        search__enabled=True,
        job__active=True,
        job__feed__enabled=True,
        job_version=F("job__revision"),
        search_version=F("search__revision"),
    )


def refresh_search(pk):
    return refresh_many([pk])


@lru_cache(maxsize=128)
def _engine(signature):
    from types import SimpleNamespace

    rules, skills, years = json.loads(signature)
    return context(SimpleNamespace(skills=skills, experience_years=years), rules)


@lru_cache(maxsize=2048)
def _public_score(signature, feed, record_json):
    # No account, recipient, private import or time-dependent checks enter this cache.
    rules, _, years = json.loads(signature)
    return score(_engine(signature), feed, json.loads(record_json), rules, years)


def refresh_many(pks):
    """One bounded collection read and one transaction per page of searches."""
    now = timezone.now()
    searches = list(
        Search.objects.filter(
            pk__in=pks,
            enabled=True,
            user__is_active=True,
            user__profile__verified=True,
            user__profile__experience_years__isnull=False,
        )
        .select_related("user__profile")
        .order_by("pk")
    )
    if not searches:
        return 0
    jobs = Job.objects.filter(
        Q(owner=None) | Q(owner_id__in={s.user_id for s in searches}),
        active=True,
        feed__enabled=True,
    )
    if all(s.checked for s in searches):
        jobs = jobs.filter(
            updated__gte=min(s.checked for s in searches) - timedelta(seconds=30)
        )
    groups = defaultdict(list)
    for s in searches:
        p = s.user.profile
        if p.skills:
            groups[
                json.dumps([s.rules, p.skills, p.experience_years], sort_keys=True)
            ].append(s)
    hits = defaultdict(list)
    for job in jobs.iterator(chunk_size=250):
        if blocked(job.data):
            continue
        public_json = json.dumps(job.data, sort_keys=True) if not job.owner_id else None
        for signature, group in groups.items():
            rules = group[0].rules
            if rules.get("companies") and job.feed_id not in rules["companies"]:
                continue
            allowed = [
                s
                for s in group
                if (not job.owner_id or job.owner_id == s.user_id)
                and (
                    s.checked is None
                    or job.updated >= s.checked - timedelta(seconds=30)
                )
            ]
            if not allowed or not fresh(job, rules, now):
                continue
            if public_json and len(public_json) <= 30000:
                result = _public_score(signature, job.feed_id, public_json)
            else:
                result = score(
                    _engine(signature),
                    job.feed_id,
                    dict(job.data),
                    rules,
                    group[0].user.profile.experience_years,
                )
            if result:
                for s in allowed:
                    hits[s.pk].append(
                        (job.pk, job.revision, job.native_id, job.found, *result)
                    )
    with transaction.atomic():
        # A saved preference or a competing worker may supersede a batch in flight.
        locked = {
            s.pk: s
            for s in Search.objects.select_for_update()
            .filter(pk__in=pks, enabled=True)
            .order_by("pk")
        }
        valid = [
            s
            for s in searches
            if s.pk in locked
            and s.revision == locked[s.pk].revision
            and s.checked == locked[s.pk].checked
        ]
        legacy_ids = [s.user_id for s in valid if s.user.profile.legacy_id]
        delivered = set(
            Observation.objects.filter(
                user_id__in=legacy_ids, kind="reported"
            ).values_list("user_id", "legacy_key")
        )
        matches = []
        pending = {}
        for s in valid:
            if s.revision > 1 and not s.checked:
                Match.objects.filter(search=s).exclude(
                    search_version=s.revision
                ).delete()
            p = s.user.profile
            due = due_time(p, s.frequency, now)
            for pk, revision, native, found, percentage, why in hits[s.pk]:
                matches.append(
                    Match(
                        job_id=pk,
                        search_id=s.pk,
                        job_version=revision,
                        search_version=s.revision,
                        score=percentage,
                        reasons=why,
                    )
                )
                if not p.active():
                    continue
                if p.legacy_id and (
                    (s.user_id, native) in delivered
                    or (p.activation and found < p.activation)
                ):
                    continue
                key = (s.user_id, pk)
                pending[key] = min(due, pending.get(key, due))
        Match.objects.bulk_create(
            matches,
            update_conflicts=True,
            unique_fields=["job", "search"],
            update_fields=["job_version", "search_version", "score", "reasons"],
            batch_size=250,
        )
        Alert.objects.bulk_create(
            [
                Alert(user_id=uid, job_id=pk, due=due)
                for (uid, pk), due in sorted(pending.items())
            ],
            ignore_conflicts=True,
            batch_size=250,
        )
        if pending:
            earlier = []
            for item in Alert.objects.filter(
                user_id__in={key[0] for key in pending},
                message=None,
                due__gt=min(pending.values()),
            ).only("id", "user_id", "job_id", "due"):
                new_due = pending.get((item.user_id, item.job_id))
                if new_due and item.due > new_due:
                    item.due = new_due
                    earlier.append(item)
            Alert.objects.filter(message=None).bulk_update(
                earlier, ["due"], batch_size=250
            )
        Search.objects.filter(pk__in=[s.pk for s in valid]).update(
            checked=now, leased_until=None
        )
    return len(matches)
