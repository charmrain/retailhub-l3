"""Importing Retail's campaign sheets as last year's offers (apps/offers/history.py)."""

from datetime import date

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from openpyxl import Workbook

from apps.offers.history import HistoryError, campaigns_in, import_campaign_sheet, parse_aliases
from apps.offers.models import LyOffer
from apps.offers.tests.helpers import at
from apps.stores.brands import brand_key
from apps.stores.models import Store

pytestmark = pytest.mark.django_db
HEADER = ["品牌", "RM", "Ski Season Campaign offer（11/6-11/15）", None, "是否独家（Y/N）", "E-Voucher",
          "EOY  offer（11/19-11/29）", "In-store Event"]


def sheet(tmp_path, rows, header=HEADER):
    workbook = Workbook()
    workbook.active.append(header)
    for row in rows:
        workbook.active.append(row)
    path = tmp_path / "nov_campaign.xlsx"
    workbook.save(path)
    return path


@pytest.fixture(autouse=True)
def stores():
    for lease_id, name in (("JOSEP1", "Joseph"), ("ONRUN1", "On Running"), ("DYSON1", "Dyson")):
        Store.objects.create(
            lease_id=lease_id, village_id="SZV", lease_type="Retail", brand_name=name, brand_key=brand_key(name),
            open_date=date(2020, 1, 1), synced_at=at(1),
        )


ROWS = [
    ["Joseph", "Cici Xing", "精选商品3折起，满3000-288", None, "N", None, "精选商品3折起", "Y"],
    ["  joseph ", "Cici Xing", None, None, None, None, None, None],  # same brand again: counted once
    ["Dyson", "Daniel Hua", "TBD", None, "N", None, "TBD", None],
    ["On", "Derek Zeng", "低至5折起，精选商品", "standee", None, None, None, None],
]


def test_campaign_columns_and_their_dates():
    ski, eoy = campaigns_in(HEADER, 2025)

    assert (ski.column, ski.name, ski.start, ski.end) == (2, "Ski Season Campaign offer", date(2025, 11, 6), date(2025, 11, 15))
    assert (eoy.column, eoy.name, eoy.start, eoy.end) == (6, "EOY offer", date(2025, 11, 19), date(2025, 11, 29))
    assert campaigns_in(["New Year offer (12/26 - 1/4)"], 2025)[0].end == date(2026, 1, 4)


def test_each_campaign_cell_becomes_an_offer_with_its_own_dates(tmp_path):
    report = import_campaign_sheet(sheet(tmp_path, ROWS), village="SZV", year=2025, aliases=parse_aliases(["On=On Running"]))

    offers = {(o.brand_key, o.period_name): o for o in LyOffer.objects.all()}
    assert set(offers) == {("JOSEPH", "Ski Season Campaign offer"), ("JOSEPH", "EOY offer"), ("ON RUNNING", "Ski Season Campaign offer")}
    ski = offers["JOSEPH", "Ski Season Campaign offer"]
    assert (ski.village_id, ski.period_type, ski.period_start, ski.period_end) == ("SZV", "range", date(2025, 11, 6), date(2025, 11, 15))
    assert (ski.offer_text, ski.source_file) == ("精选商品3折起，满3000-288", "nov_campaign.xlsx · Ski Season Campaign offer")
    assert offers["ON RUNNING", "Ski Season Campaign offer"].brand_name == "On"  # shown as written, matched as the store
    assert (report.brands, report.imported, report.unmatched) == (3, 3, [])
    assert report.not_offers == [("Dyson", "Ski Season Campaign offer", "TBD"), ("Dyson", "EOY offer", "TBD")]


def test_brands_without_a_store_are_reported_with_the_closest_names(tmp_path):
    report = import_campaign_sheet(sheet(tmp_path, ROWS), village="SZV", year=2025)

    assert [(brand, closest[0]) for brand, closest in report.unmatched] == [("On", "On Running")]
    assert LyOffer.objects.filter(brand_key="ON").exists()  # still imported, under its own name


def test_importing_the_file_again_replaces_it_and_a_dry_run_writes_nothing(tmp_path):
    import_campaign_sheet(sheet(tmp_path, ROWS), village="SZV", year=2025)
    LyOffer.objects.create(village_id="SZV", brand_name="Other", brand_key="OTHER", period_type="week",
                           period_start=date(2025, 11, 3), period_end=date(2025, 11, 9), offer_text="x", source_file="other.xlsx")

    import_campaign_sheet(sheet(tmp_path, ROWS[:1]), village="SZV", year=2025)
    assert LyOffer.objects.filter(source_file__startswith="nov_campaign.xlsx").count() == 2
    assert LyOffer.objects.filter(source_file="other.xlsx").exists()

    report = import_campaign_sheet(sheet(tmp_path, ROWS), village="SZV", year=2025, dry_run=True)
    assert (report.imported, LyOffer.objects.filter(source_file__startswith="nov_campaign.xlsx").count()) == (3, 2)


def test_a_sheet_without_dated_campaign_columns_is_refused(tmp_path):
    with pytest.raises(HistoryError, match="带日期的活动列"):
        import_campaign_sheet(sheet(tmp_path, ROWS, header=["品牌", "RM", "Offer"]), village="SZV", year=2025)
    with pytest.raises(HistoryError, match="别名要写成"):
        parse_aliases(["On Running"])


def test_command_reports_what_it_imported(tmp_path, capsys):
    call_command("import_ly_offers", str(sheet(tmp_path, ROWS)), "--village", "SZV", "--year", "2025", "--dry-run")

    out = capsys.readouterr().out
    assert "Ski Season Campaign offer  2025-11-06 ~ 2025-11-15  2 条 Offer" in out
    assert "On（最接近：On Running" in out and "试运行" in out
    assert not LyOffer.objects.exists()
    with pytest.raises(CommandError):
        call_command("import_ly_offers", str(tmp_path / "missing.xlsx"), "--village", "SZV", "--year", "2025")
