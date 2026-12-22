from datetime import date

import pytest
from django.core.management import CommandError, call_command
from openpyxl import Workbook

from apps.audit.models import AuditLog
from apps.offers.models import Offer, OfferSubmission
from apps.offers.processing import process_due
from apps.offers.samples import SampleError, load_samples, remove_samples
from apps.offers.tests.helpers import at
from apps.stores.brands import brand_key
from apps.stores.models import Store

pytestmark = pytest.mark.django_db
WEEK = date(2026, 11, 2)


@pytest.fixture(autouse=True)
def debug(settings):
    settings.DEBUG = True


def make_store(lease_id, brand_name, village_id="SZV", unit_no="A1", rm="Cici Xing"):
    Store.objects.create(
        lease_id=lease_id, village_id=village_id, lease_type="Retail", unit_no=unit_no, brand_name=brand_name,
        brand_key=brand_key(brand_name), retail_manager=rm, open_date=date(2025, 1, 1), synced_at=at(1),
    )


def sheet(tmp_path, *rows):
    book = Workbook()
    book.active.append(["品牌", "RM", "Ski Season Campaign offer（11/6-11/15）"])
    for row in rows:
        book.active.append(list(row))
    path = tmp_path / "campaign.xlsx"
    book.save(path)
    return path


def test_each_brand_becomes_its_stores_offer_for_the_period(tmp_path):
    make_store("GGOOS1", "Golden Goose")
    make_store("UGGS01", "UGG", unit_no="B2")
    path = sheet(tmp_path, ("golden goose", "Cici Xing", "精选商品满1500减100"), ("UGG", "Teddy Xu", "全场7折起"))

    report = load_samples(path, village="SZV", week=WEEK)

    assert (report.rows, report.loaded) == (2, 2)
    submission = OfferSubmission.objects.get(lease_id="GGOOS1")
    assert (submission.week_start, submission.offer_text, submission.status) == (WEEK, "精选商品满1500减100", "active")
    assert submission.source_id.startswith("sample-")
    assert AuditLog.objects.get(event_type="sample_offers_load").detail["count"] == 2


def test_the_rm_picks_among_stores_of_the_same_brand(tmp_path):
    make_store("KOLON1", "Kolon Sport", unit_no="A1", rm="Cici Xing")
    make_store("KOLON2", "Kolon Sport", unit_no="C3", rm="Teddy Xu")
    make_store("ECCO01", "Ecco", unit_no="D1", rm="Cici Xing")
    make_store("ECCO02", "Ecco", unit_no="D2", rm="Cici Xing")
    path = sheet(tmp_path, ("Kolon Sport", "Teddy Xu", "全场8折"), ("Ecco", "Cici Xing", "全场9折"))

    load_samples(path, village="SZV", week=WEEK)

    assert sorted(OfferSubmission.objects.values_list("lease_id", flat=True)) == ["ECCO01", "ECCO02", "KOLON2"]


def test_unmatched_blank_and_already_submitted_are_reported(tmp_path):
    make_store("GGOOS1", "Golden Goose")
    make_store("ONRUN1", "On Running")
    make_store("UGGS01", "UGG", village_id="SHV")  # another village
    OfferSubmission.objects.create(
        source_id="OF1", lease_id="GGOOS1", week_start=WEEK, offer_text="店铺自己填的", status="active",
        source_version=1, updated_at=at(1), content_hash="x", synced_at=at(1),
    )
    path = sheet(tmp_path, ("Golden Goose", "", "全场7折"), ("On", "", "全场8折"), ("UGG", "", "全场9折"), ("Moncler", "", None))

    report = load_samples(path, village="SZV", week=WEEK)

    assert report.loaded == 0 and report.blank == 1
    assert report.existing == [("Golden Goose", "A1")]
    assert report.unmatched == [("On", ["On Running"]), ("UGG", [])]
    assert OfferSubmission.objects.get(lease_id="GGOOS1").offer_text == "店铺自己填的"


def test_samples_are_processed_and_removed_with_their_results(tmp_path):
    make_store("GGOOS1", "Golden Goose")
    OfferSubmission.objects.create(
        source_id="OF1", lease_id="OTHER1", week_start=WEEK, offer_text="real", status="active",
        source_version=1, updated_at=at(1), content_hash="x", synced_at=at(1),
    )
    load_samples(sheet(tmp_path, ("Golden Goose", "", "全场7折")), village="SZV", week=WEEK)
    process_due()
    assert Offer.objects.get(submission__lease_id="GGOOS1").review_status == "pending_review"

    assert remove_samples(WEEK) == 1

    assert list(OfferSubmission.objects.values_list("source_id", flat=True)) == ["OF1"]
    assert not Offer.objects.filter(submission__lease_id="GGOOS1").exists()
    assert AuditLog.objects.filter(event_type="sample_offers_remove").exists()


def test_dry_run_writes_nothing(tmp_path):
    make_store("GGOOS1", "Golden Goose")
    report = load_samples(sheet(tmp_path, ("Golden Goose", "", "全场7折")), village="SZV", week=WEEK, dry_run=True)
    assert report.loaded == 1 and not OfferSubmission.objects.exists()


def test_only_in_debug(tmp_path, settings):
    settings.DEBUG = False
    make_store("GGOOS1", "Golden Goose")
    with pytest.raises(SampleError, match="只用于本地和测试环境"):
        load_samples(sheet(tmp_path, ("Golden Goose", "", "全场7折")), village="SZV", week=WEEK)


def test_command_loads_and_removes(tmp_path, capsys):
    make_store("GGOOS1", "Golden Goose")
    path = sheet(tmp_path, ("Golden Goose", "", "全场7折"), ("Nobody", "", "全场8折"))

    make_store("ONRUN1", "On Running", unit_no="B1")
    path = sheet(tmp_path, ("Golden Goose", "", "全场7折"), ("On", "", "全场6折"), ("Nobody", "", "全场8折"))

    call_command("load_sample_offers", str(path), "--village", "SZV", "--week", "2026-11-10", "--alias", "On=On Running")
    output = capsys.readouterr().out
    assert "已导入 2 条" in output and "Nobody" in output
    assert set(OfferSubmission.objects.values_list("week_start", flat=True)) == {WEEK}  # any day of the period

    call_command("load_sample_offers", "--remove", "--week", "2026-11-02")
    assert "已删除" in capsys.readouterr().out and not OfferSubmission.objects.exists()

    with pytest.raises(CommandError, match="--village"):
        call_command("load_sample_offers", str(path))
