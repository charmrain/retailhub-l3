import httpx
import pytest

from apps.offers.brand_service import BrandServiceClient
from apps.offers.models import OfferSubmission, SyncRun
from apps.offers.sync import run_incremental
from apps.offers.tests.helpers import at
from apps.stores.models import Store

pytestmark = pytest.mark.django_db
MOCK_PATH = "/dev/mock-brand-service/api/retailhub/offers"


@pytest.fixture
def debug_on(settings):
    settings.DEBUG = True
    settings.BRAND_SERVICE_API_KEY = "dev-key"


def get(client, **params):
    return client.get(MOCK_PATH, params, headers={"X-API-Key": "dev-key"})


def test_mock_is_hidden_unless_debug(client, settings):
    settings.DEBUG = False
    assert client.get(MOCK_PATH).status_code == 404


def test_mock_checks_the_api_key(client, debug_on):
    assert client.get(MOCK_PATH).status_code == 401
    assert get(client).status_code == 200


def test_mock_filters_and_pages(client, debug_on):
    assert get(client).json()["total"] == 6
    week = get(client, week_start="2026-10-26").json()
    assert [item["id"] for item in week["items"]] == ["OF20261026000045"]
    recent = get(client, updated_since="2026-11-02T15:00:00+08:00").json()
    assert {item["lease_id"] for item in recent["items"]} == {"GGOOH3", "BONPS2", "NEWXH1"}
    page_two = get(client, page=2, page_size=4).json()
    assert (page_two["page"], len(page_two["items"])) == (2, 2)


def test_mock_rejects_bad_parameters(client, debug_on):
    assert get(client, updated_since="soon").status_code == 400


def test_sync_runs_end_to_end_against_the_mock(client, debug_on):
    for lease_id in ("GGOOH3", "ISMIS1", "ERDOS9", "BONPS2"):
        Store.objects.create(
            lease_id=lease_id, village_id="SH1", lease_type="Retail",
            brand_name=lease_id, brand_key=lease_id, synced_at=at(1),
        )

    def forward(request):  # route the client's HTTP calls into the Django test client
        response = client.get(request.url.path, dict(request.url.params), headers={"X-API-Key": request.headers["X-API-Key"]})
        return httpx.Response(response.status_code, content=response.content, headers={"content-type": response["Content-Type"]})

    api = BrandServiceClient("http://testserver/dev/mock-brand-service", "dev-key", transport=httpx.MockTransport(forward))
    run = run_incremental(api)

    assert run.status == SyncRun.Status.SUCCESS
    assert run.inserted == 6
    assert run.unknown_leases == ["NEWXH1"]
    assert OfferSubmission.objects.get(lease_id="BONPS2").status == OfferSubmission.Status.WITHDRAWN
