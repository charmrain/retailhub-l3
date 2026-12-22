from datetime import date, timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.utils import timezone

from apps.accounts.models import VillageAccess
from apps.offers.models import Offer, OfferPeriod, OfferSubmission
from apps.stores.models import BusinessCalendarWeek, Store

from ...models import Booking, POPUP_VILLAGE
from ...services import confirm, submit


DEMO_PASSWORD = "RetailHub-Local-Demo-2026"


class Command(BaseCommand):
    help = "Create two local accounts, sample offers, and a Pop-up booking scenario."

    @transaction.atomic
    def handle(self, *args, **options):
        db = connection.settings_dict
        if not (
            settings.DEBUG and not settings.LDAP_ENABLED and settings.AI_PROVIDER == "stub"
            and db["NAME"] == "retailhub_events_local" and db["HOST"] == "mysql"
        ):
            raise CommandError("This command requires the dedicated Events local Compose database.")

        permits = Permission.objects.filter(content_type__app_label="events", codename__in=[
            "view_booking", "add_booking", "approve_booking",
        ])
        offer = Permission.objects.get(content_type__app_label="offers", codename="view_offer")
        accounts = {}
        for role, approver in [("booker", False), ("approver", True)]:
            group, _ = Group.objects.get_or_create(name=f"Pop-up demo {role}")
            event_permissions = permits if approver else permits.exclude(codename="approve_booking")
            group.permissions.set([offer, *event_permissions])
            user, created = get_user_model().objects.get_or_create(
                username=f"popup_{role}", defaults={"first_name": "Demo", "last_name": role.title()}
            )
            if created:
                user.set_password(DEMO_PASSWORD)
                user.save(update_fields=["password"])
            user.groups.add(group)
            VillageAccess.objects.get_or_create(user=user, defaults={"villages": [POPUP_VILLAGE]})
            accounts[role] = user

        now = timezone.now()
        today = timezone.localdate(now)
        monday = today - timedelta(days=today.weekday())
        for offset in range(-4, 53):
            week = monday + timedelta(weeks=offset)
            year, number, _ = week.isocalendar()
            BusinessCalendarWeek.objects.get_or_create(
                monday=week, defaults={"week_year": year, "week_number": number}
            )

        for number, brand in enumerate(("Demo Pine", "Demo Lake", "Demo Fern"), start=1):
            Store.objects.get_or_create(lease_id=f"POPUP-DEMO-{number}", defaults={
                "village_id": POPUP_VILLAGE, "lease_type": "Retail", "unit_no": f"DEMO-{number}",
                "brand_name": brand, "brand_key": brand.upper(), "retail_manager": "Demo Booker",
                "open_date": date(2024, 1, 1), "synced_at": now,
            })

        period = OfferPeriod.for_dates(
            monday, monday + timedelta(days=6), name="Events demo week", key=f"events-demo-{monday}"
        )
        offer_text = "SELECTED ITEMS 20% OFF"
        digest = OfferSubmission.compute_hash(offer_text, "active")
        offer_submission, created = OfferSubmission.objects.get_or_create(
            source_id=f"EVENTS-DEMO-OFFER-{monday}", defaults={
                "period": period, "week_start": monday, "valid_until": monday + timedelta(days=6),
                "lease_id": "POPUP-DEMO-1", "status": "active", "offer_text": offer_text,
                "source_version": 1, "updated_at": now, "synced_at": now, "content_hash": digest,
            },
        )
        if created:
            Offer.objects.create(
                submission=offer_submission, review_status="confirmed", processed_hash=digest, final_text_en=offer_text
            )

        booker, approver = accounts["booker"], accounts["approver"]
        if not Booking.objects.filter(requested_by=booker, notes="Synthetic starter booking").exists():
            week = BusinessCalendarWeek.objects.get(pk=monday)
            submit(week, booker, "M5.1", {"brand": "Demo Pine", "notes": "Synthetic starter booking"})
            combined = submit(week, approver, "M5.1+M5.2", {"brand": "Demo Lake"})
            submit(week, booker, "M1.2", {"brand": "Demo Fern"})
            confirm(combined, approver)
        self.stdout.write(self.style.SUCCESS("Synthetic Pop-up database and demo accounts are ready."))
