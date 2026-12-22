from datetime import date

import pytest

from apps.offers.brand_service import BrandServiceError, FetchResult
from apps.offers.models import OfferSubmission, OfferSubmissionVersion, SyncRun
from apps.offers.sync import OVERLAP, last_watermark, run_incremental, run_reconcile
from apps.offers.tests.helpers import FakeClient, at, remote
from apps.stores.models import Store

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def known_store():
    Store.objects.create(
        lease_id="GGOOH3", village_id="SH1", lease_type="Retail",
        brand_name="Golden Goose", brand_key="GOLDEN GOOSE", synced_at=at(1),
    )


def sync(*offers):
    return run_incremental(FakeClient(list(offers)))


def test_new_record_is_inserted_with_its_first_version():
    run = sync(remote())

    submission = OfferSubmission.objects.get()
    assert (run.status, run.fetched, run.inserted) == (SyncRun.Status.SUCCESS, 1, 1)
    assert (submission.source_id, submission.source_version) == ("OF1", 1)
    assert submission.versions.count() == 1


def test_edit_overwrites_the_same_row_and_keeps_history():
    sync(remote())

    run = sync(remote(version=2, offer_text="Selected items 40% off", updated_at=at(3)))

    submission = OfferSubmission.objects.get()
    assert run.updated == 1
    assert submission.offer_text == "Selected items 40% off"
    assert list(submission.versions.values_list("source_version", "offer_text")) == [
        (1, "Selected items 30% off"),
        (2, "Selected items 40% off"),
    ]


def test_same_or_older_version_is_ignored():
    sync(remote(version=2, offer_text="v2"))

    run = sync(remote(version=1, offer_text="v1"), remote(version=2, offer_text="v2"))

    assert run.ignored == 2
    assert OfferSubmission.objects.get().offer_text == "v2"


def test_new_version_with_the_same_content_counts_as_unchanged():
    sync(remote())

    run = sync(remote(version=2, updated_at=at(3)))

    assert run.unchanged == 1
    assert OfferSubmission.objects.get().source_version == 2
    assert OfferSubmissionVersion.objects.count() == 1


def test_withdrawal_is_stored_as_status():
    sync(remote())

    sync(remote(version=2, status="withdrawn", updated_at=at(3)))

    assert OfferSubmission.objects.get().status == OfferSubmission.Status.WITHDRAWN


def test_unknown_lease_is_kept_and_reported():
    run = sync(remote(id="OF9", lease_id="NEWXH1"))

    assert run.unknown_leases == ["NEWXH1"]
    assert OfferSubmission.objects.filter(lease_id="NEWXH1").exists()


def test_record_moved_to_another_week():
    sync(remote())

    run = sync(remote(version=2, week_start=date(2026, 11, 9), updated_at=at(3)))

    assert run.updated == 1
    assert OfferSubmission.objects.get().week_start == date(2026, 11, 9)


def test_record_moved_onto_an_occupied_week_is_reported_not_applied():
    sync(remote(), remote(id="OF2", week_start=date(2026, 11, 9)))

    run = sync(remote(version=2, week_start=date(2026, 11, 9), updated_at=at(3)))

    assert run.status == SyncRun.Status.SUCCESS
    assert "OF1" in run.errors[0]
    assert OfferSubmission.objects.get(source_id="OF1").week_start == date(2026, 11, 2)


def test_second_record_id_for_the_same_week_keeps_the_latest():
    sync(remote())

    run = sync(remote(id="OF2", offer_text="Selected items 50% off", updated_at=at(3)))

    submission = OfferSubmission.objects.get()
    assert (submission.source_id, submission.offer_text) == ("OF2", "Selected items 50% off")
    assert "两个记录 ID" in run.errors[0]


def test_watermark_moves_forward_with_overlap():
    client = FakeClient([remote(updated_at=at(2, 10))], [])

    first = run_incremental(client)
    second = run_incremental(client)

    assert client.calls[0]["updated_since"] is None
    assert first.watermark_to == at(2, 10)
    assert client.calls[1]["updated_since"] == at(2, 10) - OVERLAP
    assert second.watermark_to == at(2, 10)


def test_failed_run_keeps_the_watermark():
    client = FakeClient([remote(updated_at=at(2, 10))], BrandServiceError("HTTP 502"), [])
    run_incremental(client)

    failed = run_incremental(client)

    assert failed.status == SyncRun.Status.FAILED
    assert "HTTP 502" in failed.errors[0]
    assert last_watermark() == at(2, 10)
    run_incremental(client)
    assert client.calls[2]["updated_since"] == at(2, 10) - OVERLAP


def test_refetching_the_overlap_changes_nothing():
    sync(remote())

    run = sync(remote())

    assert (run.inserted, run.updated, run.ignored) == (0, 0, 1)
    assert OfferSubmissionVersion.objects.count() == 1


def test_unreadable_records_are_kept_on_the_run():
    run = run_incremental(FakeClient(FetchResult(offers=[remote()], errors=["记录 OF7：缺少字段 lease_id"])))

    assert run.status == SyncRun.Status.SUCCESS
    assert run.errors == ["记录 OF7：缺少字段 lease_id"]


def test_reconcile_fills_gaps_and_reports_local_only_records():
    sync(remote(id="OF-LOCAL", lease_id="ISMIS1"))
    client = FakeClient([remote(id="OF-NEW")], [])

    run = run_reconcile(client, today=date(2026, 11, 4))

    assert run.kind == SyncRun.Kind.RECONCILE
    assert [call["week_start"] for call in client.calls] == [date(2026, 11, 2), date(2026, 10, 19)]  # this period, the one before
    assert run.inserted == 1
    assert any("OF-LOCAL" in error for error in run.errors)
    assert last_watermark() == at(2)  # reconciling never moves the incremental watermark
