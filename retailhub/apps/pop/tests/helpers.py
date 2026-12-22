from datetime import date

from django.contrib.auth.models import Group

from apps.accounts.tests.helpers import give_villages
from apps.offers.models import Offer, OfferSubmission
from apps.offers.tests.helpers import at
from apps.stores.brands import brand_key, is_popup
from apps.stores.models import Store

WEEK = date(2026, 11, 2)
JOSEPH_CN = "精选商品3折起，满3,000元减288元"
JOSEPH_EN = "SELECTED ITEMS UP TO 70% OFF, SPEND 3,000 RMB AND SAVE 288 RMB"


def make_store(lease_id, brand_name, village_id="SH1", unit_no="A1", rm="RM One", brand_identity=""):
    return Store.objects.create(
        lease_id=lease_id, village_id=village_id, lease_type="Retail", unit_no=unit_no, brand_name=brand_name,
        brand_key=brand_key(brand_name), is_popup=is_popup(brand_name), retail_manager=rm, brand_identity=brand_identity,
        open_date=date(2025, 1, 1), synced_at=at(1),
    )


def make_offer(lease_id, status="active", review_status=Offer.ReviewStatus.CONFIRMED, promote=True, cn=JOSEPH_CN, en=JOSEPH_EN):
    """An offer as the pipeline leaves it: confirmed ones carry the Master Offer copy."""
    submission = OfferSubmission.objects.create(
        source_id=f"{lease_id}-{WEEK}", lease_id=lease_id, week_start=WEEK, offer_text=cn, status=status,
        source_version=1, updated_at=at(2), content_hash="h", synced_at=at(2),
    )
    if status != "active":
        review_status = Offer.ReviewStatus.NO_OFFER
    confirmed = review_status == Offer.ReviewStatus.CONFIRMED
    return Offer.objects.create(
        submission=submission, review_status=review_status, promote=promote, std_text_cn=cn, std_text_en=en,
        final_text_cn=cn if confirmed else "", final_text_en=en if confirmed else "",
    )


def user_in(django_user_model, group, username, villages=None):
    """A user with a role; sees every village unless `villages` lists some (or none)."""
    user = django_user_model.objects.create_user(username=username, password="a-long-password-1")
    if group:
        user.groups.add(Group.objects.get(name=group))
    return give_villages(user, villages)
