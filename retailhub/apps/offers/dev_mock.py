"""A stand-in for the Brand Service offer API, for local development only (DEBUG).

Serves fixtures/brand_service_sample.json with the same parameters and paging as
the real API (system design 6.2), so sync_offers runs end to end before the
vendor's test environment is ready.
"""

import json
from datetime import datetime
from pathlib import Path

from django.conf import settings
from django.http import Http404, JsonResponse

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "brand_service_sample.json"
MAX_PAGE_SIZE = 500


def offers(request):
    if not settings.DEBUG:
        raise Http404
    expected_key = settings.BRAND_SERVICE_API_KEY
    if expected_key and request.headers.get(settings.BRAND_SERVICE_API_KEY_HEADER) != expected_key:
        return JsonResponse({"error": "invalid api key"}, status=401)

    items = json.loads(FIXTURE.read_text(encoding="utf-8"))["items"]
    try:
        if since := request.GET.get("updated_since"):
            cutoff = datetime.fromisoformat(since)
            items = [item for item in items if datetime.fromisoformat(item["updated_at"]) > cutoff]
        if week := request.GET.get("week_start"):
            items = [item for item in items if item["week_start"] == week]
        page = max(int(request.GET.get("page", 1)), 1)
        page_size = min(max(int(request.GET.get("page_size", MAX_PAGE_SIZE)), 1), MAX_PAGE_SIZE)
    except (TypeError, ValueError) as exc:
        return JsonResponse({"error": str(exc)}, status=400)

    items.sort(key=lambda item: (item["updated_at"], item["id"]))
    page_items = items[(page - 1) * page_size : page * page_size]
    return JsonResponse({"page": page, "page_size": page_size, "total": len(items), "items": page_items})
