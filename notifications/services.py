"""
notifications/services.py

The "brain" of the feature. Views call notify_period_start(period); this file:
  1. finds eligible students                 (get_eligible_students)
  2. makes sure each has a tracking row      (bulk_create ... ignore_conflicts)
  3. picks only rows NOT yet sent            (pending / failed / invalid / stuck "sending")
  4. CHECKS the email address (validation.py) - bad ones are marked INVALID, never sent
  5. "claims" each good row, sends via Mailjet/Brevo, saves the result
  6. stops safely before the web request times out (time budget)
"""
import time
from dataclasses import dataclass, field
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db.models import Count, F, Q
from django.template.loader import render_to_string
from django.utils import timezone

from .email_client import EmailSendError, get_email_client
from .models import EvaluationNotification
from .validation import check_email

Status = EvaluationNotification.Status

# A row stuck in "sending" this long means the server crashed mid-send -> retry it.
STALE_SENDING_AFTER = timedelta(minutes=10)


# --------------------------------------------------------------------------
# 1. WHO should get the email?  (change the rule only here)
# --------------------------------------------------------------------------
def get_eligible_students(period):
    """
    Eligible = an ACTIVE user with role "student", who HAS an email, whose
    section is active and has at least one TeachingAssignment for the SAME
    school year + semester as this period (so they have instructors to evaluate).

    How the lookup walks your tables:
        User.section  ->  Section.assignments (TeachingAssignment)
    Both assignment conditions sit in ONE filter() call, so they must match the
    SAME assignment row (not one row for the year and another for the semester).
    """
    User = get_user_model()
    return (
        User.objects.filter(
            is_active=True,
            role="student",
            section__is_active=True,
            section__assignments__school_year=period.school_year,
            section__assignments__semester=period.semester,
        )
        .exclude(email__isnull=True)
        .exclude(email="")
        .distinct()   # a student with 6 assignments must appear ONCE, not 6 times
        .order_by("id")
    )


# --------------------------------------------------------------------------
# 2. WHAT does the email say?
# --------------------------------------------------------------------------
def build_period_email(period, student):
    context = {
        "student_name": student.get_full_name() or student.email,
        # e.g. "Second Semester, Midterm (S.Y. 2026-2027)"
        "period_name": f"{period.get_semester_display()}, {period.get_term_display()} "
                       f"(S.Y. {period.school_year})",
        "start_date": period.start_date,
        "end_date": period.end_date,
        "site_url": getattr(settings, "SITE_URL", ""),
    }
    subject = f"Instructor evaluation is now open: {context['period_name']}"
    html = render_to_string("notifications/emails/period_started.html", context)
    text = render_to_string("notifications/emails/period_started.txt", context)
    return subject, html, text


# --------------------------------------------------------------------------
# 3. Result object the view turns into a message for the admin
# --------------------------------------------------------------------------
@dataclass
class NotificationResult:
    eligible: int = 0
    sent_now: int = 0
    failed_now: int = 0
    total_sent: int = 0      # all-time for this period (includes earlier runs)
    total_failed: int = 0
    total_pending: int = 0   # not attempted yet (time budget / fatal stop)
    invalid_now: int = 0     # skipped this run because the address failed the check
    total_invalid: int = 0
    invalid_students: list = field(default_factory=list)  # [(name, email, reason)] for the admin
    stopped_early: bool = False
    stop_reason: str = ""
    errors: list = field(default_factory=list)


def summarize(period):
    """Counts per status for one period (used by result + admin panel)."""
    rows = (EvaluationNotification.objects.filter(period=period)
            .values("status").annotate(n=Count("id")))
    counts = {r["status"]: r["n"] for r in rows}
    return {
        "sent": counts.get(Status.SENT, 0),
        "failed": counts.get(Status.FAILED, 0),
        "pending": counts.get(Status.PENDING, 0) + counts.get(Status.SENDING, 0),
        "invalid": counts.get(Status.INVALID, 0),
        "total": sum(counts.values()),
    }


# --------------------------------------------------------------------------
# 3b. Per-student report (the page that makes the numbers useful)
# --------------------------------------------------------------------------
# group -> (label shown to admin, what the admin should do)
REPORT_GROUPS = {
    "invalid": ("Invalid email", "Fix this student's email in User Management, then click Retry emails."),
    "failed": ("Failed", "Temporary problem with the email service. Click Retry emails."),
    "waiting": ("Not sent yet", "Click Retry emails to send."),
    "sent": ("Notified", ""),
}
GROUP_ORDER = {"invalid": 0, "failed": 1, "waiting": 2, "sent": 3}  # problems first
STATUS_TO_GROUP = {
    Status.SENT: "sent", Status.INVALID: "invalid", Status.FAILED: "failed",
    Status.PENDING: "waiting", Status.SENDING: "waiting",
}


def build_report(period):
    """
    One row per student for this period:
      * every recorded notification (sent / invalid / failed / waiting), and
      * eligible students with NO record yet (e.g. added to a section later).
    Returns {"rows": [...], "counts": {...}, "total": n}.
    """
    records = list(
        EvaluationNotification.objects.filter(period=period)
        .select_related("student", "student__section")
    )
    rows = []
    for r in records:
        group = STATUS_TO_GROUP.get(r.status, "waiting")
        rows.append({
            "name": r.student.get_full_name() or r.student.email,
            "section": str(r.student.section) if r.student.section_id else "—",
            "email": r.student.email or r.email,
            "group": group,
            "label": REPORT_GROUPS[group][0],
            "reason": r.last_error if group in ("invalid", "failed") else "",
            "action": REPORT_GROUPS[group][1],
            "when": r.sent_at if group == "sent" else r.updated_at,
            "attempts": r.attempts,
        })

    recorded = {r.student_id for r in records}
    for s in get_eligible_students(period).select_related("section"):
        if s.id not in recorded:
            rows.append({
                "name": s.get_full_name() or s.email,
                "section": str(s.section) if s.section_id else "—",
                "email": s.email,
                "group": "waiting",
                "label": REPORT_GROUPS["waiting"][0],
                "reason": "New eligible student since the last send.",
                "action": REPORT_GROUPS["waiting"][1],
                "when": None,
                "attempts": 0,
            })

    rows.sort(key=lambda x: (GROUP_ORDER[x["group"]], x["name"].lower()))
    counts = {g: 0 for g in REPORT_GROUPS}
    for row in rows:
        counts[row["group"]] += 1
    return {"rows": rows, "counts": counts, "total": len(rows)}


# --------------------------------------------------------------------------
# 4. The main job
# --------------------------------------------------------------------------
def notify_period_start(period, *, client=None, time_budget=None):
    """
    Safe to call many times (idempotent): students already marked SENT are
    never emailed again.
    """
    result = NotificationResult()
    if time_budget is None:
        time_budget = getattr(settings, "NOTIFY_TIME_BUDGET_SECONDS", 20)

    students = list(get_eligible_students(period))
    result.eligible = len(students)
    student_ids = [s.id for s in students]

    # Step A: one tracking row per student. ignore_conflicts=True + the unique
    # constraint means existing rows are left alone (no duplicates, no errors).
    EvaluationNotification.objects.bulk_create(
        [EvaluationNotification(period=period, student=s, email=s.email) for s in students],
        ignore_conflicts=True,
    )

    # Step B: only rows that still need an email. INVALID rows are included so
    # a corrected address (fixed in User Management) is picked up on Retry.
    stale_cutoff = timezone.now() - STALE_SENDING_AFTER
    to_send = list(
        EvaluationNotification.objects
        .filter(period=period, student_id__in=student_ids)
        .filter(Q(status__in=[Status.PENDING, Status.FAILED, Status.INVALID])
                | Q(status=Status.SENDING, updated_at__lt=stale_cutoff))
        .select_related("student")
        .order_by("id")
    )

    if to_send:
        owns_client = client is None
        client = client or get_email_client()   # Mailjet or Brevo, from settings
        deadline = time.monotonic() + time_budget
        try:
            for notif in to_send:
                if time.monotonic() >= deadline:
                    result.stopped_early = True
                    result.stop_reason = "time limit reached"
                    break

                student = notif.student

                # Step C: CHECK the address first. Bad address -> mark INVALID,
                # no API call, no attempt counted. Re-checked on the next Retry.
                ok, reason = check_email(student.email)
                if not ok:
                    EvaluationNotification.objects.filter(
                        pk=notif.pk, status=notif.status, updated_at=notif.updated_at
                    ).update(status=Status.INVALID, email=student.email or "",
                             last_error=reason, updated_at=timezone.now())
                    result.invalid_now += 1
                    result.invalid_students.append(
                        (student.get_full_name() or student.email, student.email, reason))
                    continue

                # Step D: CLAIM the row. The UPDATE only succeeds if nobody else
                # changed it since we read it. If the admin double-clicks, the
                # second request gets 0 here and skips -> no double email.
                claimed = EvaluationNotification.objects.filter(
                    pk=notif.pk, status=notif.status, updated_at=notif.updated_at
                ).update(status=Status.SENDING, attempts=F("attempts") + 1,
                         updated_at=timezone.now())
                if not claimed:
                    continue

                subject, html, text = build_period_email(period, student)
                try:
                    message_id = client.send_email(
                        to_email=student.email,
                        to_name=student.get_full_name(),
                        subject=subject, html=html, text=text,
                    )
                except EmailSendError as exc:
                    if exc.is_invalid_recipient:
                        # The provider itself says the address is bad -> same as our check.
                        EvaluationNotification.objects.filter(pk=notif.pk).update(
                            status=Status.INVALID, last_error=str(exc)[:1000],
                            updated_at=timezone.now(),
                        )
                        result.invalid_now += 1
                        result.invalid_students.append(
                            (student.get_full_name() or student.email, student.email, str(exc)))
                        continue
                    EvaluationNotification.objects.filter(pk=notif.pk).update(
                        status=Status.FAILED, last_error=str(exc)[:1000],
                        updated_at=timezone.now(),
                    )
                    result.failed_now += 1
                    result.errors.append(f"{student.email}: {exc}")
                    if exc.is_fatal:
                        # Bad key / no credits: every next email would fail too.
                        result.stopped_early = True
                        result.stop_reason = str(exc)
                        break
                else:
                    now = timezone.now()
                    EvaluationNotification.objects.filter(pk=notif.pk).update(
                        status=Status.SENT, email=student.email,
                        brevo_message_id=message_id or "", last_error="",
                        sent_at=now, updated_at=now,
                    )
                    result.sent_now += 1
        finally:
            if owns_client:
                client.close()

    totals = summarize(period)
    result.total_sent = totals["sent"]
    result.total_failed = totals["failed"]
    result.total_pending = totals["pending"]
    result.total_invalid = totals["invalid"]
    return result