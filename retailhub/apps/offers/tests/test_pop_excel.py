from io import BytesIO
from types import SimpleNamespace

import pytest
from django.utils import translation
from openpyxl import load_workbook

from apps.offers.excel import review_workbook
from apps.reports.excel import overview_workbook
from apps.reports.overview import Filters
from apps.stores.weeks import parse_week


CN = "部分货品2件折上8.5折，3件折上8折，满1,300元减100元"
EN = "SELECTED ITEMS BUY 2 GET EXTRA 15% OFF, BUY 3 GET EXTRA 20% OFF, SPEND 1,300 RMB AND SAVE 100 RMB"
POP = "部分货品2件折上8.5折\nSELECTED ITEMS BUY 2 GET EXTRA 15% OFF\n\n3件折上8折\nBUY 3 GET EXTRA 20% OFF\n\n满1,300元减100元\nSPEND 1,300 RMB AND SAVE 100 RMB"


def test_offer_overview_adds_formatted_pop_without_changing_existing_columns():
    row = SimpleNamespace(brand="Rare", store=None, rm="", text_cn=CN, text_en=EN,
                          offer=SimpleNamespace(submission=SimpleNamespace(offer_text="原文"), promote=True),
                          status_label="待校对")
    missing = SimpleNamespace(brand_name="Missing", unit_no="1", village_id="SHV", rm_display="")
    user = SimpleNamespace(get_username=lambda: "tester")
    with translation.override("en"):
        data = review_workbook(parse_week("2026-11-16"), [row], [missing], user, "")
    sheet = load_workbook(BytesIO(data))["Offer Overview"]
    assert (sheet["G2"].value, sheet["H2"].value) == (CN, EN)
    assert sheet["J2"].value == "待校对"
    assert sheet["K1"].value == "POP Copy (Chinese above English per item)"
    assert sheet["K2"].value == POP
    assert sheet["K3"].value is None
    assert sheet["K2"].alignment.wrap_text and sheet["K2"].alignment.vertical == "top"
    assert sheet.row_dimensions[2].height >= 8 * 15
    assert sheet.auto_filter.ref == "A1:K3"


def test_strength_export_adds_the_same_pop_column_at_the_end():
    row = SimpleNamespace(submission=None, brand="Rare", unit_no="1", village_id="SHV", rm="", ly_text="", ly_period="",
                          ty_cn=CN, ty_en=EN, result_label="", reason="", edited=False,
                          source_dates="2026-11-16 – 2026-11-29")
    user = SimpleNamespace(get_username=lambda: "tester")
    data = overview_workbook(parse_week("2026-11-16"), [row], Filters(), user)
    sheet = load_workbook(BytesIO(data))["Offer Strength Review"]
    assert sheet["A2"].value == row.source_dates
    assert (sheet["H2"].value, sheet["I2"].value) == (CN, EN)
    assert sheet["M2"].value == POP
    assert sheet["M2"].alignment.wrap_text


@pytest.mark.parametrize(("cn", "en", "expected"), [
    ("", "", ""),
    ("中文", "", "中文"),
    ("", "ENGLISH", "ENGLISH"),
    ("精选商品，满1,500元减100元", "SELECTED ITEMS, SPEND 1,500 RMB AND SAVE 100 RMB",
     "精选商品\nSELECTED ITEMS\n\n满1,500元减100元\nSPEND 1,500 RMB AND SAVE 100 RMB"),
    ("以下折扣任选其一：精选商品，2件8折", "CHOOSE ONE OF THE FOLLOWING OFFERS: SELECTED ITEMS, BUY 2 GET 20% OFF",
     "以下折扣任选其一\nCHOOSE ONE OF THE FOLLOWING OFFERS\n\n精选商品\nSELECTED ITEMS\n\n2件8折\nBUY 2 GET 20% OFF"),
    ("精选商品7折，满800元减50元", "SELECTED ITEMS GET 30% OFF",
     "精选商品7折，满800元减50元\nSELECTED ITEMS GET 30% OFF"),
    ("=1+1", "+SUM(A1)", "=1+1\n+SUM(A1)"),
])
def test_pop_export_pairing_is_conservative(cn, en, expected):
    from apps.reports.excel import pop_copy
    assert pop_copy(cn, en) == expected

@pytest.mark.parametrize("text", ["=1+1", "+SUM(A1)", "@A1"])
def test_new_pop_column_is_literal_not_a_formula(text):
    row = SimpleNamespace(brand="Formula-like copy", store=None, rm="", text_cn=text, text_en="ENGLISH",
                          offer=SimpleNamespace(submission=SimpleNamespace(offer_text=text), promote=True),
                          status_label="")
    user = SimpleNamespace(get_username=lambda: "tester")
    sheet = load_workbook(BytesIO(review_workbook(parse_week("2026-11-16"), [row], [], user, "")))["Offer Overview"]
    assert sheet["K2"].data_type == "s"
    assert sheet["K2"].value == text + "\nENGLISH"
