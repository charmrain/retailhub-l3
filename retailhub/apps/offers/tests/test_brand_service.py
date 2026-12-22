from datetime import date, datetime, timedelta
from datetime import timezone as dt_timezone

import httpx
import pytest

from apps.offers.brand_service import BrandServiceClient, BrandServiceError


def item(**overrides):
    values = {
        "id": "OF1",
        "lease_id": "GGOOH3",
        "week_start": "2026-11-02",
        "week_label": "2026-W45",
        "status": "active",
        "offer_text": "Selected items 30% off",
        "version": 1,
        "submitted_by": "U1",
        "submitted_at": "2026-11-02T10:15:00+08:00",
        "updated_by": "U1",
        "updated_at": "2026-11-02T10:15:00+08:00",
    }
    values.update(overrides)
    return values


def page_response(items, page=1, page_size=500, total=None):
    body = {"page": page, "page_size": page_size, "total": len(items) if total is None else total, "items": items}
    return httpx.Response(200, json=body)


def make_client(handler):
    return BrandServiceClient(
        "https://bs.test", "secret-key", transport=httpx.MockTransport(handler), backoff_seconds=0
    )


def test_fetch_follows_the_server_page_size():
    items = [item(id=f"OF{n}", lease_id=f"L{n}") for n in range(3)]

    def handler(request):
        page = int(request.url.params["page"])
        return page_response(items[(page - 1) * 2 : page * 2], page=page, page_size=2, total=3)

    result = make_client(handler).fetch()

    assert [offer.id for offer in result.offers] == ["OF0", "OF1", "OF2"]


def test_sends_api_key_and_filters():
    seen = []

    def handler(request):
        seen.append(request)
        return page_response([])

    since = datetime(2026, 11, 3, 9, 35, tzinfo=dt_timezone(timedelta(hours=8)))
    make_client(handler).fetch(updated_since=since, week_start=date(2026, 11, 2))

    request = seen[0]
    assert request.url.path == "/api/retailhub/offers"
    assert request.headers["X-API-Key"] == "secret-key"
    assert request.url.params["updated_since"] == "2026-11-03T09:35:00+08:00"
    assert request.url.params["week_start"] == "2026-11-02"


def test_server_errors_are_retried():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(503) if len(calls) == 1 else page_response([item()])

    assert len(make_client(handler).fetch().offers) == 1
    assert len(calls) == 2


def test_gives_up_after_two_retries():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(502)

    with pytest.raises(BrandServiceError, match="HTTP 502"):
        make_client(handler).fetch()
    assert len(calls) == 3


def test_connection_errors_are_retried():
    calls = []

    def handler(request):
        calls.append(request)
        raise httpx.ConnectError("connection refused")

    with pytest.raises(BrandServiceError, match="连接失败"):
        make_client(handler).fetch()
    assert len(calls) == 3


def test_rejected_requests_are_not_retried():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(401, json={"error": "invalid api key"})

    with pytest.raises(BrandServiceError, match="HTTP 401"):
        make_client(handler).fetch()
    assert len(calls) == 1


def test_bad_records_are_reported_and_skipped():
    items = [
        item(),
        item(id="OF2", lease_id=""),
        item(id="OF3", week_start="2026-11-03"),
        item(id="OF4", status="deleted"),
        item(id="OF5", updated_at="yesterday"),
    ]

    result = make_client(lambda request: page_response(items)).fetch()

    assert [offer.id for offer in result.offers] == ["OF1"]
    assert len(result.errors) == 4
    assert "OF2" in result.errors[0] and "lease_id" in result.errors[0]
    assert "不是周一" in result.errors[1]
    assert "deleted" in result.errors[2]
    assert "OF5" in result.errors[3]


def test_a_record_dated_on_the_periods_second_monday_files_under_the_period():
    result = make_client(lambda request: page_response([item(week_start="2026-11-09")])).fetch()

    assert result.offers[0].week_start == date(2026, 11, 2)  # the period 11/02-11/15 starts on its first Monday


def test_timestamps_without_offset_are_shanghai_time():
    result = make_client(lambda request: page_response([item(updated_at="2026-11-03T09:40:00")])).fetch()
    assert result.offers[0].updated_at.utcoffset() == timedelta(hours=8)


def test_missing_url_is_reported():
    with pytest.raises(BrandServiceError, match="BRAND_SERVICE_API_URL"):
        BrandServiceClient(base_url="", api_key="")
