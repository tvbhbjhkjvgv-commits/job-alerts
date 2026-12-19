from django.core.management.base import BaseCommand, CommandError
from django.contrib.auth.models import User
from django_otp.plugins.otp_totp.models import TOTPDevice


class Command(BaseCommand):
    help = "Create an initial authenticator secret in a trusted local terminal."

    def add_arguments(self, p):
        p.add_argument("username")

    def handle(self, *args, **options):
        user = User.objects.get(username=options["username"], is_staff=True)
        if TOTPDevice.objects.filter(user=user).exists():
            raise CommandError("Operator already enrolled.")
        device = TOTPDevice.objects.create(user=user, name="Authenticator")
        self.stdout.write(
            "Import this private setup URI in your authenticator. Never share or log it."
        )
        self.stdout.write(device.config_url)
