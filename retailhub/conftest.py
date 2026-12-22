import pytest
from django.utils import translation


@pytest.fixture(autouse=True)
def offline_ai(settings):
    """Tests never call a real AI service, whatever .env says."""
    settings.AI_PROVIDER = "stub"
    settings.AI_RETRY_BACKOFF_SECONDS = 0


@pytest.fixture(autouse=True)
def offline_dwh(settings):
    """Tests never connect to the real DWH, whatever .env says. Tests that need one set fake values."""
    settings.DWH_HOST = ""
    settings.DWH_USER = ""
    settings.DWH_PASSWORD = ""


@pytest.fixture(autouse=True)
def pages_in_chinese(settings):
    """Retail's pages are in English until the user picks Chinese; tests read them in Chinese, as most
    were written that way. Tests of the language switch set the cookie themselves."""
    settings.RETAIL_DEFAULT_LANGUAGE = "zh-hans"
    # Direct helper tests must not inherit the last HTTP request's active language.
    with translation.override("zh-hans"):
        yield


@pytest.fixture(autouse=True)
def pop_work_inline(settings):
    """POP background work (apps/pop/tasks.py) runs in the request in tests, and draws no previews:
    no LibreOffice. Tests of the previews put a stand-in renderer in."""
    settings.POP_TASKS_INLINE = True
    settings.POP_PREVIEWS = False
