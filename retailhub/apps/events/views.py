import logging
from datetime import timedelta
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Count, Exists, OuterRef
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from apps.accounts.access import allowed_villages, allows
from apps.audit.events import AuditWriteError, record_event
from apps.audit.models import AuditLog
from apps.stores.models import BusinessCalendarWeek

from .admin import can_delete_bookings
from .excel import XLSX, booking_workbook
from .forms import BookingEditForm, BookingExportForm, BookingForm, BookingMoveForm
from .models import Booking, BookingUnit, POPUP_VILLAGE, Unit, occupying_weeks
from .portal import MAINTAIN_CARDS, portal_context
from .services import (
    SlotUnavailable, confirm, delete_waitlisted_booking, move_booking, set_signed, submit, update_details,
    waitlist_booking,
)


TABS = ("Yi", "The Apartment", "Instore Events", "TMT Support", "AAR")
logger = logging.getLogger(__name__)


def can_view_calendar(user):
    return user.has_perm("events.view_booking") and allows(allowed_villages(user), POPUP_VILLAGE)


def calendar_access(permission="view_booking"):
    def decorator(view):
        @login_required
        @wraps(view)
        def guarded(request, *args, **kwargs):
            if not can_view_calendar(request.user) or not request.user.has_perm(f"events.{permission}"):
                raise PermissionDenied
            return view(request, *args, **kwargs)
        return guarded
    return decorator


def calendar_url(week):
    return reverse("events:calendar") + f"?week={week.isoformat()}#{week.isoformat()}"


@login_required
@require_safe
def maintain(request):
    if not can_view_calendar(request.user):
        raise PermissionDenied
    return render(request, "events/maintain.html", {
        **portal_context(request, "maintain", show_maintain=True), "maintain_cards": MAINTAIN_CARDS,
    })


@calendar_access()
@require_safe
def calendar(request):
    try:
        selected = parse_date(request.GET.get("week", ""))
    except ValueError:
        selected = None
    return render(request, "events/calendar.html", calendar_context(request, selected))


def export_bookings(filters):
    # Archived bookings were confirmed, but keep their Historical label in the workbook.
    statuses = [Booking.Status.CONFIRMED, Booking.Status.HISTORICAL]
    if filters["status"] == "all":
        statuses.append(Booking.Status.PENDING)
    if filters["include_waitlist"]:
        statuses.append(Booking.Status.WAITLIST)
    matching_units = BookingUnit.objects.filter(booking_id=OuterRef("pk"), code__in=filters["venues"])
    return Booking.objects.filter(
        occupying_weeks(filters["from_week"], filters["to_week"]), Exists(matching_units), status__in=statuses,
    )


@calendar_access("approve_booking")
@require_http_methods(["GET", "POST"])
@never_cache
def download_calendar(request):
    weeks = list(BusinessCalendarWeek.objects.order_by("monday"))
    preview = request.method == "GET" and request.GET.get("preview") == "1"
    form = BookingExportForm(
        request.GET if preview else request.POST if request.method == "POST" else None,
        weeks=weeks, initial={"venues": Unit.values, "status": "all"},
    )
    if weeks:
        today = timezone.localdate()
        visible_from = today - timedelta(days=today.weekday(), weeks=4)
        first = next((week for week in weeks if week.monday >= visible_from), weeks[-1])
        form.initial.update(from_week=first.monday.isoformat(), to_week=weeks[-1].monday.isoformat())

    if preview:
        if not form.is_valid():
            return JsonResponse({"error": next(iter(form.errors.values()))[0]}, status=400)
        counts = dict(export_bookings(form.cleaned_data).order_by().values("status")
                      .annotate(total=Count("pk")).values_list("status", "total"))
        waiting = counts.pop(Booking.Status.WAITLIST, 0)
        return JsonResponse({
            "bookings": sum(counts.values()),
            "waitlist": waiting if form.cleaned_data["include_waitlist"] else None,
        })

    if request.method == "POST" and form.is_valid():
        filters = form.cleaned_data
        bookings = []
        waitlist = []
        for booking in export_bookings(filters).select_related("week", "requested_by").prefetch_related("units"):
            (waitlist if booking.status == Booking.Status.WAITLIST else bookings).append(booking)
        if not bookings and not waitlist:
            form.add_error(None, "No bookings match these filters.")
        else:
            start, end = filters["from_week"].isoformat(), filters["to_week"].isoformat()
            filename = f"Pop-up_Calendar_{start}_to_{end}.xlsx"
            content = booking_workbook(bookings, waitlist if filters["include_waitlist"] else None)
            try:
                record_event(
                    AuditLog.Category.EXPORT, "popup_calendar_export", object_type="events.Booking",
                    detail={"from_week": start, "to_week": end, "venues": filters["venues"], "status": filters["status"],
                            "include_waitlist": filters["include_waitlist"], "bookings": len(bookings), "waitlist": len(waitlist)},
                )
            except AuditWriteError:
                form.add_error(None, "The download could not be recorded. Please try again.")
            else:
                response = HttpResponse(content, content_type=XLSX)
                response["Content-Disposition"] = f'attachment; filename="{filename}"'
                return response

    return render(request, "events/calendar.html", {
        **calendar_context(request, None),
        "export_form": form, "export_has_weeks": bool(weeks), "back_url": reverse("events:calendar"),
    })


def can_manage_booking(booking, user):
    if booking.status in (Booking.Status.HISTORICAL, Booking.Status.IMPORT_CONFLICT):
        return False
    return user.has_perm("events.approve_booking") or (
        booking.requested_by_id == user.pk and user.has_perm("events.add_booking")
    )


def calendar_context(request, selected):
    can_book = request.user.has_perm("events.add_booking")
    can_approve = request.user.has_perm("events.approve_booking")
    today = timezone.localdate()
    current = today - timedelta(days=today.weekday())
    start = current - timedelta(weeks=4)
    if selected:
        start = min(start, selected)
    weeks = list(BusinessCalendarWeek.objects.filter(monday__gte=start).order_by("monday"))
    history_years = sorted(set(Booking.objects.filter(status=Booking.Status.HISTORICAL)
                               .values_list("import_data__year", flat=True)))
    history_year = next((year for year in history_years if str(year) == request.GET.get("year")), None)
    history_start = None
    if history_year is not None:
        core = BusinessCalendarWeek.objects.filter(week_year=history_year).order_by("monday")
        history_start = core.first().pk
        weeks = list(BusinessCalendarWeek.objects.filter(
            monday__range=(history_start - timedelta(weeks=8), core.last().pk + timedelta(weeks=8)),
        ).order_by("monday"))
    bookings = (Booking.objects.filter(occupying_weeks(weeks[0].pk, weeks[-1].pk)) if weeks else Booking.objects.none())
    if history_year is None:
        bookings = bookings.exclude(status=Booking.Status.HISTORICAL)
    bookings = (bookings.exclude(status=Booking.Status.WAITLIST)
                .select_related("requested_by").prefetch_related("units"))
    slots = {}
    other_history = []
    for booking in bookings:
        booking.is_owned = (can_book or can_approve) and booking.requested_by_id == request.user.pk
        booking.can_move = booking.status == Booking.Status.PENDING and can_manage_booking(booking, request.user)
        if booking.status == Booking.Status.HISTORICAL:
            actual = short_target(booking.import_data.get("actual_sales"))
            booking.sales_label = f"Actual {actual}" if actual else "Actual —"
        else:
            booking.sales_label = short_target(booking.sales_target)
        units = [unit.code for unit in booking.units.all()]
        if not units or booking.import_data.get("date_review"):
            other_history.append(booking)
            continue
        monday = max(weeks[0].pk, booking.week_id)
        last = min(weeks[-1].pk, booking.last_week or booking.week_id)
        while monday <= last:
            for unit in units:
                slots.setdefault((monday, unit), []).append(booking)
            monday += timedelta(weeks=1)
    rows = []
    for week in weeks:
        cells = []
        units = iter(Unit)
        for unit in units:
            items = slots.get((week.monday, unit), [])
            confirmed = next((item for item in items if item.status == Booking.Status.CONFIRMED), None)
            span = 1
            if (unit == Unit.M51 and confirmed and len(confirmed.units.all()) == 2
                    and slots.get((week.monday, Unit.M52)) == [confirmed]):
                span = 2
                next(units)  # A confirmed M5.1 + M5.2 booking occupies both adjacent columns.
            cells.append({
                "unit": unit, "bookings": items, "locked": confirmed is not None, "span": span,
            })
        rows.append({"week": week, "ends": week.monday + timedelta(days=6), "cells": cells})
    waitlist = Booking.objects.filter(status=Booking.Status.WAITLIST).select_related("requested_by").prefetch_related("units")
    if history_year is not None:
        waitlist = waitlist.none()
    for booking in waitlist:
        booking.is_owned = (can_book or can_approve) and booking.requested_by_id == request.user.pk
        booking.can_move = can_manage_booking(booking, request.user)
        label = short_target(booking.sales_target)
        booking.waitlist_target = f"RMB {label}" if label else "—"
    return {
        **portal_context(request, "maintain", show_maintain=True),
        "tabs": TABS, "units": Unit.values, "rows": rows, "current": current,
        "waitlist": waitlist, "can_book": can_book, "can_approve": can_approve,
        "history_years": history_years, "history_year": history_year, "history_start": history_start,
        "other_history": other_history,
    }


def short_target(amount):
    if amount is None:
        return ""
    if amount >= 1_000_000:
        return f"{amount / 1_000_000:.2f}M"
    if amount >= 1_000:
        return f"{amount / 1_000:g}K"
    return str(amount)


@calendar_access("add_booking")
@require_http_methods(["GET", "POST"])
def request_booking(request, monday, unit):
    try:
        day = parse_date(monday)
    except ValueError as error:
        raise Http404 from error
    if day is None or unit not in Unit.values:
        raise Http404
    week = get_object_or_404(BusinessCalendarWeek, pk=day)
    if week.monday + timedelta(days=6) < timezone.localdate():
        raise Http404
    form = BookingForm(
        request.POST if request.method == "POST" else None,
        request.FILES if request.method == "POST" else None,
        initial={"units": unit},
    )
    if request.method == "POST" and form.is_valid():
        selection = form.cleaned_data["units"]
        upload = form.cleaned_data["merchandise_file"]
        fields = {
            name: value for name, value in form.cleaned_data.items() if name not in {"units", "merchandise_file"}
        }
        try:
            booking = submit(week, request.user, selection, fields, merchandise_file=upload)
        except SlotUnavailable as error:
            form.add_error("units", str(error))
        except OSError:
            logger.exception("Could not store the merchandise file for a Pop-up booking.")
            form.add_error("merchandise_file", "Could not save the Excel file. Select it again and retry.")
        else:
            messages.success(request, f"{booking.brand} was submitted for approval.")
            return redirect(calendar_url(week.monday))
    return render(request, "events/calendar.html", {
        **calendar_context(request, week.monday),
        "form": form, "week": week, "week_end": week.monday + timedelta(days=6),
        "unit": unit, "back_url": calendar_url(week.monday),
    })


@calendar_access()
@require_safe
def booking_detail(request, pk):
    booking = get_object_or_404(
        Booking.objects.select_related("week", "requested_by", "reviewed_by").prefetch_related("units"), pk=pk,
    )
    context = calendar_context(request, booking.week_id)
    back_url = calendar_url(booking.week_id)
    if context["history_year"] is not None:
        back_url = f"{reverse('events:calendar')}?year={context['history_year']}#{booking.week_id.isoformat()}"
    return render(request, "events/calendar.html", {
        **context,
        "booking": booking, "back_url": back_url,
        "can_edit_booking": can_manage_booking(booking, request.user),
        "can_delete_booking": can_delete_bookings(request.user),
        "can_delete_waitlisted": context["can_approve"] and booking.status == Booking.Status.WAITLIST,
        "confirm_waitlist_delete": request.GET.get("delete") == "1",
    })


@calendar_access()
@require_http_methods(["GET", "POST"])
def edit_booking(request, pk):
    saving = request.method == "POST"
    with transaction.atomic():
        bookings = Booking.objects.select_for_update() if saving else Booking.objects.all()
        booking = get_object_or_404(bookings, pk=pk)
        if not can_manage_booking(booking, request.user):
            raise PermissionDenied
        old_file = booking.merchandise_file.name
        attachment_label = booking.merchandise_filename if old_file else ""
        form = BookingEditForm(request.POST if saving else None, request.FILES if saving else None, instance=booking)
        if saving and form.is_valid():
            fields = [name for name in form.changed_data if name != "revision"]
            try:
                with transaction.atomic():
                    update_details(booking, request.user, fields, upload=request.FILES.get("merchandise_file"), old_file=old_file)
            except OSError:
                logger.exception("Could not update a Pop-up booking.")
                form.add_error("merchandise_file", "Could not save the Excel file. Select it again and retry.")
            else:
                messages.success(request, "Booking details saved.")
                return redirect("events:detail", pk=pk)
    week = booking.week
    return render(request, "events/calendar.html", {
        **calendar_context(request, booking.week_id),
        "form": form, "week": week, "week_end": week.monday + timedelta(days=6),
        "unit": booking.unit_label, "back_url": reverse("events:detail", args=[pk]),
        "editing_booking": booking, "attachment_label": attachment_label,
    })


@calendar_access()
@require_safe
@never_cache
def merchandise_download(request, pk):
    booking = get_object_or_404(Booking, pk=pk)
    if not booking.merchandise_file:
        raise Http404
    try:
        attachment = booking.merchandise_file.open("rb")
    except FileNotFoundError as error:
        raise Http404 from error
    try:
        if request.method == "GET":
            record_event(
                AuditLog.Category.EXPORT, "popup_merchandise_downloaded", user=request.user,
                object_type="events.Booking", object_id=booking.pk,
            )
        return FileResponse(attachment, as_attachment=True, filename=booking.merchandise_filename)
    except Exception:
        attachment.close()
        raise


@calendar_access()
@require_POST
def resubmit_booking(request, pk):
    booking = get_object_or_404(Booking, pk=pk)
    if not can_manage_booking(booking, request.user):
        raise PermissionDenied
    form = BookingMoveForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Choose an available week and unit.")
        return redirect("events:calendar")
    day = form.cleaned_data["week"]
    week = BusinessCalendarWeek.objects.filter(pk=day).first()
    if week is None or day + timedelta(days=6) < timezone.localdate():
        messages.error(request, "Choose a current or future calendar slot.")
        return redirect("events:calendar")
    was_waitlisted = booking.status == Booking.Status.WAITLIST
    try:
        moved = move_booking(
            booking, request.user, week, form.cleaned_data["unit"],
            expected_slot=form.cleaned_data["source_slot"], expected_status=form.cleaned_data["source_status"],
        )
    except Booking.DoesNotExist as error:
        raise Http404 from error
    except SlotUnavailable as error:
        messages.error(request, str(error))
    else:
        if moved and was_waitlisted:
            messages.success(request, f"{booking.brand} was resubmitted for approval.")
    return redirect(calendar_url(day))


@calendar_access("approve_booking")
@require_POST
def move_to_waitlist(request, pk):
    try:
        waitlist_booking(pk, request.user, expected_slot=request.POST.get("source_slot", ""))
    except Booking.DoesNotExist as error:
        raise Http404 from error
    except SlotUnavailable as error:
        messages.error(request, str(error))
    return redirect("events:calendar")


@calendar_access("approve_booking")
@require_POST
def delete_from_waitlist(request, pk):
    try:
        delete_waitlisted_booking(pk, request.user)
    except Booking.DoesNotExist as error:
        raise Http404 from error
    except SlotUnavailable as error:
        messages.error(request, str(error))
        return redirect("events:detail", pk=pk)
    messages.success(request, "Waitlisted booking deleted.")
    return redirect("events:calendar")


@calendar_access("approve_booking")
@require_POST
def approve(request, pk):
    booking = get_object_or_404(Booking, pk=pk)
    try:
        confirm(booking, request.user, expected_slot=request.POST.get("slot"))
    except SlotUnavailable as error:
        messages.error(request, str(error))
        return redirect("events:detail", pk=pk)
    messages.success(request, f"{booking.brand} is confirmed.")
    return redirect(calendar_url(booking.week_id))


@calendar_access("approve_booking")
@require_POST
def contract(request, pk):
    booking = get_object_or_404(Booking, pk=pk)
    try:
        set_signed(booking, request.user, request.POST.get("signed") == "1")
    except SlotUnavailable as error:
        messages.error(request, str(error))
    return redirect("events:detail", pk=pk)
