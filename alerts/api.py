import uuid
from datetime import timedelta
from django.conf import settings
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.models import User
from django.contrib.auth.tokens import default_token_generator as tokens
from django.contrib.auth.password_validation import validate_password
from django.core import signing
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import F, OuterRef, Subquery
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt, csrf_protect, ensure_csrf_cookie
from django.utils.cache import add_never_cache_headers
from django.views.decorators.http import require_POST
from rest_framework.decorators import api_view, permission_classes, throttle_classes
from rest_framework.response import Response
from rest_framework.permissions import AllowAny
from rest_framework.throttling import AnonRateThrottle, UserRateThrottle
from standardwebhooks.webhooks import Webhook, WebhookVerificationError
from .models import Alert, Event, Feed, JobState, Message, Profile
from .serializers import Settings, SavedSearch
from .delivery import transport
from .quality import fresh
from .matching import live_matches


def private_responses(get_response):
    """Do not reuse one account's dashboard, export or access link after logout."""

    def middleware(request):
        response = get_response(request)
        if request.path == "/" or request.path.startswith("/api/"):
            add_never_cache_headers(response)
        return response

    return middleware


@ensure_csrf_cookie
def index(request):
    return render(request, "index.html")


def error(msg, status=400):
    return Response({"detail": msg}, status=status)


@api_view(["GET"])
@permission_classes([AllowAny])
def session(request):
    if not request.user.is_authenticated or not hasattr(request.user, "profile"):
        return Response({"email": None})
    p = request.user.profile
    return Response(
        {
            "email": request.user.email,
            "profile": Settings(p).data,
            "active": p.active(),
            "searches": SavedSearch(
                request.user.searches.order_by("pk"), many=True
            ).data,
            "feeds": list(
                Feed.objects.filter(enabled=True)
                .values("key", "name", "last_ok", "status")
                .order_by("name")
            ),
        }
    )


@api_view(["POST"])
@permission_classes([AllowAny])
@throttle_classes([AnonRateThrottle, UserRateThrottle])
@csrf_protect
def account(request, action):
    d = request.data
    if not isinstance(d, dict):
        return error("Use a JSON object.")
    if action == "logout":
        logout(request)
        return Response({})
    if action == "unsubscribe":
        try:
            uid = signing.loads(str(d.get("code", "")), salt="unsubscribe")
        except signing.BadSignature:
            return error("Invalid unsubscribe link.")
        Profile.objects.filter(user_id=uid).update(enabled=False)
        return Response({})
    if action == "confirm":
        uid, _, token = str(d.get("code", "")).partition(".")
        if not uid.isascii() or not uid.isdigit() or len(uid) > 18:
            return error("Invalid link.")
        with transaction.atomic():
            user = (
                User.objects.select_for_update()
                .filter(pk=uid, is_staff=False, profile__isnull=False)
                .first()
            )
            if (
                not user
                or not tokens.check_token(user, token)
                or (user.profile.verified and not user.is_active)
            ):
                return error("Link expired or already used. Request a new one.")
            password = d.get("password")
            if not isinstance(password, str) or not 8 <= len(password) <= 256:
                return error("Use a password between 8 and 256 characters.")
            try:
                validate_password(password, user)
            except ValidationError as exc:
                return error(" ".join(exc.messages))
            p = user.profile
            user.set_password(password)
            user.is_active = True
            user.save()
            if not p.verified:
                p.verified = True
                p.activation = timezone.now()
                if not p.legacy_id:
                    p.trial_until = p.activation + timedelta(days=7)
                p.save()
                if not p.legacy_id:
                    Message.objects.get_or_create(
                        user=user,
                        key=f"welcome-{user.pk}-{p.activation.date()}",
                        defaults={
                            "payload": {
                                "subject": "Welcome to Job Alerts",
                                "body": f"Set up your first search at {settings.BASE_URL}. Your trial ends {p.trial_until.date()}.",
                            }
                        },
                    )
            login(request, user)
        return Response({})
    email = str(d.get("email", "")).lower().strip()
    try:
        validate_email(email)
    except ValidationError:
        return error("Enter a valid email address.")
    if len(email) > 150:
        return error("Email is too long.")
    if action == "login":
        if not isinstance(d.get("password"), str) or len(d["password"]) > 256:
            return error("Check your email and password.", 403)
        user = authenticate(
            request, username=email, password=str(d.get("password", ""))[:256]
        )
        if (
            not user
            or user.is_staff
            or not hasattr(user, "profile")
            or not user.profile.verified
        ):
            return error("Check your email and password or verify your account.", 403)
        login(request, user)
        return Response({})
    if action not in ("register", "reset"):
        return error("Unknown action.")
    if not settings.DEBUG and not (
        settings.RESEND_API_KEY
        and settings.WEBHOOK_SECRET
        and not settings.DEFAULT_FROM_EMAIL.endswith(".invalid")
    ):
        return error("Email service is not configured.", 503)
    if cache.add("access-link:" + email, True, timeout=60):
        with transaction.atomic():
            if action == "register":
                user, created = User.objects.get_or_create(
                    username=email, defaults={"is_active": False, "email": email}
                )
                if created:
                    user.set_unusable_password()
                    user.save()
                    Profile.objects.create(user=user)
            else:
                user = User.objects.filter(username=email).first()
            if (
                user
                and not user.is_staff
                and hasattr(user, "profile")
                and (user.is_active or not user.profile.verified)
            ):
                code = f"{user.pk}.{tokens.make_token(user)}"
                link = f"{settings.BASE_URL}/#confirm={code}"
                body = f"Open the link below to verify your email and choose a password. It expires in one hour.\n\n{link}\n\nIgnore this message if you did not request it."
                outcome, _ = transport(
                    email, "Your Job Alerts access link", body, uuid.uuid4()
                )
                if outcome != "accepted":
                    return error("Email unavailable. Please try again later.", 503)
    return Response({"detail": "Check your inbox for the access link."})


@api_view(["PATCH", "DELETE"])
@transaction.atomic
def profile(request):
    p = get_object_or_404(Profile.objects.select_for_update(), user=request.user)
    if request.method == "DELETE":
        if not isinstance(request.data, dict):
            return error("Use a JSON object.")
        if not request.user.check_password(str(request.data.get("password", ""))):
            return error("Check password.", 403)
        user = request.user
        logout(request)
        user.delete()
        return Response({})
    s = Settings(p, data=request.data, partial=True)
    s.is_valid(raise_exception=True)
    s.save()
    request.user.searches.update(
        checked=None, leased_until=None, revision=F("revision") + 1
    )
    Alert.objects.filter(user=request.user, message=None).delete()
    return Response(s.data)


@api_view(["POST", "PUT", "DELETE"])
@transaction.atomic
def searches(request, pk=None):
    p = get_object_or_404(Profile.objects.select_for_update(), user=request.user)
    if (pk is None) != (request.method == "POST"):
        return error("Invalid operation.", 405)
    instance = (
        get_object_or_404(request.user.searches.select_for_update(), pk=pk)
        if pk
        else None
    )
    if request.method == "DELETE":
        instance.delete()
        return Response({})
    if not p.skills or p.experience_years is None:
        return error("Save your profile first.")
    if not instance and request.user.searches.count() >= 25:
        return error("Limit of 25 saved searches reached.")
    s = SavedSearch(instance, data=request.data)
    s.is_valid(raise_exception=True)
    s.save(
        user=request.user,
        checked=None,
        leased_until=None,
        revision=instance.revision + 1 if instance else 1,
    )
    return Response(s.data)


@api_view(["GET"])
def matches(request):
    # Apply owner, status and cursor restrictions before loading any job bodies.
    # The stable job ID keeps overlapping searches together on a single page.
    state = JobState.objects.filter(user=request.user, job_id=OuterRef("job_id"))
    rows = (
        live_matches(request.user)
        .select_related("job", "search")
        .annotate(my_state=Subquery(state.values("state")[:1]))
        .order_by("-job_id", "-score", "pk")
    )
    search_key = request.GET.get("search", "")
    before = request.GET.get("before", "")
    limit = request.GET.get("limit", "200")
    for value in [search_key, before, limit]:
        if value and not (value.isascii() and value.isdigit() and len(value) < 19):
            return error("Invalid search or page.")
    if not limit or not 1 <= int(limit) <= 200:
        return error("Select between 1 and 200 results.")
    paged = "limit" in request.GET
    size = int(limit)
    if before:
        rows = rows.filter(job_id__lt=int(before))
    if search_key:
        rows = rows.filter(search_id=int(search_key))
    status = request.GET.get("state", "")
    if status == "latest":
        rows = rows.exclude(
            job_id__in=JobState.objects.filter(
                user=request.user, state="hidden"
            ).values("job_id")
        )
    elif status in ("saved", "applied", "hidden"):
        rows = rows.filter(my_state=status)
    elif status:
        return error("Unknown job status.")
    results = []
    previous = None
    next_page = None
    now = timezone.now()
    for m in rows.iterator(chunk_size=200):
        if m.job_id == previous:
            continue
        j = m.job
        if not fresh(j, m.search.rules, now):
            continue
        if len(results) == size:
            next_page = previous
            break
        previous = j.pk
        results.append(
            dict(
                id=j.pk,
                title=j.title,
                company=j.company,
                location=j.location,
                url=j.url,
                score=m.score,
                found=j.found,
                posted=j.data.get("posted_time", ""),
                source="Naukri · private" if j.owner_id else "Company careers",
                state=m.my_state or "",
                search=m.search.name,
                **m.reasons,
            )
        )
    if paged:
        return Response({"results": results, "before": next_page})
    return Response(results)


@api_view(["PUT"])
def mark(request, pk):
    if not live_matches(request.user).filter(job_id=pk).exists():
        return error("No such match.", 404)
    if not isinstance(request.data, dict):
        return error("Use a JSON object.")
    flag = request.data.get("state")
    if flag not in ("", "saved", "hidden", "applied"):
        return error("Invalid status.")
    JobState.objects.update_or_create(
        user=request.user, job_id=pk, defaults={"state": flag}
    )
    return Response({})


def history(user):
    return (
        Message.objects.filter(user=user)
        .order_by("-created")
        .values("created", "state", "attempts")
    )


@api_view(["GET"])
def alerts(request):
    return Response(list(history(request.user)[:100]))


@api_view(["GET"])
def export(request):
    result = {
        "account": session_data(request.user),
        "alerts": list(history(request.user)),
        "jobs": list(
            JobState.objects.filter(user=request.user).values("job__url", "state")
        ),
        "matches": list(
            live_matches(request.user).values(
                "job__url", "search__name", "score", "reasons"
            )
        ),
    }
    return JsonResponse(
        result,
        headers={"Content-Disposition": 'attachment; filename="my-job-alerts.json"'},
    )


def session_data(user):
    return {
        "email": user.email,
        "profile": Settings(user.profile).data,
        "searches": SavedSearch(user.searches.all(), many=True).data,
    }


@csrf_exempt
@require_POST
@transaction.atomic
def webhook(request):
    if not settings.WEBHOOK_SECRET:
        return HttpResponse(status=503)
    headers = {
        "webhook-" + k: request.headers.get("svix-" + k, "")
        for k in ("id", "timestamp", "signature")
    }
    try:
        event = Webhook(settings.WEBHOOK_SECRET).verify(request.body, headers)
    except (WebhookVerificationError, ValueError):
        return HttpResponse(status=400)
    if not isinstance(event, dict) or not isinstance(event.get("data"), dict):
        return HttpResponse(status=400)
    kind = event.get("type")
    state = {
        "email.delivered": "delivered",
        "email.bounced": "bounced",
        "email.complained": "complained",
        "email.failed": "failed",
    }.get(kind)
    provider_id = event.get("data", {}).get("email_id")
    if not state or not provider_id:
        return HttpResponse(status=204)
    msg = Message.objects.select_for_update().filter(provider_id=provider_id).first()
    if not msg:
        return HttpResponse(status=204)
    _, created = Event.objects.get_or_create(
        event_id=headers["webhook-id"], defaults={"message": msg, "kind": kind}
    )
    if created and msg.state not in ("bounced", "complained"):
        msg.state = state
        msg.save(update_fields=["state"])
        if state in ("bounced", "complained"):
            Profile.objects.filter(user_id=msg.user_id).update(suppressed=True)
    return HttpResponse(status=204)


def health(request):
    Feed.objects.exists()
    return JsonResponse({"status": "ok"})
