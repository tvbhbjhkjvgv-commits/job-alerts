from datetime import timedelta
from celery import shared_task
from django.conf import settings
from django.db.models import Q
from django.utils import timezone
from django.contrib.sessions.models import Session
from .models import Alert, Feed, Message, Search, Scan, Job
from .collection import synchronize
from .delivery import deliver, bundle
from .matching import refresh_search


@shared_task
def poll():
    now = timezone.now()
    for key in (
        Feed.objects.filter(
            Q(lease__isnull=True) | Q(lease__lt=now), enabled=True, next_scan__lte=now
        )
        .exclude(pk="demo")
        .values_list("pk", flat=True)
    ):
        collect.delay(key)


@shared_task
def collect(key):
    if Feed.objects.filter(pk=key, next_scan__lte=timezone.now()).exists():
        synchronize(key)


@shared_task
def schedule_matches():
    latest = Job.objects.order_by("-updated").values_list("updated", flat=True).first()
    cutoff = timezone.now() - timedelta(minutes=15)
    due = Q(checked=None) | Q(checked__lt=cutoff)
    if latest:
        due |= Q(checked__lt=latest)
    for pk in Search.objects.filter(
        due, enabled=True, user__profile__verified=True
    ).values_list("pk", flat=True):
        refresh.delay(pk)


@shared_task
def refresh(pk):
    return refresh_search(pk)


@shared_task
def dispatch():
    if not settings.SEND_ENABLED:
        return
    now = timezone.now()
    ids = (
        Alert.objects.filter(due__lte=now, message=None, user__profile__enabled=True)
        .values_list("user_id", flat=True)
        .distinct()
    )
    for uid in ids:
        bundle(uid)
    for pk in (
        Message.objects.filter(
            retry_at__lte=timezone.now(), state__in=["queued", "retry", "unknown"]
        )
        .order_by("retry_at")
        .values_list("pk", flat=True)[:500]
    ):
        send.delay(str(pk))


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
