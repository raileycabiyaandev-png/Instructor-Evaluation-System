"""
notifications/views.py

1. send_period_notifications  - admin presses Send / Retry emails (POST only)
2. period_email_report        - admin sees WHO was notified and WHAT to fix (GET)
3. send_and_flash             - shared helper: run the job + ONE short message
"""
import logging
from functools import wraps

from django.contrib import messages
from django.core.exceptions import ImproperlyConfigured
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.html import format_html
from django.views.decorators.http import require_POST

from evaluation.models import EvaluationPeriod

from .services import REPORT_GROUPS, build_report, notify_period_start

logger = logging.getLogger(__name__)


def admin_only(view_func):
    """Same rule as admin_required in evaluation/views.py: role must be 'admin'."""
    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated or request.user.role != "admin":
            return redirect("login")
        return view_func(request, *args, **kwargs)
    return wrapper


def period_label(period):
    return f"{period.get_semester_display()}, {period.get_term_display()} (S.Y. {period.school_year})"


def send_and_flash(request, period):
    """
    Runs the email job and shows ONE short message:
      green = everyone is notified
      red   = something needs the admin (with a link to the report)
    Used by the Send/Retry button and by toggle_active / manage_evaluations /
    update_evaluation in evaluation/views.py.
    """
    try:
        result = notify_period_start(period)
    except ImproperlyConfigured as exc:
        messages.error(request, f"Emails were not sent: {exc}")
        return None
    except Exception:
        logger.exception("Notification job crashed for period %s", period.pk)
        messages.error(request, "Emails could not be sent because of a server error. Check the server logs.")
        return None

    if result.eligible == 0:
        messages.error(
            request,
            "No students to email: no active student has a section with teaching "
            "assignments for this school year and semester.",
        )
        return result

    problems = []
    if result.total_invalid:
        problems.append(f"{result.total_invalid} invalid email")
    if result.total_failed:
        problems.append(f"{result.total_failed} failed")
    if result.total_pending:
        problems.append(f"{result.total_pending} not sent yet")

    summary = f"Emails: {result.total_sent} of {result.eligible} students notified"
    if result.sent_now:
        summary += f" ({result.sent_now} just now)"

    if not problems:
        messages.success(request, summary + ".")
    else:
        report_url = reverse("notifications:period_email_report", args=[period.pk])
        # format_html escapes every value, so names/emails can never inject HTML
        messages.error(
            request,
            format_html('{}. Needs attention: {}. <a href="{}">View email report</a>',
                        summary, ", ".join(problems), report_url),
        )
    return result


@admin_only
@require_POST  # a plain link, bot or browser prefetch can never trigger emails
def send_period_notifications(request, period_id):
    period = get_object_or_404(EvaluationPeriod, pk=period_id)
    if not period.is_active:
        messages.error(request, "Activate the evaluation period first.")
    else:
        send_and_flash(request, period)

    # Retry pressed on the report page -> stay on the report page
    if request.POST.get("return_to") == "report":
        return redirect("notifications:period_email_report", period_id=period.pk)
    return redirect("manage_evaluations")


@admin_only
def period_email_report(request, period_id):
    period = get_object_or_404(EvaluationPeriod, pk=period_id)
    report = build_report(period)

    current = request.GET.get("status", "all")
    if current not in REPORT_GROUPS:
        current = "all"
    rows = report["rows"] if current == "all" else [r for r in report["rows"] if r["group"] == current]

    tabs = [("all", "All", report["total"])] + [
        (key, label, report["counts"][key]) for key, (label, _) in REPORT_GROUPS.items()
    ]
    needs_attention = report["total"] - report["counts"]["sent"]

    return render(request, "notifications/period_report.html", {
        "period": period,
        "period_label": period_label(period),
        "report": report,
        "rows": rows,
        "tabs": tabs,
        "current": current,
        "needs_attention": needs_attention,
        "percent": round(report["counts"]["sent"] / report["total"] * 100) if report["total"] else 0,
    })