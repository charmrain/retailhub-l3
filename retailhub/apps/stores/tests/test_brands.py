import pytest

from apps.stores.brands import base_brand_key, brand_key, clean_brand_name, is_popup


@pytest.mark.parametrize(
    "name, expected",
    [
        ("Golden Goose", "GOLDEN GOOSE"),
        ("  golden   goose ", "GOLDEN GOOSE"),
        ("MLB Kids", "MLB KIDS"),
        (None, ""),
    ],
)
def test_brand_key_ignores_case_and_spacing(name, expected):
    assert brand_key(name) == expected


def test_clean_brand_name_keeps_case_for_display():
    assert clean_brand_name("  Issey   Miyake ") == "Issey Miyake"


@pytest.mark.parametrize(
    "name, popup, base",
    [
        ("Aigle Pop-up", True, "AIGLE"),
        ("Kate Spade pop-up", True, "KATE SPADE"),
        ("Fila Popup", True, "FILA"),
        ("Maia Active Pop up", True, "MAIA ACTIVE"),
        ("Aigle", False, "AIGLE"),
        ("Pop-up Market", False, "POP-UP MARKET"),  # only a trailing suffix marks a pop-up
    ],
)
def test_popup_detection(name, popup, base):
    assert is_popup(name) is popup
    assert base_brand_key(name) == base
