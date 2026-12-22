"""Import last year's offers from Retail's campaign sheets into ly_offer (system design 5.5).

A sheet has one row per brand: 品牌, RM, then one column per campaign, its dates in the header, e.g.
"Ski Season Campaign offer（11/6-11/15）". Other columns (是否独家, E-Voucher, In-store Event) are not offers
and are left out. The sheet names neither the year nor the village, so both are given.

Retail's history has brand names only, no LeaseID. That is how last year's offer is found anyway
(VillageID + brand_key, design 4.3), so a brand matches when its name is the store master's name up to
case and spacing. Names that differ (the sheet's "On" is "On Running" in the DWH) are mapped with aliases;
the report lists brands with no store in the village and the closest store names.
"""

import difflib
import re
from dataclasses import dataclass, field
from datetime import date

from django.db import transaction
from openpyxl import load_workbook

from apps.offers.models import LyOffer
from apps.stores.brands import brand_key, clean_brand_name
from apps.stores.models import Store

# "（11/6-11/15）" or "(11/19 - 11/29)", in the campaign column's header.
_DATES = re.compile(r"[（(]\s*(\d{1,2})/(\d{1,2})\s*[-–~至]\s*(\d{1,2})/(\d{1,2})\s*[）)]")
# Cells that hold a note, not an offer: nothing to compare with.
_NOT_AN_OFFER = re.compile(r"^(TBD|TBC|N/?A|-+|无)$|关店|装修", re.IGNORECASE)
BRAND_HEADERS = ("品牌", "brand")


class HistoryError(Exception):
    pass


@dataclass
class Campaign:
    column: int
    name: str
    start: date
    end: date
    offers: int = 0


@dataclass
class ImportReport:
    campaigns: list
    brands: int = 0
    imported: int = 0
    blank: int = 0
    not_offers: list = field(default_factory=list)  # (brand, campaign, text)
    unmatched: list = field(default_factory=list)  # (brand, [closest store names])


def campaigns_in(header, year):
    """The campaign columns of a header row. A campaign that runs into January ends the next year."""
    found = []
    for column, title in enumerate(header):
        match = _DATES.search(str(title or ""))
        if not match:
            continue
        start_month, start_day, end_month, end_day = map(int, match.groups())
        try:
            start = date(year, start_month, start_day)
            end = date(year if end_month >= start_month else year + 1, end_month, end_day)
        except ValueError as exc:
            raise HistoryError(f"第 {column + 1} 列的日期不对：{title}（{exc}）") from None
        name = clean_brand_name(_DATES.sub("", str(title)))
        found.append(Campaign(column, name, start, end))
    return found


def parse_aliases(pairs):
    """["On=On Running"] -> {"ON": "ON RUNNING"}: the sheet's name, then the store master's."""
    aliases = {}
    for pair in pairs:
        sheet_name, sep, store_name = pair.partition("=")
        if not sep or not sheet_name.strip() or not store_name.strip():
            raise HistoryError(f"别名要写成「表里的品牌名=店铺主数据里的品牌名」：{pair}")
        aliases[brand_key(sheet_name)] = brand_key(store_name)
    return aliases


def _closest(key, stores):
    """Store keys to suggest for an unmatched brand: names holding it as a word ("ON" -> "ON RUNNING") first."""
    words = [store for store in stores if re.search(rf"(^|\W){re.escape(key)}(\W|$)", store)]
    return (words + [k for k in difflib.get_close_matches(key, list(stores), n=3, cutoff=0.5) if k not in words])[:3]


def import_campaign_sheet(path, *, village, year, aliases=None, source_name="", dry_run=False):
    """Replace the offers imported earlier from this file for this village. Returns an ImportReport."""
    aliases = aliases or {}
    source_name = source_name or getattr(path, "name", str(path))
    sheet = load_workbook(path, read_only=True, data_only=True).worksheets[0]
    rows = sheet.iter_rows(values_only=True)
    header = next(rows, None) or ()
    campaigns = campaigns_in(header, year)
    if not campaigns:
        raise HistoryError("表头里没有找到带日期的活动列，例如「Ski Season Campaign offer（11/6-11/15）」")
    titles = [str(title or "").strip().lower() for title in header]
    brand_column = next((titles.index(name) for name in BRAND_HEADERS if name in titles), 0)

    stores = {}
    for name in Store.objects.active().filter(village_id=village).values_list("brand_name", flat=True):
        stores.setdefault(brand_key(name), name)
    report = ImportReport(campaigns=campaigns)
    offers, seen = [], set()
    for row in rows:
        brand_name = clean_brand_name(str(row[brand_column] or "")) if len(row) > brand_column else ""
        if not brand_name:
            continue
        key = aliases.get(brand_key(brand_name), brand_key(brand_name))
        if key not in seen:
            seen.add(key)
            report.brands += 1
            if key not in stores:
                report.unmatched.append((brand_name, [stores[k] for k in _closest(key, stores)]))
        for campaign in campaigns:
            text = str(row[campaign.column] or "").strip() if len(row) > campaign.column else ""
            if not text:
                report.blank += 1
                continue
            if _NOT_AN_OFFER.search(text):
                report.not_offers.append((brand_name, campaign.name, text))
                continue
            campaign.offers += 1
            offers.append(LyOffer(
                village_id=village, brand_name=brand_name, brand_key=key, period_type=LyOffer.PeriodType.RANGE,
                period_start=campaign.start, period_end=campaign.end, period_name=campaign.name[:100],
                offer_text=text, source_file=f"{source_name} · {campaign.name}"[:255],
            ))
    report.imported = len(offers)
    if not dry_run:
        with transaction.atomic():
            previous = LyOffer.objects.filter(village_id=village, source_file__startswith=f"{source_name} · ")
            def input_key(row):
                return row.brand_name, row.brand_key, row.period_start, row.period_end, row.source_file, row.offer_text

            copies = {input_key(row): row.standardized_copy for row in previous
                      if row.standardized_copy.get("state") == "ready"}
            previous.delete()
            for offer in offers:
                offer.standardized_copy = copies.get(input_key(offer), {})
            for offer in offers:
                offer.ensure_period()
            LyOffer.objects.bulk_create(offers)
    return report
