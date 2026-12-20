from datetime import timedelta
from celery import shared_task
from django.conf import settings
from django.core.cache import cache
from hashlib import sha256
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.contrib.sessions.models import Session
from .models import Alert, Feed, Message, Search, Scan, Job
from .collection import synchronize
from .delivery import deliver, bundle
from .matching import refresh_search, refresh_many


@shared_task
def poll():
    now = timezone.now()
    for key in (
        Feed.objects.filter(
            Q(lease__isnull=True) | Q(lease__lt=now), enabled=True, next_scan__lte=now
        )
        .exclude(pk__in=["demo", "naukri"])
        .values_list("pk", flat=True)
    ):
        collect.delay(key)


@shared_task
def collect(key):
    if Feed.objects.filter(pk=key, next_scan__lte=timezone.now()).exists():
        synchronize(key)


@shared_task
def schedule_matches():
    latest = (
        Job.objects.filter(owner=None, feed__enabled=True)
        .order_by("-updated")
        .values_list("updated", flat=True)
        .first()
    )
    now = timezone.now()
    cutoff = now - timedelta(minutes=15)
    due = Q(checked=None) | Q(checked__lt=cutoff)
    if latest:
        due |= Q(checked__lt=latest)
    with transaction.atomic():
        ids = list(
            Search.objects.select_for_update(skip_locked=True, of=("self",))
            .filter(
                due,
                Q(leased_until=None) | Q(leased_until__lt=now),
                Q(user__profile__trial_until=None)
                | Q(user__profile__trial_until__gt=now),
                enabled=True,
                user__is_active=True,
                user__profile__verified=True,
                user__profile__experience_years__isnull=False,
            )
            .order_by("pk")
            .values_list("pk", flat=True)[:10000]
        )
        Search.objects.filter(pk__in=ids).update(
            leased_until=now + timedelta(minutes=10)
        )
    for i in range(0, len(ids), 100):
        refresh_batch.delay(ids[i : i + 100])


@shared_task
def refresh_batch(ids):
    return refresh_many(ids)


@shared_task
def refresh(pk):
    return refresh_search(pk)


@shared_task
def dispatch():
    if not settings.SEND_ENABLED:
        return
    now = timezone.now()
    # Send existing durable retries first. New mail is bundled on its own queue.
    for pk in (
        Message.objects.filter(
            retry_at__lte=timezone.now(), state__in=["queued", "retry", "unknown"]
        )
        .order_by("retry_at")
        .values_list("pk", flat=True)[:500]
    ):
        send.delay(str(pk))

    ids = (
        Alert.objects.filter(
            Q(user__profile__trial_until=None) | Q(user__profile__trial_until__gt=now),
            due__lte=now,
            message=None,
            user__is_active=True,
            user__profile__verified=True,
            user__profile__enabled=True,
            user__profile__suppressed=False,
        )
        .order_by("user_id")
        .values_list("user_id", flat=True)
        .distinct()
    )
    batch = []
    for uid in ids.iterator(chunk_size=500):
        batch.append(uid)
        if len(batch) == 25:
            queue_mail(batch)
            batch = []
    if batch:
        queue_mail(batch)


def queue_mail(ids):
    # Short-lived duplicate prevention only. PostgreSQL still owns pending alerts.
    key = "mail-batch:" + sha256(str(ids).encode()).hexdigest()
    if cache.add(key, True, timeout=300):
        try:
            prepare_mail.delay(ids, key)
        except Exception:
            cache.delete(key)
            raise


@shared_task
def prepare_mail(ids, key):
    try:
        if settings.SEND_ENABLED:
            for uid in ids:
                pk = bundle(uid)
                if pk:
                    send.delay(str(pk))
    finally:
        cache.delete(key)


@shared_task
def send(pk):
    return deliver(pk)


@shared_task
def cleanup():
    now = timezone.now()
    Session.objects.filter(expire_date__lt=now).delete()
    Scan.objects.filter(started__lt=now - timedelta(days=30)).delete()
    Message.objects.filter(
        created__lt=now - timedelta(days=30),
        state__in=["accepted", "delivered", "bounced", "cancelled", "failed"],
    ).update(payload={})
