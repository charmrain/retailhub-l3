from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.template.response import TemplateResponse
from django.urls import path
from django.utils.http import urlencode
from django.views.decorators.http import require_safe
from unfold.admin import ModelAdmin
from unfold.decorators import display

from apps.accounts.access import allowed_villages, allows
from apps.audit.models import AuditLog

from .models import Booking, POPUP_VILLAGE
from .services import booking_audit


ACTIVITY_LABELS = {
    "popup_requested": "Requested",
    "popup_confirmed": "Approved",
    "popup_edited": "Edited",
    "popup_moved": "Moved",
    "popup_resubmitted": "Resubmitted from Waitlist",
    "popup_waitlisted": "Moved to Waitlist",
    "popup_waitlist_deleted": "Deleted Waitlisted Booking",
    "popup_admin_deleted": "Deleted Booking",
    "popup_contract_updated": "Updated Contract Status",
    "popup_calendar_export": "Exported Calendar",
    "popup_merchandise_downloaded": "Downloaded Merchandise List",
}


def can_monitor_events(user):
    return user.is_active and user.is_staff and (
        user.is_superuser or (
            user.has_perm("events.view_booking") and allows(allowed_villages(user), POPUP_VILLAGE)
            and user.groups.filter(name="admin").exists()
        )
    )


def can_delete_bookings(user):
    # Superusers normally inherit every permission. Require an explicit assignment here.
    return user.is_active and user.is_staff and user.is_superuser and user.user_permissions.filter(
        content_type__app_label="events", codename="delete_booking",
    ).exists()


@admin.register(Booking)
class BookingAdmin(ModelAdmin):
    list_display = ("brand", "week", "venue", "status", "requester", "approver", "contract_signed")
    list_filter = ("status", "units__code", "contract_signed")
    date_hierarchy = "week__monday"
    list_select_related = ("week", "requested_by", "reviewed_by")
    search_fields = ("brand", "lease_id", "requested_by__username", "requested_by__first_name", "requested_by__last_name")
    actions = None

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("units")

    def changelist_view(self, request, extra_context=None):
        return super().changelist_view(request, extra_context={"title": "Booking List", **(extra_context or {})})

    @display(description="Venue")
    def venue(self, obj):
        return obj.venue_label

    @display(description="Requested by")
    def requester(self, obj):
        return (obj.import_data.get("manager") or "—") if obj.import_key else (
            obj.requested_by.get_full_name() or obj.requested_by.get_username()
        )

    @display(description="Approved by")
    def approver(self, obj):
        if obj.status == Booking.Status.CONFIRMED and obj.reviewed_by:
            return obj.reviewed_by.get_full_name() or obj.reviewed_by.get_username()
        return "—"

    def has_delete_permission(self, request, obj=None):
        return can_delete_bookings(request.user)

    def has_module_permission(self, request):
        return self.has_view_permission(request)

    def has_view_permission(self, request, obj=None):
        return can_monitor_events(request.user)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def delete_model(self, request, obj):
        booking_audit("popup_admin_deleted", obj, request.user)
        super().delete_model(request, obj)

    def get_urls(self):
        return [
            path("activity/", self.admin_site.admin_view(require_safe(self.activity)), name="events_booking_activity"),
            *super().get_urls(),
        ]

    def activity(self, request):
        if not self.has_view_permission(request):
            raise PermissionDenied

        action = request.GET.get("action", "")
        actor = request.GET.get("actor", "").strip()[:150]
        entries = AuditLog.objects.filter(
            object_type="events.Booking", result=AuditLog.Result.SUCCESS, event_type__in=ACTIVITY_LABELS,
        ).order_by("-occurred_at", "-pk")
        if action in ACTIVITY_LABELS:
            entries = entries.filter(event_type=action)
        if actor:
            entries = entries.filter(username__icontains=actor)

        page = Paginator(entries, 25).get_page(request.GET.get("page"))
        booking_ids = {entry.object_id: int(entry.object_id) for entry in page
                       if entry.object_id.isascii() and entry.object_id.isdecimal()}
        bookings = Booking.objects.prefetch_related("units").in_bulk(booking_ids.values())
        rows = []
        for entry in page:
            booking = bookings.get(booking_ids.get(entry.object_id))
            rows.append({
                "entry": entry, "action": ACTIVITY_LABELS[entry.event_type], "booking": booking,
                "brand": entry.detail.get("brand") or (booking.brand if booking else ""),
                "slot": entry.detail.get("slot") or (booking.slot_key if booking else ""),
                "current_slot": not entry.detail.get("slot"),
            })
        return TemplateResponse(request, "admin/events/booking_activity.html", {
            **self.admin_site.each_context(request), "opts": self.model._meta,
            "title": "Activity Log", "rows": rows, "page": page, "action": action,
            "actor": actor, "actions": ACTIVITY_LABELS.items(), "filters": urlencode({"actor": actor, "action": action}),
        })
