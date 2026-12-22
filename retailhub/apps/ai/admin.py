from django.contrib import admin
from django.urls import path

from apps.ai import rule_views
from unfold.admin import ModelAdmin
from unfold.decorators import display

from apps.ai.models import AICallLog


@admin.register(AICallLog)
class AICallLogAdmin(ModelAdmin):
    list_display = ("created_at", "purpose", "model", "object_ref", "attempt", "status_label", "latency_ms", "tokens_in", "tokens_out")
    list_filter = ("purpose", "status", "model")
    search_fields = ("object_ref", "prompt_version")
    date_hierarchy = "created_at"
    list_per_page = 100

    def get_urls(self):
        custom = [
            path("standardization/" + route, self.admin_site.admin_view(view), name="copy_" + name)
            for route, view, name in rule_views.routes
        ]
        return custom + super().get_urls()

    @display(description="结果", ordering="status", label={"success": "success", "invalid": "warning", "error": "danger"})
    def status_label(self, obj):
        return obj.status, obj.get_status_display()

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
