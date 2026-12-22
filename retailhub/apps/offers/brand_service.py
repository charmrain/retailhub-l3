"""Client for the Brand Service offer API (system design 6.2)."""

import time
from dataclasses import dataclass, field
from datetime import date, datetime
from zoneinfo import ZoneInfo

import httpx
from django.conf import settings

from apps.stores import weeks

OFFERS_PATH = "/api/retailhub/offers"
PAGE_SIZE = 500
STATUSES = {"active", "no_offer", "withdrawn"}
REQUIRED_FIELDS = ("id", "lease_id", "week_start", "status", "version", "updated_at")
SHANGHAI = ZoneInfo("Asia/Shanghai")


class BrandServiceError(Exception):
    """The API could not be read, so nothing from this run is applied."""


@dataclass(frozen=True)
class RemoteOffer:
    id: str
    lease_id: str
    week_start: date
    status: str
    offer_text: str
    version: int | None
    submitted_by: str
    submitted_at: datetime | None
    updated_by: str
    updated_at: datetime
    end_date: date | None = None
    period_key: str = ""
    period_name: str = ""
    metadata: dict = field(default_factory=dict)


@dataclass
class FetchResult:
    offers: list[RemoteOffer] = field(default_factory=list)
    # Records that could not be read. They are reported; the rest of the batch still applies.
    errors: list[str] = field(default_factory=list)


def _datetime(value):
    moment = datetime.fromisoformat(value)
    return moment if moment.tzinfo else moment.replace(tzinfo=SHANGHAI)


def parse_offer(raw):
    """One API item -> RemoteOffer. Raises ValueError naming the record and the problem."""
    record = raw.get("id") or "(无 id)"
    missing = [name for name in REQUIRED_FIELDS if raw.get(name) in (None, "")]
    if missing:
        raise ValueError(f"记录 {record}：缺少字段 {', '.join(missing)}")
    if raw["status"] not in STATUSES:
        raise ValueError(f"记录 {record}：status 取值无法识别：{raw['status']}")
    try:
        week_start = date.fromisoformat(raw["week_start"])
        updated_at = _datetime(raw["updated_at"])
        submitted_at = _datetime(raw["submitted_at"]) if raw.get("submitted_at") else None
        version = int(raw["version"])
    except (TypeError, ValueError) as exc:
        raise ValueError(f"记录 {record}：日期或版本号格式不对（{exc}）") from None
    end_date = date.fromisoformat(raw["end_date"]) if raw.get("end_date") else None
    if end_date and end_date < week_start:
        raise ValueError(f"记录 {record}：开始日期晚于结束日期")
    if not end_date and week_start.weekday() != 0:
        raise ValueError(f"记录 {record}：week_start {week_start} 不是周一")
    return RemoteOffer(
        id=str(raw["id"]),
        lease_id=str(raw["lease_id"]).strip(),
        week_start=week_start if end_date else weeks.week_start(week_start),  # a period's second Monday files under the period (its first Monday)
        status=raw["status"],
        offer_text=raw.get("offer_text") or "",
        version=version,
        submitted_by=str(raw.get("submitted_by") or ""),
        submitted_at=submitted_at,
        updated_by=str(raw.get("updated_by") or ""),
        updated_at=updated_at, end_date=end_date, period_key=str(raw.get("period_id") or ""),
        period_name=str(raw.get("period_name") or ""),
    )


class BrandServiceClient:
    def __init__(self, base_url=None, api_key=None, *, transport=None, retries=2, backoff_seconds=2.0):
        self.base_url = (settings.BRAND_SERVICE_API_URL if base_url is None else base_url).rstrip("/")
        api_key = settings.BRAND_SERVICE_API_KEY if api_key is None else api_key
        if not self.base_url:
            raise BrandServiceError("BRAND_SERVICE_API_URL 未配置")
        self.retries = retries
        self.backoff_seconds = backoff_seconds
        headers = {settings.BRAND_SERVICE_API_KEY_HEADER: api_key} if api_key else {}
        self._http = httpx.Client(transport=transport, timeout=settings.BRAND_SERVICE_TIMEOUT_SECONDS, headers=headers)

    def fetch(self, *, updated_since=None, week_start=None):
        """Every record matching the filter, across all pages."""
        params = {"page_size": PAGE_SIZE}
        if updated_since is not None:
            params["updated_since"] = updated_since.astimezone(SHANGHAI).isoformat()
        if week_start is not None:
            params["week_start"] = week_start.isoformat()

        result = FetchResult()
        page = 1
        while True:
            data = self._get_page({**params, "page": page})
            items = data.get("items") or []
            for raw in items:
                try:
                    result.offers.append(parse_offer(raw))
                except ValueError as exc:
                    result.errors.append(str(exc))
            # The server may cap page_size below what was asked for, so page by what it returned.
            page_size = int(data.get("page_size") or PAGE_SIZE)
            if not items or page * page_size >= int(data.get("total") or 0):
                return result
            page += 1

    def _get_page(self, params):
        url = self.base_url + OFFERS_PATH
        for attempt in range(self.retries + 1):
            try:
                response = self._http.get(url, params=params)
            except httpx.TransportError as exc:
                problem = f"连接失败：{exc}"
            else:
                if response.status_code < 400:
                    try:
                        return response.json()
                    except ValueError:
                        raise BrandServiceError(f"返回的不是 JSON（HTTP {response.status_code}）") from None
                if response.status_code < 500:
                    raise BrandServiceError(f"请求被拒绝：HTTP {response.status_code} {response.text[:200]}")
                problem = f"服务端错误：HTTP {response.status_code}"
            if attempt < self.retries:
                time.sleep(self.backoff_seconds * (attempt + 1))
        raise BrandServiceError(f"重试 {self.retries} 次后仍失败，{problem}")
