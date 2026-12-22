"""Record an operator-verified deployment, without any release or hot-reload action."""

import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.ai.feedback import assess
from apps.ai.models import RuleRelease, RuleSuggestion
from apps.ai.rule_catalog import bundle_id
from apps.ai.standardize import build_standardization_snapshot
from apps.audit.events import record_event
from apps.audit.models import AuditLog


class Command(BaseCommand):
    help = "登记已核实的交付回执，不改变运行版本或历史 Offer。"

    def add_arguments(self, parser):
        parser.add_argument("--receipt", type=Path, required=True)

    @transaction.atomic
    def handle(self, *args, **options):
        try:
            info = json.loads(options["receipt"].read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            raise CommandError(str(exc)) from exc
        fields = (
            "environment",
            "release_id",
            "build",
            "bundle_id",
            "reason",
            "evidence",
            "validation",
            "observed",
        )
        if not isinstance(info, dict) or not all(
            isinstance(info.get(k), str) and info[k].strip() for k in fields
        ):
            raise CommandError("回执需要填写：" + ", ".join(fields))
        info.pop("suggestion_support", None)  # Never take a caller's counts as evidence.
        rules = info.get("rules")
        ids = info.get("suggestions", [])
        if not isinstance(rules, list) or not rules or not all(isinstance(r, str) and r for r in rules):
            raise CommandError("请列出实际变化的规则编号。")
        if not isinstance(ids, list) or any(type(pk) is not int for pk in ids):
            raise CommandError("建议编号须为整数列表。")
        scope = RuleRelease.objects.filter(environment=info["environment"])
        existing = scope.filter(release_id=info["release_id"]).first()
        if existing:
            # Support is a server-generated snapshot, never a user-supplied assertion.
            if {k: v for k, v in existing.receipt.items() if k != "suggestion_support"} != info:
                raise CommandError("同名交付已登记，内容不一致，不覆盖原回执。")
            self.stdout.write("原回执一致，未重复登记。")
            return
        snapshot = build_standardization_snapshot()
        if bundle_id(snapshot) != info["bundle_id"]:
            raise CommandError("实际规则包与回执不一致。")
        suggestions = list(RuleSuggestion.objects.select_for_update().filter(pk__in=ids, decision="accept"))
        if len(suggestions) != len(set(ids)):
            raise CommandError("关联建议未采纳或不存在。")
        snapshots = {}
        for item in suggestions:
            decision = item.history[-1] if item.history else {}
            independent = decision.get("support", {}).get("independent_basis", "")
            _, support = assess(item, independent)
            snapshots[str(item.pk)] = dict(support, revision=item.revision)
            if support["valid"] < support["total"]:
                self.stderr.write(
                    f"建议 #{item.pk} 有效支持 {support['valid']} / {support['total']}，失效证据仅作历史引用。"
                )
        if snapshots:
            info["suggestion_support"] = snapshots
        previous = scope.select_for_update().first()
        if (info.get("previous") or "") != (previous.release_id if previous else ""):
            raise CommandError("请核实上一份交付记录。")
        if (
            info.get("restore")
            and not scope.filter(release_id=info["restore"], bundle_id=info["bundle_id"]).exists()
        ):
            raise CommandError("无法核实恢复目标及包摘要。")
        release = RuleRelease.objects.create(
            environment=info["environment"],
            release_id=info["release_id"],
            system=snapshot.system,
            prompt_version=snapshot.version,
            system_sha256=snapshot.digest,
            bundle_id=info["bundle_id"],
            receipt=info,
        )
        record_event(
            AuditLog.Category.ADMIN,
            "copy_release_registered",
            object_type="rule_release",
            object_id=release.pk,
            detail={"environment": release.environment, "release_id": release.release_id},
        )
        self.stdout.write("已登记交付回执，未切换或发布应用。")
