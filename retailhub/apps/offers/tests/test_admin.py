"""Running sync and AI processing by hand from the admin (apps/offers/operations.py, SyncRunAdmin, OfferAdmin)."""

import pytest
from django.contrib.auth.models import Group
from django.urls import reverse

from apps.audit.events import AuditWriteError
from apps.audit.models import AuditLog
from apps.offers import manual_pipeline, operations, shop_offer_sync
from apps.offers.models import Offer, SyncRun
from apps.offers.processing import MAX_ATTEMPTS
from apps.offers.sync import run_incremental
from apps.offers.tests.helpers import FakeClient, remote
from apps.offers.tests.test_shop_offer_sync import NativeClient, native
from apps.pop.tests.helpers import make_store

pytestmark = pytest.mark.django_db


def staff_in(django_user_model, group, username):
    user = django_user_model.objects.create_user(username=username, password="a-long-password-1", is_staff=True)
    user.groups.add(Group.objects.get(name=group))
    return user


@pytest.fixture
def admin_client(client, django_user_model):
    client.force_login(staff_in(django_user_model, "admin", "admin1"))
    return client


@pytest.fixture
def failed_offer():
    """An offer the AI gave up on: process_due won't try it again by itself."""
    make_store("GGOOH3", "Golden Goose")
    run_incremental(FakeClient([remote(id="OF1", lease_id="GGOOH3", offer_text="Selected items 30% off")]))
    offer = Offer.objects.create(
        submission_id=Offer._meta.get_field("submission").related_model.objects.get().pk,
        review_status=Offer.ReviewStatus.AI_FAILED, retry_count=MAX_ATTEMPTS, last_error="timeout",
    )
    return offer


def run(client, job):
    return client.post(reverse("admin:offers_syncrun_run", args=[job]), follow=True)


def messages_of(response):
    return [str(message) for message in response.context["messages"]]


def test_admin_role_can_see_the_operational_records():
    codenames = set(Group.objects.get(name="admin").permissions.values_list("codename", flat=True))
    assert {"run_jobs", "view_syncrun", "view_aicalllog", "view_store", "view_offersubmission"} <= codenames
    assert not codenames & {"change_user", "view_user", "view_auditlog"}  # users and audit stay with others
    assert not Group.objects.get(name="retail").permissions.filter(codename="run_jobs").exists()


def test_sync_runs_by_hand_and_is_audited(admin_client, monkeypatch, settings, django_capture_on_commit_callbacks):
    settings.BRAND_SERVICE_SYNC_START_TIME = "2026-11-10 00:00:00"
    monkeypatch.setattr(manual_pipeline, "_launch", manual_pipeline.execute)
    monkeypatch.setattr(shop_offer_sync, "ShopOfferClient", lambda: NativeClient([native()]))
    with django_capture_on_commit_callbacks(execute=True):
        redirect = admin_client.post(reverse("admin:offers_syncrun_run", args=["sync"]))
    receipt = SyncRun.objects.get()
    assert redirect.url == reverse("admin:offers_syncrun_change", args=[receipt.pk])
    assert receipt.inserted == 1 and receipt.pipeline_steps["ai"]["status"] == "success"
    assert Offer.objects.get().review_status == Offer.ReviewStatus.PENDING_REVIEW
    event = AuditLog.objects.get(event_type="manual_job")
    assert (event.object_id, event.username) == ("sync", "admin1")


def test_no_audit_record_no_run(admin_client, monkeypatch):
    def fail(*args, **kwargs):
        raise AuditWriteError("db down")

    monkeypatch.setattr(manual_pipeline, "record_event", fail)
    monkeypatch.setattr(manual_pipeline, "_launch", lambda *args: pytest.fail("ran without an audit record"))

    response = run(admin_client, "sync")

    assert any("审计记录写入失败" in message for message in messages_of(response))
    assert not SyncRun.objects.exists()


def test_only_admins_run_jobs_and_only_by_post(client, django_user_model, admin_client):
    assert admin_client.get(reverse("admin:offers_syncrun_run", args=["sync"])).status_code == 405
    assert admin_client.post(reverse("admin:offers_syncrun_run", args=["drop_tables"])).status_code == 404

    client.force_login(staff_in(django_user_model, "retail", "retail1"))
    assert client.post(reverse("admin:offers_syncrun_run", args=["sync"])).status_code == 403
    assert not AuditLog.objects.filter(event_type="manual_job").exists()


def test_changelist_shows_only_one_run_button(admin_client):
    content = admin_client.get(reverse("admin:offers_syncrun_changelist")).content.decode()
    assert reverse("admin:offers_syncrun_run", args=["sync"]) in content and "手动运行全链路" in content
    for job in ("process", "reconcile"):
        assert reverse("admin:offers_syncrun_run", args=[job]) not in content
        assert admin_client.post(reverse("admin:offers_syncrun_run", args=[job])).status_code == 404


def test_reprocess_gives_a_failed_offer_another_go(admin_client, failed_offer):
    response = admin_client.post(
        reverse("admin:offers_offer_changelist"),
        {"action": "reprocess", "_selected_action": [failed_offer.pk]},
        follow=True,
    )

    failed_offer.refresh_from_db()
    assert failed_offer.review_status == Offer.ReviewStatus.PENDING_REVIEW
    assert any("重新处理 1 条：成功 1" in message for message in messages_of(response))
    assert AuditLog.objects.get(event_type="offer_reprocess").detail["offer_ids"] == [failed_offer.pk]


def test_reprocess_leaves_reviewed_offers_alone(admin_client, failed_offer):
    failed_offer.review_status, failed_offer.final_text_en = Offer.ReviewStatus.CONFIRMED, "SELECTED ITEMS 30% OFF"
    failed_offer.save()

    response = admin_client.post(
        reverse("admin:offers_offer_changelist"),
        {"action": "reprocess", "_selected_action": [failed_offer.pk]},
        follow=True,
    )

    failed_offer.refresh_from_db()
    assert failed_offer.review_status == Offer.ReviewStatus.CONFIRMED
    assert any("没有重新处理" in message for message in messages_of(response))
    assert not AuditLog.objects.filter(event_type="offer_reprocess").exists()
