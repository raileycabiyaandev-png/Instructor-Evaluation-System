"""
notifications/mailjet.py

The "messenger" for Mailjet. Same job as brevo.py: deliver ONE email.

Mailjet API used:  POST https://api.mailjet.com/v3.1/send
Login:             Basic Auth -> API Key (username) + Secret Key (password)
Success:           HTTP 200  {"Messages": [{"Status": "success", "To": [{"MessageUUID": ...}]}]}
Sandbox test:      "SandboxMode": true  -> Mailjet checks everything but does NOT deliver
"""
import logging

import requests
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from .email_client import EmailSendError

logger = logging.getLogger(__name__)

MAILJET_SEND_URL = "https://api.mailjet.com/v3.1/send"


class MailjetClient:
    def __init__(self, api_key=None, secret_key=None, sender_email=None,
                 sender_name=None, sandbox=None, timeout=10):
        self.api_key = api_key or getattr(settings, "MAILJET_API_KEY", "")
        self.secret_key = secret_key or getattr(settings, "MAILJET_SECRET_KEY", "")
        self.sender_email = sender_email or getattr(settings, "MAILJET_SENDER_EMAIL", "")
        self.sender_name = sender_name or getattr(settings, "MAILJET_SENDER_NAME", "")
        self.sandbox = getattr(settings, "MAILJET_SANDBOX", False) if sandbox is None else sandbox
        self.timeout = timeout

        if not (self.api_key and self.secret_key and self.sender_email):
            raise ImproperlyConfigured(
                "MAILJET_API_KEY, MAILJET_SECRET_KEY and MAILJET_SENDER_EMAIL must be set in environment variables."
            )

        self.session = requests.Session()           # one connection for all emails = faster
        self.session.auth = (self.api_key, self.secret_key)  # secret: only sent to Mailjet, never logged
        self.session.headers.update({"Content-Type": "application/json"})

    def send_email(self, *, to_email, to_name, subject, html, text=""):
        message = {
            "From": {"Email": self.sender_email, "Name": self.sender_name},
            "To": [{"Email": to_email, "Name": to_name or to_email}],
            "Subject": subject,
            "HTMLPart": html,
        }
        if text:
            message["TextPart"] = text
        payload = {"Messages": [message]}
        if self.sandbox:
            payload["SandboxMode"] = True  # root level, next to "Messages"

        try:
            response = self.session.post(MAILJET_SEND_URL, json=payload, timeout=self.timeout)
        except requests.RequestException as exc:
            raise EmailSendError(f"Network error: {exc.__class__.__name__}") from exc

        try:
            data = response.json()
        except ValueError:
            data = {}

        first = (data.get("Messages") or [{}])[0]
        if response.status_code in (200, 201) and first.get("Status") == "success":
            to = (first.get("To") or [{}])[0]
            return to.get("MessageUUID") or str(to.get("MessageID") or "")

        # Error: either inside the message ("Errors": [...]) or a global error.
        err = (first.get("Errors") or [data])[0] if first else data
        code = err.get("ErrorCode")
        message_text = err.get("ErrorMessage") or response.text[:300] or "no details"
        status = err.get("StatusCode") or response.status_code
        logger.warning("Mailjet refused email to %s: %s %s", to_email, status, code)
        raise EmailSendError(
            f"Mailjet {status}{' ' + code if code else ''}: {message_text}",
            status_code=status, code=code,
        )

    def close(self):
        self.session.close()