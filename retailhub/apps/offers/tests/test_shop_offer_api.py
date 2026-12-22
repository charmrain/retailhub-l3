"""Signed openPage v1.1 contract, including updateTime and AUTO/CUSTOM periods."""
import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from io import StringIO

import httpx
import pytest
from django.core.management import CommandError, call_command

from apps.offers.brand_service import BrandServiceError
from apps.offers.shop_offer_api import ShopOfferClient, sign_request

SINCE = datetime(2026, 11, 17, 1, 2, 3, tzinfo=timezone.utc)


def item(**overrides):
    raw = {
        "id": "9007199254740993123", "leaseId": "SH1-001", "villageId": "SH1",
        "villageName": "上海", "storeName": "示例品牌", "storeType": "零售",
        "brandIdentity": "EXAMPLE", "startDate": "2026-11-16", "endDate": "2026-11-29",
        "periodType": "AUTO",
        "weekYear": 2026, "weekNo": 47, "weekYearEnd": 2026, "weekNoEnd": 48,
        "content": "全场 8 折", "createTime": "2026-11-10 09:30:00", "updateTime": "2026-11-17 09:30:00",
    }
    raw.update(overrides)
    return raw


def response(items=None, **overrides):
    body = {"success": True, "code": "0000", "msg": "操作成功", "data": [] if items is None else items}
    body.update(overrides)
    return httpx.Response(200, json=body)


def client(handler):
    return ShopOfferClient("https://bs.test/", "brand-offer", "test-sign-key",
        transport=httpx.MockTransport(handler), backoff_seconds=0)


def test_legacy_document_signature_vector_and_excluded_sign():
    params = {"appKey": "brand-offer", "createTime": "2026-11-10 00:00:00",
              "methodVer": "1.0", "nonceStr": "123456789", "villageId": "SH1"}
    expected = "341477C8C7503B0EC2467FF201E91404F5D9A1153D2E668770E5F79362E9FF91"
    assert sign_request(params, "example-sign-key") == expected
    assert sign_request({**params, "sign": "old", "empty": "", "null": None}, "example-sign-key") == expected


def test_signature_uses_utf8_sorted_values_and_preserves_value_spaces():
    assert sign_request({"z": " 中文 ", "a": "1", "blank": "   "}, "key") == hashlib.sha256("1 中文 key".encode()).hexdigest().upper()


def test_post_signs_exact_update_time_body_and_no_api_key_header():
    seen = []
    def handler(request):
        seen.append(request)
        return response([item()])
    with client(handler) as api:
        result = api.fetch(updated_since=SINCE, village_id="SH1")
    assert len(seen) == 1
    request, body = seen[0], json.loads(seen[0].content)
    assert request.method == "POST" and str(request.url) == "https://bs.test/cms/shopOffer/openPage"
    assert request.headers["Content-Type"] == "application/json"
    assert "X-API-Key" not in request.headers and "X-Signature" not in request.headers
    assert set(body) == {"appKey", "methodVer", "nonceStr", "updateTime", "villageId", "sign"}
    assert body["appKey"] == "brand-offer" and body["methodVer"] == "1.0"
    assert body["updateTime"] == "2026-11-17 09:02:03"
    assert body["sign"] == sign_request(body, "test-sign-key")
    assert "test-sign-key" not in request.content.decode()
    assert len(result.offers) == 1 and not result.errors


def test_native_record_preserves_dates_metadata_and_id_without_inventing_status_or_version():
    raw = item(content="中文" * 10000)
    with client(lambda request: response([raw])) as api:
        offer = api.fetch(updated_since=SINCE).offers[0]
    assert offer.id == raw["id"] and offer.lease_id == "SH1-001" and offer.village_id == "SH1"
    assert offer.content == raw["content"]
    assert offer.start_date == date(2026, 11, 16) and offer.end_date == date(2026, 11, 29)
    assert offer.created_at.utcoffset() == timedelta(hours=8)
    assert offer.updated_at.isoformat() == "2026-11-17T09:30:00+08:00" and offer.raw == raw
    assert not hasattr(offer, "version") and not hasattr(offer, "status")


def test_naive_input_is_shanghai_and_optional_filters_are_omitted():
    seen = []
    def handler(request):
        seen.append(json.loads(request.content))
        return response()
    with client(handler) as api:
        api.fetch(updated_since=datetime(2026, 11, 17, 9, 0))
        api.fetch()
    assert seen[0]["updateTime"] == "2026-11-17 09:00:00" and "villageId" not in seen[0]
    assert "updateTime" not in seen[1] and "createTime" not in seen[1]
    assert seen[0]["nonceStr"] != seen[1]["nonceStr"]


@pytest.mark.parametrize("first", [503, "S999", "connect"])
def test_transient_failures_retry_with_fresh_nonce(first):
    seen = []
    def handler(request):
        seen.append(json.loads(request.content))
        if len(seen) == 1:
            if first == "connect":
                raise httpx.ConnectError("connection refused", request=request)
            if first == "S999":
                return response(success=False, code="S999", msg="查询失败，请稍后重试", data="{success: false}")
            return httpx.Response(first)
        return response([item()])
    with client(handler) as api:
        assert len(api.fetch(updated_since=SINCE).offers) == 1
    assert len(seen) == 2 and seen[0]["nonceStr"] != seen[1]["nonceStr"]
    assert all(body["sign"] == sign_request(body, "test-sign-key") for body in seen)


def test_retry_exhaustion_keeps_existing_two_retries_default():
    seen = []
    def handler(request):
        seen.append(request)
        return httpx.Response(502)
    with client(handler) as api, pytest.raises(BrandServiceError, match="重试 2 次.*HTTP 502"):
        api.fetch(updated_since=SINCE)
    assert len(seen) == 3


@pytest.mark.parametrize("status,body,match", [
    (400, {"success": False, "code": 400, "message": "签名验证失败", "data": None}, "签名验证失败"),
    (200, {"success": False, "code": "S400", "msg": "updateTime 格式错误", "data": "{success: false}"}, "S400"),
    (200, {"success": False, "code": "0000", "data": []}, "业务失败"),
])
def test_permanent_failures_are_not_retried(status, body, match):
    seen = []
    def handler(request):
        seen.append(request)
        return httpx.Response(status, json=body)
    with client(handler) as api, pytest.raises(BrandServiceError, match=match):
        api.fetch(updated_since=SINCE)
    assert len(seen) == 1


@pytest.mark.parametrize("body", [[], None, {"data": []},
    {"success": True, "code": "0000", "data": None},
    {"success": True, "code": "0000", "data": "[]"},
    {"success": "true", "code": "0000", "data": []},
])
def test_malformed_envelope_is_not_an_empty_success(body):
    with client(lambda request: httpx.Response(200, json=body)) as api:
        with pytest.raises(BrandServiceError):
            api.fetch(updated_since=SINCE)


def test_non_json_and_redirect_are_not_success():
    for status, match in [(200, "JSON"), (302, "HTTP 302")]:
        with client(lambda request: httpx.Response(status, text="<html>login</html>")) as api:
            with pytest.raises(BrandServiceError, match=match):
                api.fetch(updated_since=SINCE)


@pytest.mark.parametrize("bad", [None, [], "oops", item(id=9007199254740993123),
    item(leaseId=""), item(updateTime="yesterday"), item(startDate="2026-2-1"),
    item(endDate="2026-11-01"), item(content=None), item(villageId="OTHER"),
])
def test_invalid_records_reported_without_losing_valid_records(bad):
    with client(lambda request: response([bad, item()])) as api:
        result = api.fetch(updated_since=SINCE)
    assert len(result.offers) == 1 and len(result.errors) == 1


def test_secret_not_in_error_even_if_remote_echoes_it():
    with client(lambda request: response(success=False, code="S400", msg="bad test-sign-key")) as api:
        with pytest.raises(BrandServiceError) as exc:
            api.fetch(updated_since=SINCE)
    assert "test-sign-key" not in str(exc.value)


def test_reads_signed_config_and_closes_http_client(settings):
    settings.BRAND_SERVICE_API_URL = "https://configured.test"
    settings.BRAND_SERVICE_APP_KEY = "configured-app"
    settings.BRAND_SERVICE_SIGN_KEY = "configured-sign"
    settings.BRAND_SERVICE_METHOD_VERSION = "1.0"
    settings.BRAND_SERVICE_TIMEOUT_SECONDS = 20
    with ShopOfferClient(transport=httpx.MockTransport(lambda request: response())) as api:
        assert api.base_url == "https://configured.test" and api._http.timeout.read == 20
        api.fetch(updated_since=SINCE)
    assert api._http.is_closed


@pytest.mark.parametrize("overrides,match", [
    ({"base_url": ""}, "BRAND_SERVICE_API_URL"),
    ({"app_key": ""}, "BRAND_SERVICE_APP_KEY"),
    ({"sign_key": ""}, "BRAND_SERVICE_SIGN_KEY"),
])
def test_missing_required_config_fails_before_request(overrides, match):
    with pytest.raises(BrandServiceError, match=match):
        ShopOfferClient(**{"base_url": "https://bs.test", "app_key": "app", "sign_key": "secret", **overrides})


def test_read_only_command_uses_incremental_filter_and_reports_summary(monkeypatch):
    from apps.offers.management.commands import check_brand_service as command
    seen = []
    def handler(request):
        seen.append(json.loads(request.content))
        return response([item()])
    monkeypatch.setattr(command, "ShopOfferClient", lambda: client(handler))
    out = StringIO()
    call_command("check_brand_service", updated_since="2026-11-17 09:00:00", village="SH1", stdout=out)
    assert "读取 1 条" in out.getvalue() and "未写入" in out.getvalue()
    assert "全场" not in out.getvalue() and "test-sign-key" not in out.getvalue()
    assert seen[0]["updateTime"] == "2026-11-17 09:00:00" and seen[0]["villageId"] == "SH1"


def test_read_only_command_rejects_bad_date_before_request(monkeypatch):
    from apps.offers.management.commands import check_brand_service as command
    monkeypatch.setattr(command, "ShopOfferClient", lambda: pytest.fail("request on invalid date"))
    with pytest.raises(CommandError, match="yyyy-MM-dd HH:mm:ss"):
        call_command("check_brand_service", updated_since="bad")


def test_read_only_command_requires_explicit_incremental_start():
    with pytest.raises(CommandError, match="updated-since"):
        call_command("check_brand_service")


def test_read_only_command_reports_record_errors_as_failure(monkeypatch):
    from apps.offers.management.commands import check_brand_service as command
    monkeypatch.setattr(command, "ShopOfferClient", lambda: client(lambda request: response([item(), item(id="bad", leaseId="")])))
    out, err = StringIO(), StringIO()
    with pytest.raises(CommandError, match="1 条异常"):
        call_command("check_brand_service", updated_since="2026-11-17 09:00:00", stdout=out, stderr=err)
    assert "bad" in err.getvalue() and "未写入" in out.getvalue()


def test_nested_signing_matches_document_object_and_array_rules():
    params = {"z": [{"b": "2", "a": "1"}, 99, "ignored", {"a": "3"}],
              "a": {"z": None, "a": True}, "sign": "excluded"}
    assert sign_request(params, "key") == hashlib.sha256(b"true123key").hexdigest().upper()


@pytest.mark.parametrize("village", ["SHV", "", 123])
def test_bad_village_is_not_sent(village):
    with client(lambda request: pytest.fail("invalid village sent")) as api:
        with pytest.raises(BrandServiceError, match="villageId"):
            api.fetch(updated_since=SINCE, village_id=village)


def test_documented_village_normalization():
    seen = []
    def handler(request):
        seen.append(json.loads(request.content))
        return response()
    with client(handler) as api:
        api.fetch(updated_since=SINCE, village_id=" sz1 ")
    assert seen[0]["villageId"] == "SZ1"


def test_empty_result_is_successful_without_creating_records():
    with client(lambda request: response()) as api:
        result = api.fetch(updated_since=SINCE)
    assert result.offers == [] and result.errors == []


def test_authentication_app_key_is_not_silently_trimmed():
    seen = []
    def handler(request):
        seen.append(json.loads(request.content))
        return response()
    with ShopOfferClient("https://bs.test", " app ", "key", transport=httpx.MockTransport(handler)) as api:
        api.fetch(updated_since=SINCE)
    assert seen[0]["appKey"] == " app "
    assert seen[0]["sign"] == sign_request(seen[0], "key")


def test_command_surfaces_transport_failure_without_reporting_success(monkeypatch):
    from apps.offers.management.commands import check_brand_service as command
    def handler(request):
        raise httpx.ReadTimeout("test-sign-key should never be printed", request=request)
    monkeypatch.setattr(command, "ShopOfferClient", lambda: client(handler))
    out = StringIO()
    with pytest.raises(CommandError, match="调用失败.*ReadTimeout") as exc:
        call_command("check_brand_service", updated_since="2026-11-17 09:00:00", stdout=out)
    assert "test-sign-key" not in str(exc.value) and out.getvalue() == ""


def test_s999_exhaustion_is_failure_not_successful_empty_result():
    seen = []
    def handler(request):
        seen.append(request)
        return response(success=False, code="S999", msg="查询失败", data="{success: false}")
    with client(handler) as api, pytest.raises(BrandServiceError, match="重试 2 次.*S999"):
        api.fetch(updated_since=SINCE)
    assert len(seen) == 3


def test_bad_timestamp_error_names_record_and_source_field():
    with client(lambda request: response([item(id="BAD-TIME", updateTime="not-a-time")])) as api:
        result = api.fetch(updated_since=SINCE)
    assert "BAD-TIME" in result.errors[0] and "updateTime" in result.errors[0]



def test_v11_document_signature_vector_and_excluded_sign():
    params = {"appKey": "brand-offer", "updateTime": "2026-11-10 00:00:00",
              "methodVer": "1.0", "nonceStr": "123456789", "villageId": "SH1"}
    expected = "1E17A364AC4A480ED6ABE5D68208866FAB7DDC354C6105C49611CD71C0F801FD"
    assert sign_request(params, "example-sign-key") == expected
    assert sign_request({**params, "sign": "old"}, "example-sign-key") == expected


@pytest.mark.parametrize("period_type,start,end", [
    ("AUTO", "2026-11-16", "2026-11-29"),
    ("CUSTOM", "2026-11-18", "2026-12-03"),
])
def test_v11_period_type_and_exact_dates_are_preserved(period_type, start, end):
    raw = item(periodType=period_type, startDate=start, endDate=end)
    with client(lambda request: response([raw])) as api:
        record = api.fetch(updated_since=SINCE).offers[0]
    assert record.period_type == period_type
    assert record.start_date.isoformat() == start and record.end_date.isoformat() == end
    assert record.raw == raw


@pytest.mark.parametrize("value", [None, "", "WEEKLY", 1])
def test_v11_invalid_period_type_is_reported_not_guessed(value):
    with client(lambda request: response([item(id="BAD-PERIOD", periodType=value)])) as api:
        result = api.fetch(updated_since=SINCE)
    assert not result.offers and len(result.errors) == 1
    assert "BAD-PERIOD" in result.errors[0] and "periodType" in result.errors[0]


def test_v11_missing_period_type_is_reported_not_defaulted_to_auto():
    raw = item()
    del raw["periodType"]
    with client(lambda request: response([raw])) as api:
        result = api.fetch(updated_since=SINCE)
    assert not result.offers and "periodType" in result.errors[0]


def test_configured_domain_and_trailing_slash_use_exact_signed_endpoint():
    seen = []
    def handler(request):
        seen.append(request)
        return response()
    with ShopOfferClient("https://portal1.valueretailchina.com/", "app", "test-key",
                         transport=httpx.MockTransport(handler)) as api:
        api.fetch(updated_since=SINCE)
    assert str(seen[0].url) == "https://portal1.valueretailchina.com/cms/shopOffer/openPage"


def test_v11_closed_time_boundary_keeps_all_ids_and_old_created_record_updates():
    boundary = "2026-11-17 09:30:00"
    seen = []
    def handler(request):
        seen.append(json.loads(request.content))
        return response([
            item(id="1001", createTime="2026-01-01 09:00:00", updateTime=boundary, content="updated offer"),
            item(id="1002", updateTime=boundary),
        ])
    with client(handler) as api:
        first = api.fetch(updated_since=SINCE)
        second = api.fetch(updated_since=max(record.updated_at for record in first.offers))
    assert seen[1]["updateTime"] == boundary and "createTime" not in seen[1]
    assert [record.id for record in second.offers] == ["1001", "1002"]
    assert second.offers[0].content == "updated offer" and not second.errors
