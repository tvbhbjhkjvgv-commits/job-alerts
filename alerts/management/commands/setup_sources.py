from django.core.management.base import BaseCommand, CommandError
from alerts.models import Feed
from company_portals import PORTALS


class Command(BaseCommand):
    help = "Register existing adapters. Only explicitly named sources are enabled."

    def add_arguments(self, p):
        p.add_argument("--enable", nargs="+", default=[])

    def handle(self, *args, **options):
        if set(options["enable"]) - PORTALS.keys():
            raise CommandError("Unknown feed key")
        for key, (name, _) in PORTALS.items():
            feed, _ = Feed.objects.get_or_create(key=key, defaults={"name": name})
            if key in options["enable"]:
                feed.enabled = True
                feed.save(update_fields=["enabled"])
        self.stdout.write(
            f"{len(PORTALS)} sources registered, {Feed.objects.filter(enabled=True).count()} enabled"
        )
