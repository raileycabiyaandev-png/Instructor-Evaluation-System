from django.contrib import admin

from .models import EvaluationNotification


@admin.register(EvaluationNotification)
class EvaluationNotificationAdmin(admin.ModelAdmin):
    list_display = ("email", "period", "status", "attempts", "sent_at", "updated_at")
    list_filter = ("status", "period")
    search_fields = ("email", "student__username")
    readonly_fields = ("brevo_message_id", "last_error", "sent_at", "created_at", "updated_at")