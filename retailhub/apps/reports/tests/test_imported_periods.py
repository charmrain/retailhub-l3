from io import BytesIO

import pytest
from django.urls import reverse
from openpyxl import load_workbook

from apps.accounts.tests.helpers import give_villages
from apps.offers.models import ComparableRun, OfferSubmission
from apps.offers.tests.test_period_comparable import group, history, offer, store, user  # noqa: F401

pytestmark = pytest.mark.django_db


@pytest.fixture
def february():
    g = group("2026-02-06", "2026-03-03", "2026 Feb Offer", kind="history")
    history(g, "FEB SZV raw 6折", village="SZV", brand="Alpha")
    history(g, "FEB SZV raw full price", village="SZV", brand="Omega")
    history(g, "SHV PRIVATE", village="SHV", brand="Secret")
    return g


def test_left_picker_and_brand_search_find_imported_offers_without_submissions(client, user, february):
    give_villages(user, {"SZV"})
    client.force_login(user)
    response = client.get(reverse("reports:overview"), {"period_from": "2026-02-06", "period_to": "2026-11-29"})
    assert response.status_code == 200
    assert february.pk in [choice["period"].pk for choice in response.context["period_choices"]]
    response = client.get(reverse("reports:overview"), {"period": february.pk, "search": "ALPHA"})
    html = response.content.decode()
    assert response.status_code == 200
    assert "FEB SZV raw 6折" in html and "2026/02/06–2026/03/03" in html
    assert "FEB SZV raw full price" not in html and "SHV PRIVATE" not in html
    assert response.context["summary"]["offer_rows"] == 1
    assert not OfferSubmission.objects.exists()
    assert "/pop/?period=" not in html
    assert client.get(reverse("pop:index"), {"period": february.pk}).status_code == 404


def test_range_shows_operational_and_imported_rows_and_respects_villages(client, user, february):
    store(village="SZV", brand="Current brand")
    offer(group())
    give_villages(user, {"SZV"})
    client.force_login(user)
    response = client.get(reverse("reports:overview"), {"from": "2026-03-03", "to": "2026-11-29"})
    assert {row.brand for row in response.context["rows"]} == {"Alpha", "Omega", "Current brand"}
    assert response.context["summary"]["offer_rows"] == 3
    assert "SHV PRIVATE" not in response.content.decode()
    excluding = client.get(reverse("reports:overview"), {"from": "2026-03-04", "to": "2026-11-29"})
    assert [row.brand for row in excluding.context["rows"]] == ["Current brand"]


def test_imported_left_side_previews_exact_comparables_without_generating_decisions(client, user, february):
    baseline = group("2025-02-06", "2025-03-03", "Prior Feb Offer", kind="history")
    history(baseline, "SZV comparable 7折", village="SZV", brand="Alpha")
    history(baseline, "SHV comparable secret", village="SHV", brand="Alpha")
    client.force_login(user)
    params = {"period": february.pk, "comparable": baseline.pk, "village": "SZV", "search": "Alpha"}
    response = client.get(reverse("reports:overview"), params)
    assert response.status_code == 200
    row, = response.context["rows"]
    assert row.ly_text == "SZV comparable 7折" and row.result == "preview_only"
    assert "data-compare-action" not in response.content.decode()
    assert client.post(reverse("reports:compare", query=params)).status_code == 400
    assert not ComparableRun.objects.exists()
    same = client.get(reverse("reports:overview"), {**params, "comparable": february.pk})
    assert same.context["rows"][0].ly_text == ""


def test_export_matches_imported_view_and_actual_dates(client, user, february):
    client.force_login(user)
    response = client.get(reverse("reports:overview_export"), {"period": february.pk, "search": "Alpha"})
    assert response.status_code == 200
    sheet = load_workbook(BytesIO(response.content)).active
    assert sheet.max_row == 2
    row = list(sheet.values)[1]
    assert row[:4] == ("2026/02/06–2026/03/03", "Alpha", None, "SZV")
    assert "FEB SZV raw 6折" in row
