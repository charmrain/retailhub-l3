from django.contrib import admin
from unfold.admin import ModelAdmin

from .models import Booking


def can_delete_bookings(user):
    # Superusers normally inherit every permission. Require an explicit assignment here.
    return user.is_active and user.is_staff and user.is_superuser and user.user_permissions.filter(
        content_type__app_label="events", codename="delete_booking",
    ).exists()


@admin.register(Booking)
class BookingAdmin(ModelAdmin):
    list_display = ("brand", "week", "venue_label", "status", "contract_signed")
    list_filter = ("status",)
    search_fields = ("brand", "lease_id")
    actions = None

    def has_delete_permission(self, request, obj=None):
        return can_delete_bookings(request.user)

    def has_module_permission(self, request):
        return self.has_delete_permission(request)

    def has_view_permission(self, request, obj=None):
        return self.has_delete_permission(request, obj)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
