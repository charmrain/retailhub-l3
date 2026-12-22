"""A real MySQL row lock serializes manual/cron checkpoints, not process-local flags."""
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from django.db import close_old_connections, connection

from apps.offers import shop_offer_sync as sync
from apps.offers.models import ShopOfferSyncState, SyncRun
from apps.offers.shop_offer_api import parse_shanghai_time
from apps.offers.tests.test_shop_offer_sync import NativeClient, native


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("seed_state", [False, True])
def test_manual_and_scheduled_runs_share_one_locked_checkpoint(settings, seed_state):
    if connection.vendor != "mysql":
        pytest.skip("Real MySQL locking regression")
    settings.BRAND_SERVICE_SYNC_START_TIME = "2026-11-01 00:00:00"
    if seed_state:
        ShopOfferSyncState.objects.create(key=sync.STATE_KEY, initial_since=parse_shanghai_time("2026-11-01 00:00:00"))
    entered, release = Event(), Event()

    class SlowClient(NativeClient):
        def fetch(self, **kwargs):
            entered.set()
            if not release.wait(10):
                raise RuntimeError("test synchronization timed out")
            return super().fetch(**kwargs)

    first_client = SlowClient([native()])
    second_client = NativeClient([])

    def invoke(api, trigger):
        close_old_connections()
        try:
            return sync.run_incremental(api, trigger=trigger)
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(invoke, first_client, SyncRun.Trigger.SCHEDULED)
        assert entered.wait(5)
        second = pool.submit(invoke, second_client, SyncRun.Trigger.MANUAL)
        try:
            deadline = time.monotonic() + 5
            while SyncRun.objects.count() < 2 and time.monotonic() < deadline:
                time.sleep(0.01)
            assert SyncRun.objects.count() == 2
            assert second_client.calls == []
        finally:
            release.set()
        first_run, second_run = first.result(timeout=10), second.result(timeout=10)
    assert first_run.status == second_run.status == SyncRun.Status.SUCCESS
    assert second_client.calls == [{"updated_since": first_run.watermark_to - sync.OVERLAP}]
    assert second_run.watermark_to == first_run.watermark_to
