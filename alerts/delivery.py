"""Durable email outbox. Celery carries identifiers, never addresses or message bodies."""

from datetime import timedelta
from zoneinfo import ZoneInfo
from uuid import uuid4
import requests
from django.db import transaction
from django.utils import timezone
from django.conf import settings
from django.core import signing, mail
from .models import Alert, Attempt, JobState, Message, Profile
from .matching import live_matches


def transport(address, subject, body, key):
    if settings.DEBUG:
        mail.send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [address])
        return "accepted", str(uuid4())
    if (
        not settings.RESEND_API_KEY
        or not settings.WEBHOOK_SECRET
        or settings.DEFAULT_FROM_EMAIL.endswith(".invalid")
    ):
        return "configuration", None
    try:
        response = requests.post(
            "https://api.resend.com/emails",
            headers={
                "Authorization": "Bearer " + settings.RESEND_API_KEY,
                "Idempotency-Key": str(key),
            },
            json={
                "from": settings.DEFAULT_FROM_EMAIL,
                "to": [address],
                "subject": subject,
                "text": body,
            },
            timeout=(4, 15),
            allow_redirects=False,
        )
        if response.status_code in (200, 201):
            return "accepted", response.json()["id"]
        if response.status_code in (408, 409, 429) or response.status_code >= 500:
            return "retry", None
        return "failed", None
    except (requests.RequestException, KeyError, ValueError):
        return "unknown", None


def quiet(p, now):
    a, b = p.quiet_start, p.quiet_end
    h = now.astimezone(ZoneInfo(p.zone)).hour
    return a <= h < b if a <= b else h >= a or h < b


def eligible(user, ids):
    hidden = JobState.objects.filter(user=user, state__in=["hidden", "applied"]).values(
        "job_id"
    )
    rows = (
        live_matches(user)
        .filter(job_id__in=ids)
        .exclude(job_id__in=hidden)
        .select_related("job", "search")
        .order_by("-score", "pk")
    )
    matches = {}
    for m in rows:
        age = m.search.rules.get("age_hours")
        if age and m.job.found < timezone.now() - timedelta(hours=age):
            continue
        matches.setdefault(m.job_id, m)
    return matches


def versions(matches):
    """Bind the rendered mail to the rule and listing revisions it describes."""
    return {
        str(m.job_id): [m.job_version, m.search_id, m.search_version]
        for m in matches.values()
    }


@transaction.atomic
def bundle(user_id):
    profile = (
        Profile.objects.select_for_update()
        .select_related("user")
        .filter(user_id=user_id)
        .first()
    )
    now = timezone.now()
    if not profile or not profile.active() or quiet(profile, now):
        return
    rows = Alert.objects.filter(user_id=user_id, due__lte=now, message=None)
    ids = list(rows.order_by("due").values_list("job_id", flat=True)[:50])
    if not ids:
        return
    matches = eligible(profile.user, ids)
    rows.filter(job_id__in=set(ids) - matches.keys()).delete()
    if not matches:
        return
    parts = []
    for m in matches.values():
        job = m.job
        parts.append(
            f"{job.title} · {job.company} · {job.location}\n{m.score}% coverage · {m.reasons['experience']}\n{job.url}"
        )
    token = signing.dumps(user_id, salt="unsubscribe")
    text = (
        "\n\n".join(parts)
        + f"\n\nManage alerts or unsubscribe\n{settings.BASE_URL}/#unsubscribe={token}"
    )
    msg = Message.objects.create(
        user_id=user_id,
        key="digest-" + str(uuid4()),
        payload={
            "subject": f"Job alerts · {len(parts)} new matches",
            "body": text,
            "versions": versions(matches),
        },
    )
    rows.filter(job_id__in=matches.keys()).update(message=msg)
    return msg.pk


@transaction.atomic
def deliver(pk):
    # Bound the HTTP call. The row lock prevents competing workers from
    # submitting the same message, including across queue redelivery.
    if not settings.SEND_ENABLED:
        return
    msg = (
        Message.objects.select_for_update()
        .filter(
            pk=pk,
            state__in=["queued", "retry", "unknown"],
            retry_at__lte=timezone.now(),
        )
        .first()
    )
    if not msg:
        return
    p = Profile.objects.select_related("user").get(user_id=msg.user_id)
    now = timezone.now()
    ids = set(msg.items.values_list("job_id", flat=True))
    snapshot = msg.payload.get("versions")
    current = eligible(p.user, ids) if ids else {}
    outdated = (snapshot is not None and snapshot != versions(current)) or set(
        current
    ) != ids
    if not p.active() or outdated:
        # An earlier attempt may have reached the provider. Never silently
        # requeue that content with a new provider idempotency key.
        msg.state = "review" if msg.attempts else "cancelled"
        msg.save(update_fields=["state"])
        if msg.attempts == 0:
            msg.items.update(message=None)
        return
    if quiet(p, now):
        msg.retry_at = now + timedelta(minutes=15)
        msg.save(update_fields=["retry_at"])
        return
    if msg.attempts and msg.created < now - timedelta(hours=23):
        msg.state = "review"
        msg.save(update_fields=["state"])
        return
    outcome, provider_id = transport(
        p.user.email, msg.payload["subject"], msg.payload["body"], msg.pk
    )
    msg.attempts += 1
    Attempt.objects.create(message=msg, outcome=outcome)
    msg.state = outcome
    if outcome in ("retry", "unknown", "configuration"):
        msg.state = (
            ("unknown" if outcome == "unknown" else "retry")
            if msg.attempts < 6
            else "review"
        )
        msg.retry_at = now + timedelta(minutes=2 ** (msg.attempts - 1))
    if outcome == "accepted":
        msg.provider_id = provider_id
    msg.save()
    return msg.state
