"""Offer Overview as Excel (Cassandra's v11 design 4.2): the period, the filters and the rows on the page,
in the page's language. The last sheet records who downloaded what, so a file that travels can be traced."""

from io import BytesIO

from django.utils import timezone
from django.utils.translation import gettext as _
from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from apps.reports.excel import append_text, format_copy_sheet, pop_copy
from apps.stores.weeks import period_name

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def describe_filters(scope, search, status_label):
    parts = []
    if scope.villages:
        parts.append(_("Village: %(values)s") % {"values": ", ".join(scope.villages)})
    if scope.rms:
        parts.append(_("RM: %(values)s") % {"values": ", ".join(scope.rms)})
    if search:
        parts.append(_("Brand: %(value)s") % {"value": search})
    parts.append(_("Status: %(value)s") % {"value": status_label})
    return "; ".join(parts)


def review_workbook(week, rows, missing, user, filters, *, selection=None):
    columns = (
        (_("Offer Period"), 22), (_("Brand"), 22), (_("Unit"), 8), (_("Village"), 8), (_("RM"), 14),
        (_("Original Store Input"), 36), (_("Standardised POP Copy (Chinese)"), 32), (_("Standardised POP Copy (English)"), 40),
        (_("Include in POP"), 12), (_("Status"), 14),
        (_("POP Copy (Chinese above English per item)"), 80),
    )
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Offer Overview"
    sheet.append([title for title, _width in columns])
    for index, (_title, width) in enumerate(columns, start=1):
        sheet.cell(row=1, column=index).font = Font(bold=True)
        sheet.column_dimensions[get_column_letter(index)].width = width
    sheet.freeze_panes = "B2"
    period = selection.label if selection else period_name(week)
    yes, no = _("Yes"), _("No")
    for row in rows:
        store = row.store
        append_text(sheet, [
            row.offer.submission.validity if selection else period, row.brand, store.unit_no if store else "", store.village_id if store else "", row.rm,
            row.offer.submission.offer_text, row.text_cn, row.text_en,
            yes if row.offer.promote else no, str(row.status_label),
            pop_copy(row.text_cn, row.text_en),
        ])
    for store in missing:
        append_text(sheet, [period, store.brand_name, store.unit_no, store.village_id, store.rm_display, "", "", "", "", _("Not submitted"), ""])

    format_copy_sheet(sheet)

    info = workbook.create_sheet(_("Download details"))
    for label, value in (
        (_("Downloaded by"), user.get_username()),
        (_("Downloaded at"), timezone.localtime().strftime("%Y-%m-%d %H:%M:%S")),
        (_("Offer Period"), f"{period} ({week:%Y-%m-%d})"),
        (_("Filters applied"), filters),
        (_("Rows"), len(rows) + len(missing)),
    ):
        append_text(info, [label, value])
    info.column_dimensions["A"].width = 14
    info.column_dimensions["B"].width = 60
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()
