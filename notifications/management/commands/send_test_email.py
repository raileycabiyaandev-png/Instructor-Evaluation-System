"""
python manage.py send_test_email you@example.com            -> real email
python manage.py send_test_email you@example.com --sandbox  -> provider checks it, does NOT deliver

Uses whatever EMAIL_PROVIDER is set to (mailjet by default).
Run this FIRST to prove your keys + sender are correct, before touching students.
"""
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from notifications.email_client import EmailSendError, get_email_client


class Command(BaseCommand):
    help = "Send one test email through the configured provider (Mailjet or Brevo)."

    def add_arguments(self, parser):
        parser.add_argument("email")
        parser.add_argument("--sandbox", action="store_true")

    def handle(self, *args, **opts):
        provider = getattr(settings, "EMAIL_PROVIDER", "mailjet")
        client = get_email_client(sandbox=True if opts["sandbox"] else None)
        try:
            message_id = client.send_email(
                to_email=opts["email"], to_name="Test User",
                subject="Test email from AI Teacher Evaluation System",
                html="<p>If you can read this, email sending is working.</p>",
                text="If you can read this, email sending is working.",
            )
        except EmailSendError as exc:
            raise CommandError(str(exc))
        finally:
            client.close()
        mode = "SANDBOX (not delivered)" if client.sandbox else "LIVE"
        self.stdout.write(self.style.SUCCESS(
            f"{provider} {mode} OK. Message id: {message_id or '(none in sandbox)'}"))