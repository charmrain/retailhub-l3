"""Signed shopOffer/openPage client, staged independently of the legacy sync adapter.

The v1.1 contract (店铺Offer对外查询接口文档_20261117.md) filters by
update_time >= updateTime, ordered by update_time ASC, id ASC. Keep native dates,
AUTO/CUSTOM period type and metadata: no upstream status, version or local period
key is invented. Closed-boundary repeats are left for the persistence adapter.
"""

import hashlib
import secrets
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from zoneinfo import ZoneInfo

import httpx
from django.conf import settings

from apps.offers.brand_service import BrandServiceError

OFFERS_PATH = "/cms/shopOffer/openPage"
SHANGHAI = ZoneInfo("Asia/Shanghai")
TIME_FORMAT = "%Y-%m-%d %H:%M:%S"


def _sign_values(value):
    if isinstance(value, dict):
        return "".join(_sign_values(value[key]) for key in sorted(value))
    if isinstance(value, list):
        return "".join(_sign_values(item) for item in value if isinstance(item, dict))
    if value is None or (isinstance(value, str) and not value.strip()):
        return ""
    if isinstance(value, bool):
        return str(value).lower()
    return str(value)


def sign_request(params, sign_key):
    """Sorted values only, no separators; exclude the root sign without mutating params."""
    raw = _sign_values({key: value for key, value in params.items() if key != "sign"})
    return hashlib.sha256((raw + sign_key).encode("utf-8")).hexdigest().upper()


def parse_shanghai_time(value):
    """Strict source timestamp (also used for the read-only command's argument)."""
    if not isinstance(value, str):
        raise ValueError("时间格式应为 yyyy-MM-dd HH:mm:ss")
    try:
        moment = datetime.strptime(value, TIME_FORMAT)
    except ValueError:
        raise ValueError("时间格式应为 yyyy-MM-dd HH:mm:ss") from None
    if moment.strftime(TIME_FORMAT) != value:
        raise ValueError("时间格式应为 yyyy-MM-dd HH:mm:ss")
    return moment.replace(tzinfo=SHANGHAI)


@dataclass(frozen=True)
class ShopOfferRecord:
    id: str
    lease_id: str
    village_id: str
    period_type: str
    start_date: date
    end_date: date
    content: str
    created_at: datetime
    updated_at: datetime
    raw: dict  # Original metadata, including week fields, brand and store names.


@dataclass
class ShopOfferResult:
    offers: list[ShopOfferRecord] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def parse_shop_offer(raw):
    if not isinstance(raw, dict):
        raise ValueError("数据项必须为 JSON 对象")
    for key in ("id", "leaseId", "villageId", "startDate", "endDate", "createTime", "updateTime"):
        if not isinstance(raw.get(key), str) or not raw[key].strip():
            raise ValueError(f"{key} 必须为非空字符串")
    if raw["villageId"] not in {"SH1", "SZ1"}:
        raise ValueError("villageId 仅支持 SH1、SZ1")
    if not isinstance(raw.get("content"), str):
        raise ValueError("content 必须为字符串")
    if not isinstance(raw.get("periodType"), str) or raw["periodType"] not in {"AUTO", "CUSTOM"}:
        raise ValueError("periodType 仅支持 AUTO、CUSTOM")
    try:
        start, end = date.fromisoformat(raw["startDate"]), date.fromisoformat(raw["endDate"])
    except ValueError:
        raise ValueError("startDate/endDate 格式应为 yyyy-MM-dd") from None
    if start.isoformat() != raw["startDate"] or end.isoformat() != raw["endDate"]:
        raise ValueError("startDate/endDate 格式应为 yyyy-MM-dd")
    if start > end:
        raise ValueError("startDate 不能晚于 endDate")
    timestamps = {}
    for key in ("createTime", "updateTime"):
        try:
            timestamps[key] = parse_shanghai_time(raw[key])
        except ValueError as exc:
            raise ValueError(f"{key}：{exc}") from None
    return ShopOfferRecord(
        id=raw["id"], lease_id=raw["leaseId"], village_id=raw["villageId"],
        period_type=raw["periodType"], start_date=start, end_date=end, content=raw["content"],
        created_at=timestamps["createTime"], updated_at=timestamps["updateTime"], raw=dict(raw),
    )


class ShopOfferClient:
    def __init__(self, base_url=None, app_key=None, sign_key=None, *, transport=None,
                 retries=2, backoff_seconds=2.0):
        self.base_url = (settings.BRAND_SERVICE_API_URL if base_url is None else base_url).rstrip("/")
        self._app_key = settings.BRAND_SERVICE_APP_KEY if app_key is None else app_key
        self._sign_key = settings.BRAND_SERVICE_SIGN_KEY if sign_key is None else sign_key
        for name, value in (("BRAND_SERVICE_API_URL", self.base_url),
                            ("BRAND_SERVICE_APP_KEY", self._app_key),
                            ("BRAND_SERVICE_SIGN_KEY", self._sign_key)):
            if not value or not value.strip():
                raise BrandServiceError(f"{name} 未配置")
        self.retries = retries
        self.backoff_seconds = backoff_seconds
        self._http = httpx.Client(transport=transport, timeout=settings.BRAND_SERVICE_TIMEOUT_SECONDS)

    def close(self):
        self._http.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def fetch(self, *, updated_since=None, village_id=None):
        """One request returns all matching records. No pagination or implicit date fallback.

        Omitted updated_since is available for deliberate initialization only; the
        diagnostic command requires it. Naive datetimes are interpreted in Shanghai.
        """
        params = {"appKey": self._app_key, "methodVer": settings.BRAND_SERVICE_METHOD_VERSION}
        if updated_since is not None:
            if not isinstance(updated_since, datetime):
                raise BrandServiceError("updated_since 必须为 datetime")
            moment = updated_since.replace(tzinfo=SHANGHAI) if updated_since.tzinfo is None else updated_since
            params["updateTime"] = moment.astimezone(SHANGHAI).strftime(TIME_FORMAT)
        if village_id is not None:
            if not isinstance(village_id, str) or village_id.strip().upper() not in {"SH1", "SZ1"}:
                raise BrandServiceError("villageId 仅支持 SH1、SZ1")
            params["villageId"] = village_id.strip().upper()
        rows = self._post(params)
        result = ShopOfferResult()
        for index, raw in enumerate(rows, start=1):
            try:
                result.offers.append(parse_shop_offer(raw))
            except ValueError as exc:
                record_id = raw.get("id", "无 id") if isinstance(raw, dict) else "无 id"
                result.errors.append(f"第 {index} 条记录 {record_id}：{exc}")
        return result

    def _message(self, body):
        message = body.get("message") or body.get("msg") or "未提供错误说明"
        return str(message).replace(self._sign_key, "[REDACTED]")[:300]

    def _post(self, params):
        for attempt in range(self.retries + 1):
            body = {**params, "nonceStr": secrets.token_hex(16)}
            body["sign"] = sign_request(body, self._sign_key)
            try:
                response = self._http.post(self.base_url + OFFERS_PATH, json=body)
            except httpx.TransportError as exc:
                problem = f"连接失败（{type(exc).__name__}）"
            else:
                if response.status_code >= 500:
                    problem = f"服务端错误：HTTP {response.status_code}"
                elif not 200 <= response.status_code < 300:
                    try:
                        error = response.json()
                    except ValueError:
                        error = {}
                    message = self._message(error) if isinstance(error, dict) else "响应格式错误"
                    raise BrandServiceError(f"请求被拒绝：HTTP {response.status_code} {message}")
                else:
                    try:
                        data = response.json()
                    except ValueError:
                        raise BrandServiceError(f"返回的不是 JSON（HTTP {response.status_code}）") from None
                    if not isinstance(data, dict):
                        raise BrandServiceError("响应必须为 JSON 对象")
                    code = data.get("code")
                    if code == "S999":
                        problem = f"服务端业务错误 S999：{self._message(data)}"
                    elif data.get("success") is not True or code != "0000":
                        safe_code = str(code).replace(self._sign_key, "[REDACTED]")[:100]
                        raise BrandServiceError(f"接口业务失败（code={safe_code}）：{self._message(data)}")
                    elif not isinstance(data.get("data"), list):
                        raise BrandServiceError("成功响应的 data 必须为数组")
                    else:
                        return data["data"]
            if attempt < self.retries:
                time.sleep(self.backoff_seconds * (attempt + 1))
        raise BrandServiceError(f"重试 {self.retries} 次后仍失败，{problem}")
