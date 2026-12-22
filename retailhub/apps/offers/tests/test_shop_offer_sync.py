"""Native source sync and successful checkpoint policy (real DB transactions, mocked HTTP)."""
from datetime import timedelta

import pytest

from apps.offers import shop_offer_sync as sync
from apps.offers.models import OfferSubmission, ShopOffer, ShopOfferRevision, ShopOfferSyncState, SyncRun
from apps.offers.shop_offer_api import ShopOfferResult, parse_shop_offer
from apps.offers.tests.test_shop_offer_api import item

pytestmark = pytest.mark.django_db


def native(**changes):
    return parse_shop_offer(item(**changes))


class NativeClient:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []
        self.closed = False

    def fetch(self, **kwargs):
        self.calls.append(kwargs)
        result = self.responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return ShopOfferResult(offers=result) if isinstance(result, list) else result

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.closed = True


@pytest.fixture(autouse=True)
def explicit_start(settings):
    settings.BRAND_SERVICE_SYNC_START_TIME = "2026-11-01 00:00:00"


def test_new_source_data_keeps_custom_period_and_multiple_ids_with_independent_master_rows():
    records = [native(id="1001"), native(id="1002", periodType="CUSTOM", startDate="2026-11-18", endDate="2026-12-03")]
    run = sync.run_incremental(NativeClient(records))
    assert run.status == SyncRun.Status.SUCCESS and run.inserted == 2
    assert ShopOffer.objects.count() == 2 and ShopOfferRevision.objects.count() == 2
    assert ShopOffer.objects.get(pk="1002").period_type == "CUSTOM"
    assert ShopOffer.objects.get(pk="1002").end_date.isoformat() == "2026-12-03"
    assert OfferSubmission.objects.count() == 2
    assert OfferSubmission.objects.filter(offer__review_status="pending_process").count() == 2
    assert run.unknown_leases == ["SH1-001"]


def test_successful_watermark_minus_five_minutes_and_no_scope_filters():
    record = native()
    api = NativeClient([record], [])
    first = sync.run_incremental(api)
    second = sync.run_incremental(api)
    assert set(api.calls[0]) == {"updated_since"}
    assert api.calls[0]["updated_since"].isoformat() == "2026-11-01T00:00:00+08:00"
    assert api.calls[1]["updated_since"] == record.updated_at - timedelta(minutes=5)
    assert first.watermark_to == second.watermark_to == sync.last_watermark() == record.updated_at
    assert second.watermark_from == record.updated_at - sync.OVERLAP


def test_repeated_boundary_does_not_duplicate_rows_or_revisions():
    record = native()
    sync.run_incremental(NativeClient([record]))
    run = sync.run_incremental(NativeClient([record]))
    assert (run.inserted, run.updated, run.unchanged) == (0, 0, 1)
    assert ShopOffer.objects.count() == ShopOfferRevision.objects.count() == 1


def test_old_created_record_modified_later_is_updated_and_keeps_local_history():
    first = native(createTime="2026-01-01 00:00:00", updateTime="2026-11-17 09:00:00")
    second = native(createTime="2026-01-01 00:00:00", updateTime="2026-11-17 09:15:00", content="updated")
    sync.run_incremental(NativeClient([first]))
    run = sync.run_incremental(NativeClient([second]))
    stored = ShopOffer.objects.get()
    assert stored.content == "updated" and stored.revision == 2 and run.updated == 1
    assert list(stored.revisions.values_list("revision", flat=True)) == [1, 2]
    assert sync.last_watermark() == second.updated_at


def test_timestamp_only_update_advances_checkpoint_without_new_business_snapshot():
    sync.run_incremental(NativeClient([native()]))
    newer = native(updateTime="2026-11-17 09:45:00")
    run = sync.run_incremental(NativeClient([newer]))
    assert run.unchanged == 1 and ShopOfferRevision.objects.count() == 1
    assert ShopOffer.objects.get().source_updated_at == sync.last_watermark() == newer.updated_at


def test_same_second_content_edit_is_not_lost_by_comparing_only_update_time():
    sync.run_incremental(NativeClient([native()]))
    run = sync.run_incremental(NativeClient([native(content="changed within same second")]))
    assert run.updated == 1 and ShopOffer.objects.get().revision == 2


def test_date_metadata_change_generates_revision_even_if_content_is_unchanged():
    sync.run_incremental(NativeClient([native()]))
    run = sync.run_incremental(NativeClient([native(endDate="2026-11-30", updateTime="2026-11-17 09:45:00")]))
    assert run.updated == 1 and ShopOffer.objects.get().end_date.isoformat() == "2026-11-30"
    assert ShopOfferRevision.objects.count() == 2


def test_older_overlap_record_cannot_overwrite_current_source():
    sync.run_incremental(NativeClient([native()]))
    run = sync.run_incremental(NativeClient([native(updateTime="2026-11-17 09:29:00", content="old")]))
    assert run.ignored == 1 and ShopOffer.objects.get().content != "old"
    assert sync.last_watermark() == native().updated_at


def test_empty_first_result_keeps_null_watermark_but_remembers_explicit_start(settings):
    first = sync.run_incremental(NativeClient([]))
    assert first.status == SyncRun.Status.SUCCESS and first.watermark_to is None
    assert sync.last_watermark() is None
    settings.BRAND_SERVICE_SYNC_START_TIME = ""
    api = NativeClient([])
    second = sync.run_incremental(api)
    assert second.status == SyncRun.Status.SUCCESS
    assert api.calls[0]["updated_since"] == first.watermark_from


def test_no_initial_start_does_not_accidentally_fetch_full_history(settings):
    settings.BRAND_SERVICE_SYNC_START_TIME = ""
    api = NativeClient([])
    run = sync.run_incremental(api)
    assert run.status == SyncRun.Status.FAILED and "BRAND_SERVICE_SYNC_START_TIME" in run.errors[-1]
    assert not api.calls and not ShopOffer.objects.exists() and sync.last_watermark() is None


def test_initial_command_start_overrides_config_only_before_initialization(settings):
    settings.BRAND_SERVICE_SYNC_START_TIME = "2026-11-16 00:00:00"
    api = NativeClient([native()], [])
    first = sync.run_incremental(api, initial_since="2026-11-15 00:00:00")
    second = sync.run_incremental(api, initial_since="2030-01-01 00:00:00")
    assert api.calls[0]["updated_since"].strftime("%Y-%m-%d") == "2026-11-15"
    assert api.calls[1]["updated_since"] == first.watermark_to - sync.OVERLAP
    assert second.status == SyncRun.Status.SUCCESS


def test_fetch_failure_does_not_advance_success_watermark_and_next_run_retries_same_start():
    first = sync.run_incremental(NativeClient([native()]))
    api = NativeClient(RuntimeError("upstream unavailable"), [])
    failed = sync.run_incremental(api)
    following = sync.run_incremental(api)
    assert failed.status == SyncRun.Status.FAILED and failed.watermark_to is None
    assert api.calls[0] == api.calls[1] and following.watermark_to == first.watermark_to


def test_partial_parse_failure_rolls_back_entire_batch_and_checkpoint():
    sync.run_incremental(NativeClient([native()]))
    watermark = sync.last_watermark()
    bad = ShopOfferResult(offers=[native(id="1002", updateTime="2026-11-17 10:00:00")], errors=["记录 BROKEN 缺少 updateTime"])
    failed = sync.run_incremental(NativeClient(bad))
    assert failed.status == SyncRun.Status.FAILED and failed.fetched == 2
    assert failed.inserted == failed.updated == 0 and any("BROKEN" in value for value in failed.errors)
    assert not ShopOffer.objects.filter(pk="1002").exists() and sync.last_watermark() == watermark


def test_database_write_failure_rolls_back_source_revisions_and_checkpoint(monkeypatch):
    original = sync._apply_one
    calls = []
    def fail_after_second(record, run, now, **kwargs):
        original(record, run, now, **kwargs)
        calls.append(record.id)
        if len(calls) == 2:
            raise RuntimeError("simulated write failure")
    monkeypatch.setattr(sync, "_apply_one", fail_after_second)
    failed = sync.run_incremental(NativeClient([native(id="1001"), native(id="1002")]))
    assert failed.status == SyncRun.Status.FAILED and failed.inserted == 0
    assert not ShopOffer.objects.exists() and not ShopOfferRevision.objects.exists()
    assert not OfferSubmission.objects.exists()
    assert sync.last_watermark() is None


def test_success_receipt_save_failure_also_rolls_back_source_and_checkpoint(monkeypatch):
    save = SyncRun.save
    def fail(self, *args, **kwargs):
        if self.status == SyncRun.Status.SUCCESS:
            raise RuntimeError("receipt write failed")
        return save(self, *args, **kwargs)
    monkeypatch.setattr(SyncRun, "save", fail)
    run = sync.run_incremental(NativeClient([native()]))
    assert run.status == SyncRun.Status.FAILED and not ShopOffer.objects.exists()
    assert sync.last_watermark() is None


def test_legacy_success_run_is_not_used_as_new_protocol_checkpoint():
    SyncRun.objects.create(kind="incremental", status="success", started_at=native().updated_at, watermark_to=native().updated_at + timedelta(days=10))
    api = NativeClient([native()])
    run = sync.run_incremental(api)
    assert run.status == SyncRun.Status.SUCCESS
    assert api.calls[0]["updated_since"].day == 1


def test_reconcile_entry_reuses_shared_increment_instead_of_unsupported_period_queries():
    first = sync.run_incremental(NativeClient([native()]))
    api = NativeClient([])
    run = sync.run_reconcile(api)
    assert run.kind == SyncRun.Kind.REPLAY and run.status == SyncRun.Status.SUCCESS
    assert api.calls == [{"updated_since": first.watermark_to - sync.OVERLAP}]


def test_source_outside_requested_time_is_failure_not_a_new_checkpoint():
    run = sync.run_incremental(NativeClient([native(updateTime="2026-10-31 00:00:00")]))
    assert run.status == SyncRun.Status.FAILED and "早于查询起点" in run.errors[-1]
    assert not ShopOffer.objects.exists() and sync.last_watermark() is None


def test_default_client_is_closed(monkeypatch):
    api = NativeClient([])
    monkeypatch.setattr(sync, "ShopOfferClient", lambda: api)
    sync.run_incremental()
    assert api.closed


def test_checkpoint_save_failure_rolls_back_source_and_history(monkeypatch):
    save = ShopOfferSyncState.save
    def fail(self, *args, **kwargs):
        if self.watermark is not None:
            raise RuntimeError("checkpoint write failed")
        return save(self, *args, **kwargs)
    monkeypatch.setattr(ShopOfferSyncState, "save", fail)
    failed = sync.run_incremental(NativeClient([native()]))
    assert failed.status == SyncRun.Status.FAILED
    assert not ShopOffer.objects.exists() and not ShopOfferRevision.objects.exists()
    assert not OfferSubmission.objects.exists()
    assert sync.last_watermark() is None


def test_stale_running_receipt_is_not_a_permanent_sync_gate():
    old = SyncRun.objects.create(source="shop_offer", kind="incremental", status="running", started_at=native().updated_at)
    run = sync.run_incremental(NativeClient([native()]))
    assert run.status == SyncRun.Status.SUCCESS and run.pk != old.pk
    assert sync.last_watermark() == native().updated_at


def test_native_receipts_do_not_advance_legacy_business_watermark():
    from apps.offers.sync import last_watermark as legacy_watermark

    record = native()
    assert sync.run_incremental(NativeClient([record])).status == SyncRun.Status.SUCCESS
    assert sync.last_watermark() == record.updated_at
    assert legacy_watermark() is None
