"""Bridge the legacy rule engine to concurrent web and worker processes."""

from datetime import timedelta
import importlib.util
from zoneinfo import ZoneInfo
from django.db import transaction
from django.utils import timezone
import job_match_runner as original
from .models import Alert, Job, Match, Observation, Search


def context(profile, rules):
    # The CLI stores rule settings in module globals. Every search gets a private
    # module namespace, never shared with a second profile, thread or recipient.
    spec = importlib.util.spec_from_file_location("isolated_rules", original.__file__)
    engine = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(engine)
    engine.apply_profile(
        {
            **rules,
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
    return engine


def evaluate(engine, job, rules, years):
    if rules.get("companies") and job.feed_id not in rules["companies"]:
        return
    if rules.get("age_hours") and job.found < timezone.now() - timedelta(
        hours=rules["age_hours"]
    ):
        return
    record = dict(job.data)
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
    if score is None or score < rules["min_match"]:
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
        search__user=user,
        search__enabled=True,
        job__active=True,
        job__feed__enabled=True,
        job_version=F("job__revision"),
        search_version=F("search__revision"),
    )


def refresh_search(pk):
    # Score outside a write transaction, then check that the search hasn't been edited.
    now = timezone.now()
    search = (
        Search.objects.filter(pk=pk, enabled=True)
        .select_related("user__profile")
        .first()
    )
    if search is None:
        return 0
    profile = search.user.profile
    if profile.experience_years is None or not profile.skills or not profile.verified:
        return 0
    rules = search.rules
    jobs = Job.objects.filter(active=True, feed__enabled=True)
    if rules.get("companies"):
        jobs = jobs.filter(feed_id__in=rules["companies"])
    if search.checked:
        jobs = jobs.filter(updated__gte=search.checked - timedelta(seconds=30))
    engine = context(profile, rules)
    hits = []
    for job in jobs.iterator(chunk_size=250):
        result = evaluate(engine, job, rules, profile.experience_years)
        if result:
            hits.append((job, *result))
    with transaction.atomic():
        current = (
            Search.objects.select_for_update()
            .filter(pk=pk, revision=search.revision, enabled=True)
            .first()
        )
        if not current or current.checked != search.checked:
            return 0
        Match.objects.filter(search=current).exclude(
            search_version=current.revision
        ).delete()
        if rules.get("age_hours"):
            Match.objects.filter(
                search=current, job__found__lt=now - timedelta(hours=rules["age_hours"])
            ).delete()
        delivered = set(
            Observation.objects.filter(
                user_id=search.user_id, kind="reported"
            ).values_list("legacy_key", flat=True)
        )
        due = due_time(profile, current.frequency, now)
        Match.objects.bulk_create(
            [
                Match(
                    job=job,
                    search=current,
                    job_version=job.revision,
                    search_version=current.revision,
                    score=score,
                    reasons=reasons,
                )
                for job, score, reasons in hits
            ],
            update_conflicts=True,
            unique_fields=["job", "search"],
            update_fields=["job_version", "search_version", "score", "reasons"],
            batch_size=250,
        )
        if profile.active():
            ids = [
                j.pk
                for j, _, _ in hits
                if not profile.legacy_id
                or (
                    j.native_id not in delivered
                    and (not profile.activation or j.found >= profile.activation)
                )
            ]
            Alert.objects.bulk_create(
                [
                    Alert(user_id=current.user_id, job_id=ident, due=due)
                    for ident in ids
                ],
                ignore_conflicts=True,
                batch_size=250,
            )
            Alert.objects.filter(
                user_id=current.user_id, job_id__in=ids, message=None, due__gt=due
            ).update(due=due)
        current.checked = now
        current.save(update_fields=["checked"])
    return len(hits)
