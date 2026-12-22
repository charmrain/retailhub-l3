"""Run on each isolated build, then compare the two frozen result files by sample ID."""

import json
import uuid
from collections import Counter
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from apps.ai import tracing
from apps.ai.client import AIError
from apps.ai.models import AICallLog, StandardizationEvent
from apps.ai.rule_catalog import digest
from apps.ai.standardize import standardize


def keyed(rows):
    if not isinstance(rows, list) or not rows:
        raise ValueError("样本列表不能为空。")
    by_id = {}
    for row in rows:
        key = row["id"]
        if not isinstance(key, str) or not key.strip() or key in by_id:
            raise ValueError("样本 ID 缺失或重复。")
        by_id[key] = row
    return by_id


def replay(cases):
    rows = keyed(cases)
    for row in rows.values():
        if (
            not isinstance(row["original"], str)
            or not row["original"].strip()
            or not isinstance(row["expected"], dict)
        ):
            raise ValueError("需要原文和预期字段。")
        required = {"cn", "en", "is_offer", "promote"}
        if not required <= row["expected"].keys() or row["expected"].keys() - (required | {"flags", "mechanics"}):
            raise ValueError("预期请提供 cn / en / is_offer / promote，可追加 flags 和 mechanics。")
    results = []
    batch = str(uuid.uuid4())
    for i, (key, case) in enumerate(rows.items(), 1):
        event = StandardizationEvent(
            kind="run",
            origin="evaluation",
            brand=case.get("brand", ""),
            payload={"original": case["original"], "batch": batch, "sample": key},
        )
        row = {
            "id": key,
            "sample_hash": digest(json.dumps(case, sort_keys=True, ensure_ascii=False)),
            "run": str(event.event_id),
            "expected": case["expected"],
        }
        try:
            result = tracing.call(event, standardize, object_ref=f"eval:{batch}:{i}")
        except AIError as exc:
            row["error"] = str(exc)
            row["recorded"] = tracing.record(event, "failed")
        else:
            actual = dict(
                event.payload["after"],
                is_offer=result.output.is_offer,
                flags=sorted(f["code"] for f in result.flags),
                mechanics=event.payload["output"]["mechanics"],
            )
            row.update(actual=actual, raw=event.payload["raw"])
            row["recorded"] = tracing.record(event, "evaluated")
        attempts = AICallLog.objects.filter(run_id=event.event_id).order_by("attempt")
        row.update(
            attempts=list(attempts.values("attempt", "status", "latency_ms", "tokens_in", "tokens_out")),
            bundle=event.bundle_id,
            prompt=event.prompt_version,
            parameters={k: event.payload.get(k) for k in ("provider", "model", "temperature", "json_mode")},
        )
        results.append(row)
    return results


def mismatch(row):
    return [k for k, v in row["expected"].items() if row["actual"][k] != (sorted(v) if k == "flags" else v)]


def trace_state(row):
    if row is None:
        return "absent"
    if row.get("recorded") is True:
        return "recorded"
    if row.get("recorded") is False:
        return "missing"
    return "unknown"


def trace_pair(a, b):
    left, right = trace_state(a), trace_state(b)
    if "absent" in (left, right):
        status = "unpaired"
    elif "missing" in (left, right):
        status = "incomplete"
    elif "unknown" in (left, right):
        status = "unknown"
    else:
        status = "complete"
    return dict(baseline=left, candidate=right, status=status)


def compare(baseline, candidate):
    old, new = keyed(baseline), keyed(candidate)
    report = []
    for key in sorted(old.keys() | new.keys()):
        a, b = old.get(key), new.get(key)
        entry = {"id": key, "trace": trace_pair(a, b)}
        if not a or not b:
            status = "unpaired"
        elif "error" in a or "error" in b:
            status = "failed"
        elif (
            a["sample_hash"] != b["sample_hash"]
            or a["expected"] != b["expected"]
            or a["parameters"] != b["parameters"]
            or not a["bundle"]
            or not b["bundle"]
        ):
            status = "incomparable"
        else:
            before, after = mismatch(a), mismatch(b)
            entry.update(before_errors=before, after_errors=after)
            if set(after) - set(before):
                status = "regression"
            elif after and a["actual"] != b["actual"]:
                status = "review"
            elif before and not after:
                status = "improved"
            else:
                status = "still_failed" if after else "unchanged"
        report.append(dict(entry, status=status))
    trace_counts = Counter(row["trace"]["status"] for row in report)
    trace_summary = {state: trace_counts[state] for state in ("complete", "incomplete", "unknown", "unpaired")}
    trace_summary.update(total=len(report), paired=len(report) - trace_counts["unpaired"])
    for side in ("baseline", "candidate"):
        counts = Counter(r["trace"][side] for r in report)
        trace_summary[side] = {state: counts[state] for state in ("recorded", "missing", "unknown", "absent")}
    return {
        "summary": dict(Counter(r["status"] for r in report)),
        "trace_summary": trace_summary,
        "rows": report,
        "baseline": sorted({r["bundle"] for r in baseline}),
        "candidate": sorted({r["bundle"] for r in candidate}),
        "offline": any(r["parameters"].get("provider") == "stub" for r in baseline + candidate),
        "scope": "逐项精确匹配，不能替代业务语义复核。",
    }


class Command(BaseCommand):
    help = "隔离环境对照：--cases 用当前规则处理指定样本；--compare 只比较两个 JSON 结果，不调用 AI。"

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group(required=True)
        mode.add_argument("--cases", type=Path)
        mode.add_argument("--compare", type=Path, nargs=2)
        parser.add_argument("--out", type=Path, required=True)

    def handle(self, *args, **options):
        def load(path):
            return json.loads(path.read_text(encoding="utf-8-sig"))

        try:
            out = options["out"]
            if out.exists():
                raise CommandError("输出已存在，请指定新的证据文件。")
            result = (
                replay(load(options["cases"])) if options["cases"] else compare(*map(load, options["compare"]))
            )
            with out.open("x", encoding="utf-8") as stream:
                json.dump(result, stream, ensure_ascii=False, indent=2)
        except (OSError, TypeError, KeyError, ValueError) as exc:
            raise CommandError(f"对照未完成：{exc}") from exc
        self.stdout.write(
            f"内容质量：{result['summary']}；追溯完整性：{result['trace_summary']}"
            if options["compare"]
            else f'处理样本 {len(result)}，失败 {sum("error" in r for r in result)}，追溯缺口 {sum(not r["recorded"] for r in result)}'
        )
