import re

import pytest
from django.contrib.auth.models import Group
from django.db import IntegrityError
from django.urls import reverse

from apps.accounts.tests.helpers import give_villages
from apps.ai import stub
from apps.ai.models import AICallLog
from apps.ai.models import StandardizationEvent as Event
from apps.audit.events import AuditWriteError
from apps.audit.models import AuditLog
from apps.offers import processing, review
from apps.offers.models import Offer
from apps.offers.sync import run_incremental
from apps.offers.tests.helpers import FakeClient, remote
from apps.pop.tests.helpers import make_store

pytestmark = pytest.mark.django_db


@pytest.fixture
def editor(client, django_user_model):
    user = django_user_model.objects.create_user(username="editor", is_staff=True)
    user.groups.add(Group.objects.get(name="admin"))
    client.force_login(give_villages(user))
    return client


@pytest.fixture
def current(monkeypatch, settings):
    make_store("GGOOH3", "Sample")
    run_incremental(FakeClient([remote(offer_text="正价系列2件9折")]))
    settings.AI_RETRIES = 1
    answers = iter(
        [{}, {"standardized_cn": "正价系列2件9折", "standardized_en": "REGULAR-PRICED SERIES BUY 2 GET 10% OFF"}]
    )
    monkeypatch.setattr(stub, "respond", lambda *_: next(answers))
    assert processing.process_due().processed == 1
    return Offer.objects.get()


def opened(client):
    response = client.get(reverse("offers:review"), {"week": "2026-11-02"})
    return re.search(r'name="copy_baseline" value="([^"]+)"', response.content.decode())[1]


def save(client, offer, token, en, **kwargs):
    return client.post(
        reverse("offers:confirm", args=[offer.pk]),
        {
            "text_cn": offer.master_cn,
            "text_en": en,
            "source_version": offer.submission.source_version,
            "promote": "on",
            "copy_baseline": token,
            **kwargs,
        },
        HTTP_ACCEPT="application/json",
    )


def test_attempts_edits_and_admin_timeline(editor, current):
    run = Event.objects.get()
    assert run.event_id == current.copy_event_id
    assert list(
        AICallLog.objects.filter(run_id=run.event_id).order_by("attempt").values_list("status", flat=True)
    ) == ["invalid", "success"]
    assert run.payload["raw"]["en"].startswith("REGULAR-PRICED SERIES")
    assert current.master_en.startswith("CURRENT SEASON BESTSELLERS")
    text = "TEST BUY 2 GET 10% OFF"
    assert (
        save(editor, current, opened(editor), text, edit_category="term", edit_note="人工原因").status_code == 200
    )
    first = Event.objects.first()
    assert first.payload["opened"]["en"] == current.std_text_en == first.payload["before"]["en"]
    assert first.payload["note"] == "人工原因" and first.eligible and first.prior_event_id == run.event_id
    assert AuditLog.objects.get(event_type="offer_confirm").detail["copy_event"] == str(first.event_id)
    save(editor, current, opened(editor), text + " TODAY")
    assert Event.objects.first().payload["before"]["en"] == text
    save(editor, current, opened(editor), text + " TODAY", promote="")
    assert Event.objects.first().outcome == "promote" and not Event.objects.first().eligible
    page = editor.get(reverse("admin:copy_events"), {"tab": "feedback"})
    assert page.context["page"].paginator.count == 2
    for event in Event.objects.all():
        assert editor.get(reverse("admin:copy_event", args=[event.event_id])).status_code == 200


def test_concurrent_edits_no_false_samples(editor, current):
    token = opened(editor)
    save(editor, current, token, "FIRST")
    save(editor, current, token, "SECOND")
    item = Event.objects.first()
    assert item.payload["opened"]["en"] == current.std_text_en and item.payload["before"]["en"] == "FIRST"
    assert item.payload["evidence"] == "concurrent" and not item.eligible
    save(editor, current, token + "tampered", "THIRD")
    assert Event.objects.first().payload["opened"] is None and not Event.objects.first().eligible


def test_nonessential_trace_failure_does_not_mask_or_prevent_save(editor, current, monkeypatch):
    def fail(*args, **kwargs):
        raise IntegrityError("trace failed")

    monkeypatch.setattr(Event, "save", fail)
    assert save(editor, current, opened(editor), "NEW COPY").status_code == 200
    current.refresh_from_db()
    assert current.master_en == "NEW COPY" and current.copy_event_id is None
    assert AuditLog.objects.get(event_type="offer_confirm").detail["trace_gap"]


def test_required_audit_failure_rolls_back_trace(editor, current, monkeypatch):
    def fail(*args, **kwargs):
        raise AuditWriteError("audit failed")

    monkeypatch.setattr(review, "record_event", fail)
    assert save(editor, current, opened(editor), "NOT SAVED").status_code == 500
    current.refresh_from_db()
    assert current.master_en == current.std_text_en and not Event.objects.filter(kind="review").exists()


def test_skipped_and_failed_without_calls(settings):
    settings.AI_PROVIDER = "misconfigured"
    run_incremental(FakeClient([remote(), remote(id="OF2", lease_id="other", status="no_offer", offer_text="")]))
    processing.process_due()
    assert set(Event.objects.values_list("outcome", flat=True)) == {"skipped", "failed"}
    assert not AICallLog.objects.exists()
    assert Event.objects.get(outcome="failed").payload["error"]


def test_feedback_workflow_is_deduplicated_scoped_and_not_a_release(editor, current, monkeypatch):
    from django.core.management import call_command

    from apps.ai import feedback
    from apps.ai.models import RuleRelease, RuleSuggestion

    save(
        editor,
        current,
        opened(editor),
        "CURRENT SEASON BEST SELLERS BUY 2 GET 10% OFF",
        edit_note="Staff sensitive note",
    )
    revision = Event.objects.first()
    url = reverse("admin:copy_propose")
    form = {"evidence": [str(revision.event_id)] * 2, "topic": "用语核对", "rule": "GL16"}
    assert editor.post(url, form).status_code == 302
    assert editor.post(url, form).status_code == 302
    item = RuleSuggestion.objects.get()
    assert len(item.evidence) == 1 and item.analysis == "pending"
    assert not AICallLog.objects.filter(purpose="copy_feedback").exists()
    assert editor.get(reverse("admin:copy_suggestions")).status_code == 200
    assert editor.get(reverse("admin:copy_suggestion", args=[item.pk])).status_code == 200
    monkeypatch.undo()
    call_command("analyze_copy_feedback", suggestion=item.pk)
    item.refresh_from_db()
    assert item.analysis == "ready" and item.report["model"] == "stub"
    call = AICallLog.objects.get(purpose="copy_feedback")
    assert "Staff sensitive note" not in str(call.request) and "actor_id" not in str(call.request)
    assert "模型" not in str(call.request[-1])
    assert editor.get(reverse("admin:copy_suggestion", args=[item.pk])).status_code == 200
    choice = reverse("admin:copy_decide", args=[item.pk])
    body = {"revision": item.revision, "action": "accept", "reason": "仅作为待验证样例"}
    assert editor.post(choice, body).status_code == 302
    assert editor.post(choice, body).status_code == 409
    item.refresh_from_db()
    assert item.history[-1]["reason"] == body["reason"] and not RuleRelease.objects.exists()
    current.refresh_from_db()
    assert current.master_en == "CURRENT SEASON BEST SELLERS BUY 2 GET 10% OFF"
    with pytest.raises(ValueError):
        feedback.analyze(item.pk)


def test_unsupported_reference_and_cancelled_approval(editor, current, monkeypatch):
    from apps.ai import feedback

    save(editor, current, opened(editor), "OTHER BUY 2 GET 10% OFF")
    row = Event.objects.first()
    item = feedback.propose([str(row.event_id)], "校对", "")
    monkeypatch.setattr(
        stub,
        "respond",
        lambda *_: dict(
            category="case", proposal="X", applies="Y", excludes="Z", counterexample="A", references=[2]
        ),
    )
    assert feedback.analyze(item.pk).analysis == "failed"
    current.refresh_from_db()
    save(editor, current, opened(editor), current.std_text_en)
    with pytest.raises(ValueError, match="替代"):
        feedback.evidence(item.evidence)
    returned = Event.objects.first()
    assert returned.payload["reverted"] and not returned.eligible
    assert editor.get(reverse("admin:copy_events"), {"eligible": 1}).context["page"].paginator.count == 0


def test_store_fact_changes_and_tampering_are_excluded(editor, current):
    save(editor, current, opened(editor), "BUY 2 GET 30% OFF", edit_category="term")
    row = Event.objects.first()
    assert not row.eligible and row.payload["possible_fact_change"]
    assert (
        editor.post(reverse("admin:copy_propose"), {"evidence": [str(row.event_id)], "topic": "x"}).status_code
        == 422
    )


def test_manual_topic_does_not_need_ai_or_an_edit(editor):
    from apps.ai.models import RuleSuggestion

    assert (
        editor.post(reverse("admin:copy_propose"), {"topic": "已有英文仍提示", "rule": "GL01"}).status_code == 302
    )
    assert RuleSuggestion.objects.get().analysis == "manual"
    assert not Event.objects.exists() and not AICallLog.objects.exists()


def test_draft_trace_records_stale_result_and_adopts_only_latest(editor, current, monkeypatch):
    from apps.ai.schemas import StandardizeOutput
    from apps.ai.standardize import StandardizeResult

    save(editor, current, opened(editor), "FIRST BUY 2 GET 10% OFF")
    current.refresh_from_db()
    before = current.copy_event_id
    current.upstream_review = {"version": 2, "draft_status": "pending"}
    current.save()

    def obsolete(*args, **kwargs):
        Offer.objects.filter(pk=current.pk).update(upstream_review={"version": 3, "draft_status": "pending"})
        return StandardizeResult(
            StandardizeOutput(standardized_cn="旧稿", standardized_en="STALE"), "stub", "demo"
        )

    monkeypatch.setattr(processing, "standardize", obsolete)
    assert processing.process_one(current.pk) is None
    assert Event.objects.first().outcome == "superseded"
    monkeypatch.setattr(
        processing,
        "standardize",
        lambda *a, **k: StandardizeResult(
            StandardizeOutput(standardized_cn="新稿", standardized_en="LATEST"), "stub", "demo"
        ),
    )
    processing.process_one(current.pk)
    draft = Event.objects.first()
    current.refresh_from_db()
    assert draft.outcome == "draft_ready" and current.copy_event_id == before
    assert save(editor, current, "", "", source_action="adopt", source_review_version="3").status_code == 200
    current.refresh_from_db()
    adopted = Event.objects.first()
    assert current.master_en == "LATEST" and current.copy_event_id == draft.event_id
    assert adopted.payload["before"]["en"] == "FIRST BUY 2 GET 10% OFF"
    assert adopted.outcome == "source_adopt" and adopted.draft_run_id == draft.event_id and not adopted.eligible


def test_no_authority_to_manage_or_read_raw(editor, current, django_user_model):
    user = django_user_model.objects.create_user(username="read-only-staff", is_staff=True)
    user.groups.add(Group.objects.get(name="retail"))
    editor.force_login(user)
    details = editor.get(reverse("admin:copy_event", args=[current.copy_event_id]))
    assert details.status_code == 200
    assert "REGULAR-PRICED SERIES" not in details.content.decode()
    assert editor.post(reverse("admin:copy_propose"), {"topic": "not allowed"}).status_code == 403
    assert editor.get(reverse("admin:copy_propose")).status_code == 405


def test_no_live_prompt_write_or_lost_decision_during_analysis(current, editor, monkeypatch):
    from apps.ai import feedback

    save(editor, current, opened(editor), "APPROVED BUY 2 GET 10% OFF")
    row = Event.objects.first()
    item = feedback.propose([str(row.event_id)], "核实", "GL16")

    def decide_while_running(*args):
        feedback.decide(item.pk, "2", "hold", "等待业务答复", "")
        return dict(category="case", proposal="X", applies="Y", excludes="Z", counterexample="A", references=[1])

    monkeypatch.setattr(stub, "respond", decide_while_running)
    with pytest.raises(feedback.Conflict):
        feedback.analyze(item.pk)
    item.refresh_from_db()
    assert item.decision == "hold" and "proposal" not in item.report and item.analysis != "analyzing"


def test_run_gap_is_visible_without_blocking_processing(monkeypatch):
    def fail(*args, **kwargs):
        raise IntegrityError("failed projection")

    monkeypatch.setattr(Event, "save", fail)
    run_incremental(FakeClient([remote()]))
    summary = processing.process_due()
    assert summary.processed == 1 and summary.trace_gaps == 1 and "trace_gap" in summary.text()
    assert Offer.objects.get().master_en and Offer.objects.get().copy_event_id is None


def test_unreadable_runtime_source_is_recorded_without_false_prompt(monkeypatch, tmp_path):
    from apps.ai import standardize

    monkeypatch.setattr(standardize, "PROMPT_FILE", tmp_path / "absent")
    run_incremental(FakeClient([remote()]))
    assert processing.process_due().failed == 1
    event = Event.objects.get()
    assert (
        not event.prompt_version and event.outcome == "failed" and "FileNotFoundError" in event.payload["error"]
    )
    assert not AICallLog.objects.exists()
