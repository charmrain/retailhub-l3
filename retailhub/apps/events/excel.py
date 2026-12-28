from datetime import timedelta
from io import BytesIO
from zoneinfo import ZoneInfo

from django.utils import timezone
from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .models import Booking, Unit


XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
INTEGER = "#,##0"
DATE_AND_TIME = "yyyy-mm-dd hh:mm"
CHINA_TIME = ZoneInfo("Asia/Shanghai")
COLUMNS = (
    ("Week", 17, None), ("Dates", 16, None), ("Venue", 17, None),
    ("Brand", 30, None), ("Lease ID", 19, None), ("Requested by", 26, None),
    ("Status", 15, None), ("Contract signed", 16, None),
    ("Sales target (RMB)", 20, INTEGER), ("Footfall target", 16, INTEGER),
    ("Inventory (pcs)", 16, INTEGER), ("Stock value after discount (RMB)", 23, INTEGER),
    ("Discount range", 24, None), ("Average discount", 18, "0%"),
    ("Check-in (China time)", 24, DATE_AND_TIME), ("Check-out (China time)", 24, DATE_AND_TIME),
    ("Merchandise filename", 27, None), ("Vinyl needed", 16, None),
    ("Support PT needed", 19, None), ("Furniture moving needed", 23, None),
    ("Other information", 42, None),
)
VENUE_ORDER = {unit: index for index, unit in enumerate(Unit.values)}


def excel_time(value):
    return timezone.localtime(value, CHINA_TIME).replace(tzinfo=None) if value is not None else None


def booking_row(booking):
    start = booking.week_id
    end = (booking.last_week or start) + timedelta(days=6)
    user = booking.requested_by
    return (
        f"Week {booking.week.week_number} {booking.week.week_year}",
        f"{start.month}/{start.day}–{end.month}/{end.day}",
        booking.unit_label, booking.brand, booking.lease_id,
        booking.import_data.get("manager") if booking.import_key else user.get_full_name() or user.username,
        booking.get_status_display(),
        ("Yes" if booking.contract_signed else "No") if booking.status == Booking.Status.CONFIRMED else None,
        booking.sales_target, booking.footfall_target, booking.stock, booking.stock_value,
        booking.discount_range, booking.average_discount / 100 if booking.average_discount is not None else None,
        excel_time(booking.check_in), excel_time(booking.check_out),
        booking.merchandise_filename if booking.merchandise_file else None,
        booking.vinyl, booking.part_time_support, booking.furniture, booking.notes,
    )


def booking_order(booking):
    venue = min((VENUE_ORDER[unit.code] for unit in booking.units.all()), default=len(VENUE_ORDER))
    return booking.week_id, venue, booking.created_at, booking.pk


def write_sheet(sheet, bookings):
    header_fill = PatternFill("solid", fgColor="E5EEE9")
    header_font = Font(name="Helvetica Neue", size=10, bold=True, color="173F35")
    body_font = Font(name="Helvetica Neue", size=10, color="242622")
    header_alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    text_alignment = Alignment(vertical="top", wrap_text=True)
    for index, (title, width, _) in enumerate(COLUMNS, 1):
        cell = sheet.cell(1, index, title)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = header_alignment
        sheet.column_dimensions[get_column_letter(index)].width = width
    sheet.row_dimensions[1].height = 30

    for row_index, booking in enumerate(sorted(bookings, key=booking_order), 2):
        for col_index, (value, (_, _, number_format)) in enumerate(zip(booking_row(booking), COLUMNS), 1):
            if isinstance(value, bool):
                value = "Yes" if value else "No"
            cell = sheet.cell(row_index, col_index)
            cell.font = body_font
            if isinstance(value, str):
                cell.value = ILLEGAL_CHARACTERS_RE.sub("", value) or None
                if cell.value is not None:
                    cell.data_type = "s"  # Keep user input literal, including formula-like text.
                cell.alignment = text_alignment
            else:
                cell.value = value
            if number_format:
                cell.number_format = number_format
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions


def booking_workbook(bookings, waitlist=None):
    workbook = Workbook()
    workbook.active.title = "Pop-up Calendar"
    write_sheet(workbook.active, bookings)
    if waitlist is not None:
        write_sheet(workbook.create_sheet("Waitlist"), waitlist)
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()
