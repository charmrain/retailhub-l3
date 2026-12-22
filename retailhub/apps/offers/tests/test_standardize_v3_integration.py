"""standardize-v3 stays compatible with v0.43's no-confirmation Master Offer and v11 languages."""

from io import BytesIO

import pytest
from django.utils import translation
from openpyxl import load_workbook

from apps.ai import stub
from apps.offers import review
from apps.offers.excel import review_workbook
from apps.offers.models import Offer
from apps.offers.processing import process_due
from apps.offers.sync import run_incremental
from apps.offers.tests.helpers import FakeClient, remote
from apps.pop import edits
from apps.pop.selection import week_entries
from apps.pop.tests.helpers import WEEK, make_store, user_in
from apps.reports.excel import overview_workbook, pop_copy
from apps.reports.overview import Filters, week_rows as strength_rows

pytestmark = pytest.mark.django_db
CN = "精选商品，2件折上8.5折，3件折上7.5折"
EN = "SELECTED ITEMS, BUY 2 GET EXTRA 15% OFF, BUY 3 GET EXTRA 25% OFF"
SCOPE_MESSAGE = "原文没有「精选商品」，AI 补上了适用范围，请核对。"


@pytest.fixture
def v3_offer(monkeypatch):
    make_store("LULU1", "Lululemon")
    answer = {
        "standardized_cn": CN, "standardized_en": EN, "mechanics": [], "tags": [],
        "ambiguities": [], "notes": [], "promote": True, "is_offer": True,
    }
    monkeypatch.setattr(stub, "respond", lambda purpose, messages: answer)
    run_incremental(FakeClient([remote(id="V3-1", lease_id="LULU1", offer_text="2件折上85折，3件折上7.5折")]))
    # Even an English worker must persist canonical Chinese flags for later translation.
    with translation.override("en"):
        assert process_due().processed == 1
    return Offer.objects.get(submission__lease_id="LULU1")


def test_scope_flag_is_stored_in_chinese_and_displayed_in_both_languages(v3_offer):
    assert v3_offer.flags == [{"code": "scope_added", "message": SCOPE_MESSAGE}]
    assert v3_offer.prompt_version.startswith("standardize_v3:")
    with translation.override("en"):
        message = review.notice_text(v3_offer.flags[0])
        assert "SELECTED ITEMS" in message and "scope" in message.lower()
        assert "精选商品" not in message
    with translation.override("zh-hans"):
        assert review.notice_text(v3_offer.flags[0]) == SCOPE_MESSAGE


@pytest.mark.parametrize("message", [
    "原文没有「精选商品」，AI 补上了适用范围，请确认",
    SCOPE_MESSAGE,
])
def test_old_and_new_scope_flags_are_read_in_the_page_language(message):
    with translation.override("en"):
        translated = review.notice_text({"code": "scope_added", "message": message})
        assert "SELECTED ITEMS" in translated and "scope" in translated.lower()
        assert "精选商品" not in translated


def assert_copy_everywhere(offer, user, cn, en):
    offer.refresh_from_db()
    assert (offer.master_cn, offer.master_en) == (cn, en)
    row = review.week_rows(WEEK)[0]
    strength = strength_rows(WEEK)[0]
    entry = week_entries(WEEK)[0]
    assert (row.text_cn, row.text_en) == (cn, en)
    assert (strength.ty_cn, strength.ty_en) == (cn, en)
    assert entry.included and edits.page_texts(entry) == ("Lululemon", cn, en)
    overview = load_workbook(BytesIO(review_workbook(WEEK, [row], [], user, "")))["Offer Overview"]
    comparison = load_workbook(BytesIO(overview_workbook(WEEK, [strength], Filters(), user)))["Offer Strength Review"]
    assert (overview.cell(2, 7).value, overview.cell(2, 8).value) == (cn, en)
    assert (comparison.cell(2, 8).value, comparison.cell(2, 9).value) == (cn, en)
    assert overview["K2"].value == comparison["M2"].value == pop_copy(cn, en)


def test_scope_warning_does_not_block_master_offer_exports_or_pop(v3_offer, django_user_model):
    user = user_in(django_user_model, "retail", "scope-reader")
    assert v3_offer.review_status == Offer.ReviewStatus.PENDING_REVIEW
    assert review.week_rows(WEEK)[0].needs_review
    assert_copy_everywhere(v3_offer, user, CN, EN)


def test_retail_edits_win_but_pop_edits_do_not_change_master_or_exports(v3_offer, django_user_model):
    user = user_in(django_user_model, "retail", "scope-editor")
    cn, en = "精选商品2件折上8.5折", "SELECTED ITEMS BUY 2 GET EXTRA 15% OFF"
    review.confirm(v3_offer, user, text_cn=cn, text_en=en, promote=True)
    assert_copy_everywhere(v3_offer, user, cn, en)
    entry = week_entries(WEEK)[0]
    edit = edits.save(WEEK, entry, user, brand_name="Lululemon POP", text_cn="全场5折", text_en="ALL ITEMS GET 50% OFF")
    assert edits.page_texts(entry, edit) == ("Lululemon POP", "全场5折", "ALL ITEMS GET 50% OFF")
    assert_copy_everywhere(v3_offer, user, cn, en)
    assert edits.remove(WEEK, entry, user)
    assert edits.page_texts(entry) == ("Lululemon", cn, en)


def test_new_ai_fixed_terms_persist_to_master_and_both_exports(monkeypatch, django_user_model):
    make_store("LULU1", "Lululemon")
    cn = "精选商品3件折上8折，正价系列8.5折"
    old_en = "SELECTED ITEMS BUY 3 GET EXTRA 20% OFF, REGULAR-PRICED SERIES GET 15% OFF"
    en = old_en.replace("REGULAR-PRICED SERIES", "CURRENT SEASON BESTSELLERS")
    answer = {"standardized_cn": cn, "standardized_en": old_en, "mechanics": [], "tags": [],
              "ambiguities": [], "notes": [], "promote": True, "is_offer": True}
    monkeypatch.setattr(stub, "respond", lambda purpose, messages: answer)
    run_incremental(FakeClient([remote(id="RARE-FEEDBACK", lease_id="LULU1", offer_text=cn)]))
    assert process_due().processed == 1
    offer = Offer.objects.get(submission__lease_id="LULU1")
    user = user_in(django_user_model, "retail", "fixed-terms-reader")
    assert_copy_everywhere(offer, user, cn, en)
    # A deliberate Retail edit is not silently rewritten by export or the new glossary.
    review.confirm(offer, user, text_cn=cn, text_en=old_en, promote=True)
    assert_copy_everywhere(offer, user, cn, old_en)
