import re
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from openpyxl import load_workbook
from openpyxl.utils.datetime import from_excel

from apps.events.models import Booking, BookingUnit, UNIT_SELECTIONS, occupying_weeks
from apps.events.services import booking_audit
from apps.stores.models import BusinessCalendarWeek


CHINA = ZoneInfo("Asia/Shanghai")
WEEK = timedelta(weeks=1)
DATE_PATTERN = re.compile(r"(\d{1,2})/(\d{1,2})\s+(\d{1,2})(?::(\d{2}))?\s*([ap]m)", re.I)
SHEET_PATTERN = re.compile(r"(20\d{2}) Calendar")
ARCHIVE_YEARS = (2025, 2026)
ACTIVE_YEAR = 2027
IMPORT_USER = "calendar_workbook_import"
NUMBERS = {
    "Sales target (RMB)": "sales_target", "Footfall target": "footfall_target",
    "Total stock (pcs)": "stock", "Stock value after discount (RMB)": "stock_value",
}
OPTIONS = {"Vinyl needed": "vinyl", "Support PT needed": "part_time_support", "Furniture moving needed": "furniture"}


@dataclass
class WorkbookRow:
    key: str
    monday: date
    last: date
    units: tuple
    status: str
    fields: dict
    source: dict


def monday(day):
    return day - timedelta(days=day.weekday())


def parse_timestamp(value, year, epoch):
    if isinstance(value, int):
        value = from_excel(value, epoch)
    if isinstance(value, datetime):
        return value.replace(tzinfo=CHINA)
    match = DATE_PATTERN.fullmatch(str(value).strip())
    if not match:
        raise ValueError(f"Unsupported date {value!r}")
    month, day, hour, minute, end = match.groups()
    hour = int(hour)
    if not 1 <= hour <= 12:
        raise ValueError(f"Unsupported hour in {value!r}")
    return datetime.combine(
        date(year, int(month), int(day)), time(hour % 12 + 12 * (end.lower() == "pm"), int(minute or 0)), CHINA,
    )


def workbook_row(year, row_number, row, epoch):
    brand = str(row["Brand name"]).strip()
    venue = str(row["Units"]).strip()
    selection = re.sub(r"\s+", "", venue.upper()).replace("&", "+")
    units = UNIT_SELECTIONS.get(selection, ())
    if year == ACTIVE_YEAR and not units:
        raise ValueError(f"Unsupported live venue {venue!r}")

    check_out = parse_timestamp(row["Check out"], year, epoch)
    check_in = parse_timestamp(row["Check in"], year, epoch)
    if isinstance(row["Check in"], str) and check_in.month == 12 and check_out.month == 1:
        check_in = check_in.replace(year=year - 1)
    bad_dates = check_in >= check_out or check_out - check_in > timedelta(days=21)
    if bad_dates and year == ACTIVE_YEAR:
        raise ValueError("Check-in and check-out must be confirmed before importing this live booking")
    first = monday(check_in.date())
    # A Monday checkout belongs to the week that just ended in this Tuesday–Monday workbook.
    last = monday(check_out.date() - timedelta(days=1))
    if bad_dates:
        first = last

    source = {
        "year": year, "row": row_number, "venue": venue,
        "manager": str(row.get("Retail Manager") or "").strip(),
        "actual_sales": row.get("Actual Sales"),
        "date_review": bad_dates,
        "raw_check_in": str(row["Check in"]), "raw_check_out": str(row["Check out"]),
    }
    if year == ACTIVE_YEAR and str(row.get("Status") or "").strip().casefold() != "confirmed":
        raise ValueError("Expected a confirmed booking on the live calendar tab")
    fields = {
        "brand": brand, "lease_id": str(row.get("Lease ID") or "").strip(),
        "discount_range": str(row.get("Discount range") or "").strip(),
        "check_in": None if bad_dates else check_in,
        "check_out": check_out,
    }
    for column, field in NUMBERS.items():
        fields[field] = row.get(column)
    comments = []
    discount = row.get("Average discount (%)")
    if discount is not None:
        match = re.match(r"(\d{1,3}(?:\.\d+)?)\s*%\s*(?:off)?", str(discount), re.I)
        if not match or Decimal(match[1]) > 100:
            raise ValueError(f"Unsupported average discount {discount!r}")
        rate = Decimal(match[1])
        if rate == int(rate):
            fields["average_discount"] = int(rate)
        else:
            source["average_discount_text"] = str(discount)
        if str(discount)[match.end():].strip():
            comments.append(f"Average discount in workbook: {discount}")
    for column, field in OPTIONS.items():
        value = str(row.get(column) or "").strip()
        if value.casefold() in {"yes", "no"}:
            fields[field] = value.casefold() == "yes"
        elif value:
            comments.append(f"{column}: {value}")
    source["comment"] = ". ".join(comments)
    status = Booking.Status.CONFIRMED if year == ACTIVE_YEAR else Booking.Status.HISTORICAL
    return WorkbookRow(f"popup-calendar-{year}-row-{row_number}", first, max(first, last), units, status, fields, source)


def read_workbook(path):
    workbook = load_workbook(path, data_only=True, read_only=True)
    try:
        parsed = []
        for sheet in workbook:
            match = SHEET_PATTERN.fullmatch(sheet.title)
            if not match or int(match[1]) not in (*ARCHIVE_YEARS, ACTIVE_YEAR):
                raise CommandError(f"Unexpected workbook tab: {sheet.title}")
            year = int(match[1])
            rows = sheet.values
            headers = [str(value).splitlines()[0].strip() for value in next(rows)]
            for row_number, values in enumerate(rows, 2):
                if not any(value is not None for value in values):
                    continue
                try:
                    parsed.append(workbook_row(year, row_number, dict(zip(headers, values)), workbook.epoch))
                except (KeyError, TypeError, ValueError) as error:
                    raise CommandError(f"{sheet.title}, row {row_number}: {error}") from error
        return parsed
    finally:
        workbook.close()


def add_calendar_weeks(rows):
    first = min(monday(date(year, 1, 4)) for year in ARCHIVE_YEARS) - 8 * WEEK
    last = max(monday(date(year, 1, 4)) for year in ARCHIVE_YEARS) + 60 * WEEK
    first = min(first, *(row.monday for row in rows))
    last = max(last, *(row.last for row in rows))
    existing = set(BusinessCalendarWeek.objects.filter(pk__range=(first, last)).values_list("pk", flat=True))
    missing = []
    for offset in range(0, (last - first).days + 1, 7):
        day = first + timedelta(days=offset)
        if day not in existing:
            year, week, _ = day.isocalendar()
            missing.append(BusinessCalendarWeek(monday=day, week_year=year, week_number=week))
    BusinessCalendarWeek.objects.bulk_create(missing, ignore_conflicts=True)


def plan_live_row(row):
    matches = (Booking.objects.filter(week_id=row.monday, brand__iexact=row.fields["brand"],
               status__in=(Booking.Status.PENDING, Booking.Status.CONFIRMED), import_key__isnull=True)
               .prefetch_related("units"))
    matching = next((booking for booking in matches if set(booking.units.values_list("code", flat=True)) == set(row.units)
                     and (booking.last_week or booking.week_id) == row.last), None)
    conflicts = Booking.objects.filter(
        occupying_weeks(row.monday, row.last), status=Booking.Status.CONFIRMED, units__code__in=row.units,
    ).exclude(pk=matching.pk if matching else None)
    return matching, conflicts.exists()


def workbook_priority_conflicts(row):
    return list(Booking.objects.filter(
        occupying_weeks(row.monday, row.last), units__code__in=row.units,
        status__in=(Booking.Status.CONFIRMED, Booking.Status.PENDING),
    ).distinct().order_by("pk"))


def park_existing_booking(booking, row, importer):
    booking_audit(
        "popup_waitlisted_by_workbook", booking, importer, source=row.key,
        previous_status=booking.status, previously_signed=booking.contract_signed,
    )
    booking.status = Booking.Status.WAITLIST
    booking.contract_signed = False
    booking.save(update_fields=["status", "contract_signed"])


class Command(BaseCommand):
    help = "Preview or import the 2025–2027 Pop-up Calendar Collection workbook."

    def add_arguments(self, parser):
        parser.add_argument("workbook", type=Path)
        parser.add_argument("--apply", action="store_true", help="Write the previewed changes to this database.")
        parser.add_argument(
            "--prefer-workbook", action="store_true",
            help="Give confirmed workbook rows priority and preserve overlapping existing proposals on the waitlist.",
        )

    @transaction.atomic
    def handle(self, *args, workbook, apply, prefer_workbook, **options):
        rows = read_workbook(workbook)
        if not rows:
            raise CommandError("The workbook has no booking rows.")
        importer = None
        if apply:
            add_calendar_weeks(rows)
            live_weeks = {day for row in rows if row.source["year"] == ACTIVE_YEAR
                          for day in (row.monday + offset * WEEK for offset in range((row.last - row.monday).days // 7 + 1))}
            list(BusinessCalendarWeek.objects.select_for_update().filter(pk__in=live_weeks).order_by("pk"))
            importer, created = get_user_model().objects.get_or_create(username=IMPORT_USER, defaults={"is_active": False})
            if importer.is_active:
                raise CommandError("The workbook import account must be inactive.")
            if created:
                importer.set_unusable_password()
                importer.save(update_fields=["password"])

        counts = Counter()
        claimed_slots = set()
        displaced_ids = set()
        for row in rows:
            year = row.source["year"]
            if Booking.objects.filter(import_key=row.key).exists():
                counts[year, "already imported"] += 1
                continue
            existing = None
            displaced = []
            status = row.status
            if year == ACTIVE_YEAR:
                if prefer_workbook:
                    slots = {
                        (row.monday + offset * WEEK, unit)
                        for offset in range((row.last - row.monday).days // 7 + 1)
                        for unit in row.units
                    }
                    overlaps = workbook_priority_conflicts(row)
                    conflict = bool(slots & claimed_slots) or any(booking.import_key for booking in overlaps)
                    if not conflict:
                        claimed_slots.update(slots)
                        displaced = [booking for booking in overlaps if booking.pk not in displaced_ids]
                        displaced_ids.update(booking.pk for booking in displaced)
                else:
                    existing, conflict = plan_live_row(row)
                if conflict:
                    existing = None
                    status = Booking.Status.IMPORT_CONFLICT
                    conflict_note = "An existing confirmed booking overlaps this row. Review both records."
                    row.source["comment"] = " ".join(filter(None, (conflict_note, row.source["comment"])))
                    self.stdout.write(f"Conflict: {row.fields['brand']}, {row.source['venue']}, {row.monday} to {row.last}")
            for booking in displaced:
                self.stdout.write(
                    f"Workbook priority: {row.fields['brand']} ({row.source['venue']}) keeps the slot. "
                    f"Waitlist #{booking.pk} {booking.brand} ({booking.unit_label}, {booking.week_id}; was {booking.get_status_display()})."
                )
                counts[year, "existing bookings moved to waitlist"] += 1
                if apply:
                    park_existing_booking(booking, row, importer)
            if row.source["date_review"]:
                self.stdout.write(f"Dates to confirm: {year} row {row.source['row']} ({row.source['raw_check_in']} to {row.source['raw_check_out']})")
            counts[year, status.label] += 1
            if not apply:
                continue
            last_week = row.last if row.last != row.monday else None
            if existing:
                for name, value in row.fields.items():
                    if value not in (None, ""):
                        setattr(existing, name, value)
                existing.status = status
                existing.import_key = row.key
                existing.import_data = row.source
                existing.save()
            else:
                booking = Booking.objects.create(
                    week_id=row.monday, last_week=last_week, status=status, requested_by=importer,
                    import_key=row.key, import_data=row.source, **row.fields,
                )
                BookingUnit.objects.bulk_create([BookingUnit(booking=booking, code=unit) for unit in row.units])
        for (year, outcome), count in sorted(counts.items()):
            self.stdout.write(f"{year} {outcome}: {count}")
        self.stdout.write("Import applied." if apply else "Preview only. No database changes.")
