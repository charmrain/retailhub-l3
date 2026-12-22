from django.urls import reverse

from apps.accounts.tests.helpers import give_villages
from apps.offers.models import LyOffer, OfferSubmission
from apps.offers.tests.test_period_comparable import current, group, history, user  # noqa: F401

import pytest

pytestmark = pytest.mark.django_db


@pytest.fixture
def historical():
    g = group("2026-02-06", "2026-03-03", "2026 Feb Offer", kind="history")
    history(g, "ONLY-SZV historic text\nwith original line break", village="SZV", brand="Unmatched brand")
    history(g, "PRIVATE-SHV text", village="SHV", brand="Private brand")
    return g


def test_offer_overview_picker_and_history_work_without_a_current_offer(client, user, historical):
    give_villages(user, {"SZV"})
    client.force_login(user)
    url = reverse("offers:review")
    response = client.get(url, {"period_from": "2026-02-06", "period_to": "2026-03-03"})
    assert response.status_code == 200
    assert f'data-picker-option="{historical.pk}"' in response.content.decode()
    assert '2026 Feb Offer' in response.content.decode()
    assert "Historical Offers" not in response.content.decode()

    response = client.get(url, {"period": historical.pk, "village": "SZV"})
    html = response.content.decode()
    assert response.status_code == 200
    assert "ONLY-SZV historic text\nwith original line break" in html
    assert "PRIVATE-SHV" not in html and "Private brand" not in html
    assert 'class="data review"' in html and 'class="stats three"' not in html
    assert "Historical Offers" not in html and "历史 Offer" not in html
    assert reverse("offers:review_export") not in html
    assert not OfferSubmission.objects.exists()
    target_entry = [x for x in response.context["nav"] if x["url"].startswith(reverse("reports:overview"))][0]
    assert target_entry["url"] == reverse("reports:overview") + f"?period={historical.pk}&village=SZV"


def test_history_is_separate_in_date_range_and_respects_brand_and_village(client, user, current, historical):
    client.force_login(user)
    url = reverse("offers:review")
    params = {"from": "2026-03-03", "to": "2026-11-29", "village": "SZV", "search": "unmatched"}
    response = client.get(url, params)
    assert response.status_code == 200
    html = response.content.decode()
    assert html.count('class="data review"') == 1 and "ONLY-SZV" in html and "PRIVATE-SHV" not in html
    assert response.context["summary"]["total"] == 0
    assert response.context["lists"][0]["selected"] == ("SZV",)
    assert client.get(url, {k: v for k, v in params.items() if k != "search"}).context["summary"]["total"] == 0
    response = client.get(url, {**params, "from": "2026-03-04"})
    assert "ONLY-SZV" not in response.content.decode()
    response = client.get(url, {"period": current.submission.period_id})
    assert response.status_code == 200 and "ONLY-SZV" not in response.content.decode()


def test_history_id_does_not_widen_village_access_or_become_current_for_other_modules(client, user, historical):
    give_villages(user, {"SHV"})
    client.force_login(user)
    for route in ("pop:index", "offers:review_export"):
        assert client.get(reverse(route), {"period": historical.pk}).status_code == 404
    give_villages(user, {"NO_ACCESS"})
    new_response = client.get(reverse("offers:review"), {"period": historical.pk})
    assert new_response.status_code == 404
    assert client.get(reverse("reports:overview"), {"period": historical.pk}).status_code == 404


def test_archived_original_and_standardized_text_use_the_same_overview_columns(client, user, historical):
    row = LyOffer.objects.get(period=historical, village_id="SZV")
    row.standardized_copy = {"state": "ready", "cn": "精选商品3折起", "en": "SELECTED ITEMS UP TO 70% OFF", "is_offer": True}
    row.save(update_fields=["standardized_copy"])
    client.force_login(user)
    html = client.get(reverse("offers:review"), {"period": historical.pk, "village": "SZV"}).content.decode()
    assert '<td class="original">' in html and 'ONLY-SZV historic text' in html
    assert '<td class="result">' in html and '<span class="cn">精选商品3折起</span>' in html
    assert '<span class="en">SELECTED ITEMS UP TO 70% OFF</span>' in html
    assert 'data-edit-copy' not in html


def test_standardization_uses_only_the_selected_batch_original_and_leaves_comparison_copy(historical, monkeypatch):
    from io import StringIO
    from django.core.management import call_command
    from django.core.management.base import CommandError
    from apps.ai.client import AIError
    from apps.ai.schemas import StandardizeOutput
    from apps.ai.standardize import StandardizeResult
    from apps.offers.management.commands import standardize_history_offers as command

    archives = LyOffer.objects.filter(period=historical)
    archives.update(source_file="batch.xlsx · Feb Offer", std_text_en="VERIFIED COMPARISON TEXT")
    first = archives.get(village_id="SZV")
    another = history(historical, "another file", village="SZV", brand="Another brand")
    another.source_file = "other.xlsx · Feb Offer"
    another.save(update_fields=["source_file"])
    calls = []

    def fail(brand, original, *, object_ref):
        calls.append((brand, original, object_ref))
        raise AIError("offline failure")

    args = ["standardize_history_offers", "--village", "SZV", "--file", "batch.xlsx"]
    monkeypatch.setattr(command, "standardize", fail)
    with pytest.raises(CommandError):
        call_command(*args, stdout=StringIO(), stderr=StringIO())
    first.refresh_from_db()
    assert first.standardized_copy["state"] == "failed"

    def success(brand, original, *, object_ref):
        calls.append((brand, original, object_ref))
        return StandardizeResult(StandardizeOutput(standardized_cn="精选商品3折起", standardized_en="SELECTED ITEMS 70% OFF"), "test", "standardize_v3:test")

    monkeypatch.setattr(command, "standardize", success)
    for _ in range(2):
        call_command(*args, stdout=StringIO())
    first.refresh_from_db()
    assert calls == [(first.brand_name, first.offer_text, f"ly_offer:{first.pk}")] * 2
    assert first.standardized_copy["cn"] == "精选商品3折起" and first.standardized_copy["state"] == "ready"
    assert first.text == "VERIFIED COMPARISON TEXT"
    assert not archives.get(village_id="SHV").standardized_copy
    another.refresh_from_db()
    assert not another.standardized_copy
    assert not OfferSubmission.objects.exists()
