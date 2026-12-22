import re
import hashlib
from datetime import date
from io import BytesIO

import pytest
from django.http import QueryDict
from django.urls import reverse
from openpyxl import load_workbook

from apps.ai.tests.test_rules import COACH_LY, COACH_TY
from apps.audit.events import AuditWriteError
from apps.audit.models import AuditLog
from apps.offers.comparison import compare_due
from apps.offers.models import LyOffer, Offer
from apps.offers.processing import process_due
from apps.offers.sync import run_incremental
from apps.offers.tests.helpers import FakeClient, at, remote
from apps.offers.tests.test_review import user_in
from apps.offers.review import not_open
from apps.reports.overview import Filters, apply_filters, filter_choices, summarize, week_rows
from apps.stores.scope import selection_text
from apps.stores.brands import brand_key
from apps.stores.models import Store

pytestmark = pytest.mark.django_db
WEEK = date(2026, 11, 2)


def make_store(lease_id, brand_name, village_id, rm, segment, open_date=date(2025, 1, 1), close_date=None):
    Store.objects.create(
        lease_id=lease_id, village_id=village_id, lease_type="Retail", unit_no="A1", brand_name=brand_name,
        brand_key=brand_key(brand_name), segment=segment, retail_manager=rm, open_date=open_date, close_date=close_date,
        synced_at=at(1),
    )


@pytest.fixture(autouse=True)
def a_week():
    make_store("GGOOH3", "Golden Goose", "SH1", "RM One", "Footwear")
    make_store("ERDOS9", "Erdos", "SZ1", "", "General Fashion")
    make_store("ISMIS1", "Issey Miyake", "SH1", "RM Two", "Designer")
    make_store("BONPS2", "Bonpoint", "SZ1", "RM One", "Kids")  # never submitted
    make_store("MLBKH3", "MLB Kids", "SH1", "RM Two", "Kids")
    LyOffer.objects.create(
        village_id="SH1", brand_name="Golden Goose", brand_key="GOLDEN GOOSE", period_type="week",
        period_start=date(2025, 11, 3), period_end=date(2025, 11, 9),
        offer_text="Up to 50% off + extra 10% off 2 pcs", mechanics=COACH_LY,
    )
    run_incremental(FakeClient([
        remote(id="OF1", lease_id="GGOOH3", offer_text="Up to 50% off + extra 20% off 2 pcs"),
        remote(id="OF2", lease_id="ERDOS9", offer_text="正价商品2件9折"),
        remote(id="OF3", lease_id="ISMIS1", status="no_offer", offer_text=""),
        remote(id="OF4", lease_id="MLBKH3", status="withdrawn", offer_text="Kids 20% off"),
        remote(id="OF5", lease_id="NEWXH1", offer_text="Members enjoy extra 10% off"),  # not in the store master
    ]))
    process_due()
    Offer.objects.filter(submission__lease_id="GGOOH3").update(mechanics=COACH_TY)  # what a real model extracts
    compare_due(today=date(2026, 11, 4))


def results(rows):
    return {row.brand: row.result for row in rows}


def test_a_row_per_store_open_that_week():
    assert results(week_rows(WEEK)) == {
        "Bonpoint": "missing",
        "Erdos": "no_ly",
        "Golden Goose": "stronger",
        "Issey Miyake": "no_offer",
        "MLB Kids": "withdrawn",
    }  # NEWXH1 submitted, but isn't in the store master: named by not_open() instead


# The period is 2026-11-02 to 11-15 (two weeks).
@pytest.mark.parametrize("open_date, close_date, listed", [
    (date(2026, 11, 12), None, True),  # opens in the second week
    (date(2020, 1, 1), date(2026, 11, 2), True),  # closes on the first Monday
    (date(2020, 1, 1), date(2026, 11, 15), True),  # closes on the last Sunday
    (date(2026, 11, 16), None, False),  # opens the Monday after
    (date(2020, 1, 1), date(2026, 11, 1), False),  # closed the Sunday before
])
def test_a_store_is_listed_when_its_open_dates_overlap_the_period(open_date, close_date, listed):
    make_store("EDGE01", "Edge Brand", "SH1", "RM One", "Kids", open_date, close_date)

    assert ("Edge Brand" in results(week_rows(WEEK))) is listed


def test_submissions_of_stores_not_open_are_named_not_listed():
    make_store("CLOSED", "Closed Brand", "SZ1", "RM One", "Kids", date(2020, 1, 1), date(2026, 10, 31))
    run_incremental(FakeClient([remote(id="OF9", lease_id="CLOSED", offer_text="Kids 30% off")]))

    assert "Closed Brand" not in results(week_rows(WEEK))
    assert not_open(WEEK) == ["Closed Brand（CLOSED）", "NEWXH1"]
    assert not_open(WEEK, villages=("SH1",)) == []
    assert not_open(WEEK, allowed={"SZ1"}) == ["Closed Brand（CLOSED）"]  # a lease without a village: all-village users only


def test_counts():
    summary = summarize(week_rows(WEEK))

    assert summary["expected"] == 5
    assert (summary["stronger"], summary["no_ly"], summary["missing"], summary["no_offer"], summary["withdrawn"]) == (1, 1, 1, 1, 1)


@pytest.mark.parametrize(
    "filters, brands",
    [
        (Filters(village=("SZ1",)), ["Bonpoint", "Erdos"]),
        (Filters(rm=("未分配",)), ["Erdos"]),
        (Filters(segment=("Kids",)), ["Bonpoint", "MLB Kids"]),
        (Filters(segment=("Kids", "Footwear")), ["Bonpoint", "Golden Goose", "MLB Kids"]),  # any of the ticked values
        (Filters(village=("SH1",), rm=("RM One", "RM Two")), ["Golden Goose", "Issey Miyake", "MLB Kids"]),
        (Filters(search="goose"), ["Golden Goose"]),
        (Filters(result="missing"), ["Bonpoint"]),
    ],
)
def test_filters(filters, brands):
    assert [row.brand for row in apply_filters(week_rows(WEEK), filters)] == brands


def test_filters_take_several_values_from_the_query():
    query = QueryDict("village=SH1&village=SZ1&village=SH1&rm=+RM+One+&rm=&result=bogus&search=+goose+")

    filters = Filters.from_query(query)

    assert filters == Filters(village=("SH1", "SZ1"), rm=("RM One",), search="goose")
    assert filters.describe() == "Village：SH1、SZ1；RM：RM One；品牌：goose"


def test_rm_follows_village():
    rows = week_rows(WEEK)

    filters, choices = filter_choices(rows, Filters(village=("SZ1",), rm=("RM One", "RM Two")))

    rm = next(choice for choice in choices if choice["name"] == "rm")
    assert [option["value"] for option in rm["options"] if not option["hidden"]] == ["RM One", "未分配"]
    assert {option["value"]: option["villages"] for option in rm["options"]} == {"RM One": "SH1 SZ1", "RM Two": "SH1", "未分配": "SZ1"}
    assert filters.rm == ("RM One",)  # RM Two has no store in SZ1: dropped, not left in effect without a tick
    assert [choice["text"] for choice in choices] == ["SZ1", "RM One", "全部"]

    _, choices = filter_choices(rows, Filters())
    assert not any(option["hidden"] for choice in choices for option in choice["options"])


def test_what_a_closed_multi_select_shows():
    assert [selection_text(values) for values in ((), ("SH1",), ("SH1", "SZ1"), ("A", "B", "C"))] == [
        "全部", "SH1", "SH1、SZ1", "已选 3 个",
    ]


def test_ty_and_ly_texts_follow_the_review():
    golden = next(row for row in week_rows(WEEK) if row.brand == "Golden Goose")
    assert golden.ly_text == "Up to 50% off + extra 10% off 2 pcs"
    assert golden.ly_period == "去年同期 2025/11/03–11/16"
    assert (golden.ty_en, golden.edited) == ("Up to 50% off + extra 20% off 2 pcs", False)

    Offer.objects.filter(submission__lease_id="GGOOH3").update(
        review_status="confirmed", final_text_cn="低至5折，2件再享8折", final_text_en="UP TO 50% OFF, BUY 2 GET EXTRA 20% OFF"
    )

    golden = next(row for row in week_rows(WEEK) if row.brand == "Golden Goose")
    assert (golden.ty_cn, golden.ty_en, golden.edited) == ("低至5折，2件再享8折", "UP TO 50% OFF, BUY 2 GET EXTRA 20% OFF", True)


def test_ly_period_names_the_campaign_last_years_offer_came_from():
    LyOffer.objects.create(
        village_id="SZ1", brand_name="Erdos", brand_key="ERDOS", period_type="range", period_name="Ski Season Campaign offer",
        period_start=date(2025, 11, 6), period_end=date(2025, 11, 15), offer_text="精选商品满5000元减500元",
    )
    compare_due(today=date(2026, 11, 4))

    erdos = next(row for row in week_rows(WEEK) if row.brand == "Erdos")

    assert (erdos.ly_text, erdos.ly_period) == ("精选商品满5000元减500元", "Ski Season Campaign offer · 2025/11/06–11/15")


def test_an_offer_being_reprocessed_shows_as_pending():
    Offer.objects.filter(submission__lease_id="GGOOH3").update(review_status="pending_process")
    assert results(week_rows(WEEK))["Golden Goose"] == "processing"


@pytest.fixture
def viewer(client, django_user_model):
    client.force_login(user_in(django_user_model, "viewer", "viewer1"))
    return client


def overview(client, **params):
    from apps.offers.comparable import refresh
    from apps.offers.models import OfferPeriod
    baseline = OfferPeriod.objects.get(kind="history")
    for offer in Offer.objects.select_related("submission").filter(review_status__in=["confirmed", "pending_review"]):
        refresh(offer, baseline)
    return client.get(reverse("reports:overview"), {"week": "2026-11-02", "comparable": str(baseline.pk), **params})


def test_page_needs_login_and_a_role(client, django_user_model):
    assert overview(client).status_code == 302
    client.force_login(user_in(django_user_model, None, "nobody"))
    assert overview(client).status_code == 403


def test_page_shows_counts_rows_and_both_offers(viewer):
    content = overview(viewer).content.decode()

    assert "另有 1 条提交的店铺本期不在列表里" in content and "NEWXH1" in content

    assert "Stronger" in content and "Golden Goose" in content
    this_year, last_year = "Up to 50% off + extra 20% off 2 pcs", "Up to 50% off + extra 10% off 2 pcs"
    table = content.split('id="overview-table"', 1)[1].split("</table>", 1)[0]
    assert table.index('>当前 Offer</th>') < table.index('>对照 Offer</th>')
    goose_row = next(row for row in table.split("</tr>") if "Golden Goose" in row)
    assert goose_row.index(this_year) < goose_row.index(last_year)
    assert "result=missing" in content  # each count links to its stores


def test_brand_search_auto_applies_without_a_comparable_period(viewer):
    url = reverse("reports:overview")
    params = {"week": "2026-11-02", "village": "SH1"}
    response = viewer.get(url, {**params, "search": "  gOoSe  "})

    assert response.status_code == 200
    assert response.context["baseline"] is None
    assert [row.brand for row in response.context["rows"]] == ["Golden Goose"]
    assert response.context["summary"]["offer_rows"] == 1
    assert QueryDict(response.context["export_query"]).dict() == {**params, "search": "  gOoSe  "}
    search_input = re.search(r'<input id="search"[^>]*>', response.content.decode()).group()
    assert 'value="gOoSe"' in search_input
    assert "data-search-apply" in search_input

    cleared = viewer.get(url, {**params, "search": ""})
    assert [row.brand for row in cleared.context["rows"]] == ["Golden Goose", "Issey Miyake", "MLB Kids"]

    export_url = reverse("reports:overview_export") + "?" + response.context["export_query"]
    export_response = viewer.get(export_url)
    rows = list(load_workbook(BytesIO(export_response.content))["Offer Strength Review"].iter_rows(values_only=True))
    assert [row[1] for row in rows[1:]] == ["Golden Goose"]


def test_page_takes_several_values_and_shows_them_ticked(viewer):
    response = overview(viewer, village=["SH1", "SZ1"], segment=["Kids", "Footwear"], rm="RM Two")

    assert [row.brand for row in response.context["rows"]] == ["MLB Kids"]
    content = response.content.decode()
    assert 'type="checkbox" name="segment"' not in content  # v11 has no Segment list; a Segment in the link still applies
    assert ">SH1、SZ1<" in content
    assert "清除筛选" in content
    assert "{#" not in content and "filter_choices" not in content  # template comments stay out of the page


def test_an_rm_of_a_village_no_longer_ticked_is_dropped(viewer):
    response = overview(viewer, village="SZ1", rm="RM Two")  # RM Two's stores are in SH1

    assert response.context["filters"].rm == ()
    assert [row.brand for row in response.context["rows"]] == ["Bonpoint", "Erdos"]
    assert 'data-villages="SH1" hidden><input type="checkbox" name="rm" value="RM Two">' in response.content.decode()


def test_result_filter_keeps_the_counts_for_the_whole_scope(viewer):
    response = overview(viewer, result="missing")

    assert [row.brand for row in response.context["rows"]] == ["Bonpoint"]
    assert {chip["key"]: chip["count"] for chip in response.context["chips"]}["stronger"] == 1


from apps.reports import views  # noqa: E402
from apps.reports.views import XLSX  # noqa: E402


def export(client, **params):
    from apps.offers.comparable import refresh
    from apps.offers.models import OfferPeriod
    baseline = OfferPeriod.objects.get(kind="history")
    for offer in Offer.objects.select_related("submission").filter(review_status__in=["confirmed", "pending_review"]):
        refresh(offer, baseline)
    return client.get(reverse("reports:overview_export"), {"week": "2026-11-02", "comparable": str(baseline.pk), **params})


def test_export_writes_the_filtered_rows_and_who_exported_them(viewer):
    response = export(viewer, village="SH1")

    assert response["Content-Type"] == XLSX
    assert "Offer_Strength_20261102-20261115_CP-" in response["Content-Disposition"]
    workbook = load_workbook(BytesIO(response.content))
    rows = list(workbook["Offer Strength Review"].iter_rows(values_only=True))
    assert rows[0][:4] == ("Offer 周期", "品牌", "铺位", "Village")
    assert rows[0][5:11] == ("对照 Offer", "对照期", "当前 Offer（中文）", "当前 Offer（英文）", "判定结果", "判定理由")  # retain the existing spreadsheet column order
    assert rows[1][0] == "2026/11/02–2026/11/15"
    assert [row[1] for row in rows[1:]] == ["Golden Goose", "Issey Miyake", "MLB Kids"]
    info = {row[0]: row[1] for row in workbook["导出信息"].iter_rows(values_only=True)}
    assert (info["导出人"], info["筛选条件"], info["行数"]) == ("viewer1", "Village：SH1", 3)
    event = AuditLog.objects.get(event_type="excel_export")
    assert (event.detail["rows"], event.detail["filters"]) == (3, {"village": ["SH1"]})
    assert event.detail["sha256"] == hashlib.sha256(response.content).hexdigest()


def test_export_applies_the_filters_as_the_page_does(viewer):
    response = export(viewer, village=["SZ1"], rm=["RM One", "RM Two"])  # RM Two is dropped, as on the page

    rows = list(load_workbook(BytesIO(response.content))["Offer Strength Review"].iter_rows(values_only=True))
    assert [row[1] for row in rows[1:]] == ["Bonpoint"]
    assert AuditLog.objects.get(event_type="excel_export").detail["filters"] == {"village": ["SZ1"], "rm": ["RM One"]}


def test_no_audit_record_no_file(viewer, monkeypatch):
    def fail(*args, **kwargs):
        raise AuditWriteError("db down")

    monkeypatch.setattr(views, "record_event", fail)

    response = export(viewer)

    assert response.status_code == 302
    assert not AuditLog.objects.filter(event_type="excel_export").exists()


def test_text_that_looks_like_a_formula_stays_text(viewer):
    Offer.objects.filter(submission__lease_id="GGOOH3").update(std_text_en='=HYPERLINK("http://example.com","click")')

    cell = load_workbook(BytesIO(export(viewer, search="goose").content))["Offer Strength Review"]["I2"]

    assert cell.data_type == "s"
    assert cell.value.startswith("=HYPERLINK")


def test_navigation_links_to_strength_review(viewer):
    assert reverse("reports:overview") in viewer.get(reverse("offers:review")).content.decode()
