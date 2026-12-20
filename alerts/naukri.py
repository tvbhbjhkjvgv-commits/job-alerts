"""Private, owner-reviewed Naukri listings. Never fetch a supplied URL."""

import re
from urllib.parse import urlsplit
from django.db import transaction
from django.utils import timezone
from rest_framework import serializers
from rest_framework.decorators import api_view
from rest_framework.response import Response
from company_portals import _record
from .models import Feed, Job, Profile
from .quality import blocked

PATH = re.compile(r"/job-listings-[a-zA-Z0-9_.+%-]+-(\d{8,18})/?")


class Listing(serializers.Serializer):
    url = serializers.URLField(max_length=2048)
    title = serializers.CharField(max_length=300)
    company = serializers.CharField(max_length=200)
    location = serializers.CharField(max_length=350)
    description = serializers.CharField(min_length=30, max_length=25000)
    posted = serializers.DateField(required=False, allow_null=True)

    def validate_url(self, value):
        parsed = urlsplit(value)
        if (
            parsed.scheme != "https"
            or parsed.netloc.lower() not in ("www.naukri.com", "naukri.com")
            or not PATH.fullmatch(parsed.path)
        ):
            raise serializers.ValidationError(
                "Use a direct https://www.naukri.com/job-listings-… link ending in its job ID."
            )
        return "https://www.naukri.com" + parsed.path.rstrip("/")

    def validate_posted(self, value):
        if value and value > timezone.localdate():
            raise serializers.ValidationError(
                "Use the employer's original posting date."
            )
        return value

    def validate(self, data):
        if blocked(data):
            raise serializers.ValidationError(
                "This listing appears closed or requests a payment."
            )
        return data


@api_view(["GET", "POST", "DELETE"])
@transaction.atomic
def imports(request):
    profile = (
        Profile.objects.select_for_update()
        .filter(user=request.user, verified=True)
        .first()
    )
    if not profile:
        return Response({"detail": "Verify your email first."}, status=403)
    mine = Job.objects.filter(owner=request.user, feed_id="naukri")
    if request.method == "GET":
        return Response(
            list(
                mine.order_by("-found").values(
                    "id", "title", "location", "company", "url", "found"
                )
            )
        )
    if request.method == "DELETE":
        ident = request.data.get("id") if isinstance(request.data, dict) else None
        if type(ident) != int or ident < 1 or ident > 2**63 - 1:
            return Response({"detail": "Invalid listing."}, status=400)
        count, _ = mine.filter(pk=ident).delete()
        if not count:
            return Response({"detail": "No such listing."}, status=404)
        return Response({})
    s = Listing(data=request.data)
    s.is_valid(raise_exception=True)
    d = s.validated_data
    feed, _ = Feed.objects.get_or_create(
        pk="naukri",
        defaults={
            "name": "Naukri · private imports",
            "enabled": True,
            "status": "Manual import",
        },
    )
    if not feed.enabled:
        return Response({"detail": "Imports are paused."}, status=409)
    number = PATH.fullmatch(urlsplit(d["url"]).path)[1]
    native = f"{request.user.pk}:{number}"
    row = mine.filter(native_id=native).first()
    if row is None and mine.count() >= 100:
        return Response(
            {"detail": "Remove an older import before adding more than 100."},
            status=400,
        )
    data = _record(
        "naukri",
        d["company"],
        number,
        d["title"],
        d["location"],
        d["url"],
        description=d["description"],
        posted=str(d.get("posted") or ""),
    )
    data["source"] = "Naukri"
    if row and row.data == data:
        return Response({"id": row.pk, "changed": False})
    row, _ = Job.objects.update_or_create(
        feed=feed,
        owner=request.user,
        native_id=native,
        defaults={
            **{key: d[key] for key in ("company", "url", "title", "location")},
            "data": data,
            "revision": row.revision + 1 if row else 1,
            "updated": timezone.now(),
            "active": True,
        },
    )
    # Wake only this candidate's searches. Private jobs never enter shared AI or external requests.
    request.user.searches.filter(enabled=True).update(checked=None, leased_until=None)
    return Response({"id": row.pk, "changed": True}, status=201)
