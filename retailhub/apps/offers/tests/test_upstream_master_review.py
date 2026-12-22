from datetime import date

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.accounts.tests.helpers import give_villages
from apps.ai.client import AIError
from apps.ai.schemas import StandardizeOutput
from apps.ai.standardize import StandardizeResult
from apps.audit.models import AuditLog
from apps.offers import processing, shop_offer_sync as sync
from apps.offers.models import Offer, OfferSubmission, ShopOffer, ShopOfferRevision, ShopOfferSyncState, SyncRun
from apps.offers.tests.test_shop_offer_sync import NativeClient, native
from apps.pop.selection import week_entries
from apps.stores.models import Store

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def start(settings):
    settings.BRAND_SERVICE_SYNC_START_TIME = "2026-11-10 00:00:00"


def synchronize(*rows):
    run = sync.run_incremental(NativeClient(list(rows)))
    assert run.status == SyncRun.Status.SUCCESS, run.errors
    return run


def refreshed(content="Selected items 30% off", **fields):
    return native(content=content, **{"updateTime": "2026-11-17 10:00:00", **fields})


def draft(*args, **kwargs):
    return StandardizeResult(StandardizeOutput(standardized_cn="精选商品7折", standardized_en="SELECTED ITEMS 30% OFF"), "stub", "test")


@pytest.fixture
def manual(monkeypatch):
    Store.objects.create(lease_id="SH1-001", village_id="SH1", lease_type="Retail", brand_name="Example",
                         open_date=date(2025, 1, 1), synced_at=timezone.now())
    synchronize(native())
    offer = Offer.objects.select_related('submission').get()
    offer.review_status = Offer.ReviewStatus.CONFIRMED
    offer.final_text_cn, offer.final_text_en = "人工定稿8折", "HUMAN EDIT 20% OFF"
    offer.processed_hash = offer.submission.content_hash
    offer.reviewed_at = timezone.now()
    offer.save()
    monkeypatch.setattr(processing, 'standardize', draft)
    return offer


def test_new_business_offer_and_update_stay_one_master_row():
    synchronize(native())
    offer = Offer.objects.get()
    assert offer.review_status == Offer.ReviewStatus.PENDING_PROCESS
    run = synchronize(refreshed())
    assert run.updated == 1 and Offer.objects.get().pk == offer.pk
    assert OfferSubmission.objects.get().offer_text == refreshed().content
    assert OfferSubmission.objects.get().versions.count() == 2
    assert synchronize(refreshed()).unchanged == 1
    assert OfferSubmission.objects.get().versions.count() == 2


def test_draft_is_isolated_from_master_and_pop_even_after_ai_success(manual):
    synchronize(refreshed())
    manual.refresh_from_db()
    assert manual.upstream_review['text_changed'] and manual.master_cn == '人工定稿8折'
    assert manual.upstream_review['before']['text'] == native().content
    assert processing.process_due().processed == 1
    manual.refresh_from_db()
    assert manual.upstream_review['draft_status'] == 'ready'
    assert manual.upstream_review['draft']['standardized_cn'] == '精选商品7折'
    entries = week_entries(manual.submission.week_start, period=manual.submission.period)
    assert len(entries) == 1 and entries[0].included and entries[0].offer.master_cn == '人工定稿8折'
    assert processing.process_due().processed == 0


def test_date_only_marks_review_without_ai(manual):
    synchronize(refreshed(content=native().content, endDate="2026-12-02"))
    manual.refresh_from_db()
    assert manual.upstream_review['dates_changed'] and not manual.upstream_review['text_changed']
    assert manual.upstream_review['before']['end'] == '2026-11-29'
    assert manual.submission.valid_until == date(2026, 12, 2)
    assert manual.master_en == 'HUMAN EDIT 20% OFF' and processing.process_due().processed == 0


@pytest.fixture
def retail(client, django_user_model):
    from django.contrib.auth.models import Group
    user = django_user_model.objects.create_user(username='review-source')
    user.groups.add(Group.objects.get(name='retail'))
    client.force_login(give_villages(user))
    return client


def action(client, offer, kind, version, **values):
    source_version = OfferSubmission.objects.get(pk=offer.submission_id).source_version
    return client.post(reverse('offers:confirm', args=[offer.pk]),
                       {'source_action': kind, 'source_review_version': version, 'source_version': source_version, **values})


def test_page_shows_review_and_keep_does_not_requeue(manual, retail):
    synchronize(refreshed())
    processing.process_due()
    manual.refresh_from_db()
    page = retail.get(reverse('offers:review'), {'period': manual.submission.period_id, 'status': 'need_review'})
    assert page.status_code == 200
    html = page.content.decode()
    assert '上游文案已更新，待复核' in html and '精选商品7折' in html and '人工定稿8折' in html
    assert action(retail, manual, 'keep', manual.upstream_review['version']).status_code == 302
    manual.refresh_from_db()
    assert not manual.upstream_review and manual.master_en == 'HUMAN EDIT 20% OFF'
    assert processing.process_due().processed == 0
    assert AuditLog.objects.filter(event_type='offer_source_keep', username='review-source').exists()


def test_stale_version_cannot_adopt_latest_draft_then_latest_can(manual, retail):
    synchronize(refreshed())
    processing.process_due()
    manual.refresh_from_db()
    obsolete = manual.upstream_review['version']
    synchronize(refreshed('Selected items 40% off', updateTime='2026-11-17 10:10:00'))
    processing.process_due()
    manual.refresh_from_db()
    latest = manual.upstream_review['version']
    assert latest > obsolete
    action(retail, manual, 'adopt', obsolete)
    manual.refresh_from_db()
    assert manual.upstream_review['version'] == latest and manual.master_cn == '人工定稿8折'
    action(retail, manual, 'adopt', latest)
    manual.refresh_from_db()
    assert not manual.upstream_review and manual.master_cn == '精选商品7折'
    assert AuditLog.objects.filter(event_type='offer_edit', detail__source_version=latest).exists()


def test_failed_draft_preserves_master_and_retries_after_retail_request(manual, retail, monkeypatch):
    synchronize(refreshed())
    def failed(*args, **kwargs):
        raise AIError('simulated failure')
    monkeypatch.setattr(processing, 'standardize', failed)
    for _ in range(processing.MAX_ATTEMPTS):
        assert processing.process_due().failed == 1
    manual.refresh_from_db()
    assert manual.master_cn == '人工定稿8折' and manual.upstream_review['draft_status'] == 'failed'
    action(retail, manual, 'retry', manual.upstream_review['version'])
    monkeypatch.setattr(processing, 'standardize', draft)
    assert processing.process_due().processed == 1
    manual.refresh_from_db()
    assert manual.master_cn == '人工定稿8折' and manual.upstream_review['draft_status'] == 'ready'


def test_edit_form_saves_human_copy_against_active_version(manual, retail):
    synchronize(refreshed())
    manual.refresh_from_db()
    action(retail, manual, '', manual.upstream_review['version'], text_cn='人工更新7折', text_en='MANUAL 30% OFF', promote='on')
    manual.refresh_from_db()
    assert not manual.upstream_review and manual.master_cn == '人工更新7折'
    assert processing.process_due().processed == 0


def test_human_edit_uses_latest_source_conditions_but_adopting_ai_is_unchanged(manual, retail, monkeypatch):
    source = "折后满800元折上8折（特例品除外）"
    short_cn, short_en = "满800元折上8折", "SPEND 800 RMB GET EXTRA 20% OFF"

    def short_draft(*args, **kwargs):
        return StandardizeResult(StandardizeOutput(standardized_cn=short_cn, standardized_en=short_en), "stub", "test")

    monkeypatch.setattr(processing, "standardize", short_draft)
    synchronize(refreshed(source))
    assert processing.process_due().processed == 1
    manual.refresh_from_db()
    version = manual.upstream_review["version"]
    assert action(retail, manual, "adopt", version).status_code == 302
    assert AuditLog.objects.get(event_type="offer_edit", detail__source_version=version).detail["warnings"] == []

    synchronize(refreshed(f"全场5折起，{source}", updateTime="2026-11-17 10:10:00"))
    manual.refresh_from_db()
    version = manual.upstream_review["version"]
    assert action(retail, manual, "edit", version, text_cn=f"全场5折起，{short_cn}",
                  text_en=f"UP TO 50% OFF, {short_en}").status_code == 302
    warnings = AuditLog.objects.get(event_type="offer_edit", detail__source_version=version).detail["warnings"]
    assert len(warnings) == 2 and all("满800元折上8折" in warning for warning in warnings)


def test_historical_mirror_projects_once_even_if_outside_overlapping_query():
    synchronize(native())
    OfferSubmission.objects.all().delete()
    ShopOfferSyncState.objects.update(master_initialized=False)
    assert synchronize().fetched == 0
    assert Offer.objects.filter(submission__source_id=native().id).exists()
    assert ShopOfferSyncState.objects.get().master_initialized
    synchronize()
    assert Offer.objects.count() == 1


def test_business_write_failure_rolls_back_source_versions_and_watermark(monkeypatch):
    synchronize(native())
    original = sync.project
    def broken(source, now):
        original(source, now)
        raise RuntimeError('business projection failure')
    monkeypatch.setattr(sync, 'project', broken)
    run = sync.run_incremental(NativeClient([refreshed()]))
    assert run.status == SyncRun.Status.FAILED
    assert ShopOffer.objects.get().content == OfferSubmission.objects.get().offer_text == native().content
    assert ShopOfferRevision.objects.count() == 1 and sync.last_watermark() == native().updated_at


def test_replay_with_no_changes_does_not_rewrite_source_or_offer(manual):
    original = ShopOffer.objects.get().synced_at
    assert synchronize(native()).unchanged == 1
    assert ShopOffer.objects.get().synced_at == original
    assert OfferSubmission.objects.get().versions.count() == 1
    manual.refresh_from_db()
    assert not manual.upstream_review


def test_human_no_offer_is_a_decision_not_erased_by_new_source_copy(manual):
    manual.final_text_cn = manual.final_text_en = ''
    manual.review_status = Offer.ReviewStatus.NO_OFFER
    manual.save()
    synchronize(refreshed())
    assert processing.process_due().processed == 1
    manual.refresh_from_db()
    assert manual.upstream_review['draft_status'] == 'ready'
    assert manual.review_status == Offer.ReviewStatus.NO_OFFER and not manual.master_cn


def test_audit_failure_rolls_back_the_source_review_action(manual, retail, monkeypatch):
    from apps.audit.events import AuditWriteError
    from apps.offers import review
    synchronize(refreshed())
    processing.process_due()
    manual.refresh_from_db()
    def failed(*args, **kwargs):
        raise AuditWriteError('simulated write failure')
    monkeypatch.setattr(review, 'record_event', failed)
    action(retail, manual, 'adopt', manual.upstream_review['version'])
    manual.refresh_from_db()
    assert manual.master_cn == '人工定稿8折' and manual.upstream_review['draft_status'] == 'ready'


def test_old_edit_form_without_revision_cannot_replace_pending_master(manual, retail):
    synchronize(refreshed())
    retail.post(reverse('offers:confirm', args=[manual.pk]), {'text_cn': '旧表单', 'text_en': 'OLD FORM'})
    manual.refresh_from_db()
    assert manual.master_cn == '人工定稿8折' and manual.upstream_review['text_changed']


def test_inflight_draft_cannot_attach_to_newer_source_revision(manual, monkeypatch):
    synchronize(refreshed())
    manual.refresh_from_db()
    old_version = manual.upstream_review['version']
    def changed_while_generating(*args, **kwargs):
        synchronize(refreshed('Selected items 40% off', updateTime='2026-11-17 10:10:00'))
        return draft()
    monkeypatch.setattr(processing, 'standardize', changed_while_generating)
    assert processing.process_due().processed == 0
    manual.refresh_from_db()
    assert manual.upstream_review['version'] > old_version
    assert manual.upstream_review['draft_status'] == 'pending' and 'draft' not in manual.upstream_review
    assert manual.master_cn == '人工定稿8折'


def save_copy(client, offer, version, **changes):
    return client.post(reverse('offers:confirm', args=[offer.pk]), {
        'source_version': version, 'text_cn': '人工新文案', 'text_en': 'RETAIL COPY', 'promote': 'on', **changes,
    }, HTTP_ACCEPT='application/json')


def test_dialog_save_conflict_points_to_latest_period_without_writing(manual, retail):
    before = manual.submission.source_version
    synchronize(refreshed(endDate='2026-12-02'))
    response = save_copy(retail, manual, before)
    manual.refresh_from_db()
    assert response.status_code == 409 and response.json()['code'] == 'upstream_conflict'
    assert response.json()['latest_url'] == f"{reverse('offers:review')}?period={manual.submission.period_id}#offer-{manual.pk}"
    assert manual.master_cn == '人工定稿8折' and manual.upstream_review['dates_changed']
    assert not AuditLog.objects.filter(event_type='offer_edit').exists()
    page = retail.get(response.json()['latest_url'].split('#')[0])
    assert page.status_code == 200
    assert f'name="source_version" value="{manual.submission.source_version}"' in page.content.decode()
    accepted = save_copy(retail, manual, manual.submission.source_version,
                         source_review_version=manual.upstream_review['version'])
    assert accepted.status_code == 200 and 'redirect' in accepted.json()
    manual.refresh_from_db()
    assert manual.master_cn == '人工新文案' and not manual.upstream_review


def test_stale_form_rejected_after_other_user_already_reviewed_update(manual, retail):
    before = manual.submission.source_version
    synchronize(refreshed())
    manual.refresh_from_db()
    action(retail, manual, 'keep', manual.upstream_review['version'])
    manual.refresh_from_db()
    assert not manual.upstream_review
    assert save_copy(retail, manual, before).status_code == 409
    # Tabs rendered before the release did not include a source version at all.
    assert retail.post(reverse('offers:confirm', args=[manual.pk]), {'text_cn': '旧表单', 'text_en': 'OLD FORM'},
                       HTTP_ACCEPT='application/json').status_code == 409
    manual.refresh_from_db()
    assert manual.master_cn == '人工定稿8折'


def test_source_version_check_also_applies_before_first_retail_edit(manual, retail):
    manual.review_status = Offer.ReviewStatus.PENDING_REVIEW
    manual.reviewed_at = None
    manual.save()
    before = manual.submission.source_version
    synchronize(refreshed())
    manual.refresh_from_db()
    assert not manual.upstream_review
    assert save_copy(retail, manual, before).status_code == 409
    manual.refresh_from_db()
    assert manual.review_status == Offer.ReviewStatus.PENDING_REVIEW


def test_timestamp_only_sync_does_not_invalidate_an_open_edit(manual, retail):
    before = manual.submission.source_version
    synchronize(refreshed(content=native().content))
    assert save_copy(retail, manual, before).status_code == 200
    manual.refresh_from_db()
    assert manual.master_cn == '人工新文案'


def test_edit_validation_returns_json_without_reporting_success(manual, retail):
    response = save_copy(retail, manual, manual.submission.source_version, text_en='')
    assert response.status_code == 422 and 'message' in response.json()
    manual.refresh_from_db()
    assert manual.master_cn == '人工定稿8折'
