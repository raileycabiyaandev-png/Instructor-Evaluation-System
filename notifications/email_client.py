"""
notifications/email_client.py

The "switch" that picks which email company sends the emails.
services.py only talks to this file, so changing provider = change ONE setting:

    EMAIL_PROVIDER=mailjet   (default)
    EMAIL_PROVIDER=brevo

Every provider client has the same two methods:
    send_email(to_email=..., to_name=..., subject=..., html=..., text=...) -> message id
    close()
and raises EmailSendError when the email is refused.
"""
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured


# Provider error codes meaning "this recipient address is not valid".
INVALID_RECIPIENT_CODES = {"mj-0013"}


class EmailSendError(Exception):
    """The email company did not accept the email."""

    def __init__(self, message, *, status_code=None, code=None, fatal=False):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self._fatal = fatal

    @property
    def is_invalid_recipient(self):
        """True = the provider says the RECIPIENT address is bad (only that student is skipped)."""
        return self.code in INVALID_RECIPIENT_CODES

    @property
    def is_fatal(self):
        """True = stop the whole batch (wrong keys, sender not verified...),
        because every next email would fail the same way."""
        return self._fatal or self.status_code in (401, 403)


def get_email_client(sandbox=None):
    provider = getattr(settings, "EMAIL_PROVIDER", "mailjet").lower()
    if provider == "mailjet":
        from .mailjet import MailjetClient
        return MailjetClient(sandbox=sandbox)
    if provider == "brevo":
        from .brevo import BrevoClient
        return BrevoClient(sandbox=sandbox)
    raise ImproperlyConfigured(f"Unknown EMAIL_PROVIDER '{provider}'. Use 'mailjet' or 'brevo'.")