"""Store master sync: full snapshot from the DWH store table into Store.

The source is a full snapshot, so leases missing from it are marked deleted
(never removed, so historical offers keep their store). The rows come from the
DWH (apps/stores/dwh.py) or from a CSV export of the same query; both give
{column: text}.
"""

import csv
from dataclasses import dataclass, field
from datetime import datetime

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.stores import brands
from apps.stores.models import Store

# DWH column -> Store field. Other DWH columns are ignored.
SOURCE_COLUMNS = {
    "LeaseID": "lease_id",
    "VillageID": "village_id",
    "LeaseType": "lease_type",
    "JDEUnitNumber": "unit_no",
    "BrandName": "brand_name",
    "Segment": "segment",
    "RetailManager": "retail_manager",
    "Brand_Identity": "brand_identity",  # the DWH brand table's identity; optional in a CSV
    "ContractType": "contract_type",  # "Pop-up" for pop-up contracts; optional in a CSV
    "StoreOpenDate": "open_date",
    "StoreCloseDate": "close_date",
}
SYNCED_FIELDS = [
    "village_id",
    "lease_type",
    "unit_no",
    "brand_name",
    "brand_key",
    "brand_identity",
    "is_popup",
    "contract_type",
    "segment",
    "retail_manager",
    "open_date",
    "close_date",
]
# Refuse a snapshot that would mark more than this share of active stores deleted:
# that is almost always a wrong or truncated file, not real closures.
MAX_DELETE_SHARE = 0.5


class StoreSyncError(Exception):
    pass


@dataclass
class SyncResult:
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    deleted: int = 0
    restored: int = 0
    skipped: list[str] = field(default_factory=list)
    needs_force: bool = False  # a dry run that a real sync would refuse without --force

    def summary(self):
        return (
            f"新增 {self.inserted}，更新 {self.updated}，未变化 {self.unchanged}，"
            f"标记删除 {self.deleted}，恢复 {self.restored}，跳过 {len(self.skipped)}"
        )


def read_csv(path, encoding="utf-8-sig"):
    with open(path, newline="", encoding=encoding) as handle:
        return list(csv.DictReader(handle))


def _text(value):
    value = (value or "").strip()
    return "" if value.upper() == "NULL" else value


def _date(value):
    value = _text(value)
    if not value:
        return None
    day_part = value.split()[0].replace("/", "-")  # "2025-08-01 00:00:00.000" or "2025/8/1"
    try:
        return datetime.strptime(day_part, "%Y-%m-%d").date()
    except ValueError:
        raise ValueError(f"日期无法识别：{value}") from None


def normalize_row(raw):
    """Map one source row to Store field values. Raises ValueError on unusable rows."""
    missing = [column for column in ("LeaseID", "VillageID", "BrandName") if not _text(raw.get(column))]
    if missing:
        raise ValueError(f"缺少 {', '.join(missing)}")
    values = {name: _text(raw.get(column)) for column, name in SOURCE_COLUMNS.items()}
    values["village_id"] = settings.DWH_VILLAGE_CODES.get(values["village_id"], values["village_id"])
    values["open_date"] = _date(raw.get("StoreOpenDate"))
    values["close_date"] = _date(raw.get("StoreCloseDate"))
    values["brand_name"] = brands.clean_brand_name(values["brand_name"])
    values["brand_key"] = brands.brand_key(values["brand_name"])
    values["is_popup"] = brands.is_popup(values["brand_name"])
    return values


def sync_stores(rows, *, force=False, dry_run=False, first_line=2):
    """Apply a full snapshot of source rows. Runs in one transaction: all or nothing.

    dry_run works out the same result and then rolls everything back. first_line numbers the rows in
    messages: 2 for a CSV (line 1 is the header), 1 for DWH query rows.
    """
    result = SyncResult()
    now = timezone.now()
    snapshot = {}
    for line_no, raw in enumerate(rows, start=first_line):
        try:
            values = normalize_row(raw)
        except ValueError as exc:
            result.skipped.append(f"第 {line_no} 行：{exc}")
            continue
        if values["lease_id"] in snapshot:
            result.skipped.append(f"第 {line_no} 行：LeaseID {values['lease_id']} 重复，以第一条为准")
            continue
        snapshot[values["lease_id"]] = values

    if not snapshot:
        raise StoreSyncError("源数据里没有可用的店铺记录，已取消同步。")

    with transaction.atomic():
        existing = {store.lease_id: store for store in Store.objects.select_for_update()}
        to_delete = [
            store for lease_id, store in existing.items() if lease_id not in snapshot and not store.is_deleted
        ]
        active_count = sum(1 for store in existing.values() if not store.is_deleted)
        result.needs_force = bool(active_count) and len(to_delete) / active_count > MAX_DELETE_SHARE
        if result.needs_force and not (force or dry_run):
            raise StoreSyncError(
                f"这次同步会把 {len(to_delete)} / {active_count} 家店铺标记为删除，"
                "源数据可能不完整，已取消。确认无误请加 --force。"
            )

        for lease_id, values in snapshot.items():
            store = existing.get(lease_id)
            if store is None:
                Store.objects.create(lease_id=lease_id, synced_at=now, **{f: values[f] for f in SYNCED_FIELDS})
                result.inserted += 1
                continue
            changed = [f for f in SYNCED_FIELDS if getattr(store, f) != values[f]]
            if store.is_deleted:
                result.restored += 1
            elif changed:
                result.updated += 1
            else:
                result.unchanged += 1
            for name in changed:
                setattr(store, name, values[name])
            store.is_deleted = False
            store.synced_at = now
            store.save()

        for store in to_delete:
            store.is_deleted = True
            store.synced_at = now
            store.save(update_fields=["is_deleted", "synced_at"])
        result.deleted = len(to_delete)
        if dry_run:
            transaction.set_rollback(True)

    return result
