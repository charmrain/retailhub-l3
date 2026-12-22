from datetime import date, datetime
from zoneinfo import ZoneInfo

from apps.offers.brand_service import FetchResult, RemoteOffer

SHANGHAI = ZoneInfo("Asia/Shanghai")


def at(day, hour=9, minute=0):
    """Shanghai time on a day in November 2026."""
    return datetime(2026, 11, day, hour, minute, tzinfo=SHANGHAI)


def remote(**overrides):
    values = {
        "id": "OF1",
        "lease_id": "GGOOH3",
        "week_start": date(2026, 11, 2),
        "status": "active",
        "offer_text": "Selected items 30% off",
        "version": 1,
        "submitted_by": "U1",
        "submitted_at": at(2),
        "updated_by": "U1",
        "updated_at": at(2),
    }
    values.update(overrides)
    return RemoteOffer(**values)


class FakeClient:
    """Stands in for BrandServiceClient: each fetch() returns the next queued result, or raises it."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def fetch(self, *, updated_since=None, week_start=None):
        self.calls.append({"updated_since": updated_since, "week_start": week_start})
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        if isinstance(response, list):
            return FetchResult(offers=response)
        return response
