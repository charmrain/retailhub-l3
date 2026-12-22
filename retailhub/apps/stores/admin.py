from django.contrib import admin
from unfold.admin import ModelAdmin
from unfold.decorators import display

from apps.stores.models import Store


@admin.register(Store)
class StoreAdmin(ModelAdmin):
    """Read-only: the store master is owned by the DWH and refreshed by sync_stores."""

    list_display = (
        "lease_id",
        "village_id",
        "brand_name",
        "unit_no",
        "segment",
        "rm_display",
        "open_date",
        "close_date",
        "is_popup",
        "is_deleted",
    )
    list_filter = ("village_id", "segment", "is_popup", "is_deleted")
    search_fields = ("lease_id", "brand_name", "unit_no", "retail_manager")

    @display(description="RM")
    def rm_display(self, obj):
        return obj.rm_display

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
