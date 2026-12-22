"""Brand name rules for YoY matching (system design 4.2).

Last year's offer is matched on VillageID + brand_key, so the key must not
change with spacing or letter case in the source data.
"""

import re

_SPACES = re.compile(r"\s+")
_POPUP_SUFFIX = re.compile(r"\s+pop[\s-]?up$", re.IGNORECASE)


def clean_brand_name(name: str | None) -> str:
    """Trim and collapse whitespace, keeping the original letter case for display."""
    return _SPACES.sub(" ", (name or "").strip())


def brand_key(name: str | None) -> str:
    """Matching key: cleaned name in upper case. "Aigle  pop-up " -> "AIGLE POP-UP"."""
    return clean_brand_name(name).upper()


def is_popup(name: str | None) -> bool:
    """Pop-up stores are named "<Brand> Pop-up" in the store master."""
    return bool(_POPUP_SUFFIX.search(clean_brand_name(name)))


def base_brand_key(name: str | None) -> str:
    """Key without the pop-up suffix, for comparing a pop-up with the brand's main store."""
    return brand_key(_POPUP_SUFFIX.sub("", clean_brand_name(name)))


_EXTRA_SUFFIX = re.compile(r"\s+(temp|a4)$", re.IGNORECASE)


def brand_group_name(name: str | None) -> str:
    """The brand as Retail knows it: "Ganni Pop-up" -> "Ganni", "Agnes B Temp" -> "Agnes B".
    The store master names pop-up, temporary and A4 stores after the brand with a suffix."""
    name = clean_brand_name(name)
    while (shorter := _EXTRA_SUFFIX.sub("", _POPUP_SUFFIX.sub("", name))) != name:
        name = shorter
    return name


def brand_group_key(name: str | None) -> str:
    """Matching key of brand_group_name: every store of a brand, whatever its village or suffix."""
    return brand_group_name(name).upper()
