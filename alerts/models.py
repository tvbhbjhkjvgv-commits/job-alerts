import uuid
from django.db import models
from django.contrib.auth.models import User
from django.utils import timezone


class Profile(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="profile")
    name = models.CharField(max_length=120, blank=True)
    experience_years = models.FloatField(null=True, blank=True)
    skills = models.JSONField(default=list)
    zone = models.CharField(default="Asia/Kolkata", max_length=64)
    quiet_start = models.PositiveSmallIntegerField(default=0)
    quiet_end = models.PositiveSmallIntegerField(default=0)
    enabled = models.BooleanField(default=True)
    verified = models.BooleanField(default=False)
    suppressed = models.BooleanField(default=False)
    trial_until = models.DateTimeField(
        null=True, blank=True, help_text="Leave blank for full access"
    )
    legacy_id = models.CharField(max_length=24, null=True, blank=True, unique=True)
    activation = models.DateTimeField(null=True, blank=True)

    def active(self):
        return (
            self.user.is_active
            and self.verified
            and self.enabled
            and not self.suppressed
            and (not self.trial_until or self.trial_until > timezone.now())
        )

    def __str__(self):
        return f"Account {self.user_id}"


class Feed(models.Model):
    key = models.SlugField(primary_key=True)
    name = models.CharField(max_length=100)
    enabled = models.BooleanField(default=False)
    interval_minutes = models.PositiveIntegerField(default=60)
    next_scan = models.DateTimeField(default=timezone.now)
    lease = models.DateTimeField(null=True, blank=True)
    last_ok = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=80, default="Awaiting scan")

    def __str__(self):
        return self.name


class Scan(models.Model):
    feed = models.ForeignKey(Feed, on_delete=models.CASCADE)
    started = models.DateTimeField(auto_now_add=True)
    ended = models.DateTimeField(null=True)
    count = models.PositiveIntegerField(default=0)
    outcome = models.CharField(max_length=80, default="Running")


class Job(models.Model):
    owner = models.ForeignKey(
        User,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="private_jobs",
    )
    feed = models.ForeignKey(Feed, on_delete=models.CASCADE)
    native_id = models.CharField(max_length=300)
    title = models.CharField(max_length=400)
    company = models.CharField(max_length=220)
    location = models.CharField(max_length=400)
    url = models.URLField(max_length=2048)
    data = models.JSONField()
    revision = models.PositiveIntegerField(default=1)
    active = models.BooleanField(default=True, db_index=True)
    found = models.DateTimeField(default=timezone.now)
    updated = models.DateTimeField(default=timezone.now, db_index=True)
    last_seen = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["feed", "native_id"], name="native_listing")
        ]

    def __str__(self):
        return self.title


class Search(models.Model):
    leased_until = models.DateTimeField(null=True, blank=True, db_index=True)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="searches")
    name = models.CharField(max_length=80)
    rules = models.JSONField()
    frequency = models.CharField(
        max_length=12,
        default="hourly",
        choices=[(s, s.title()) for s in ("instant", "hourly", "daily")],
    )
    enabled = models.BooleanField(default=True)
    revision = models.PositiveIntegerField(default=1)
    checked = models.DateTimeField(null=True, blank=True, db_index=True)

    def __str__(self):
        return self.name


class Match(models.Model):
    search = models.ForeignKey(Search, on_delete=models.CASCADE, related_name="matches")
    job = models.ForeignKey(Job, on_delete=models.CASCADE)
    score = models.PositiveSmallIntegerField()
    reasons = models.JSONField()
    job_version = models.PositiveIntegerField()
    search_version = models.PositiveIntegerField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["search", "job"], name="match_once")
        ]


class JobState(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    job = models.ForeignKey(Job, on_delete=models.CASCADE)
    state = models.CharField(max_length=15)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "job"], name="state_once")
        ]


class Message(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    created = models.DateTimeField(default=timezone.now)
    retry_at = models.DateTimeField(default=timezone.now, db_index=True)
    state = models.CharField(default="queued", max_length=24, db_index=True)
    attempts = models.PositiveIntegerField(default=0)
    provider_id = models.CharField(max_length=180, null=True, unique=True)
    payload = models.JSONField(default=dict)
    key = models.CharField(max_length=140, unique=True)

    def __str__(self):
        return str(self.id)


class Alert(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    job = models.ForeignKey(Job, on_delete=models.CASCADE)
    due = models.DateTimeField(db_index=True)
    message = models.ForeignKey(
        Message, null=True, on_delete=models.SET_NULL, related_name="items"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "job"], name="one_email_per_account_opening"
            )
        ]


class Attempt(models.Model):
    message = models.ForeignKey(Message, on_delete=models.CASCADE)
    at = models.DateTimeField(auto_now_add=True)
    outcome = models.CharField(max_length=80)


class Event(models.Model):
    event_id = models.CharField(primary_key=True, max_length=180)
    message = models.ForeignKey(Message, on_delete=models.CASCADE)
    at = models.DateTimeField(auto_now_add=True)
    kind = models.CharField(max_length=80)


class Observation(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    legacy_key = models.CharField(max_length=400)
    kind = models.CharField(max_length=40)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "legacy_key", "kind"], name="one_legacy_key"
            )
        ]
