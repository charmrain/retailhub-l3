"""Brand logos as Retail looks after them (system design 5.12): one logo per brand.

A brand is the store master's brand name without the Pop-up, Temp or A4 suffix (brand_group_name):
Ganni's stores in Shanghai and Suzhou and its pop-ups all print the Ganni logo, while Fila and Fila
Fusion are two brands. The 品牌 Logo page lists the brands with an open store, the villages they are
in and their logo; nothing on it is about DWH brand identities or lease IDs.
"""

import io
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy
from PIL import Image

from apps.audit.events import record_event
from apps.audit.models import AuditLog
from apps.pop.logos import MASK_VERSION, LogoError, black_logo, store_image, typical_print_dpi
from apps.pop.models import BrandLogo
from apps.stores.brands import brand_group_key, brand_group_name
from apps.stores.models import Store

SCALES = list(range(50, 201, 10))
PREVIEW_HEIGHT_PX = 160  # pictures on the page are shown 40-80 px high; twice that for sharp screens
STATUS_LABELS = {"missing": gettext_lazy("No logo"), "lowres": gettext_lazy("Low resolution"), "suspect": gettext_lazy("May be a solid block"), "ok": gettext_lazy("OK")}
VILLAGE_NAMES = {"SHV": gettext_lazy("Shanghai"), "SZV": gettext_lazy("Suzhou")}


def village_name(village_id):
    if village_id in VILLAGE_NAMES:
        return VILLAGE_NAMES[village_id]
    name = dict(settings.VILLAGES).get(village_id, village_id)
    return name.removesuffix("购物村") or village_id


@dataclass
class Brand:
    key: str
    name: str
    stores: list = field(default_factory=list)
    logo: BrandLogo = None  # None, or without an image: no logo yet
    has_offer: bool = False

    @property
    def has_logo(self):
        return self.logo is not None and bool(self.logo.image)

    @property
    def dpi(self):
        if not (self.has_logo and self.logo.width_px and self.logo.height_px):
            return None
        return round(typical_print_dpi(self.logo.width_px, self.logo.height_px))

    @property
    def low_res(self):
        return self.dpi is not None and self.dpi < settings.POP_LOGO_MIN_DPI

    @property
    def villages(self):
        return sorted({str(village_name(store.village_id)) for store in self.stores})

    @property
    def has_popup(self):
        return any(store.is_popup for store in self.stores)

    @property
    def scale(self):
        return self.logo.display_scale if self.logo is not None else 100

    @property
    def statuses(self):
        if not self.has_logo:
            return ["missing"]
        found = [key for key, on in (("lowres", self.low_res), ("suspect", self.logo.suspect)) if on]
        return found or ["ok"]


def open_stores():
    """Listed Retail stores (no pop-up contracts) that are open or yet to open."""
    today = timezone.localdate()
    return Store.objects.listed().filter(Q(close_date__isnull=True) | Q(close_date__gte=today))


def brands(villages=None, offer_leases=()):
    """Every brand with an open store (open_stores), by name. With `villages`, only brands with a store
    there (a brand's logo is the same in every village, so all its stores are listed).
    `offer_leases`: the stores with an offer this period."""
    found = {}
    for store in open_stores().order_by("brand_name", "lease_id"):
        key = brand_group_key(store.brand_name)
        if key:
            found.setdefault(key, Brand(key, "")).stores.append(store)
    logos = BrandLogo.objects.in_bulk(list(found))
    for brand in found.values():
        brand.name = _name(brand.stores)
        brand.logo = logos.get(brand.key)
        brand.has_offer = any(store.lease_id in offer_leases for store in brand.stores)
    listed = found.values()
    if villages is not None:
        listed = [brand for brand in listed if any(store.village_id in villages for store in brand.stores)]
    return sorted(listed, key=lambda brand: (brand.name.upper(), brand.key))


def brand(key):
    return next((found for found in brands() if found.key == key), None)


def _name(stores):
    """The brand's name as most of its stores spell it."""
    counts = defaultdict(int)
    for store in stores:
        counts[brand_group_name(store.brand_name)] += 1
    return max(counts, key=lambda name: (counts[name], name))


def _logo(brand):
    logo = brand.logo or BrandLogo(brand=brand.key)
    logo.name = brand.name
    return logo


def upload(brand, data, extension, display_scale=None):
    """Save the brand's logo (checked with check_image first), for all its stores. Raises
    AuditWriteError (nothing saved) if the audit fails."""
    with transaction.atomic():
        logo = _logo(brand)
        if display_scale is not None:
            logo.display_scale = display_scale
        store_image(logo, data, extension)
        record_event(
            AuditLog.Category.CHANGE, "brand_logo_upload", object_type="brand", object_id=brand.name,
            detail={"sha256": logo.digest, "suspect": logo.suspect, "display_scale": logo.display_scale},
        )
    brand.logo = logo
    return logo


def set_scale(brand, display_scale):
    with transaction.atomic():
        logo = _logo(brand)
        logo.display_scale = display_scale
        logo.save()
        record_event(
            AuditLog.Category.CHANGE, "brand_logo_scale", object_type="brand", object_id=brand.name,
            detail={"display_scale": display_scale},
        )
    brand.logo = logo


def preview_path(digest):
    return Path(settings.MEDIA_ROOT) / "pop" / "logo-previews" / f"{digest}-v{MASK_VERSION}.png"


def preview(digest):
    """A logo in black as it prints, small enough for the page (made once per picture)."""
    path = preview_path(digest)
    if path.is_file():
        return path
    logo = BrandLogo.objects.filter(digest=digest).exclude(image="").first()
    if logo is None or not Path(logo.image.path).is_file():
        return None
    try:
        data, _ = black_logo(logo.image.path)
    except (OSError, ValueError, LogoError):
        return None
    image = Image.open(io.BytesIO(data))
    image.thumbnail((PREVIEW_HEIGHT_PX * 6, PREVIEW_HEIGHT_PX))
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(".part")
    image.save(partial, format="PNG")
    partial.replace(path)
    return path

