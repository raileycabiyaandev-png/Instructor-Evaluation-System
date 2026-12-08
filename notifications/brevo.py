"""
notifications/brevo.py

A tiny "messenger" that knows ONE thing: how to ask Brevo to deliver one email.
It knows nothing about students or periods. Keeping it separate means:
  * tests can swap it for a fake (no real emails while testing);
  * if you ever change provider, only this file changes.

Brevo API used:  POST https://api.brevo.com/v3/smtp/email
Success:         HTTP 201  {"messageId": "<...>"}
"""
import logging

import requests
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from .email_client import EmailSendError

logger = logging.getLogger(__name__)

BREVO_SEND_URL = "https://api.brevo.com/v3/smtp/email"

# Error codes after which sending more emails is pointless (every one would fail).
FATAL_CODES = {
    "unauthorized",
    "permission_denied",
    "not_enough_credits",
    "Insufficient credits",
    "Authentication failed",
}


class BrevoError(EmailSendError):
    """Raised when Brevo did not accept the email."""

    def __init__(self, message, *, status_code=None, code=None):
        super().__init__(message, status_code=status_code, code=code,
                         fatal=code in FATAL_CODES)


class BrevoClient:
    def __init__(self, api_key=None, sender_email=None, sender_name=None,
                 sandbox=None, timeout=10):
        self.api_key = api_key or getattr(settings, "BREVO_API_KEY", "")
        self.sender_email = sender_email or getattr(settings, "BREVO_SENDER_EMAIL", "")
        self.sender_name = sender_name or getattr(settings, "BREVO_SENDER_NAME", "")
        self.sandbox = getattr(settings, "BREVO_SANDBOX", False) if sandbox is None else sandbox
        self.timeout = timeout  # seconds; never wait forever for Brevo

        if not self.api_key or not self.sender_email:
            raise ImproperlyConfigured(
                "BREVO_API_KEY and BREVO_SENDER_EMAIL must be set in environment variables."
            )

        # A Session re-uses one connection for many emails -> much faster loops.
        self.session = requests.Session()
        self.session.headers.update({
            "accept": "application/json",
            "content-type": "application/json",
            "api-key": self.api_key,  # secret: only ever sent to Brevo, never logged
        })

    def send_email(self, *, to_email, to_name, subject, html, text=""):
        """Send ONE email to ONE person. Returns Brevo's messageId or raises BrevoError."""
        payload = {
            "sender": {"name": self.sender_name, "email": self.sender_email},
            "to": [{"email": to_email, "name": to_name or to_email}],
            "subject": subject,
            "htmlContent": html,
        }
        if text:
            payload["textContent"] = text
        if self.sandbox:
            # Brevo checks the request but does NOT deliver it. Free, safe testing.
            payload["headers"] = {"X-Sib-Sandbox": "drop"}

        try:
            response = self.session.post(BREVO_SEND_URL, json=payload, timeout=self.timeout)
        except requests.RequestException as exc:
            # Timeout, DNS failure, no internet... -> mark failed, retry later.
            raise BrevoError(f"Network error: {exc.__class__.__name__}") from exc

        if response.status_code == 201:
            try:
                return response.json().get("messageId", "")
            except ValueError:
                return ""

        try:
            data = response.json()
        except ValueError:
            data = {}
        code = data.get("code")
        message = data.get("message") or response.text[:300]
        logger.warning("Brevo refused email to %s: %s %s", to_email, response.status_code, code)
        raise BrevoError(
            f"Brevo {response.status_code}{' ' + code if code else ''}: {message or 'no details'}",
            status_code=response.status_code,
            code=code,
        )

    def close(self):
        self.session.close()