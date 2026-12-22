"""Synthetic data for the dedicated local database. Run via manage.py shell only."""
from datetime import date
from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone
from apps.stores.models import Store, BusinessCalendarWeek
from apps.offers.models import Offer, OfferPeriod, OfferSubmission, LyOffer
from apps.pop.models import BrandLogo
from apps.pop.logos import store_image
from apps.pop.tests.samples import wordmark

if not (settings.DEBUG and settings.AI_PROVIDER == "stub" and
        connection.settings_dict["NAME"] == "retailhub_handoff" and
        connection.settings_dict["HOST"] == "db"):
    raise SystemExit("Only for the dedicated local retailhub_handoff database with DEBUG and AI stub.")

now = timezone.now()
start, end = date(2026, 12, 14), date(2026, 12, 20)
with transaction.atomic():
    period = OfferPeriod.for_dates(start, end, name="Demo Week", key="handoff-collection-2026-12-14")
    history = OfferPeriod.for_dates(date(2025, 12, 15), date(2025, 12, 21), name="Demo Prior", kind="history", key="handoff-history-2025-12-15")
    for monday, year, number in [(start, 2026, 51), (date(2026, 12, 28), 2027, 1), (date(2027, 1, 4), 2027, 2)]:
        BusinessCalendarWeek.objects.get_or_create(monday=monday, defaults={"week_year": year, "week_number": number})
    for i, (lease, village, brand) in enumerate([("DEMO-A", "SHV", "Demo Pine"), ("DEMO-B", "SZV", "Demo Pine"), ("DEMO-C", "SZV", "Demo Lake")]):
        Store.objects.get_or_create(lease_id=lease, defaults={"village_id": village, "lease_type": "Retail",
            "brand_name": brand, "brand_key": brand.upper(), "unit_no": f"DEMO-{i+1}", "retail_manager": f"Demo RM {i+1}",
            "contract_type": "Retail", "open_date": date(2024, 1, 1), "synced_at": now})
        if i == 2:
            continue  # Unsubmitted store for the Overview filter.
        cn, en = [("精选商品8折", "SELECTED ITEMS 20% OFF"), ("精选商品7折", "SELECTED ITEMS 30% OFF")][i]
        digest = OfferSubmission.compute_hash(cn, "active")
        sub, created = OfferSubmission.objects.get_or_create(source_id=f"HANDOFF-{lease}", defaults={
            "period": period, "week_start": start, "valid_until": end, "lease_id": lease, "status": "active",
            "offer_text": cn, "source_version": 1, "updated_at": now, "synced_at": now, "content_hash": digest})
        if created:
            Offer.objects.create(submission=sub, review_status="confirmed", processed_hash=digest, final_text_cn=cn, final_text_en=en)
        LyOffer.objects.get_or_create(village_id=village, period=history, lease_id=lease, defaults={
            "brand_name": brand, "brand_key": brand.upper(), "period_type": "range", "period_name": history.name,
            "period_start": history.start_date, "period_end": history.end_date, "offer_text": "精选商品9折",
            "source_file": "Synthetic · Demo Prior", "standardized_copy": {"state":"ready", "is_offer":True,
            "cn":"精选商品9折", "en":"SELECTED ITEMS 10% OFF"}})
if not BrandLogo.objects.filter(brand="DEMO PINE").exists():
    store_image(BrandLogo(brand="DEMO PINE", display_scale=100), wordmark(), "png")
print(f"Demo ready: /offers/review/?period={period.pk}  /reports/overview/?period={period.pk}&comparable={history.pk}  /pop/?period={period.pk}")
