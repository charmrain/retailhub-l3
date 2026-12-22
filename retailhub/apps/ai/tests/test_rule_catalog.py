import hashlib
import json

import pytest
from django.contrib.auth.models import Group
from django.urls import reverse

from apps.ai import standardize as std
from apps.ai.models import AICallLog

pytestmark = pytest.mark.django_db


@pytest.fixture
def operator(client, django_user_model):
    staff = django_user_model.objects.create_user(username="rule-admin", is_staff=True)
    staff.groups.add(Group.objects.get(name="admin"))
    client.force_login(staff)
    return client


def test_actual_message_is_the_one_shown_without_generating_another_answer(operator):
    result = std.standardize("Test", "only in user message", object_ref="submission:21")
    log = AICallLog.objects.get()
    text = log.request[0]["content"]
    assert (
        hashlib.sha256(text.encode()).hexdigest()
        == "44a589d35e615a8b6ca087fa60d13e853b264ebb73d73d7c4c8553186d44642f"
    )
    assert json.loads(log.request[1]["content"]) == {"brand": "Test", "offer_text": "only in user message"}
    page = operator.get(reverse("admin:copy_prompt"))
    assert page.status_code == 200 and page.context["system"] == text
    assert "only in user message" not in page.content.decode()
    home = operator.get(reverse("admin:copy_rules"))
    assert result.prompt_version in home.content.decode()
    assert home.context["latest"].pk == log.pk
    assert not home.context["unmapped"]
    assert AICallLog.objects.count() == 1


def test_word_search_and_history(operator):
    url = reverse("admin:copy_rules")
    assert "CURRENT SEASON BESTSELLERS" in operator.get(url, {"q": "正价系列"}).content.decode()
    assert "未明确收录" in operator.get(url, {"q": "精选货品"}).content.decode()
    for tab in ["ST", "EN", "GL", "CK", "EX", "CN"]:
        assert operator.get(url, {"tab": tab}).status_code == 200
    std.standardize("Demo", "demo", object_ref="eval:2")
    assert operator.get(url).context["latest"] is None
    log = AICallLog.objects.get()
    log.request = [{"role": "system", "content": "<script>bad()</script>"}]
    log.save()
    page = operator.get(reverse("admin:copy_compare"), {"left": log.pk, "right": "current"})
    assert "&lt;script&gt;" in page.content.decode() and "不一致" in page.content.decode()
    log.purpose = "compare"
    log.save()
    assert operator.get(reverse("admin:copy_prompt"), {"call_id": log.pk}).status_code == 404


def test_role_boundary(client, django_user_model):
    staff = django_user_model.objects.create_user(username="staff", is_staff=True)
    client.force_login(staff)
    assert client.get(reverse("admin:copy_rules")).status_code == 403
    staff.groups.add(Group.objects.get(name="retail"))
    assert client.get(reverse("admin:copy_rules")).status_code == 200
    assert client.get(reverse("admin:copy_prompt")).status_code == 403
    assert client.get(reverse("admin:copy_compare")).status_code == 403


def test_missing_or_stale_metadata_cannot_change_runtime(operator, tmp_path, monkeypatch):
    from apps.ai import rule_catalog

    monkeypatch.setattr(rule_catalog, "INDEX", tmp_path / "missing.yaml")
    before = std.build_standardization_snapshot()
    page = operator.get(reverse("admin:copy_rules"))
    assert page.context["unmapped"] and "未映射" in page.content.decode()
    assert std.standardize("X", "Test").prompt_version == before.version


def test_eval_pair_and_register_recovery(operator, tmp_path):
    from django.core.management import CommandError, call_command

    from apps.ai.management.commands.eval_copy_versions import compare
    from apps.ai.models import RuleRelease, StandardizationEvent
    from apps.ai.rule_catalog import bundle_id

    src = tmp_path / "input.json"
    out = tmp_path / "old.json"
    src.write_text(
        json.dumps(
            [
                {
                    "id": "positive",
                    "original": "Offer",
                    "expected": {"cn": "Offer", "en": "Offer", "is_offer": True, "promote": True},
                }
            ]
        )
    )
    call_command("eval_copy_versions", cases=src, out=out)
    sample = json.loads(out.read_text("utf8"))
    assert StandardizationEvent.objects.get().origin == "evaluation"
    assert compare(sample, sample)["summary"] == {"unchanged": 1}
    changed = dict(sample[0], actual={**sample[0]["actual"], "en": "invalid"})
    assert compare(sample, [changed])["summary"] == {"regression": 1}
    assert compare(sample, [dict(changed, id="other")])["summary"] == {"unpaired": 2}
    assert compare(sample, [dict(changed, parameters={})])["summary"] == {"incomparable": 1}
    with pytest.raises(ValueError):
        compare(sample, sample * 2)
    receipt = tmp_path / "receipt.json"
    data = dict(
        environment="test",
        release_id="B",
        build="testbuild",
        bundle_id=bundle_id(std.build_standardization_snapshot()),
        reason="Synthetic proof",
        rules=["GL16"],
        evidence="case 1",
        validation="offline",
        observed="test only",
    )
    receipt.write_text(json.dumps(data))
    call_command("register_copy_release", receipt=receipt)
    call_command("register_copy_release", receipt=receipt)
    assert RuleRelease.objects.count() == 1
    receipt.write_text(json.dumps(dict(data, reason="overwriting")))
    with pytest.raises(CommandError):
        call_command("register_copy_release", receipt=receipt)
    receipt.write_text(json.dumps(dict(data, release_id="C", previous="B", restore="B")))
    call_command("register_copy_release", receipt=receipt)
    assert RuleRelease.objects.count() == 2
    assert "Synthetic proof" in operator.get(reverse("admin:copy_versions")).content.decode()
    page = operator.get(reverse("admin:copy_compare"), {"left": f"release:{RuleRelease.objects.first().pk}"})
    assert page.status_code == 200 and not page.context["diff"]


def test_catalog_source_changes_do_not_reuse_wrong_business_labels(operator, tmp_path, monkeypatch):
    from apps.ai import rule_catalog

    original = std.build_standardization_snapshot()
    candidate = tmp_path / "candidate.md"
    candidate.write_text(
        original.template.replace(
            "英文文案（standardized_en）\n1. 所有英文字母大写。", "英文文案（standardized_en）\n1. 测试用指令。"
        ),
        encoding="utf8",
    )
    monkeypatch.setattr(std, "PROMPT_FILE", candidate)
    updated = std.build_standardization_snapshot()
    assert original.version != updated.version
    cards, _ = rule_catalog.catalog(updated)
    assert [row["code"] for row in cards if row["body"] == "测试用指令。"] == [""]
    assert operator.get(reverse("admin:copy_rule", args=["GL16"])).status_code == 200
    assert operator.get(reverse("admin:copy_rule", args=["EN01"])).status_code == 404


def test_versions_gets_no_other_ai_purposes(operator):
    log = AICallLog.objects.create(
        purpose="compare", attempt=1, status="success", object_ref="do-not-list", request=[]
    )
    assert "do-not-list" not in operator.get(reverse("admin:copy_versions")).content.decode()
    assert operator.get(reverse("admin:copy_compare"), {"left": log.pk}).status_code == 404
    assert operator.get(reverse("admin:copy_prompt"), {"call_id": "../foo"}).status_code == 404


def test_paired_check_catches_swapped_tiers_even_if_legacy_numbers_are_identical(tmp_path, monkeypatch):
    from apps.ai import stub
    from apps.ai.management.commands.eval_copy_versions import replay, compare

    cn = "精选货品，2件折上9折，3件折上8折"
    en = "SELECTED ITEMS, BUY 2 GET EXTRA 10% OFF, BUY 3 GET EXTRA 20% OFF"
    swapped = "SELECTED ITEMS, BUY 2 GET EXTRA 20% OFF, BUY 3 GET EXTRA 10% OFF"
    cases = [
        {
            "id": "A03",
            "brand": "Sample",
            "original": "精选货品 2件折上9折，3件折上8折",
            "expected": {"cn": cn, "en": en, "promote": True, "is_offer": True},
        }
    ]
    answers = iter([en, swapped])
    monkeypatch.setattr(stub, "respond", lambda *_: dict(standardized_cn=cn, standardized_en=next(answers)))
    old, new = replay(cases), replay(cases)
    report = compare(old, new)
    assert (
        report["offline"]
        and report["rows"][0]["after_errors"] == ["en"]
        and report["summary"] == {"regression": 1}
    )


def test_rule_detail_and_log_link_are_permission_checked(operator):
    for name, args in [("copy_rule", ["GL16"]), ("copy_versions", []), ("copy_suggestions", [])]:
        page = operator.get(reverse("admin:" + name, args=args), {"rule": "GL16"})
        assert page.status_code == 200
    assert "C017" in operator.get(reverse("admin:copy_rule", args=["GL16"])).content.decode()
