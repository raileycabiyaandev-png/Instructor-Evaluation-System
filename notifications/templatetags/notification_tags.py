from django import template

from notifications.models import EvaluationNotification
from notifications.services import get_eligible_students, summarize

register = template.Library()


@register.simple_tag
def notification_summary(period):
    """
    Usage: {% notification_summary period as s %}
    -> s.sent, s.failed, s.pending, s.invalid, s.new, s.total, s.problems, s.percent

    s.new = eligible students with no email record yet (added to a section
    after the last send). Counted only for the active period.
    """
    s = summarize(period)
    s["new"] = 0
    if period.is_active and s["total"]:
        recorded = EvaluationNotification.objects.filter(period=period).values("student_id")
        s["new"] = get_eligible_students(period).exclude(id__in=recorded).count()
    s["total"] += s["new"]
    s["problems"] = s["failed"] + s["pending"] + s["invalid"] + s["new"]
    s["percent"] = round(s["sent"] / s["total"] * 100) if s["total"] else 0
    return s