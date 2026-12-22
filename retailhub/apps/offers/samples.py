"""Load a Retail campaign sheet as one period's store submissions, so the AI and the review page can be
tried with real offer copy before Brand Service sends any. Local and test environments only (DEBUG).

The sheet is the one Retail keeps today: one row per brand (品牌, RM, then the offer text). A brand is
matched to the village's stores open that period by brand_key, like last year's offers (history.py); when
the village has more than one store of the brand, the sheet's RM picks the right ones. Every store found
gets the offer. Stores that already have a submission for the period are left alone.

Sample submissions are marked by their source_id ("sample-…") and removed with remove_samples(). Remove
them before syncing the real Brand Service: its sync leaves a store's offer alone when the period already
has another record for that store.
"""

from dataclasses import dataclass, field

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from openpyxl import load_workbook
from openpyxl.utils import column_index_from_string

from apps.audit.events import record_event
from apps.audit.models import AuditLog
from apps.offers.history import _closest
from apps.offers.models import OfferSubmission
from apps.stores.brands import brand_key, clean_brand_name
from apps.stores.models import Store

SAMPLE_PREFIX = "sample-"
SUBMITTED_BY = "样例数据"


class SampleError(Exception):
    pass


@dataclass
class SampleReport:
    rows: int = 0
    loaded: int = 0
    blank: int = 0
    existing: list = field(default_factory=list)  # (brand, unit_no): already had a submission this period
    unmatched: list = field(default_factory=list)  # (brand, [closest store names])


def column(letter):
    try:
        return column_index_from_string(letter.strip().upper()) - 1
    except ValueError:
        raise SampleError(f"列要写成字母，例如 A、C：{letter}") from None


def _cell(row, at):
    return str(row[at] or "").strip() if at is not None and at < len(row) else ""


def _check_allowed():
    if not settings.DEBUG:
        raise SampleError("样例数据只用于本地和测试环境（DEBUG），正式环境的 Offer 只从 Brand Service 同步")


def load_samples(path, *, village, week, text_column="C", brand_column="A", rm_column="B", aliases=None, dry_run=False):
    """Create a submission for every store of the sheet's brands in `village` open in period `week`.
    `aliases` maps a sheet name's brand_key to the store master's (history.parse_aliases)."""
    aliases = aliases or {}
    _check_allowed()
    text_at, brand_at, rm_at = column(text_column), column(brand_column), column(rm_column) if rm_column else None
    stores = {}
    for store in Store.objects.expected_for_week(week).filter(village_id=village).order_by("unit_no"):
        stores.setdefault(store.brand_key, []).append(store)
    if not stores:
        raise SampleError(f"{village} 在这一期没有营业的店铺，先同步店铺主数据")
    submitted = set(OfferSubmission.objects.filter(week_start=week).values_list("lease_id", flat=True))

    report, new, now = SampleReport(), [], timezone.now()
    sheet = load_workbook(path, read_only=True, data_only=True).worksheets[0]
    for row in sheet.iter_rows(min_row=2, values_only=True):
        brand = clean_brand_name(_cell(row, brand_at))
        if not brand:
            continue
        report.rows += 1
        text = _cell(row, text_at)
        if not text:
            report.blank += 1
            continue
        key = aliases.get(brand_key(brand), brand_key(brand))
        found = stores.get(key, [])
        if not found:
            report.unmatched.append((brand, [stores[k][0].brand_name for k in _closest(key, stores)]))
            continue
        rm = _cell(row, rm_at).casefold()
        found = [store for store in found if store.rm_display.casefold() == rm] or found
        for store in found:
            if store.lease_id in submitted:
                report.existing.append((store.brand_name, store.unit_no))
                continue
            submitted.add(store.lease_id)
            status = OfferSubmission.Status.ACTIVE
            new.append(OfferSubmission(
                source_id=f"{SAMPLE_PREFIX}{week:%Y%m%d}-{store.lease_id}", lease_id=store.lease_id, week_start=week,
                offer_text=text, status=status, source_version=1, submitted_by=SUBMITTED_BY, submitted_at=now,
                updated_by=SUBMITTED_BY, updated_at=now,
                content_hash=OfferSubmission.compute_hash(text, status), synced_at=now,
            ))
    report.loaded = len(new)
    if not dry_run and new:
        with transaction.atomic():  # no audit record, no change
            for submission in new:
                submission.prepare_period()
            OfferSubmission.objects.bulk_create(new)
            record_event(
                AuditLog.Category.ADMIN, "sample_offers_load", object_type="offer_submission",
                detail={"file": getattr(path, "name", str(path)), "village": village, "week_start": str(week), "count": len(new)},
            )
    return report


def remove_samples(week):
    """Delete the period's sample submissions with their AI results and reviews. Returns how many."""
    _check_allowed()
    samples = OfferSubmission.objects.filter(week_start=week, source_id__startswith=SAMPLE_PREFIX)
    with transaction.atomic():
        count = samples.count()
        if count:
            samples.delete()
            record_event(
                AuditLog.Category.ADMIN, "sample_offers_remove", object_type="offer_submission",
                detail={"week_start": str(week), "count": count},
            )
    return count
