"""Idempotent, offline migration. A data owner must confirm the email before sign-in."""

from collections import Counter
from pathlib import Path
import json
from django.contrib.auth.models import User
from django.core.management.base import BaseCommand
from django.core.validators import validate_email
from django.core.exceptions import ValidationError
from django.db import transaction
from alerts.models import Profile, Search, Observation
from alerts.serializers import Rules
from job_match_runner import load_profile, trial_end


class Command(BaseCommand):
    help = "Preview a directory of legacy candidate JSON. Use --apply to persist."

    def add_arguments(self, p):
        p.add_argument("folder", type=Path)
        p.add_argument("--apply", action="store_true")
        p.add_argument(
            "--history",
            type=Path,
            help="Directory of per-candidate legacy state folders.",
        )

    def handle(self, *args, **opts):
        records = []
        addresses = Counter()
        for path in sorted(opts["folder"].glob("*.json")):
            try:
                record = load_profile(path)
                if record["id"] != path.stem or len(record["emails"]) != 1:
                    raise ValueError
                email = record["emails"][0].lower()
                validate_email(email)
                if len(email) > 150:
                    raise ValueError
                addresses[email] += 1
                records.append((record, email))
            except (ValidationError, ValueError, OSError):
                self.stderr.write(
                    f"Review {path.name} manually. Check address, profile or ID."
                )
        for record, email in records:
            ident = record["id"]
            if Profile.objects.filter(legacy_id=ident).exists():
                self.stdout.write(f"{ident} already imported")
                continue
            if (
                addresses[email] > 1
                or User.objects.filter(username__iexact=email).exists()
            ):
                self.stderr.write(f"{ident} skipped due to shared or existing account")
                continue
            source = record["career_sites"]
            rules = Rules(
                data={
                    **record,
                    "companies": source["companies"],
                    "min_match": source["min_match"],
                }
            )
            if not rules.is_valid():
                self.stderr.write(f"{ident} requires manual rule review")
                continue
            if not opts["apply"]:
                self.stdout.write(f"{ident} ready for import")
                continue
            with transaction.atomic():
                u = User.objects.create_user(
                    username=email, email=email, password=None, is_active=False
                )
                Profile.objects.create(
                    user=u,
                    legacy_id=ident,
                    name=record["name"][:120],
                    skills=record["skills"],
                    experience_years=record["experience_years"],
                    trial_until=trial_end(record),
                    enabled=record["enabled"],
                )
                Search.objects.create(
                    user=u,
                    rules=rules.validated_data,
                    name="Imported career alerts",
                    enabled=source["enabled"],
                )
                if opts["history"]:
                    folder = opts["history"] / ident
                    for file in [
                        "company_portal_state.json",
                        "seen_job_ids.json",
                        "hyderabad_alert_state.json",
                    ]:
                        path = folder / file
                        if not path.is_file():
                            continue
                        hist = json.loads(path.read_text())
                        for kind in ["reported", "seen_job_ids", "alerted", "decided"]:
                            for key in hist.get(kind, []):
                                Observation.objects.get_or_create(
                                    user=u, kind=kind, legacy_key=str(key)[:400]
                                )
            self.stdout.write(
                f"{ident} imported, awaiting verification. Review any separate legacy channels."
            )
