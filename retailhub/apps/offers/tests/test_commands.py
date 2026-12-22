import pytest
from django.core.management import CommandError, call_command

from apps.offers import shop_offer_sync as sync
from apps.offers.models import SyncRun
from apps.offers.tests.test_shop_offer_sync import NativeClient, native

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def initial_start(settings):
    settings.BRAND_SERVICE_SYNC_START_TIME = "2026-11-01 00:00:00"


def use_client(monkeypatch, client):
    monkeypatch.setattr(sync, "ShopOfferClient", lambda: client)


def test_sync_offers_prints_summary_and_unknown_leases(monkeypatch, capsys):
    use_client(monkeypatch, NativeClient([native(leaseId="NEWXH1")]))
    call_command("sync_offers")
    out, err = capsys.readouterr()
    assert "新增 1" in out and "NEWXH1" in err
    assert SyncRun.objects.get().trigger == SyncRun.Trigger.COMMAND


def test_sync_offers_fails_loudly(monkeypatch):
    use_client(monkeypatch, NativeClient(RuntimeError("HTTP 502")))
    with pytest.raises(CommandError, match="HTTP 502"):
        call_command("sync_offers")


def test_reconcile_offers_uses_shared_increment_not_two_week_requests(monkeypatch, capsys):
    api = NativeClient([])
    use_client(monkeypatch, api)
    call_command("reconcile_offers", trigger="scheduled")
    assert len(api.calls) == 1 and api.calls[0]["updated_since"] is not None
    assert "增量重读完成" in capsys.readouterr().out
    assert SyncRun.objects.get().trigger == SyncRun.Trigger.SCHEDULED


def test_initial_since_and_scheduled_trigger_are_forwarded(monkeypatch, settings):
    settings.BRAND_SERVICE_SYNC_START_TIME = ""
    api = NativeClient([])
    use_client(monkeypatch, api)
    call_command("sync_offers", initial_since="2026-11-10 00:00:00", trigger="scheduled")
    assert api.calls[0]["updated_since"].day == 10
    assert SyncRun.objects.get().trigger == SyncRun.Trigger.SCHEDULED
