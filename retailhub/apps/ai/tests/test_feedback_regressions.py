"""C092: reproduce through the real edit form, selection, decision and release paths."""

import json
import re
from io import StringIO

import pytest
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.db import IntegrityError
from django.urls import reverse

from apps.accounts.tests.helpers import give_villages
from apps.ai import feedback, stub
from apps.ai.management.commands.eval_copy_versions import compare, replay
from apps.ai.models import AICallLog, RuleRelease, RuleSuggestion
from apps.ai.models import StandardizationEvent as Event
from apps.ai.rule_catalog import bundle_id, digest
from apps.ai.standardize import build_standardization_snapshot
from apps.offers import processing
from apps.offers.models import Offer
from apps.offers.sync import run_incremental
from apps.offers.tests.helpers import FakeClient, remote
from apps.pop.tests.helpers import make_store

pytestmark = pytest.mark.django_db
BASIC = ("精选商品8折", "SELECTED ITEMS GET 20% OFF")
WORDING = ("精选商品8折", "SELECTED PRODUCTS GET 20% OFF")
MEMBER = ("会员专享精选商品8折", "MEMBERS GET 20% OFF ON SELECTED ITEMS")
SHOES = ("精选鞋履8折", "SELECTED SHOES GET 20% OFF")
APPAREL = ("精选服饰8折", "SELECTED APPAREL GET 20% OFF")


@pytest.fixture
def editor(client, django_user_model):
    user = django_user_model.objects.create_user(username="reviewer", is_staff=True)
    user.groups.add(Group.objects.get(name="admin"))
    client.force_login(give_villages(user))
    return client


def prepare(monkeypatch, *copies):
    rows = []
    for n, (cn, en) in enumerate(copies):
        lease = f"STORE{n}"
        make_store(lease, f"Sample {n}")
        rows.append(remote(id=f"O{n}", lease_id=lease, offer_text=cn))
    run_incremental(FakeClient(rows))
    answers = iter(copies)

    def answer(*args):
        cn, en = next(answers)
        return {"standardized_cn": cn, "standardized_en": en}

    with monkeypatch.context() as patch:
        patch.setattr(stub, "respond", answer)
        assert processing.process_due().processed == len(copies)
    return list(Offer.objects.select_related("submission").order_by("submission__source_id"))


def edit(editor, offer, copy, category=""):
    page = editor.get(reverse("offers:review"), {"week": "2026-11-02"})
    html = page.content.decode().split(f'id="review-{offer.pk}"', 1)[1].split("</form>", 1)[0]
    token = re.search(r'name="copy_baseline" value="([^"]+)"', html)[1]
    response = editor.post(
        reverse("offers:confirm", args=[offer.pk]),
        {
            "source_version": offer.submission.source_version,
            "copy_baseline": token,
            "text_cn": copy[0],
            "text_en": copy[1],
            "promote": "on",
            "edit_category": category,
        },
        HTTP_ACCEPT="application/json",
    )
    assert response.status_code == 200
    offer.refresh_from_db()
    assert (offer.master_cn, offer.master_en) == copy and offer.promote
    return Event.objects.get(event_id=offer.copy_event_id)


def proposal(rows):
    return feedback.propose([str(row.event_id) for row in rows], "词汇修改", "GL01")


def accept(editor, item, basis=""):
    return editor.post(
        reverse("admin:copy_decide", args=[item.pk]),
        {
            "revision": item.revision,
            "action": "accept",
            "reason": "留作验证",
            "independent_basis": basis,
        },
        follow=True,
    )


def receipt(tmp_path, item, name="B", previous=""):
    info = dict(
        environment="test",
        release_id=name,
        previous=previous,
        build="synthetic",
        bundle_id=bundle_id(build_standardization_snapshot()),
        reason="test",
        rules=["GL01"],
        evidence="QA-02",
        validation="offline",
        observed="test only",
        suggestions=[item.pk],
    )
    file = tmp_path / "receipt.json"
    file.write_text(json.dumps(info), encoding="utf8")
    out = StringIO()
    call_command("register_copy_release", receipt=file, stdout=out, stderr=out)
    return RuleRelease.objects.get(release_id=name), out.getvalue()


@pytest.mark.parametrize("before,after", [(MEMBER, BASIC), (SHOES, APPAREL)], ids=["QA-01a", "QA-01b"])
@pytest.mark.parametrize("side", ["both", "cn", "en"])
@pytest.mark.parametrize("category", ["", "term"])
def test_scope_changes_not_samples(editor, monkeypatch, before, after, side, category):
    (offer,) = prepare(monkeypatch, before)
    copy = (before[0] if side == "en" else after[0], before[1] if side == "cn" else after[1])
    event = edit(editor, offer, copy, category)
    assert event.payload["possible_fact_change"] and not event.eligible
    assert not editor.get(reverse("admin:copy_events"), {"eligible": "1"}).context["page"].paginator.count
    assert not editor.get(reverse("admin:copy_event", args=[event.event_id])).context["event"].selectable
    with pytest.raises(ValueError):
        proposal([event])
    assert (
        editor.post(reverse("admin:copy_propose"), {"topic": "x", "evidence": [str(event.event_id)]}).status_code
        == 422
    )


def test_qa02_reverted_after_ready(editor, monkeypatch, tmp_path):
    (offer,) = prepare(monkeypatch, BASIC)
    event = edit(editor, offer, WORDING)
    item = feedback.analyze(proposal([event]).pk)
    assert item.analysis == "ready"
    edit(editor, offer, BASIC)
    url = reverse("admin:copy_suggestion", args=[item.pk])
    page = editor.get(url)
    assert "已撤回" in page.content.decode() and "当前有效支持 0 / 1" in page.content.decode()
    assert "仅作历史引用" in accept(editor, item).content.decode()
    item.refresh_from_db()
    assert item.history[-1]["support"]["basis"] == "historical"
    rel, msg = receipt(tmp_path, item)
    snapshot = rel.receipt["suggestion_support"][str(item.pk)]
    assert snapshot["valid"] == 0 and snapshot["basis"] == "historical" and "仅作历史引用" in msg
    assert "仅作历史引用" in editor.get(reverse("admin:copy_versions")).content.decode()
    assert "一致" in receipt(tmp_path, item)[1]
    assert RuleRelease.objects.count() == 1 and Event.objects.filter(event_id=event.event_id).exists()


@pytest.mark.parametrize("rule", ["", "GL01"])
def test_qa03_topic_survives_and_duplicate_is_clear(editor, monkeypatch, rule):
    (offer,) = prepare(monkeypatch, BASIC)
    event = edit(editor, offer, WORDING)
    url = reverse("admin:copy_propose")
    form = {"topic": "词汇修改", "rule": rule, "evidence": [str(event.event_id)]}
    first = editor.post(url, form, follow=True)
    again = editor.post(url, form, follow=True)
    second = editor.post(url, {**form, "topic": "英文语序问题"}, follow=True)
    assert list(RuleSuggestion.objects.order_by("pk").values_list("topic", flat=True)) == [
        "词汇修改",
        "英文语序问题",
    ]
    assert first.redirect_chain == again.redirect_chain != second.redirect_chain
    assert "复用已有建议" in again.content.decode() and "已登记建议" not in again.content.decode()
    assert "英文语序问题" in second.content.decode()


def test_qa04_quality_is_not_evidence_coverage(monkeypatch):
    case = [
        {
            "id": "case",
            "original": "Offer",
            "expected": {"cn": "Offer", "en": "Offer", "is_offer": True, "promote": True},
        }
    ]
    good = replay(case)

    def broken(*args, **kwargs):
        raise IntegrityError("event storage error")

    monkeypatch.setattr(Event, "save", broken)
    gap = replay(case)
    assert gap[0]["recorded"] is False and good[0]["recorded"] is True
    report = compare(good, gap)
    assert report["summary"] == {"unchanged": 1}
    assert report["rows"][0]["trace"] == {"baseline": "recorded", "candidate": "missing", "status": "incomplete"}
    assert report["trace_summary"]["incomplete"] == 1 and report["trace_summary"]["complete"] == 0


@pytest.mark.parametrize(
    "before,after",
    [
        (BASIC, WORDING),
        (SHOES, ("精选鞋类8折", "SELECTED FOOTWEAR GET 20% OFF")),
        (MEMBER, ("会员专享精选产品8折", "MEMBERS GET 20% OFF ON SELECTED PRODUCTS")),
    ],
)
def test_pure_wording_keeps_same_qualifiers(editor, monkeypatch, before, after):
    (offer,) = prepare(monkeypatch, before)
    event = edit(editor, offer, after, "term")
    assert event.eligible and not event.payload["possible_fact_change"]
    assert feedback.evidence([str(event.event_id)]) == [event]
    page = editor.get(reverse("admin:copy_events"), {"tab": "feedback", "eligible": "1"})
    assert page.context["page"].paginator.count == 1 and page.context["page"][0].selectable


def test_legacy_false_positive_cannot_bypass_new_rule(editor, monkeypatch):
    (offer,) = prepare(monkeypatch, MEMBER)
    event = edit(editor, offer, BASIC)
    # Reproduce the persisted C091 values, not just new writes.
    Event.objects.filter(pk=event.pk).update(
        eligible=True, payload={**event.payload, "possible_fact_change": False}
    )
    for query in ({"tab": "feedback"}, {"tab": "feedback", "eligible": 1}):
        page = editor.get(reverse("admin:copy_events"), query).context["page"]
        assert not any(e.selectable for e in page)
        assert page.paginator.count == int("eligible" not in query)
    with pytest.raises(ValueError, match="资格"):
        feedback.evidence([str(event.event_id)])
    event.refresh_from_db()
    assert event.eligible and not event.payload["possible_fact_change"]


def test_partial_support_then_loss_after_acceptance(editor, monkeypatch, tmp_path):
    a, b = prepare(monkeypatch, BASIC, BASIC)
    first, second = [edit(editor, o, WORDING) for o in (a, b)]
    item = feedback.analyze(proposal([first, second]).pk)
    edit(editor, a, ("精选商品8折", "SELECTED GOODS GET 20% OFF"))
    page = accept(editor, item)
    assert "已被替代" in page.content.decode() and "当前有效支持 1 / 2" in page.content.decode()
    item.refresh_from_db()
    decision = item.history[-1]["support"]
    assert decision["basis"] == "partial" and decision["valid"] == 1
    first_release, _ = receipt(tmp_path, item)
    edit(editor, b, BASIC)
    second_release, _ = receipt(tmp_path, item, "C", "B")
    assert second_release.receipt["suggestion_support"][str(item.pk)]["basis"] == "historical"
    page = editor.get(reverse("admin:copy_versions"), {"release": "B"}).content.decode()
    assert "回执登记时有效支持 1 / 2" in page and "当前有效支持 0 / 2" in page
    assert "当前有效支持 0 / 2" in editor.get(reverse("admin:copy_suggestions")).content.decode()
    old, _ = receipt(tmp_path, item)
    assert old.receipt == first_release.receipt and old.receipt["suggestion_support"][str(item.pk)]["valid"] == 1
    item.refresh_from_db()
    assert item.history[-1]["support"] == decision and item.analysis == "ready"
    page = editor.get(reverse("admin:copy_suggestion", args=[item.pk])).content.decode()
    assert "当前有效支持 0 / 2" in page and "决议时有效支持 1 / 2" in page


@pytest.mark.parametrize("manual", [True, False])
def test_independent_business_basis_is_not_edit_support(editor, monkeypatch, tmp_path, manual):
    if manual:
        item = feedback.propose([], "词库缺项，业务决定", "GL01")
    else:
        (offer,) = prepare(monkeypatch, BASIC)
        item = proposal([edit(editor, offer, WORDING)])
        edit(editor, offer, BASIC)
    external = "业务会议纪要第3条" if not manual else ""
    assert accept(editor, item, external).status_code == 200
    item.refresh_from_db()
    rel, _ = receipt(tmp_path, item)
    for proof in (item.history[-1]["support"], rel.receipt["suggestion_support"][str(item.pk)]):
        assert proof["valid"] == 0 and proof["total"] == int(not manual)
        assert proof["basis"] == "independent" and proof["independent_basis"] == external


@pytest.mark.parametrize("timing", ["before", "during"])
def test_withdrawal_around_analysis(editor, monkeypatch, timing):
    (offer,) = prepare(monkeypatch, BASIC)
    item = proposal([edit(editor, offer, WORDING)])
    if timing == "before":
        edit(editor, offer, BASIC)
    else:
        original = stub.respond

        def revert(*args):
            edit(editor, offer, BASIC)
            return original(*args)

        monkeypatch.setattr(stub, "respond", revert)
    result = feedback.analyze(item.pk)
    assert result.analysis == "failed" and "已撤回" in result.report["error"]
    assert AICallLog.objects.filter(purpose="copy_feedback").count() == int(timing == "during")


def test_legacy_fingerprint_reuses_only_the_identical_topic(editor, monkeypatch):
    (offer,) = prepare(monkeypatch, BASIC)
    event = edit(editor, offer, WORDING)
    old = proposal([event])
    old.fingerprint = digest(json.dumps([old.evidence, old.rule, old.bundle_id, feedback.VERSION]))
    old.save(update_fields=["fingerprint"])
    feedback.decide(old.pk, str(old.revision), "hold", "旧意见保留", "")
    assert proposal([event]).pk == old.pk
    new = feedback.propose(old.evidence, "不同主题", old.rule)
    assert new.pk != old.pk and not new.history
    old.refresh_from_db()
    assert old.history[-1]["reason"] == "旧意见保留"


def test_trace_matrix_keeps_quality_and_missing_denominators_separate():
    base = {
        "sample_hash": "sample",
        "expected": {"cn": "ok"},
        "actual": {"cn": "ok"},
        "bundle": "bundle",
        "parameters": {"provider": "stub"},
        "recorded": True,
    }
    old = {
        k: dict(base, id=k)
        for k in ("baseline", "candidate", "both", "legacy", "failed", "incomparable", "regression", "ok")
    }
    new = {k: dict(v) for k, v in old.items()}
    old["baseline"]["recorded"] = new["candidate"]["recorded"] = False
    old["both"]["recorded"] = new["both"]["recorded"] = False
    del old["legacy"]["recorded"]
    new["failed"]["error"] = "offline"
    new["incomparable"]["sample_hash"] = "other"
    new["regression"]["actual"] = {"cn": "wrong"}
    new["extra"] = dict(base, id="extra")
    report = compare(list(old.values()), list(new.values()))
    proof = report["trace_summary"]
    assert (
        proof["total"],
        proof["paired"],
        proof["complete"],
        proof["unknown"],
        proof["incomplete"],
        proof["unpaired"],
    ) == (9, 8, 4, 1, 3, 1)
    assert proof["baseline"] == {"recorded": 5, "missing": 2, "unknown": 1, "absent": 1}
    assert proof["candidate"] == {"recorded": 7, "missing": 2, "unknown": 0, "absent": 0}
    assert report["summary"] == {"unchanged": 5, "regression": 1, "failed": 1, "incomparable": 1, "unpaired": 1}
    traces = {r["id"]: r["trace"] for r in report["rows"]}
    assert traces["legacy"]["status"] == "unknown" and traces["extra"]["baseline"] == "absent"
    assert traces["both"] == {"baseline": "missing", "candidate": "missing", "status": "incomplete"}
    assert traces["baseline"]["baseline"] == "missing" and traces["candidate"]["candidate"] == "missing"


def test_adding_english_member_condition_is_not_a_wording_edit(editor, monkeypatch):
    (offer,) = prepare(monkeypatch, ("正价系列2件9折", "CURRENT SEASON BESTSELLERS BUY 2 GET 10% OFF"))
    changed = edit(editor, offer, (offer.master_cn, "MEMBER BUY 2 GET 10% OFF"), "term")
    assert changed.payload["possible_fact_change"] and not changed.eligible
    with pytest.raises(ValueError):
        proposal([changed])
