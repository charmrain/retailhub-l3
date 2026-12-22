from datetime import date

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.stores.models import Store
from apps.stores.sync import StoreSyncError, sync_stores

# Rows as they come from the DWH store table. RM names are made up.
GOLDEN_GOOSE = {
    "LeaseID": "GGOOH3",
    "VillageID": "SH1",
    "LeaseType": "Retail",
    "JDELeaseNumber": "10300312",
    "JDEUnitNumber": "P1",
    "StoreOpenDate": "2025-08-01",
    "StoreCloseDate": "2029-12-14",
    "UnitSizeOut": "125",
    "BrandName": "Golden Goose",
    "Segment": "Footwear",
    "RetailManager": "RM One",
}
AIGLE_POPUP = {
    **GOLDEN_GOOSE,
    "LeaseID": "AIGLH13",
    "JDEUnitNumber": "DORA",
    "StoreOpenDate": "2025-03-19 00:00:00.000",
    "StoreCloseDate": "2025-03-24 00:00:00.000",
    "BrandName": "Aigle Pop-up",
    "Segment": "Pop-up",
    "RetailManager": "NULL",
}
ERDOS = {
    **GOLDEN_GOOSE,
    "LeaseID": "ERDOS9",
    "VillageID": "SZ1",
    "JDEUnitNumber": "W5",
    "StoreOpenDate": "2025/4/25",
    "StoreCloseDate": "2035/4/24",
    "BrandName": "Erdos",
    "Segment": "General Fashion",
    "RetailManager": "",
}

pytestmark = pytest.mark.django_db


def test_first_sync_inserts_and_normalizes():
    result = sync_stores([GOLDEN_GOOSE, AIGLE_POPUP, ERDOS])

    assert (result.inserted, result.updated, result.deleted) == (3, 0, 0)
    popup = Store.objects.get(lease_id="AIGLH13")
    assert popup.is_popup is True
    assert popup.brand_key == "AIGLE POP-UP"
    assert popup.retail_manager == ""
    assert popup.rm_display == "未分配"
    assert popup.open_date == date(2025, 3, 19)
    assert Store.objects.get(lease_id="ERDOS9").open_date == date(2025, 4, 25)


def test_second_sync_updates_only_changed_rows():
    sync_stores([GOLDEN_GOOSE, ERDOS])

    result = sync_stores([{**GOLDEN_GOOSE, "RetailManager": "RM Two"}, ERDOS])

    assert (result.inserted, result.updated, result.unchanged) == (0, 1, 1)
    assert Store.objects.get(lease_id="GGOOH3").retail_manager == "RM Two"


def test_missing_lease_is_marked_deleted_and_restored_when_it_returns():
    sync_stores([GOLDEN_GOOSE, AIGLE_POPUP, ERDOS])

    removed = sync_stores([GOLDEN_GOOSE, ERDOS])
    assert removed.deleted == 1
    assert Store.objects.get(lease_id="AIGLH13").is_deleted is True
    assert Store.objects.active().count() == 2

    back = sync_stores([GOLDEN_GOOSE, AIGLE_POPUP, ERDOS])
    assert back.restored == 1
    assert Store.objects.get(lease_id="AIGLH13").is_deleted is False


def test_unusable_rows_are_skipped_with_line_numbers():
    result = sync_stores([GOLDEN_GOOSE, {**ERDOS, "LeaseID": ""}, {**ERDOS, "StoreOpenDate": "soon"}, GOLDEN_GOOSE])

    assert result.inserted == 1
    assert len(result.skipped) == 3
    assert result.skipped[0].startswith("第 3 行")
    assert "日期无法识别" in result.skipped[1]
    assert "重复" in result.skipped[2]


def test_empty_snapshot_is_refused():
    with pytest.raises(StoreSyncError):
        sync_stores([{**GOLDEN_GOOSE, "LeaseID": ""}])


def test_snapshot_that_drops_most_stores_needs_force():
    sync_stores([GOLDEN_GOOSE, AIGLE_POPUP, ERDOS])

    with pytest.raises(StoreSyncError):
        sync_stores([GOLDEN_GOOSE])
    assert Store.objects.active().count() == 3

    result = sync_stores([GOLDEN_GOOSE], force=True)
    assert result.deleted == 2


def test_dwh_village_codes_become_retail_hubs(settings):
    settings.DWH_VILLAGE_CODES = {"SH1": "SHV", "SZ1": "SZV"}

    sync_stores([GOLDEN_GOOSE, ERDOS, {**ERDOS, "LeaseID": "OTHER1", "VillageID": "XX1"}])

    villages = dict(Store.objects.values_list("lease_id", "village_id"))
    assert villages == {"GGOOH3": "SHV", "ERDOS9": "SZV", "OTHER1": "XX1"}


def test_dry_run_reports_without_writing():
    sync_stores([GOLDEN_GOOSE, AIGLE_POPUP, ERDOS])

    result = sync_stores([{**GOLDEN_GOOSE, "RetailManager": "RM Two"}], dry_run=True)

    assert (result.updated, result.deleted, result.needs_force) == (1, 2, True)  # no StoreSyncError in a dry run
    assert Store.objects.get(lease_id="GGOOH3").retail_manager == "RM One"
    assert Store.objects.active().count() == 3


def test_dwh_rows_are_numbered_from_one():
    result = sync_stores([GOLDEN_GOOSE, {**ERDOS, "LeaseID": ""}], first_line=1)

    assert result.skipped[0].startswith("第 2 行")


def write_csv(path, rows=(GOLDEN_GOOSE, ERDOS), encoding="utf-8-sig"):
    """A CSV export of the DWH store table, as sync_stores reads it."""
    lines = [",".join(GOLDEN_GOOSE)] + [",".join(row[column] for column in GOLDEN_GOOSE) for row in rows]
    path.write_text("\n".join(lines), encoding=encoding)
    return path


def test_sync_command_reads_csv(tmp_path):
    call_command("sync_stores", csv=str(write_csv(tmp_path / "stores.csv")))

    assert Store.objects.count() == 2


def test_sync_command_reads_the_configured_csv(tmp_path, settings):
    settings.STORE_CSV_PATH = str(write_csv(tmp_path / "stores.csv"))

    call_command("sync_stores")

    assert Store.objects.count() == 2


def test_sync_command_uses_the_configured_encoding(tmp_path, settings):
    rows = [{**ERDOS, "BrandName": "鄂尔多斯"}]
    settings.STORE_CSV_PATH = str(write_csv(tmp_path / "stores.csv", rows, encoding="gbk"))
    settings.STORE_CSV_ENCODING = "gbk"

    call_command("sync_stores")

    assert Store.objects.get(lease_id="ERDOS9").brand_name == "鄂尔多斯"


def test_sync_command_names_the_missing_csv(tmp_path, settings):
    settings.STORE_CSV_PATH = str(tmp_path / "missing.csv")

    with pytest.raises(CommandError, match="missing.csv"):
        call_command("sync_stores")


def test_sync_command_needs_the_dwh_or_a_csv(settings):
    settings.STORE_CSV_PATH = ""

    with pytest.raises(CommandError, match="DWH_HOST.*STORE_CSV_PATH"):
        call_command("sync_stores")


def test_expected_for_week_uses_open_period_overlap():
    sync_stores([GOLDEN_GOOSE, AIGLE_POPUP, ERDOS, {**ERDOS, "LeaseID": "WH1", "LeaseType": "Warehouse"}])

    # The pop-up ran 2025-03-19 to 03-24: that period (03-10 to 03-23) and the next one (03-24 to 04-06).
    popup_week = set(Store.objects.expected_for_week(date(2025, 3, 20)).values_list("lease_id", flat=True))
    assert popup_week == {"AIGLH13"}
    assert "AIGLH13" in Store.objects.expected_for_week(date(2025, 4, 6)).values_list("lease_id", flat=True)
    assert "AIGLH13" not in Store.objects.expected_for_week(date(2025, 4, 7)).values_list("lease_id", flat=True)

    # Golden Goose opened on 2025-08-01; Warehouse leases never need an offer.
    week = set(Store.objects.expected_for_week(date(2026, 11, 2)).values_list("lease_id", flat=True))
    assert week == {"GGOOH3", "ERDOS9"}


def test_brand_identity_links_a_store_to_the_dwh_brand_table():
    sync_stores([{**GOLDEN_GOOSE, "Brand_Identity": "15669"}, ERDOS])  # older exports have no such column

    assert Store.objects.get(lease_id="GGOOH3").brand_identity == "15669"
    assert Store.objects.get(lease_id="ERDOS9").brand_identity == ""


def test_pop_up_contracts_are_left_out_of_the_lists():
    sync_stores([
        {**GOLDEN_GOOSE, "ContractType": "Long Term"},
        {**ERDOS, "LeaseID": "ERDOP1", "BrandName": "Erdos Pop-up", "ContractType": "Pop-up"},
        ERDOS,  # older exports have no ContractType: listed
    ])

    assert Store.objects.get(lease_id="ERDOP1").contract_type == "Pop-up"
    week = set(Store.objects.expected_for_week(date(2026, 11, 2)).values_list("lease_id", flat=True))
    assert week == {"GGOOH3", "ERDOS9"}
    assert set(Store.objects.listed().values_list("lease_id", flat=True)) == {"GGOOH3", "ERDOS9"}
