from django.contrib import admin
from django.utils import timezone
from django_otp.admin import OTPAdminSite
from .models import Feed, Profile, Scan, Message, Attempt, Job

operations = OTPAdminSite(name="otpadmin")
operations.site_header = "Job Alerts • Operations"


class ExistingOnly(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Profile, site=operations)
class Profiles(ExistingOnly):
    list_display = ["id", "user", "verified", "enabled", "suppressed", "trial_until"]
    list_filter = ["verified", "enabled", "suppressed"]
    search_fields = ["user__email"]
    fields = ["user", "enabled", "suppressed", "trial_until", "verified", "legacy_id"]
    readonly_fields = ["user", "verified", "legacy_id"]


@admin.register(Feed, site=operations)
class Feeds(ExistingOnly):
    list_display = [
        "key",
        "name",
        "enabled",
        "status",
        "last_ok",
        "next_scan",
        "interval_minutes",
    ]
    list_filter = ["enabled", "status"]
    readonly_fields = ["key", "name", "status", "last_ok", "lease"]
    actions = ["rescan"]

    @admin.action(
        description="Request a scan on the next scheduler tick", permissions=["change"]
    )
    def rescan(self, request, queryset):
        for feed in queryset:
            feed.next_scan = timezone.now()
            feed.save(update_fields=["next_scan"])
            self.log_change(request, feed, "Requested rescan")


@admin.register(Job, site=operations)
class Jobs(ExistingOnly):
    list_display = ["title", "company", "active", "found", "last_seen"]
    search_fields = ["company", "title", "native_id"]
    fields = ["title", "company", "url", "active"]
    readonly_fields = ["title", "company", "url"]


@admin.register(Message, site=operations)
class Messages(ExistingOnly):
    list_display = ["id", "user_id", "created", "state", "attempts", "retry_at"]
    list_filter = ["state"]
    fields = readonly_fields = [
        "id",
        "user_id",
        "created",
        "state",
        "attempts",
        "provider_id",
        "retry_at",
    ]
    actions = ["retry"]

    @admin.action(description="Retry a confirmed failed email", permissions=["change"])
    def retry(self, request, queryset):
        for row in queryset.filter(state="failed"):
            if Message.objects.filter(
                pk=row.pk, state="failed", provider_id=None
            ).update(state="retry", retry_at=timezone.now()):
                self.log_change(request, row, "Requested delivery retry")


class ReadOnly(ExistingOnly):
    def has_change_permission(self, request, obj=None):
        return False


@admin.register(Scan, site=operations)
class Scans(ReadOnly):
    list_display = ["feed", "started", "ended", "outcome", "count"]
    list_filter = ["feed", "outcome"]


@admin.register(Attempt, site=operations)
class Attempts(ReadOnly):
    list_display = ["message_id", "at", "outcome"]
