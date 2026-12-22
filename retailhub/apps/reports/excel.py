"""Offer Strength Review as Excel (V1 plan 4.4; Cassandra's v11 design 5.3), in the page's language. The last
sheet records who downloaded what with which filters, so a file that travels can be traced back."""

from io import BytesIO
from math import ceil
from unicodedata import east_asian_width

from django.utils import timezone
from django.utils.translation import gettext as _
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter

from apps.pop.pairs import offer_pairs
from apps.stores.weeks import period_name


def columns():
    return (
        (_("Offer Period"), 22), (_("Brand"), 22), (_("Unit"), 8), (_("Village"), 8), (_("RM"), 14),
        (_("Comparable Offer"), 40), (_("Comparable Period"), 30), (_("Current Offer (Chinese)"), 30), (_("Current Offer (English)"), 40),
        (_("Strength"), 12), (_("Reason"), 40), (_("Edited"), 10),
        (_("POP Copy (Chinese above English per item)"), 80),
    )


def append_text(sheet, values):
    """Append a row. Text typed by stores is never turned into a formula, even if it starts with "="."""
    sheet.append(values)
    for cell in sheet[sheet.max_row]:
        if cell.data_type == "f":
            cell.data_type = "s"


def pop_copy(text_cn, text_en):
    """Same item pairing as POP review; keep the whole copy if item counts differ.

    This is a text layout, not a claim of PPT rendering/semantic validation.
    """
    pairs, _itemized = offer_pairs(text_cn or "", text_en or "")
    return "\n\n".join("\n".join(text for text in pair if text) for pair in pairs if any(pair))


def format_copy_sheet(sheet):
    """Wrap copy and size rows for explicit newlines AND display-width wrapping."""
    sheet.auto_filter.ref = sheet.dimensions
    sheet.row_dimensions[1].height = 36
    for row in sheet.iter_rows():
        lines = 1
        for cell in row:
            cell.alignment = Alignment(wrap_text=True, vertical="top")
            width = sheet.column_dimensions[cell.column_letter].width
            # Count blank spacer lines and wide Chinese glyphs; allow font-width slack.
            cell_lines = sum(max(1, ceil(sum(2 if east_asian_width(c) in "WF" else 1 for c in text)
                                          / max(1, width - 2)))
                             for text in str(cell.value or "").split("\n"))
            lines = max(lines, cell_lines)
        if row[0].row > 1:
            sheet.row_dimensions[row[0].row].height = lines * 15 + 8


def overview_workbook(week, rows, filters, user, *, selection=None, baseline=None):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Offer Strength Review"
    sheet.append([title for title, _width in columns()])
    for index, (_title, width) in enumerate(columns(), start=1):
        sheet.cell(row=1, column=index).font = Font(bold=True)
        sheet.column_dimensions[get_column_letter(index)].width = width
    sheet.freeze_panes = "A2"
    period = selection.label if selection else period_name(week)
    for row in rows:
        append_text(sheet, [
            row.source_dates or period, row.brand, row.unit_no, row.village_id, row.rm, row.ly_text, row.ly_period,
            row.ty_cn, row.ty_en, str(row.result_label), row.reason, _("Yes") if row.edited else _("No"),
            pop_copy(row.ty_cn, row.ty_en),
        ])

    format_copy_sheet(sheet)

    info = workbook.create_sheet(_("Download details"))
    for label, value in (
        (_("Downloaded by"), user.get_username()),
        (_("Downloaded at"), timezone.localtime().strftime("%Y-%m-%d %H:%M:%S")),
        (_("Offer Period"), f"{period} ({week:%Y-%m-%d})"),
        (_("Comparable Period"), str(baseline) if baseline else "未选择 / Not selected"),
        (_("Filters applied"), filters.describe()),
        (_("Rows"), len(rows)),
    ):
        append_text(info, [label, value])
    info.column_dimensions["A"].width = 10
    info.column_dimensions["B"].width = 40

    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()
