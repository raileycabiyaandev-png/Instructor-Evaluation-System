"""
notifications/models.py

ONE table: EvaluationNotification.
Each row = "Did student X get the 'evaluation period started' email for period Y?"

This table is the system's memory. Because of it:
  * the admin can SEE who was notified, who failed, and why;
  * a retry only emails students whose row is NOT 'sent'
    (so nobody gets the same email twice).
"""
from django.conf import settings
from django.db import models


class EvaluationNotification(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"   # row created, email not attempted yet
        SENDING = "sending", "Sending"   # a worker "claimed" it and is talking to Brevo now
        SENT = "sent", "Sent"            # Brevo accepted it (HTTP 201) -> never send again
        FAILED = "failed", "Failed"      # Brevo or the network refused -> retry allowed
        INVALID = "invalid", "Invalid email"  # address failed our check -> NOT sent; re-checked on retry

    period = models.ForeignKey(
        "evaluation.EvaluationPeriod",
        on_delete=models.CASCADE,
        related_name="start_notifications",
    )
    student = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="evaluation_notifications",
    )
    # Copy of the address we used, so the record still makes sense if the
    # student changes their email later.
    email = models.EmailField()

    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.PENDING
    )
    attempts = models.PositiveSmallIntegerField(default=0)
    brevo_message_id = models.CharField(max_length=255, blank=True)
    last_error = models.TextField(blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            # The DATABASE itself refuses a 2nd row for the same student+period.
            # This is the strongest guard against duplicates.
            models.UniqueConstraint(
                fields=["period", "student"],
                name="unique_start_notification_per_student_period",
            )
        ]
        indexes = [models.Index(fields=["period", "status"])]
        ordering = ["-updated_at"]

    def __str__(self):
        return f"{self.email} / period {self.period_id} / {self.status}"