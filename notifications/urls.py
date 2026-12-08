from django.urls import path

from . import views

app_name = "notifications"

urlpatterns = [
    path(
        "periods/<int:period_id>/send-notifications/",
        views.send_period_notifications,
        name="send_period_notifications",
    ),
    path(
        "periods/<int:period_id>/email-report/",
        views.period_email_report,
        name="period_email_report",
    ),
]