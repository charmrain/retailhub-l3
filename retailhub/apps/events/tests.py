import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from decimal import Decimal
from io import BytesIO
from threading import Barrier
from zoneinfo import ZoneInfo

import pytest
from django.contrib.admin.models import DELETION, LogEntry
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import connection, connections
from django.test import TransactionTestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import Workbook, load_workbook

from apps.accounts.models import VillageAccess
from apps.audit.models import AuditLog
from apps.stores.models import BusinessCalendarWeek, Store

from .forms import BookingForm, MERCHANDISE_MAX_BYTES
from .models import Booking, POPUP_VILLAGE
from .services import SlotUnavailable, confirm, submit


def create_scenario(django_user_model):
    today = timezone.localdate()
    monday = today - timedelta(days=today.weekday())
    year, number, _ = monday.isocalendar()
    week = BusinessCalendarWeek.objects.create(monday=monday, week_year=year, week_number=number)
    booker = django_user_model.objects.create_user(username="test_booker", password="test-password-123")
    approver = django_user_model.objects.create_user(username="test_approver", password="test-password-123")
    for user in (booker, approver):
        VillageAccess.objects.create(user=user, villages=[POPUP_VILLAGE])
        user.user_permissions.add(*Permission.objects.filter(
            content_type__app_label="events", codename__in=["view_booking", "add_booking"]
        ))
    approver.user_permissions.add(Permission.objects.get(content_type__app_label="events", codename="approve_booking"))
    for number, name in enumerate(("Demo Pine", "Demo Lake", "Demo Fern")):
        Store.objects.create(
            lease_id=f"test-{number}", village_id=POPUP_VILLAGE, lease_type="Retail", contract_type="Retail",
            brand_name=name, brand_key=name.upper(), open_date=date(2024, 1, 1), synced_at=timezone.now(),
        )
    return booker, approver, week


@pytest.fixture
def scenario(django_user_model):
    return create_scenario(django_user_model)


@pytest.mark.django_db
def test_only_explicitly_authorized_superuser_can_delete_approved_booking(client, scenario, django_user_model):
    booker, approver, week = scenario
    booking = submit(week, booker, "M5.1", {"brand": "Approved Test Booking"})
    confirm(booking, approver)
    booking.refresh_from_db()
    assert booking.status == Booking.Status.CONFIRMED

    authorized = django_user_model.objects.create_superuser("authorized_admin")
    other_admin = django_user_model.objects.create_superuser("other_admin")
    deletion = Permission.objects.get(content_type__app_label="events", codename="delete_booking")
    authorized.user_permissions.add(deletion)
    approver.is_staff = True
    approver.save(update_fields=["is_staff"])
    approver.user_permissions.add(deletion)

    list_url = reverse("admin:events_booking_changelist")
    delete_url = reverse("admin:events_booking_delete", args=[booking.pk])
    change_url = reverse("admin:events_booking_change", args=[booking.pk])
    detail_url = reverse("events:detail", args=[booking.pk])
    for user in (booker, approver, other_admin):
        client.force_login(user)
        detail = client.get(detail_url)
        assert detail.status_code == 200
        assert b"Delete booking" not in detail.content

    for user, can_view in ((approver, False), (other_admin, True)):
        client.force_login(user)
        assert (list_url.encode() in client.get(reverse("admin:index")).content) is can_view
        assert client.get(change_url).status_code == (200 if can_view else 403)
        assert client.post(delete_url, {"post": "yes"}).status_code == 403
        assert Booking.objects.filter(pk=booking.pk).exists()

    client.force_login(authorized)
    detail = client.get(detail_url)
    assert detail.status_code == 200
    assert f'href="{delete_url}">Delete booking</a>'.encode() in detail.content
    assert list_url.encode() in client.get(reverse("admin:index")).content
    details = client.get(change_url)
    assert details.status_code == 200
    assert delete_url.encode() in details.content
    confirm_delete = client.get(delete_url)
    assert confirm_delete.status_code == 200
    assert b"Approved Test Booking" in confirm_delete.content
    assert Booking.objects.filter(pk=booking.pk).exists()
    assert client.post(delete_url, {"post": "yes"}).status_code == 302
    assert not Booking.objects.filter(pk=booking.pk).exists()
    assert LogEntry.objects.filter(user=authorized, object_id=booking.pk, action_flag=DELETION).exists()
    assert AuditLog.objects.get(event_type="popup_admin_deleted").detail["brand"] == "Approved Test Booking"


@pytest.mark.django_db
def test_event_admin_monitoring_shows_requester_and_approver(client, scenario, django_user_model):
    booker, approver, week = scenario
    booking = submit(week, booker, "M5.1", {"brand": "Monitored Brand", "lease_id": "TEST-001"})
    confirm(booking, approver)
    activity = reverse("admin:events_booking_activity")
    booking_list = reverse("admin:events_booking_changelist")

    monitor = django_user_model.objects.create_user("event_admin", is_staff=True)
    monitor.groups.add(Group.objects.get(name="admin"))
    monitor.user_permissions.add(Permission.objects.get(content_type__app_label="events", codename="view_booking"))
    scope = VillageAccess.objects.create(user=monitor, villages=["SHV"])
    client.force_login(monitor)
    assert client.get(activity).status_code == 403
    assert client.get(booking_list).status_code == 403

    scope.villages = [POPUP_VILLAGE]
    scope.save(update_fields=["villages"])
    home = client.get(reverse("admin:index"))
    assert b"Event Management" in home.content
    assert b'href="/admin/#event-management"' in home.content
    assert b'id="event-management"' in home.content
    assert [card["value"] for card in home.context["rh_event_cards"]] == [0, 0, 1]
    listing = client.get(home.context["rh_event_cards"][2]["url"])
    assert listing.headers["Content-Language"] == "en" and listing.context["title"] == "Booking List"
    assert list(listing.context["cl"].result_list) == [booking]
    search = client.get(booking_list, {"q": "TEST-001"})
    assert list(search.context["cl"].result_list) == [booking]
    assert booker.username in search.content.decode() and approver.username in search.content.decode()
    log = client.get(activity)
    assert log.status_code == 200
    assert log.headers["Content-Language"] == "en"
    assert b"Activity Log" in log.content
    assert [(row["entry"].username, row["brand"]) for row in log.context["rows"]] == [
        (approver.username, booking.brand), (booker.username, booking.brand),
    ]
    filtered = client.get(activity, {"action": "popup_requested", "actor": booker.username})
    assert [row["entry"].event_type for row in filtered.context["rows"]] == ["popup_requested"]


@pytest.mark.django_db
def test_booking_and_combined_approval_through_pages(client, scenario):
    booker, approver, week = scenario
    calendar = reverse("events:calendar")
    assert client.get(calendar).status_code == 302
    assert client.login(username=booker.username, password="test-password-123")
    home = client.get(reverse("home"))
    assert home.context["show_maintain"] is True
    home_html = home.content.decode()
    assert home_html.count('class="module-card"') == 7
    assert home_html.index('class="nav-maintain"') < home_html.index('class="avatar"')
    assert 'title="test_booker">TE</summary>' in home_html
    landing = client.get(reverse("maintain"))
    assert landing.status_code == 200
    assert landing.content.count(b'class="mg-tag">Coming soon') == 7
    assert b"Brand Contacts" in landing.content
    url = reverse("events:request", args=[week.pk.isoformat(), "M5.1"])

    form_page = client.get(url)
    assert form_page.status_code == 200
    assert b'class="sc-table g-popup"' in form_page.content
    assert b'<dialog class="booking-dialog"' in form_page.content
    assert b'>Request a Pop-up booking</h2>' in form_page.content
    assert b'<option value="Demo Pine">' in form_page.content
    invalid = client.post(url, {"brand": "Outside Brand", "lease_id": "x" * 33, "units": "M5.1"})
    assert "lease_id" in invalid.context["form"].errors
    assert b'<dialog class="booking-dialog"' in invalid.content
    assert b'value="Outside Brand"' in invalid.content
    assert Booking.objects.count() == 0
    assert client.post(url, {"brand": "Outside Brand", "lease_id": "0007-A", "units": "M5.1"}).status_code == 302
    assert client.post(url, {"brand": "Demo Fern", "units": "M1.2"}).status_code == 302
    outside = Booking.objects.get(brand="Outside Brand")
    assert outside.lease_id == "0007-A"
    assert b"0007-A" in client.get(reverse("events:detail", args=[outside.pk])).content
    assert client.post(reverse("events:approve", args=[outside.pk])).status_code == 403

    client.logout()
    approver.first_name = "Demo"
    approver.last_name = "Approver"
    approver.save(update_fields=["first_name", "last_name"])
    assert client.login(username=approver.username, password="test-password-123")
    assert client.post(url, {"brand": "Demo Lake", "units": "M5.1+M5.2"}).status_code == 302
    lake = Booking.objects.get(brand="Demo Lake")
    approval = reverse("events:approve", args=[lake.pk])
    review = client.get(reverse("events:detail", args=[lake.pk]))
    combined_marker = f'data-combined-booking="{lake.pk}"'.encode()
    assert b'class="sc-table g-popup"' in review.content
    assert review.content.count(combined_marker) == 2
    assert review.content.count(b'class="booking-owner">Requested by Demo Approver</span>') == 2
    assert b'<dialog class="booking-dialog"' in review.content
    assert b'Confirm booking' in review.content
    assert client.get(approval).status_code == 405
    assert client.post(approval).status_code == 302
    lake.refresh_from_db()
    outside.refresh_from_db()
    assert lake.status == Booking.Status.CONFIRMED
    assert set(lake.units.values_list("code", flat=True)) == {"M5.1", "M5.2"}
    assert outside.status == Booking.Status.WAITLIST
    assert Booking.objects.get(brand="Demo Fern").status == Booking.Status.PENDING
    assert AuditLog.objects.filter(event_type="popup_confirmed").get().detail == {
        "waitlisted": [outside.pk], "brand": lake.brand, "slot": lake.slot_key,
    }
    assert client.post(approval).status_code == 302
    assert AuditLog.objects.filter(event_type="popup_confirmed").count() == 1
    response = client.post(url, {"brand": "Demo Fern", "units": "M5.2"})
    assert "already booked" in response.context["form"].errors["units"][0]

    contract = reverse("events:contract", args=[lake.pk])
    detail_url = reverse("events:detail", args=[lake.pk])
    assert b'class="btn primary" type="submit" name="signed" value="1">Mark contract as signed' in client.get(detail_url).content
    assert client.post(contract, {"signed": "1"}).status_code == 302
    lake.refresh_from_db()
    assert lake.contract_signed
    signed_detail = client.get(detail_url)
    assert signed_detail.status_code == 200
    assert b'class="btn contract-unsigned" type="submit" name="signed" value="0">Mark contract as unsigned' in signed_detail.content
    page = client.get(calendar)
    assert page.status_code == 200
    assert page.context["waitlist"].get().pk == outside.pk
    assert b"Contract signed" in page.content
    assert b'colspan="2"' in page.content
    assert b'class="sc-chip conf has-sign is-owned"' in page.content
    assert page.content.count(combined_marker) == 1
    assert b'class="booking-owner">Requested by Demo Approver</span>' in page.content
    assert b'class="booking-owner">Requested by test_booker</span>' in page.content.split(b'class="pool-list"')[1]
    assert page.content.count(f'href="{reverse("events:detail", args=[lake.pk])}"'.encode()) == 1
    assert b'aria-current="true">Pop-up approver' in page.content

    VillageAccess.objects.filter(user=approver).update(villages=["SHV"])
    assert client.get(calendar).status_code == 403


def add_week(week, offset):
    monday = week.pk + timedelta(weeks=offset)
    year, number, _ = monday.isocalendar()
    return BusinessCalendarWeek.objects.create(monday=monday, week_year=year, week_number=number)


@pytest.mark.django_db
@pytest.mark.parametrize("prefer_workbook", [False, True])
def test_import_workbook_preserves_live_slots_and_shows_history(client, scenario, tmp_path, prefer_workbook):
    booker, approver, _ = scenario
    occupied_date = date(2027, 1, 25)
    occupied_week, _ = BusinessCalendarWeek.objects.get_or_create(
        monday=occupied_date, defaults={"week_year": 2027, "week_number": 5},
    )
    original = submit(occupied_week, booker, "M5.1", {"brand": "Already confirmed"})
    confirm(original, approver)
    Booking.objects.filter(pk=original.pk).update(contract_signed=True)
    workbook = Workbook()
    workbook.remove(workbook.active)
    headers = ["Brand name", "Units", "Retail Manager", "Actual Sales", "Check in", "Check out", "Status"]
    for year, rows in {
        2025: [("Historic 2025", "M5.1", "Manager A", 1200, "12/23 6am", "12/29 11pm", None)],
        2026: [
            ("Historic 2026", "M5.2", "Manager B", 2300, "12/15 6am", "12/21 11pm", None),
            ("Other historical venue", "Yi Space", "Manager B", 3200, "12/15 6am", "12/21 11pm", None),
            ("Unclear dates", "M1.2", "Manager B", 700, "12/20 6am", "1/26 11pm", None),
        ],
        2027: [
            ("Two-week 2027", "M5.1 & M5.2", "Manager C", None, datetime(2027, 1, 12), datetime(2027, 1, 25), "confirmed"),
            ("Workbook clash", "M5.1", "Manager C", None, datetime(2027, 1, 26), datetime(2027, 2, 1), "confirmed"),
        ],
    }.items():
        sheet = workbook.create_sheet(f"{year} Calendar")
        sheet.append(headers)
        for row in rows:
            sheet.append(row)
    path = tmp_path / "calendar.xlsx"
    workbook.save(path)
    call_command("import_popup_workbook", path, prefer_workbook=prefer_workbook)
    assert Booking.objects.count() == 1
    original.refresh_from_db()
    assert original.status == Booking.Status.CONFIRMED
    call_command("import_popup_workbook", path, apply=True, prefer_workbook=prefer_workbook)
    call_command("import_popup_workbook", path, apply=True, prefer_workbook=prefer_workbook)
    assert Booking.objects.count() == 7
    original.refresh_from_db()
    clash = Booking.objects.get(brand="Workbook clash")
    if prefer_workbook:
        assert original.status == Booking.Status.WAITLIST
        assert original.requested_by == booker
        assert not original.contract_signed
        assert clash.status == Booking.Status.CONFIRMED
        audit = AuditLog.objects.get(event_type="popup_waitlisted_by_workbook", object_id=original.pk)
        assert audit.detail["previous_status"] == Booking.Status.CONFIRMED
        assert audit.detail["previously_signed"] is True
    else:
        assert original.status == Booking.Status.CONFIRMED
        assert original.contract_signed
        assert clash.status == Booking.Status.IMPORT_CONFLICT
    two_week = Booking.objects.get(brand="Two-week 2027")
    assert two_week.last_week == date(2027, 1, 18)
    second_week = BusinessCalendarWeek.objects.get(pk=two_week.last_week)
    with pytest.raises(SlotUnavailable, match="already booked"):
        submit(second_week, booker, "M5.2", {"brand": "Overlap in second week"})

    client.force_login(approver)
    page = client.get(reverse("events:calendar"), {"year": "2026"})
    rows = page.context["rows"]
    assert sum(r["week"].week_year == 2025 for r in rows) == 8
    assert sum(r["week"].week_year == 2027 for r in rows) == 8
    assert b"Historic 2025" in page.content and b"Two-week 2027" in page.content
    assert page.content.count(b"Two-week 2027") == 2
    assert b"Other historical venue" in page.content and b"Dates need confirmation" in page.content
    historic = Booking.objects.get(brand="Historic 2026")
    assert historic.import_data["actual_sales"] == 2300
    Booking.objects.filter(pk=historic.pk).update(sales_target=9500)
    history = client.get(reverse("events:calendar"), {"year": "2026"})
    assert b"Actual 2.3K" in history.content and b"9.5K" not in history.content
    detail = client.get(reverse("events:detail", args=[historic.pk]), {"year": "2026"})
    assert b"Actual sales (RMB)" in detail.content and b"Sales target (RMB)" not in detail.content
    assert client.get(reverse("events:edit", args=[historic.pk])).status_code == 403


@pytest.mark.django_db
@pytest.mark.parametrize("status", ["confirmed", "all"])
def test_calendar_download_includes_confirmed_history_in_selected_weeks_and_venues(client, scenario, status):
    booker, approver, week = scenario
    previous = add_week(week, -1)
    following = add_week(week, 1)
    for brand, start, end, venue in (
        ("History spanning selected week", previous, week, "M5.1"),
        ("History outside selected week", following, following, "M5.1"),
        ("History in another venue", week, week, "M5.2"),
    ):
        Booking.objects.create(
            brand=brand, week=start, last_week=end.pk, status=Booking.Status.HISTORICAL,
            requested_by=booker,
        ).units.create(code=venue)
    submit(week, booker, "M5.1", {"brand": "New request"})

    client.force_login(approver)
    path = reverse("events:download")
    filters = {"from_week": week.pk.isoformat(), "to_week": week.pk.isoformat(), "venues": ["M5.1"], "status": status}
    expected = [("History spanning selected week", "Historical")]
    if status == "all":
        expected.append(("New request", "TBC"))
    assert client.get(path, {**filters, "preview": "1"}).json() == {"bookings": len(expected), "waitlist": None}
    response = client.post(path, filters)
    assert response.status_code == 200
    with BytesIO(response.content) as content:
        workbook = load_workbook(content)
        rows = [(row[3], row[6]) for row in workbook.active.iter_rows(min_row=2, values_only=True)]
        assert rows == expected


@pytest.mark.django_db
def test_download_calendar_filters_and_optional_waitlist(client, scenario):
    booker, approver, week = scenario
    following = add_week(week, 1)
    outside_range = add_week(week, 2)
    check_in = datetime(2027, 2, 8, 9, 30, tzinfo=ZoneInfo("Asia/Shanghai"))
    combined = submit(week, booker, "M5.1+M5.2", {
        "brand": "=1+1", "lease_id": "0007", "check_in": check_in, "average_discount": 55, "sales_target": 0,
    })
    submit(week, booker, "M5.2", {"brand": "Waiting for two"})
    confirm(combined, approver)
    submit(following, booker, "M5.2", {"brand": "Pending in range"})
    submit(following, booker, "M1.2", {"brand": "Other venue"})
    submit(outside_range, booker, "M5.2", {"brand": "Outside the dates"})
    path = reverse("events:download")
    assert client.get(path).status_code == 302
    client.force_login(booker)
    assert f'href="{path}"'.encode() not in client.get(reverse("events:calendar")).content
    assert client.get(path).status_code == 403
    assert client.get(path, {"preview": "1"}).status_code == 403
    assert client.post(path).status_code == 403
    client.force_login(approver)
    assert f'href="{path}"'.encode() in client.get(reverse("events:calendar")).content
    options = client.get(path).content
    assert b"Download Excel" in options
    assert options.index(b"> M1.2</label>") < options.index(b"Include waitlist")
    base = {"from_week": week.pk.isoformat(), "to_week": following.pk.isoformat(), "venues": ["M5.2"], "status": "all"}
    filters = {**base, "include_waitlist": "on"}
    assert client.get(path, {**filters, "preview": "1"}).json() == {"bookings": 2, "waitlist": 1}
    assert client.get(path, {**filters, "preview": "1", "status": "confirmed"}).json() == {"bookings": 1, "waitlist": 1}
    assert client.get(path, {**filters, "preview": "1", "venues": []}).status_code == 400
    assert client.get(path, {**filters, "preview": "1", "from_week": following.pk, "to_week": week.pk}).status_code == 400
    assert client.get(path, {**filters, "preview": "1", "venues": ["invalid"]}).status_code == 400

    response = client.post(path, filters)
    assert response.status_code == 200
    assert response["Content-Disposition"].endswith('.xlsx"')
    workbook = load_workbook(BytesIO(response.content))
    assert workbook.sheetnames == ["Pop-up Calendar", "Waitlist"]
    calendar, waitlist = workbook.worksheets
    headings = {cell.value: cell.column for cell in calendar[1]}
    assert calendar.freeze_panes == "A2" and calendar.auto_filter.ref == calendar.dimensions
    assert [cell.value for cell in calendar["D"][1:]] == ["=1+1", "Pending in range"]
    assert calendar["D2"].data_type == "s"
    assert calendar["C2"].value == "M5.1 + M5.2"
    assert calendar.cell(2, headings["Lease ID"]).value == "0007"
    assert calendar.cell(2, headings["Requested by"]).value == booker.username
    assert calendar.cell(2, headings["Sales target (RMB)"]).value == 0
    assert calendar.cell(2, headings["Average discount"]).value == 0.55
    assert calendar.cell(2, headings["Check-in (China time)"]).value == check_in.replace(tzinfo=None)
    assert calendar.cell(2, headings["Contract signed"]).value == "No"
    assert calendar.cell(3, headings["Contract signed"]).value is None
    assert waitlist["D2"].value == "Waiting for two"
    assert waitlist["G2"].value == "Waitlist"
    assert AuditLog.objects.get(event_type="popup_calendar_export").detail["waitlist"] == 1

    response = client.post(path, {**base, "venues": ["M5.1", "M5.2"], "status": "confirmed"})
    workbook = load_workbook(BytesIO(response.content))
    assert workbook.sheetnames == ["Pop-up Calendar"]
    assert workbook.active.max_row == 2  # Combined venue appears once when both units match.

    VillageAccess.objects.filter(user=approver).update(villages=["SHV"])
    assert client.get(path, {**filters, "preview": "1"}).status_code == 403
    assert client.post(path, filters).status_code == 403


@pytest.mark.django_db
@pytest.mark.parametrize("as_approver", [False, True])
def test_waitlist_resubmission_through_calendar(client, scenario, as_approver):
    booker, approver, week = scenario
    destination = add_week(week, 1)
    past = add_week(week, -1)
    check_in = timezone.now()
    proposal = submit(week, booker, "M5.1", {
        "brand": "Outside Brand", "lease_id": "0007-A", "check_in": check_in,
    })
    confirm(submit(week, approver, "M5.1", {"brand": "Winner"}), approver)
    competing = submit(destination, booker, "M1.2", {"brand": "Pending competitor"})
    confirm(submit(destination, approver, "M5.2", {"brand": "Confirmed occupant"}), approver)

    actor = approver if as_approver else booker
    client.force_login(actor)
    route = reverse("events:resubmit", args=[proposal.pk])
    calendar = reverse("events:calendar")
    calendar_html = client.get(calendar).content
    assert f'data-resubmit-url="{route}"'.encode() in calendar_html
    assert b"Choose slot" not in calendar_html
    assert (b'class="pool-chip is-owned"' in calendar_html) == (not as_approver)
    assert client.get(route).status_code == 405
    locked = client.post(route, {"week": destination.pk.isoformat(), "unit": "M5.2"}, follow=True)
    assert b"already booked" in locked.content
    expired = client.post(route, {"week": past.pk.isoformat(), "unit": "M1.2"}, follow=True)
    assert b"Choose a current or future calendar slot" in expired.content
    proposal.refresh_from_db()
    assert proposal.status == Booking.Status.WAITLIST
    assert proposal.week_id == week.pk

    target = {
        "week": destination.pk.isoformat(), "unit": "M1.2",
        "source_slot": proposal.slot_key, "source_status": Booking.Status.WAITLIST,
    }
    moved = client.post(route, target, follow=True)
    assert b"Outside Brand was resubmitted for approval" in moved.content
    assert f'data-resubmit-url="{route}"'.encode() in moved.content
    assert b'data-source-status="tbc"' in moved.content
    proposal.refresh_from_db()
    competing.refresh_from_db()
    assert proposal.week_id == destination.pk
    assert proposal.unit_label == "M1.2"
    assert proposal.status == competing.status == Booking.Status.PENDING
    assert proposal.lease_id == "0007-A"
    assert proposal.requested_by == booker
    assert proposal.reviewed_by is None and proposal.reviewed_at is None
    assert proposal.check_in == check_in + timedelta(weeks=1)
    replay = client.post(route, target, follow=True)
    assert b"This proposal has moved" in replay.content
    audit = AuditLog.objects.get(event_type="popup_resubmitted")
    assert audit.detail == {
        "from_week": week.pk.isoformat(), "from_units": ["M5.1"],
        "to_week": destination.pk.isoformat(), "to_units": ["M1.2"],
        "brand": proposal.brand, "slot": proposal.slot_key,
    }

    client.force_login(approver)
    approval = reverse("events:approve", args=[proposal.pk])
    stale = client.post(approval, {"slot": f"{week.pk} M5.1"}, follow=True)
    assert b"Review its new slot before confirming" in stale.content
    proposal.refresh_from_db()
    assert proposal.status == Booking.Status.PENDING
    assert client.post(approval, {"slot": proposal.slot_key}).status_code == 302
    competing.refresh_from_db()
    assert competing.status == Booking.Status.WAITLIST


@pytest.mark.django_db
def test_pending_moves_and_waitlist_ownership(client, scenario):
    booker, approver, week = scenario
    destination = add_week(week, 1)
    own = submit(week, booker, "M5.1+M5.2", {"brand": "Own pending"})
    other = submit(week, approver, "M5.1", {"brand": "Other pending"})
    waiting = submit(week, approver, "M1.2", {"brand": "Other waitlisted"})
    winner = submit(week, approver, "M1.2", {"brand": "Confirmed"})
    confirm(winner, approver)
    locked = submit(destination, approver, "M5.2", {"brand": "Confirmed destination"})
    confirm(locked, approver)

    def route(booking):
        return reverse("events:resubmit", args=[booking.pk])

    client.force_login(booker)
    html = client.get(reverse("events:calendar")).content
    assert html.count(f'data-resubmit-url="{route(own)}"'.encode()) == 2
    assert html.count(b'class="sc-chip tbc is-owned"') == 2
    for booking in (other, waiting, winner):
        assert f'data-resubmit-url="{route(booking)}"'.encode() not in html
    target = {"week": destination.pk.isoformat(), "unit": "M5.1"}
    for booking in (other, waiting):
        assert client.post(route(booking), target).status_code == 403
        booking.refresh_from_db()
        assert booking.week_id == week.pk
    occupied = client.post(route(own), target, follow=True)
    assert b"already booked" in occupied.content
    free = add_week(week, 2)
    moved = client.post(route(own), {**target, "week": free.pk.isoformat()}, follow=True)
    assert moved.status_code == 200
    assert b"was moved and is pending approval" not in moved.content
    own.refresh_from_db()
    assert own.week_id == free.pk
    assert own.unit_label == "M5.1 + M5.2"
    assert own.requested_by == booker

    client.force_login(approver)
    html = client.get(reverse("events:calendar")).content
    assert f'data-resubmit-url="{route(own)}"'.encode() in html
    assert client.post(route(own), {**target, "week": week.pk.isoformat()}).status_code == 302
    own.refresh_from_db()
    assert own.week_id == week.pk
    assert own.requested_by == booker
    assert AuditLog.objects.filter(event_type="popup_moved", object_id=own.pk).count() == 2
    rejected = client.post(route(winner), target, follow=True)
    assert b"Only pending and waitlisted proposals can be moved" in rejected.content
    winner.refresh_from_db()
    assert winner.week_id == week.pk
    assert winner.status == Booking.Status.CONFIRMED


@pytest.mark.django_db
def test_combined_waitlist_resubmission_requires_both_units(client, scenario):
    booker, approver, week = scenario
    partially_occupied = add_week(week, 1)
    destination = add_week(week, 2)
    proposal = submit(week, booker, "M5.1+M5.2", {"brand": "Combined proposal"})
    confirm(submit(week, approver, "M5.2", {"brand": "Winner"}), approver)
    confirm(submit(partially_occupied, approver, "M5.2", {"brand": "Confirmed occupant"}), approver)
    client.force_login(booker)
    route = reverse("events:resubmit", args=[proposal.pk])
    incompatible = client.post(route, {"week": destination.pk.isoformat(), "unit": "M1.2"}, follow=True)
    assert b"needs both M5.1 and M5.2" in incompatible.content
    occupied = client.post(route, {"week": partially_occupied.pk.isoformat(), "unit": "M5.1"}, follow=True)
    assert b"already booked" in occupied.content
    assert client.post(route, {"week": destination.pk.isoformat(), "unit": "M5.2"}).status_code == 302
    proposal.refresh_from_db()
    assert proposal.week_id == destination.pk
    assert proposal.unit_label == "M5.1 + M5.2"
    assert proposal.status == Booking.Status.PENDING


@pytest.mark.django_db
def test_merchandise_upload_is_attached_to_booking(client, scenario, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    booker, approver, week = scenario
    client.force_login(booker)
    route = reverse("events:request", args=[week.pk.isoformat(), "M5.1"])
    page = client.get(route)
    assert b'enctype="multipart/form-data"' in page.content
    assert b"<legend>Other Information</legend>" in page.content

    workbook = Workbook()
    workbook.active.append(["SKU", "Quantity"])
    workbook.active.append(["ITEM-01", 10])
    stream = BytesIO()
    workbook.save(stream)
    contents = stream.getvalue()
    fields = {"brand": "Merchandise Test", "units": "M5.1", "vinyl": "on", "furniture": "on"}
    wrong_type = client.post(route, {
        **fields, "merchandise_file": SimpleUploadedFile("stock.csv", b"sku,quantity"),
    })
    assert "Excel file in .xlsx or .xls format" in wrong_type.context["form"].errors["merchandise_file"][0]
    renamed = client.post(route, {**fields, "merchandise_file": SimpleUploadedFile("stock.xlsx", b"not a workbook")})
    assert "valid Excel workbook" in renamed.context["form"].errors["merchandise_file"][0]
    at_limit = SimpleUploadedFile("stock.xlsx", contents)
    at_limit.size = MERCHANDISE_MAX_BYTES
    form = BookingForm(fields, {"merchandise_file": at_limit})
    assert "smaller than 50 MB" in form.errors["merchandise_file"][0]
    assert not Booking.objects.exists()

    upload = SimpleUploadedFile("Stock June.xlsx", contents)
    assert client.post(route, {**fields, "merchandise_file": upload}).status_code == 302
    booking = Booking.objects.get()
    assert booking.merchandise_filename == "Stock June.xlsx"
    assert booking.vinyl and booking.furniture and not booking.part_time_support
    with booking.merchandise_file.open("rb") as saved_file:
        assert saved_file.read() == contents

    download = reverse("events:merchandise", args=[booking.pk])
    client.force_login(approver)
    detail = client.get(reverse("events:detail", args=[booking.pk]))
    assert b"Stock June.xlsx" in detail.content
    file_response = client.get(download)
    assert file_response["Content-Disposition"] == 'attachment; filename="Stock June.xlsx"'
    assert b"".join(file_response.streaming_content) == contents
    assert AuditLog.objects.get(event_type="popup_merchandise_downloaded").username == approver.username
    VillageAccess.objects.filter(user=approver).update(villages=["SHV"])
    assert client.get(download).status_code == 403
    client.logout()
    assert client.get(download).status_code == 302


@pytest.mark.django_db
def test_approver_can_waitlist_and_delete_pending_request_with_role_and_status_guards(client, scenario):
    booker, approver, week = scenario
    pending = submit(week, booker, "M5.1", {"brand": "Move to waitlist"})
    confirmed = submit(week, booker, "M5.2", {"brand": "Keep booked"})
    confirm(confirmed, approver)
    calendar_url = reverse("events:calendar")
    waitlist_url = reverse("events:waitlist", args=[pending.pk])
    delete_url = reverse("events:delete_waitlisted", args=[pending.pk])
    detail_url = reverse("events:detail", args=[pending.pk])
    client.force_login(booker)
    assert b"data-waitlist-target" not in client.get(calendar_url).content
    assert client.post(waitlist_url, {"source_slot": pending.slot_key}).status_code == 403
    assert client.post(delete_url).status_code == 403

    client.force_login(approver)
    calendar = client.get(calendar_url).content
    assert b"data-waitlist-target" in calendar
    assert f'data-waitlist-url="{waitlist_url}"'.encode() in calendar
    assert client.get(waitlist_url).status_code == 405
    assert client.post(delete_url).status_code == 302
    assert client.post(waitlist_url, {"source_slot": "stale slot"}).status_code == 302
    pending.refresh_from_db()
    assert pending.status == Booking.Status.PENDING
    locked = reverse("events:waitlist", args=[confirmed.pk])
    assert client.post(locked, {"source_slot": confirmed.slot_key}).status_code == 302
    confirmed.refresh_from_db()
    assert confirmed.status == Booking.Status.CONFIRMED

    assert client.post(waitlist_url, {"source_slot": pending.slot_key}).status_code == 302
    pending.refresh_from_db()
    assert pending.status == Booking.Status.WAITLIST and pending.reviewed_by == approver
    assert pending.requested_by == booker and pending.week == week
    assert AuditLog.objects.get(event_type="popup_waitlisted", object_id=pending.pk).username == approver.username

    client.force_login(booker)
    assert b"Delete booking" not in client.get(detail_url).content
    assert client.post(delete_url).status_code == 403
    client.force_login(approver)
    assert b"Delete booking" in client.get(detail_url).content
    assert b"Confirm deletion" in client.get(detail_url, {"delete": "1"}).content
    assert client.get(delete_url).status_code == 405
    assert Booking.objects.filter(pk=pending.pk).exists()
    assert client.post(delete_url).status_code == 302
    assert not Booking.objects.filter(pk=pending.pk).exists()
    assert AuditLog.objects.get(event_type="popup_waitlist_deleted", object_id=pending.pk).username == approver.username


@pytest.mark.django_db
def test_booking_edit_permissions_and_attachment(client, scenario, settings, tmp_path, django_capture_on_commit_callbacks):
    settings.MEDIA_ROOT = tmp_path
    booker, approver, week = scenario
    other = get_user_model().objects.create_user("other_booker")
    other.user_permissions.set(booker.user_permissions.all())
    VillageAccess.objects.create(user=other, villages=[POPUP_VILLAGE])
    workbook = Workbook()
    workbook.active.append(["SKU", "Stock"])
    stream = BytesIO()
    workbook.save(stream)
    contents = stream.getvalue()
    booking = submit(week, booker, "M5.1+M5.2", {"brand": "Editable Brand"}, merchandise_file=SimpleUploadedFile("original.xlsx", contents))
    original_file = booking.merchandise_file.path
    detail_url = reverse("events:detail", args=[booking.pk])
    edit_url = reverse("events:edit", args=[booking.pk])

    client.force_login(booker)
    assert b"Edit booking" in client.get(detail_url).content
    edit_page = client.get(edit_url)
    assert b"Edit Pop-up booking" in edit_page.content
    assert b"original.xlsx" in edit_page.content
    assert "units" not in edit_page.context["form"].fields
    owner_data = {
        "revision": edit_page.context["form"]["revision"].value(), "brand": "Editable Brand",
        "notes": "Missing information added", "footfall_target": "120",
        "check_in": f"{week.pk.isoformat()}T09:30",
        "units": "M1.2", "status": "confirmed", "requested_by": other.pk,
    }

    client.force_login(other)
    assert b"Edit booking" not in client.get(detail_url).content
    assert client.get(edit_url).status_code == 403
    assert client.post(edit_url, owner_data).status_code == 403

    client.force_login(booker)
    assert client.post(edit_url, owner_data).url == detail_url
    booking.refresh_from_db()
    assert booking.notes == "Missing information added" and booking.footfall_target == 120
    assert booking.week_id == week.pk and booking.unit_label == "M5.1 + M5.2"
    assert booking.requested_by_id == booker.pk and booking.status == Booking.Status.PENDING
    assert booking.merchandise_file.path == original_file
    assert b"value=\"" + f"{week.pk.isoformat()}T09:30:00".encode() + b"\"" in client.get(edit_url).content
    stale = client.post(edit_url, {**owner_data, "notes": "Stale edit"})
    assert b"This booking changed while you were editing it" in stale.content
    booking.refresh_from_db()
    assert booking.notes == "Missing information added"

    confirm(booking, approver)
    client.force_login(approver)
    assert client.post(reverse("events:contract", args=[booking.pk]), {"signed": "1"}).status_code == 302
    assert b"Edit booking" in client.get(detail_url).content
    revision = client.get(edit_url).context["form"]["revision"].value()
    approver_data = {**owner_data, "revision": revision, "notes": "Approver update"}
    invalid = client.post(edit_url, {**approver_data, "merchandise_file": SimpleUploadedFile("incorrect.xlsx", b"bad file")})
    assert "merchandise_file" in invalid.context["form"].errors
    booking.refresh_from_db()
    assert booking.merchandise_file.path == original_file
    with django_capture_on_commit_callbacks(execute=True):
        saved = client.post(edit_url, {**approver_data, "merchandise_file": SimpleUploadedFile("replacement.xlsx", contents)})
    assert saved.url == detail_url
    booking.refresh_from_db()
    assert booking.contract_signed and booking.status == Booking.Status.CONFIRMED
    assert booking.notes == "Approver update" and booking.requested_by_id == booker.pk
    assert booking.merchandise_filename == "replacement.xlsx"
    assert not (tmp_path / original_file).exists()
    assert (tmp_path / booking.merchandise_file.name).read_bytes() == contents
    assert AuditLog.objects.filter(event_type="popup_edited", object_id=booking.pk).count() == 2


@pytest.mark.django_db
def test_booking_merchandise_fields_validate_save_display_and_edit(client, scenario):
    booker, approver, week = scenario
    client.force_login(booker)
    request_url = reverse("events:request", args=[week.pk.isoformat(), "M5.1"])
    form_page = client.get(request_url)
    assert b"Lease ID (filling if it exists)" in form_page.content
    for split in ("Category", "Gender", "Discount", "Season"):
        assert split.encode() in form_page.content
    details = {
        "brand": "Breakdown sample", "units": "M5.1", "estimated_sell_through": "46.25",
        "extra_promotion": "Buy two, save more", "discount_range_low": "30", "discount_range_high": "70",
        "merchandise_breakdown": json.dumps([
            {"split": "category", "rows": [{"group": "RTW", "stock": "15686", "stock_pct": "46.2", "skus": "483", "aur": "366.50"}]},
            {"split": "season", "rows": [{"group": "Spring", "stock": "0"}, {"group": ""}]},
        ]),
    }
    invalid = client.post(request_url, {**details, "discount_range_low": "71", "estimated_sell_through": "101"})
    assert set(invalid.context["form"].errors) == {"discount_range", "estimated_sell_through"}
    assert b"RTW" in invalid.content
    incomplete = client.post(request_url, {**details, "discount_range_high": ""})
    assert "discount_range" in incomplete.context["form"].errors
    bad_breakdown = json.dumps([{"split": "gender", "rows": [{"group": "Women", "stock_pct": "101"}]}])
    invalid = client.post(request_url, {**details, "merchandise_breakdown": bad_breakdown})
    assert "merchandise_breakdown" in invalid.context["form"].errors
    assert not Booking.objects.exists()

    assert client.post(request_url, details).status_code == 302
    booking = Booking.objects.get()
    assert booking.estimated_sell_through == Decimal("46.25")
    assert booking.extra_promotion == "Buy two, save more"
    assert booking.discount_range == "30%–70% off"
    assert booking.merchandise_breakdown[0]["rows"][0] == {
        "group": "RTW", "stock": 15686, "stock_pct": "46.20", "skus": 483, "aur": "366.50",
    }
    assert len(booking.merchandise_breakdown[1]["rows"]) == 1

    client.force_login(approver)
    detail = client.get(reverse("events:detail", args=[booking.pk]))
    assert b"Buy two, save more" in detail.content and b"RTW" in detail.content
    edit = reverse("events:edit", args=[booking.pk])
    page = client.get(edit)
    assert b'name="discount_range_low" value="30"' in page.content
    revision = page.context["form"]["revision"].value()
    update = {**details, "revision": revision, "merchandise_breakdown": "[]", "extra_promotion": "New offer"}
    assert client.post(edit, update).status_code == 302
    booking.refresh_from_db()
    assert booking.extra_promotion == "New offer" and booking.merchandise_breakdown == []
    assert booking.discount_range == "30%–70% off"

    Booking.objects.filter(pk=booking.pk).update(discount_range="Up to 70% off")
    page = client.get(edit)
    assert b"Existing range: Up to 70% off" in page.content
    assert client.post(edit, {"brand": booking.brand, "revision": page.context["form"]["revision"].value()}).status_code == 302
    booking.refresh_from_db()
    assert booking.discount_range == "Up to 70% off"


@pytest.mark.django_db
def test_failed_booking_submission_removes_saved_attachment(scenario, settings, tmp_path, monkeypatch):
    settings.MEDIA_ROOT = tmp_path
    booker, _, week = scenario

    def fail_audit(*args, **kwargs):
        raise RuntimeError("Audit unavailable")

    monkeypatch.setattr("apps.events.services.booking_audit", fail_audit)
    with pytest.raises(RuntimeError, match="Audit unavailable"):
        submit(
            week, booker, "M5.1", {"brand": "Merchandise Test"},
            merchandise_file=SimpleUploadedFile("stock.xlsx", b"already validated"),
        )
    assert not Booking.objects.exists()
    assert not list(tmp_path.rglob("*.xlsx"))


class ConcurrentApprovalTest(TransactionTestCase):
    def _fixture_teardown(self):
        # Django's MySQL flush uses TRUNCATE when resetting sequences. This clears the
        # test schema without DELETE against the existing append-only audit trigger.
        call_command("flush", verbosity=0, interactive=False, reset_sequences=True)

    def test_concurrent_combined_and_single_approvals_cannot_overlap(self):
        if connection.vendor != "mysql":
            self.skipTest("The concurrency check requires MySQL row locking.")
        booker, approver, week = create_scenario(get_user_model())
        combined = submit(week, booker, "M5.1+M5.2", {"brand": "Demo Lake"})
        single = submit(week, booker, "M5.2", {"brand": "Demo Pine"})
        barrier = Barrier(2, timeout=10)

        def approve_at_the_same_time(pk):
            try:
                booking = Booking.objects.get(pk=pk)
                barrier.wait()
                confirm(booking, approver)
                return True
            except SlotUnavailable:
                return False
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(approve_at_the_same_time, [combined.pk, single.pk]))
        assert sorted(outcomes) == [False, True]
        assert Booking.objects.filter(status=Booking.Status.CONFIRMED).count() == 1
        assert Booking.objects.filter(status=Booking.Status.WAITLIST).count() == 1
        assert AuditLog.objects.filter(event_type="popup_confirmed").count() == 1
