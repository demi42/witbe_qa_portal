from django.contrib import admin

from portal.models import ReportSubscription


@admin.register(ReportSubscription)
class ReportSubscriptionAdmin(admin.ModelAdmin):
    list_display = ("email", "label", "group", "is_active", "last_sent_at")
    list_filter = ("is_active", "group")
    search_fields = ("email", "label")
    readonly_fields = ("last_sent_at",)
