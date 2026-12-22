import pytest
from django.core.management import call_command

from apps.ai import stub
from apps.ai.client import AIError
from apps.offers import processing
from apps.offers.models import Offer
from apps.offers.processing import MAX_ATTEMPTS, process_due
from apps.offers.sync import run_incremental
from apps.offers.tests.helpers import FakeClient, at, remote
from apps.stores.models import Store

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def store():
    Store.objects.create(
        lease_id="GGOOH3", village_id="SH1", lease_type="Retail",
        brand_name="Golden Goose", brand_key="GOLDEN GOOSE", synced_at=at(1),
    )


def sync(*offers):
    run_incremental(FakeClient(list(offers)))


def offer_for(lease_id="GGOOH3"):
    return Offer.objects.get(submission__lease_id=lease_id)


def fail(*args, **kwargs):
    raise AIError("timeout")


def test_new_submission_is_standardized_and_waits_for_review():
    sync(remote(offer_text="selected items 30% off"))

    summary = process_due()

    offer = offer_for()
    assert (summary.processed, offer.review_status) == (1, Offer.ReviewStatus.PENDING_REVIEW)
    assert offer.std_text_en == "Selected items 30% off"  # the offline stub only tidies the text
    assert offer.ai_model == "stub"
    assert offer.prompt_version.startswith("standardize_v3:")
    assert offer.processed_hash == offer.submission.content_hash


def test_brand_name_from_the_store_master_is_sent(monkeypatch):
    seen = []
    real = processing.standardize

    def spy(brand_name, offer_text, **kwargs):
        seen.append(brand_name)
        return real(brand_name, offer_text, **kwargs)

    monkeypatch.setattr(processing, "standardize", spy)
    sync(remote(), remote(id="OF2", lease_id="NEWXH1"))

    process_due()

    assert sorted(seen) == ["Golden Goose", "NEWXH1"]  # unknown lease: fall back to the LeaseID


def test_no_offer_and_withdrawn_skip_ai(monkeypatch):
    monkeypatch.setattr(processing, "standardize", lambda *args, **kwargs: pytest.fail("AI must not be called"))
    sync(remote(status="no_offer", offer_text=""), remote(id="OF2", lease_id="ISMIS1", status="withdrawn"))

    summary = process_due()

    assert summary.no_offer == 2
    assert set(Offer.objects.values_list("review_status", flat=True)) == {Offer.ReviewStatus.NO_OFFER}


def test_ai_failure_is_retried_up_to_the_limit(monkeypatch):
    monkeypatch.setattr(processing, "standardize", fail)
    sync(remote())

    for _ in range(MAX_ATTEMPTS + 1):
        process_due()

    offer = offer_for()
    assert (offer.review_status, offer.retry_count) == (Offer.ReviewStatus.AI_FAILED, MAX_ATTEMPTS)
    assert "timeout" in offer.last_error


def test_store_edit_sends_a_confirmed_offer_back_for_review():
    sync(remote())
    process_due()
    Offer.objects.update(review_status=Offer.ReviewStatus.CONFIRMED, final_text_en="Selected items 30% off")

    sync(remote(version=2, offer_text="selected items 40% off", updated_at=at(3)))
    summary = process_due()

    offer = offer_for()
    assert (summary.queued, summary.processed) == (1, 1)
    assert offer.review_status == Offer.ReviewStatus.PENDING_REVIEW
    assert offer.std_text_en == "Selected items 40% off"
    assert offer.final_text_en == ""


def test_unchanged_offers_are_left_alone():
    sync(remote())
    process_due()
    Offer.objects.update(review_status=Offer.ReviewStatus.CONFIRMED)

    summary = process_due()

    assert (summary.queued, summary.processed) == (0, 0)
    assert offer_for().review_status == Offer.ReviewStatus.CONFIRMED


def test_new_content_resets_the_retry_count(monkeypatch):
    monkeypatch.setattr(processing, "standardize", fail)
    sync(remote())
    for _ in range(MAX_ATTEMPTS):
        process_due()
    monkeypatch.undo()

    sync(remote(version=2, offer_text="selected items 40% off", updated_at=at(3)))
    process_due()

    assert offer_for().review_status == Offer.ReviewStatus.PENDING_REVIEW


def test_process_offers_command(capsys):
    sync(remote())

    call_command("process_offers")

    assert "成功 1" in capsys.readouterr().out


def test_do_not_promote_and_notes_are_kept_on_the_offer(monkeypatch):
    answer = {"standardized_cn": "全场7折起", "standardized_en": "ALL ITEMS UP TO 30% OFF", "notes": ["不宣传"], "promote": False}
    monkeypatch.setattr(stub, "respond", lambda purpose, messages: answer)
    sync(remote(offer_text="全场7折起（不宣传）"))

    process_due()

    offer = offer_for()
    assert (offer.promote, offer.notes) == (False, ["不宣传"])
    assert "not_promoted" in [flag["code"] for flag in offer.flags]


def test_new_content_clears_the_do_not_promote_mark(monkeypatch):
    answer = {"standardized_cn": "全场7折起", "standardized_en": "ALL ITEMS UP TO 30% OFF", "notes": ["不宣传"], "promote": False}
    monkeypatch.setattr(stub, "respond", lambda purpose, messages: answer)
    sync(remote(offer_text="全场7折起（不宣传）"))
    process_due()
    monkeypatch.undo()

    sync(remote(version=2, offer_text="全场6折起", updated_at=at(3)))
    process_due()

    assert (offer_for().promote, offer_for().notes) == (True, [])
