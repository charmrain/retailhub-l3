import pytest

from apps.offers.models import Offer
from apps.pop.selection import week_entries
from apps.pop.tests.helpers import WEEK, make_offer, make_store
from apps.stores.scope import UNASSIGNED_RM, Scope

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def stores():
    make_store("GGOOH3", "Golden Goose")
    make_offer("GGOOH3")
    make_store("ISMIS1", "Issey Miyake")
    make_offer("ISMIS1", status="no_offer")
    make_store("MONCH1", "Moncler")
    make_offer("MONCH1", promote=False)
    make_store("ERDOS9", "Erdos", village_id="SZ1", rm="")
    make_offer("ERDOS9", review_status=Offer.ReviewStatus.PENDING_PROCESS)  # the AI hasn't written its copy yet
    make_store("BONPS2", "Bonpoint", village_id="SZ1")  # never submitted
    make_store("AIGLH1", "Aigle", rm="RM Two")
    make_offer("AIGLH1", status="withdrawn")


def reasons(entries):
    return {entry.store.brand_name: entry.reason for entry in entries}


def test_each_store_gets_a_pop_or_a_reason():
    assert reasons(week_entries(WEEK)) == {
        "Aigle": "已撤回", "Bonpoint": "未填写", "Erdos": "AI 未处理",
        "Golden Goose": "", "Issey Miyake": "本期无 Offer", "Moncler": "不宣传",
    }


def test_brands_are_listed_a_to_z():
    assert [entry.store.brand_name for entry in week_entries(WEEK)] == [
        "Aigle", "Bonpoint", "Erdos", "Golden Goose", "Issey Miyake", "Moncler",
    ]


def test_the_ai_copy_prints_without_anyone_confirming_it():
    """v0.43 (Leo 2026-11-11): the AI's copy counts as soon as it is processed; Retail's saved copy wins."""
    Offer.objects.filter(submission__lease_id="ERDOS9").update(review_status=Offer.ReviewStatus.PENDING_REVIEW)
    erdos = next(entry for entry in week_entries(WEEK) if entry.store.brand_name == "Erdos")
    assert (erdos.reason, erdos.offer.master_cn) == ("", erdos.offer.std_text_cn)

    Offer.objects.filter(submission__lease_id="ERDOS9").update(review_status=Offer.ReviewStatus.CONFIRMED, final_text_cn="全场5折", final_text_en="50% OFF")
    erdos = next(entry for entry in week_entries(WEEK) if entry.store.brand_name == "Erdos")
    assert (erdos.offer.master_cn, erdos.offer.master_en) == ("全场5折", "50% OFF")


def test_an_ai_copy_left_empty_has_no_pop():
    Offer.objects.filter(submission__lease_id="ERDOS9").update(review_status=Offer.ReviewStatus.PENDING_REVIEW, std_text_cn="", std_text_en="")
    assert reasons(week_entries(WEEK))["Erdos"] == "无文案"


def test_marked_as_no_offer_during_review():
    Offer.objects.filter(submission__lease_id="GGOOH3").update(review_status=Offer.ReviewStatus.NO_OFFER)
    assert reasons(week_entries(WEEK))["Golden Goose"] == "本期无 Offer"


def test_ticked_villages_and_rms():
    assert {e.store.brand_name for e in week_entries(WEEK, Scope(villages=("SZ1",)))} == {"Erdos", "Bonpoint"}
    assert {e.store.brand_name for e in week_entries(WEEK, Scope(rms=("RM Two",)))} == {"Aigle"}
    assert {e.store.brand_name for e in week_entries(WEEK, Scope(rms=(UNASSIGNED_RM,)))} == {"Erdos"}
    assert {e.store.brand_name for e in week_entries(WEEK, Scope(rms=("RM Two", UNASSIGNED_RM)))} == {"Aigle", "Erdos"}
    assert {e.store.brand_name for e in week_entries(WEEK, Scope(("SH1", "SZ1"), ("RM Two",)))} == {"Aigle"}
