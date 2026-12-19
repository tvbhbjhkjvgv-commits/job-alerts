from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from alerts.models import Feed, Search
from alerts.collection import synchronize
from alerts.matching import refresh_search
from company_portals import _record


class Command(BaseCommand):
    help = "Insert synthetic openings for local testing only, with no email sends."

    def handle(self, *args, **kwargs):
        if not settings.DEBUG:
            raise CommandError("Only available with ALERTS_DEV=1.")
        f, _ = Feed.objects.update_or_create(
            key="demo", defaults={"name": "Example jobs", "enabled": True}
        )
        jobs = [
            _record(
                "demo",
                "Example Labs",
                n,
                title,
                "Hyderabad, India",
                f"https://example.org/jobs/{n}",
                description=f"{years} years of experience. Required skills: {skills}.",
                employment="Full-time",
            )
            for n, title, years, skills in [
                (1, "Python Developer", "2+", "Python and FastAPI"),
                (2, "Backend Engineer", "0-2", "Python, Django and PostgreSQL"),
                (3, "AI Engineer", "2-4", "Python, Docker and FastAPI"),
            ]
        ]
        synchronize(f.key, lambda key: (jobs, False))
        for pk in Search.objects.values_list("pk", flat=True):
            refresh_search(pk)
        self.stdout.write("Three demo listings loaded. No messages sent.")
