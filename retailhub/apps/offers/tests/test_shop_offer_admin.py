import pytest
from django.contrib.auth.models import Group
from django.urls import reverse
from django.utils import timezone

from apps.audit.models import AuditLog
from apps.offers import manual_pipeline, shop_offer_sync as sync
from apps.offers.models import ShopOffer, SyncRun
from apps.offers.tests.test_shop_offer_sync import NativeClient, native

pytestmark = pytest.mark.django_db


@pytest.fixture
def native_admin(client, django_user_model, settings, monkeypatch, django_capture_on_commit_callbacks):
    monkeypatch.setattr(manual_pipeline, "_launch", manual_pipeline.execute)
    original_post = client.post

    def post(*args, follow=False, **kwargs):
        with django_capture_on_commit_callbacks(execute=True):
            response = original_post(*args, follow=False, **kwargs)
        return client.get(response.url, follow=True) if follow and response.status_code == 302 else response

    monkeypatch.setattr(client, "post", post)
    user = django_user_model.objects.create_user(username="native-admin", password="test-password", is_staff=True)
    user.groups.add(Group.objects.get(name="admin"))
    client.force_login(user)
    settings.BRAND_SERVICE_SYNC_START_TIME = "2026-11-01 00:00:00"
    monkeypatch.setattr(sync, "ShopOfferClient", lambda: NativeClient([native()]))
    return client, user


def test_manual_button_uses_new_source_sync_and_records_actor(native_admin):
    client, user = native_admin
    response = client.post(reverse("admin:offers_syncrun_run", args=["sync"]), follow=True)
    assert response.status_code == 200 and ShopOffer.objects.count() == 1
    run = SyncRun.objects.get()
    assert run.source == SyncRun.Source.SHOP_OFFER and run.trigger == SyncRun.Trigger.MANUAL
    assert run.triggered_by_id == user.pk
    assert AuditLog.objects.filter(event_type="manual_job", username=user.username).exists()
    text = response.content.decode()
    assert "管理员手动" in text and user.username in text
    assert "本次全链路运行" in text and "更新业务 Offer / Master" in text and "AI 文案处理" in text
    assert run.pipeline_steps["ai"]["processed"] == 1


def test_admin_can_view_native_source_and_history_readonly(native_admin):
    client, _ = native_admin
    client.post(reverse("admin:offers_syncrun_run", args=["sync"]))
    offer = ShopOffer.objects.get()
    response = client.get(reverse("admin:offers_shopoffer_change", args=[offer.pk]))
    assert response.status_code == 200 and "AUTO" in response.content.decode()
    assert "_save" not in response.content.decode()
    assert client.post(reverse("admin:offers_shopoffer_change", args=[offer.pk]), {"content": "overwrite"}).status_code == 403
    offer.refresh_from_db()
    assert offer.content == native().content


def test_native_sync_history_can_filter_by_trigger(native_admin):
    client, _ = native_admin
    client.post(reverse("admin:offers_syncrun_run", args=["sync"]))
    sync.run_incremental(NativeClient([]), trigger=SyncRun.Trigger.SCHEDULED)
    response = client.get(reverse("admin:offers_syncrun_changelist"), {"trigger__exact": "scheduled"})
    assert response.status_code == 200
    assert list(response.context["cl"].queryset.values_list("trigger", flat=True)) == ["scheduled"]


def test_migration_does_not_reclassify_legacy_trigger_sources():
    run = SyncRun.objects.create(kind="incremental", started_at=native().updated_at)
    assert run.source == SyncRun.Source.LEGACY and run.trigger == SyncRun.Trigger.UNKNOWN


def test_manual_initial_start_input_is_used_without_env_default(native_admin, settings):
    client, _ = native_admin
    settings.BRAND_SERVICE_SYNC_START_TIME = ""
    response = client.post(reverse("admin:offers_syncrun_run", args=["sync"]), {"initial_since": "2026-11-10T00:00"}, follow=True)
    run = SyncRun.objects.get()
    assert response.status_code == 200 and run.status == SyncRun.Status.SUCCESS
    assert timezone.localtime(run.watermark_from).strftime("%Y-%m-%d %H:%M:%S") == "2026-11-10 00:00:00"


def test_bad_manual_initial_start_is_recorded_as_failure_not_full_fetch(native_admin, settings):
    client, _ = native_admin
    settings.BRAND_SERVICE_SYNC_START_TIME = ""
    response = client.post(reverse("admin:offers_syncrun_run", args=["sync"]), {"initial_since": "invalid"}, follow=True)
    assert response.status_code == 200
    assert SyncRun.objects.get().status == SyncRun.Status.FAILED
    assert not ShopOffer.objects.exists()


def test_empty_initialized_state_shows_saved_start_not_a_new_full_query(native_admin, monkeypatch):
    client, _ = native_admin
    monkeypatch.setattr(sync, "ShopOfferClient", lambda: NativeClient([]))
    client.post(reverse("admin:offers_syncrun_run", args=["sync"]))
    response = client.get(reverse("admin:offers_syncrun_changelist"))
    content = response.content.decode()
    assert "已保存初始化起点" in content and 'type="datetime-local"' not in content


def test_page_reports_running_process_configuration_without_exposing_values(native_admin, settings):
    client, _ = native_admin
    settings.BRAND_SERVICE_API_URL = "https://brand-service.example.invalid"
    settings.BRAND_SERVICE_APP_KEY = ""
    settings.BRAND_SERVICE_SIGN_KEY = ""
    content = client.get(reverse("admin:offers_syncrun_changelist")).content.decode()
    assert "当前 web 进程尚未加载完整" in content
    settings.BRAND_SERVICE_APP_KEY = "test-app-value-not-for-display"
    settings.BRAND_SERVICE_SIGN_KEY = "test-secret-value-not-for-display"
    content = client.get(reverse("admin:offers_syncrun_changelist")).content.decode()
    assert "当前 web 进程尚未加载完整" not in content
    assert settings.BRAND_SERVICE_SIGN_KEY not in content and settings.BRAND_SERVICE_APP_KEY not in content
    settings.BRAND_SERVICE_API_URL = ""
    content = client.get(reverse("admin:offers_syncrun_changelist")).content.decode()
    assert "当前 web 进程尚未加载完整" in content


def test_console_get_is_read_only_and_distinguishes_history_from_schedule(native_admin, monkeypatch):
    from datetime import timedelta
    from apps.offers.models import ShopOfferSyncState
    from django.urls import reverse

    client, _ = native_admin
    stamp = native().updated_at
    success = SyncRun.objects.create(source='shop_offer', kind='incremental', trigger='scheduled', status='success',
                                     started_at=stamp, finished_at=stamp, fetched=4)
    failed = SyncRun.objects.create(source='shop_offer', kind='incremental', trigger='manual', status='failed',
                                    started_at=stamp + timedelta(seconds=5), finished_at=stamp + timedelta(seconds=8),
                                    errors=['连接失败'])
    SyncRun.objects.create(source='legacy', kind='incremental', trigger='scheduled', status='success',
                           started_at=stamp + timedelta(minutes=1))
    ShopOfferSyncState.objects.create(key=sync.STATE_KEY, watermark=stamp, initial_since=stamp)
    monkeypatch.setattr(sync, 'ShopOfferClient', lambda: pytest.fail('GET must not call the source API'))
    page = client.get(reverse('admin:offers_syncrun_changelist'), {'status__exact': 'failed'})
    html = page.content.decode()
    assert page.status_code == 200 and 'Brand Service 全链路运行' in html
    assert page.context['latest_source_run'] == failed
    assert page.context['latest_source_success'] == success
    assert page.context['latest_scheduled_run'] == success
    assert page.context['next_query_from'] == stamp - timedelta(minutes=5)
    assert '不代表调度服务当前在线' in html and '不是只读预览' in html
    assert SyncRun.objects.count() == 3 and not ShopOffer.objects.exists()


def test_console_shows_configured_initial_bound_without_submitting(native_admin, settings):
    client, _ = native_admin
    settings.BRAND_SERVICE_SYNC_START_TIME = '2026-11-10 00:00:00'
    url = reverse('admin:offers_syncrun_changelist')
    content = client.get(url).content.decode()
    assert '留空使用环境配置的起点：2026-11-10 00:00:00' in content
    assert not SyncRun.objects.exists()
    settings.BRAND_SERVICE_SYNC_START_TIME = 'invalid'
    content = client.get(url).content.decode()
    assert '环境中的首次起点格式无效' in content and 'step="1" required' in content


def test_sync_run_details_show_diagnostics_without_exposing_credentials(native_admin, settings):
    client, _ = native_admin
    settings.BRAND_SERVICE_APP_KEY = 'demo-credential-key'
    settings.BRAND_SERVICE_SIGN_KEY = 'demo-credential-sign'
    run = SyncRun.objects.create(source='shop_offer', kind='incremental', trigger='manual', status='failed',
                                 started_at=native().updated_at, errors=['签名异常 <sample> demo-credential-key demo-credential-sign'],
                                 unknown_leases=['MISSING-H1'])
    page = client.get(reverse('admin:offers_syncrun_change', args=[run.pk]))
    assert page.status_code == 200
    html = page.content.decode()
    assert '失败原因 / 诊断' in html and '增量起点' in html and 'MISSING-H1' in html
    assert '签名异常 &lt;sample&gt;' in html and '[已隐藏]' in html
    assert settings.BRAND_SERVICE_APP_KEY not in html and settings.BRAND_SERVICE_SIGN_KEY not in html


def test_view_only_staff_can_read_but_cannot_trigger_console(client, django_user_model):
    from django.contrib.auth.models import Permission

    reader = django_user_model.objects.create_user(username='sync-reader', is_staff=True)
    reader.user_permissions.add(Permission.objects.get(content_type__app_label='offers', codename='view_syncrun'))
    client.force_login(reader)
    response = client.get(reverse('admin:offers_syncrun_changelist'))
    html = response.content.decode()
    assert response.status_code == 200 and '没有手动运行权限' in html
    assert '手动运行全链路' not in html and '查看源 Offer' not in html
    assert client.post(reverse('admin:offers_syncrun_run', args=['sync'])).status_code == 403
    assert not SyncRun.objects.exists()


def test_full_chain_ai_failure_keeps_committed_master_and_watermark(native_admin, monkeypatch):
    from apps.ai.client import AIError
    from apps.offers import processing
    from apps.offers.models import Offer

    client, _ = native_admin
    def fail(*args, **kwargs):
        raise AIError('mock AI error')
    monkeypatch.setattr(processing, 'standardize', fail)
    page = client.post(reverse('admin:offers_syncrun_run', args=['sync']), follow=True)
    run = SyncRun.objects.get()
    assert page.status_code == 200 and run.status == SyncRun.Status.FAILED
    assert run.pipeline_steps['fetch']['status'] == run.pipeline_steps['master']['status'] == 'success'
    assert run.pipeline_steps['ai']['status'] == 'failed' and run.pipeline_steps['ai']['failed'] == 1
    assert Offer.objects.get().review_status == Offer.ReviewStatus.AI_FAILED
    assert sync.last_watermark() == native().updated_at
    progress = client.get(reverse('admin:offers_syncrun_progress', args=[run.pk])).json()
    assert progress['status'] == 'failed'
    assert [step['status'] for step in progress['steps']] == ['success', 'success', 'failed']


def test_full_chain_fetch_failure_skips_master_and_ai(native_admin, monkeypatch):
    from apps.offers import processing

    client, _ = native_admin
    monkeypatch.setattr(sync, 'ShopOfferClient', lambda: NativeClient(RuntimeError('mock API error')))
    monkeypatch.setattr(processing, 'process_one', lambda *args, **kwargs: pytest.fail('AI ran after failed fetch'))
    client.post(reverse('admin:offers_syncrun_run', args=['sync']))
    run = SyncRun.objects.get()
    assert [run.pipeline_steps[key]['status'] for key in ('fetch', 'master', 'ai')] == ['failed', 'skipped', 'skipped']
    assert not ShopOffer.objects.exists() and sync.last_watermark() is None


def test_full_chain_master_failure_rolls_back_and_skips_ai(native_admin, monkeypatch):
    from apps.offers import processing
    from apps.offers.models import Offer

    client, _ = native_admin
    original = sync.project
    def failed(*args):
        original(*args)
        raise RuntimeError('mock Master write error')
    monkeypatch.setattr(sync, 'project', failed)
    monkeypatch.setattr(processing, 'process_one', lambda *args, **kwargs: pytest.fail('AI ran after failed Master commit'))
    client.post(reverse('admin:offers_syncrun_run', args=['sync']))
    run = SyncRun.objects.get()
    assert [run.pipeline_steps[key]['status'] for key in ('fetch', 'master', 'ai')] == ['success', 'failed', 'skipped']
    assert not ShopOffer.objects.exists() and not Offer.objects.exists() and sync.last_watermark() is None


def test_full_chain_does_not_run_ai_for_unrelated_pending_offers(native_admin):
    from apps.offers.models import Offer
    from apps.offers.sync import run_incremental
    from apps.offers.tests.helpers import FakeClient, remote

    client, _ = native_admin
    run_incremental(FakeClient([remote()]))
    client.post(reverse('admin:offers_syncrun_run', args=['sync']))
    assert Offer.objects.count() == 1
    assert Offer.objects.get().submission.source_id == native().id
    assert SyncRun.objects.get(source='shop_offer').pipeline_steps['ai']['target'] == 1


def test_full_chain_empty_batch_succeeds_with_no_ai_work(native_admin, monkeypatch):
    client, _ = native_admin
    monkeypatch.setattr(sync, 'ShopOfferClient', lambda: NativeClient([]))
    client.post(reverse('admin:offers_syncrun_run', args=['sync']))
    run = SyncRun.objects.get()
    assert run.status == SyncRun.Status.SUCCESS
    assert [run.pipeline_steps[key]['status'] for key in ('fetch', 'master', 'ai')] == ['success', 'success', 'skipped']


def test_manual_offer_journey_preserves_human_master_through_upstream_updates(native_admin, monkeypatch, django_user_model):
    """One Offer across the operations console, Retail editor, and POP input selection."""
    from datetime import date

    from django.test import Client

    from apps.accounts.tests.helpers import give_villages
    from apps.ai.client import AIError
    from apps.ai.schemas import StandardizeOutput
    from apps.ai.standardize import StandardizeResult
    from apps.offers import processing
    from apps.offers.models import Offer
    from apps.pop.selection import week_entries
    from apps.stores.models import Store

    admin_client, _ = native_admin
    retail_client = Client()
    retail_user = django_user_model.objects.create_user(username="retail-journey")
    retail_user.groups.add(Group.objects.get(name="retail"))
    retail_client.force_login(give_villages(retail_user, ["SH1"]))
    Store.objects.create(lease_id="SH1-001", village_id="SH1", lease_type="Retail", brand_name="Example",
                         open_date=date(2025, 1, 1), synced_at=timezone.now())
    sync_url = reverse("admin:offers_syncrun_run", args=["sync"])

    def ship(row):
        monkeypatch.setattr(sync, "ShopOfferClient", lambda: NativeClient([row]))
        response = admin_client.post(sync_url, follow=True)
        assert response.status_code == 200
        run = SyncRun.objects.latest("pk")
        progress = admin_client.get(reverse("admin:offers_syncrun_progress", args=[run.pk])).json()
        return run, [step["status"] for step in progress["steps"]]

    def ai_draft(*args, **kwargs):
        return StandardizeResult(StandardizeOutput(standardized_cn="精选商品7折", standardized_en="SELECTED ITEMS 30% OFF"),
                                 "stub", "test")

    def save_copy(version):
        return retail_client.post(edit_url, {"source_version": version, "text_cn": "人工定稿8折",
                                            "text_en": "HUMAN EDIT 20% OFF", "promote": "on"},
                                  HTTP_ACCEPT="application/json")

    original = native(content="Selected items 20% off")
    first, steps = ship(original)
    assert steps == ["success", "success", "success"] and first.inserted == 1
    offer = Offer.objects.get(submission__source_id=original.id)
    initial_pk = offer.pk
    edit_url = reverse("offers:confirm", args=[offer.pk])
    assert save_copy(offer.submission.source_version).status_code == 200

    monkeypatch.setattr(processing, "standardize", ai_draft)
    changed = native(content="Selected items 30% off", updateTime="2026-11-17 10:00:00")
    update, steps = ship(changed)
    assert steps == ["success", "success", "success"] and update.updated == 1
    offer.refresh_from_db()
    assert Offer.objects.count() == 1 and offer.pk == initial_pk
    assert offer.submission.offer_text == changed.content
    assert offer.master_cn == "人工定稿8折" and offer.upstream_review["draft"]["standardized_cn"] == "精选商品7折"
    review_url = reverse("offers:review")
    page = retail_client.get(review_url, {"period": offer.submission.period_id, "status": "need_review"})
    assert page.status_code == 200
    html = page.content.decode()
    assert all(text in html for text in (original.content, changed.content, "人工定稿8折", "精选商品7折"))
    entries = week_entries(offer.submission.week_start, period=offer.submission.period)
    assert len(entries) == 1 and entries[0].included and entries[0].offer.master_cn == "人工定稿8折"

    old_form_version = offer.submission.source_version
    assert retail_client.post(edit_url, {"source_action": "keep", "source_version": old_form_version,
                                         "source_review_version": offer.upstream_review["version"]}).status_code == 302
    date_only = native(content=changed.content, endDate="2026-12-02", updateTime="2026-11-17 10:05:00")
    _, steps = ship(date_only)
    assert steps == ["success", "success", "skipped"]
    offer.refresh_from_db()
    assert offer.submission.valid_until == date(2026, 12, 2)
    assert offer.upstream_review["dates_changed"] and not offer.upstream_review["text_changed"]
    stale = save_copy(old_form_version)
    assert stale.status_code == 409 and stale.json()["code"] == "upstream_conflict"
    assert stale.json()["latest_url"] == f"{review_url}?period={offer.submission.period_id}#offer-{offer.pk}"
    same_version, steps = ship(date_only)
    assert same_version.unchanged == 1 and steps == ["success", "success", "skipped"]

    def fail_ai(*args, **kwargs):
        raise AIError("simulated AI failure")

    monkeypatch.setattr(processing, "standardize", fail_ai)
    newer = native(content="Selected items 40% off", endDate="2026-12-02", updateTime="2026-11-17 10:10:00")
    failure, steps = ship(newer)
    assert failure.status == SyncRun.Status.FAILED and steps == ["success", "success", "failed"]
    assert sync.last_watermark() == newer.updated_at
    offer.refresh_from_db()
    assert offer.submission.offer_text == newer.content and offer.master_cn == "人工定稿8折"
    assert offer.upstream_review["text_changed"] and "simulated AI failure" in offer.upstream_review["error"]


@pytest.mark.django_db(transaction=True)
def test_full_chain_runs_in_background_and_detail_can_poll(client, django_user_model, settings, monkeypatch):
    from threading import Event

    # This cross-connection test commits rows; Django flush cannot remove committed audit events.
    # Audit behavior itself is tested in the rollback-based admin tests above.
    monkeypatch.setattr(manual_pipeline, 'record_event', lambda *args, **kwargs: None)
    monkeypatch.setattr('apps.audit.signals.record_event', lambda *args, **kwargs: None)
    monkeypatch.setattr('apps.audit.middleware.record_event', lambda *args, **kwargs: None)
    settings.BRAND_SERVICE_SYNC_START_TIME = '2026-11-10 00:00:00'
    client.force_login(django_user_model.objects.create_superuser(username='pipeline-background-admin', password='test-password'))
    entered, release, finished = Event(), Event(), Event()
    original_worker = manual_pipeline._worker

    def observable_worker(*args):
        try:
            original_worker(*args)
        finally:
            finished.set()

    class SlowSource(NativeClient):
        def fetch(self, **kwargs):
            entered.set()
            if not release.wait(10):
                raise RuntimeError('test did not release the API response')
            return super().fetch(**kwargs)

    monkeypatch.setattr(sync, 'ShopOfferClient', lambda: SlowSource([native()]))
    monkeypatch.setattr(manual_pipeline, '_worker', observable_worker)
    try:
        response = client.post(reverse('admin:offers_syncrun_run', args=['sync']))
        assert response.status_code == 302 and entered.wait(5)
        run = SyncRun.objects.get()
        progress_url = reverse('admin:offers_syncrun_progress', args=[run.pk])
        progress = client.get(progress_url).json()
        assert progress['status'] == 'running'
        assert [step['status'] for step in progress['steps']] == ['running', 'pending', 'pending']
        page = client.get(response.url)
        assert page.status_code == 200 and 'data-progress-url' in page.content.decode()
        assert client.post(progress_url).status_code == 405
        release.set()
        assert finished.wait(10)
        run.refresh_from_db()
        assert run.status == SyncRun.Status.SUCCESS and run.pipeline_steps['ai']['processed'] == 1
    finally:
        release.set()
        finished.wait(10)
