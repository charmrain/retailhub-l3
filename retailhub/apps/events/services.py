import logging
from pathlib import Path
from uuid import uuid4

from django.db import transaction
from django.utils import timezone

from apps.audit.events import record_event
from apps.audit.models import AuditLog
from apps.stores.models import BusinessCalendarWeek

from .models import Booking, BookingUnit, UNIT_SELECTIONS, Unit, occupying_weeks


logger = logging.getLogger(__name__)


class SlotUnavailable(Exception):
    pass


def booking_audit(action, booking, user, **detail):
    record_event(
        AuditLog.Category.CHANGE, action, user=user, object_type="events.Booking",
        object_id=booking.pk, detail={"brand": booking.brand, "slot": booking.slot_key, **detail},
    )


def ensure_units_available(week, units):
    if Booking.objects.filter(occupying_weeks(week.pk, week.pk), status=Booking.Status.CONFIRMED, units__code__in=units).exists():
        raise SlotUnavailable("A selected unit is already booked this week.")


def store_merchandise(booking, upload):
    booking.merchandise_filename = upload.name
    extension = Path(upload.name).suffix.lower()
    booking.merchandise_file.save(f"{uuid4().hex}{extension}", upload, save=False)


def delete_merchandise(storage, name):
    try:
        storage.delete(name)
    except OSError:
        logger.exception("Could not clean up a Pop-up merchandise file.")


def submit(week, user, selection, fields, *, merchandise_file=None):
    units = UNIT_SELECTIONS[selection]
    booking = Booking(week=week, requested_by=user, **fields)
    try:
        with transaction.atomic():
            # All writers for a week lock the same MySQL row before checking availability.
            BusinessCalendarWeek.objects.select_for_update().get(pk=week.pk)
            ensure_units_available(week, units)
            if merchandise_file:
                store_merchandise(booking, merchandise_file)
            booking.save(force_insert=True)
            BookingUnit.objects.bulk_create([BookingUnit(booking=booking, code=unit) for unit in units])
            booking_audit("popup_requested", booking, user)
    except Exception:
        if booking.merchandise_file:
            delete_merchandise(booking.merchandise_file.storage, booking.merchandise_file.name)
        raise
    return booking


def update_details(booking, user, fields, *, upload=None, old_file=""):
    """Save validated changes while the caller holds the booking row lock."""
    if not fields:
        return
    storage = booking.merchandise_file.storage
    new_file = None
    try:
        if upload:
            store_merchandise(booking, upload)
            new_file = booking.merchandise_file.name
        booking.save(update_fields=[*fields, *(["merchandise_filename"] if upload else [])])
        booking_audit("popup_edited", booking, user, fields=sorted(fields))
    except Exception:
        if new_file:
            delete_merchandise(storage, new_file)
        raise

    if upload and old_file:
        def remove_replaced_file():
            if not Booking.objects.filter(merchandise_file=old_file).exists():
                delete_merchandise(storage, old_file)

        transaction.on_commit(remove_replaced_file, robust=True)


@transaction.atomic
def move_booking(booking, user, week, unit, *, expected_slot="", expected_status=""):
    previous_week = booking.week_id
    # Lock both weeks in the same order, including when two moves go in opposite directions.
    list(BusinessCalendarWeek.objects.select_for_update().filter(pk__in=(previous_week, week.pk)).order_by("pk"))
    booking.refresh_from_db(from_queryset=Booking.objects.select_for_update())
    if booking.week_id != previous_week or (expected_slot and expected_slot != booking.slot_key):
        raise SlotUnavailable("This proposal has moved. Reload the calendar and try again.")
    if booking.status not in (Booking.Status.PENDING, Booking.Status.WAITLIST):
        raise SlotUnavailable("Only pending and waitlisted proposals can be moved.")
    if expected_status and expected_status != booking.status:
        raise SlotUnavailable("This proposal's status has changed. Reload the calendar and try again.")
    was_waitlisted = booking.status == Booking.Status.WAITLIST
    previous_units = set(booking.units.values_list("code", flat=True))
    if len(previous_units) > 1:
        if unit not in previous_units:
            raise SlotUnavailable("This proposal needs both M5.1 and M5.2. Choose one of those columns.")
        units = previous_units
    else:
        units = {Unit(unit)}
    ensure_units_available(week, units)
    if not was_waitlisted and week.pk == previous_week and units == previous_units:
        return False

    week_offset = week.pk - previous_week
    for field in ("check_in", "check_out"):
        date_time = getattr(booking, field)
        if date_time is not None and week_offset:
            setattr(booking, field, timezone.localtime(date_time) + week_offset)
    booking.week = week
    booking.status = Booking.Status.PENDING
    booking.reviewed_by = None
    booking.reviewed_at = None
    booking.contract_signed = False
    booking.save(update_fields=["week", "status", "reviewed_by", "reviewed_at", "contract_signed", "check_in", "check_out"])
    if units != previous_units:
        booking.units.all().delete()
        BookingUnit.objects.bulk_create([BookingUnit(booking=booking, code=code) for code in units])
    booking_audit(
        "popup_resubmitted" if was_waitlisted else "popup_moved", booking, user,
        from_week=previous_week.isoformat(), from_units=sorted(previous_units),
        to_week=week.pk.isoformat(), to_units=sorted(units),
    )
    return True


@transaction.atomic
def waitlist_booking(pk, user, *, expected_slot=""):
    booking = Booking.objects.select_for_update().get(pk=pk)
    if booking.status != Booking.Status.PENDING:
        raise SlotUnavailable("Only a TBC request can be moved to the waitlist.")
    if expected_slot and booking.slot_key != expected_slot:
        raise SlotUnavailable("This request moved. Reload the calendar and try again.")
    booking.status = Booking.Status.WAITLIST
    booking.reviewed_by = user
    booking.reviewed_at = timezone.now()
    booking.save(update_fields=["status", "reviewed_by", "reviewed_at"])
    booking_audit("popup_waitlisted", booking, user, slot=booking.slot_key, brand=booking.brand)


@transaction.atomic
def delete_waitlisted_booking(pk, user):
    booking = Booking.objects.select_for_update().get(pk=pk)
    if booking.status != Booking.Status.WAITLIST:
        raise SlotUnavailable("Only a waitlisted booking can be deleted here.")
    booking_audit("popup_waitlist_deleted", booking, user, slot=booking.slot_key, brand=booking.brand)
    booking.delete()


@transaction.atomic
def confirm(booking, user, expected_slot=None):
    week = BusinessCalendarWeek.objects.select_for_update().get(pk=booking.week_id)
    booking.refresh_from_db(from_queryset=Booking.objects.select_for_update())
    if booking.week_id != week.pk or (expected_slot and expected_slot != booking.slot_key):
        raise SlotUnavailable("This booking moved. Review its new slot before confirming.")
    if booking.status == Booking.Status.CONFIRMED:
        return
    if booking.status != Booking.Status.PENDING:
        raise SlotUnavailable("Only a TBC request can be confirmed.")
    units = booking.units.values("code")
    overlaps = Booking.objects.filter(
        occupying_weeks(booking.week_id, booking.week_id), units__code__in=units,
    ).exclude(pk=booking.pk)
    if overlaps.filter(status=Booking.Status.CONFIRMED).exists():
        raise SlotUnavailable("A requested unit is already booked this week.")
    reviewed_at = timezone.now()
    booking.status = Booking.Status.CONFIRMED
    booking.reviewed_by = user
    booking.reviewed_at = reviewed_at
    booking.save(update_fields=["status", "reviewed_by", "reviewed_at"])
    waitlisted = list(overlaps.filter(status=Booking.Status.PENDING).values_list("pk", flat=True).distinct())
    Booking.objects.filter(pk__in=waitlisted).update(
        status=Booking.Status.WAITLIST, reviewed_by=user, reviewed_at=reviewed_at
    )
    booking_audit("popup_confirmed", booking, user, waitlisted=waitlisted)


@transaction.atomic
def set_signed(booking, user, signed):
    BusinessCalendarWeek.objects.select_for_update().get(pk=booking.week_id)
    booking.refresh_from_db(from_queryset=Booking.objects.select_for_update())
    if booking.status != Booking.Status.CONFIRMED:
        raise SlotUnavailable("Only a confirmed request can have a signed contract.")
    if booking.contract_signed != signed:
        booking.contract_signed = signed
        booking.save(update_fields=["contract_signed"])
        booking_audit("popup_contract_updated", booking, user, signed=signed)
