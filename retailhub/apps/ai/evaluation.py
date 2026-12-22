"""Evaluation runs for Retail to review (system design 7.5): an Excel file in, an Excel report out.

eval_comparison runs each LY/TY pair through the same steps as production (standardize
both texts, then rules or AI) and measures agreement with Retail's own judgement.
"""

import re
from collections import Counter
from dataclasses import dataclass, field

from openpyxl import Workbook, load_workbook
from openpyxl.utils import column_index_from_string

from apps.ai.client import AIError
from apps.ai.compare import compare_offers
from apps.ai.standardize import standardize
from apps.ai.tracing import evaluate
from uuid import uuid4

VERDICTS = ("stronger", "similar", "weaker")
SYSTEM_RESULTS = (*VERDICTS, "needs_review", "error")
LABELS = {
    "stronger": "stronger", "更强": "stronger", "加强": "stronger",
    "similar": "similar", "相近": "similar", "持平": "similar", "相同": "similar",
    "weaker": "weaker", "更弱": "weaker", "减弱": "weaker",
}
COLUMNS = {
    "brand": ("品牌", "brand"),
    "ly": ("ly offer", "ly", "去年 offer", "去年"),
    "ty": ("ty offer", "ty", "今年 offer", "今年"),
    "expected": ("人工判断", "expected", "判断", "result"),
    "text": ("原文", "offer", "offer text"),
}


def _column_index(header, spec):
    """A column named by its header text, or by its letter ("C")."""
    spec = spec.strip()
    if spec.lower() in header:
        return header.index(spec.lower())
    if re.fullmatch(r"[A-Za-z]{1,3}", spec) and column_index_from_string(spec.upper()) <= len(header):
        return column_index_from_string(spec.upper()) - 1
    raise ValueError(f"找不到列：{spec}")


def read_rows(path, required, columns=None):
    """Data rows of the first sheet, keyed by our column names.

    Header names are matched loosely; `columns` names them explicitly instead (by letter or
    header text), for Retail's own sheets such as the campaign offer collection.
    """
    rows = load_workbook(path, read_only=True, data_only=True).active.iter_rows(values_only=True)
    header = [str(title or "").strip().lower() for title in next(rows, ())]
    found = {}
    for name, aliases in COLUMNS.items():
        index = next((i for i, title in enumerate(header) if title in aliases), None)
        if index is not None:
            found[name] = index
    for name, spec in (columns or {}).items():
        found[name] = _column_index(header, spec)
    columns = found
    if missing := [name for name in required if name not in columns]:
        raise ValueError(f"表头缺少列：{'、'.join(COLUMNS[name][0] for name in missing)}")

    def cell(row, index):
        value = row[index] if index < len(row) else None
        return "" if value is None else str(value).strip()

    return [
        {name: cell(row, index) for name, index in columns.items()}
        for row in rows
        if any(value not in (None, "") for value in row)
    ]


@dataclass
class ComparisonEval:
    rows: list = field(default_factory=list)
    matrix: Counter = field(default_factory=Counter)  # (Retail's verdict, system result) -> count

    @property
    def total(self):
        return len(self.rows)

    @property
    def matched(self):
        return sum(1 for row in self.rows if row["match"])

    @property
    def rate(self):
        return self.matched / self.total if self.total else 0.0


def _mechanics(result):
    return [mechanic.model_dump() for mechanic in result.output.mechanics]


def evaluate_comparisons(rows):
    batch = str(uuid4())
    verdicts = [LABELS.get(row.get("expected", "").strip().lower()) for row in rows]
    unknown = [f"第 {line} 行：{row.get('expected') or '空'}" for line, (row, v) in enumerate(zip(rows, verdicts), start=2) if v is None]
    if unknown:  # check every label before spending anything on AI calls
        raise ValueError("人工判断无法识别（可用 stronger / similar / weaker 或 更强 / 相近 / 更弱）：" + "；".join(unknown))

    evaluation = ComparisonEval()
    for line, (row, verdict) in enumerate(zip(rows, verdicts), start=2):
        brand = row.get("brand", "")
        record = {"line": line, "brand": brand, "ly": row["ly"], "ty": row["ty"], "expected": verdict,
                  "ly_std": "", "ty_std": "", "method": "", "reason": ""}
        try:
            ly = evaluate(standardize, brand, row["ly"], f"eval:{line}:ly", batch)
            ty = evaluate(standardize, brand, row["ty"], f"eval:{line}:ty", batch)
            record["ly_std"], record["ty_std"] = ly.output.standardized_en, ty.output.standardized_en
            decision = compare_offers(record["ty_std"], _mechanics(ty), record["ly_std"], _mechanics(ly), object_ref=f"eval:{line}")
            record.update(actual=decision.result, method=decision.method, reason=decision.reason)
        except AIError as exc:
            record.update(actual="error", reason=str(exc))
        record["match"] = record["actual"] == verdict
        evaluation.rows.append(record)
        evaluation.matrix[(verdict, record["actual"])] += 1
    return evaluation


def write_comparison_report(evaluation, path):
    workbook = Workbook()
    detail = workbook.active
    detail.title = "逐条结果"
    detail.append(["行号", "品牌", "去年原文", "今年原文", "去年标准化", "今年标准化", "人工判断", "系统判断", "判定方式", "理由", "是否一致"])
    for r in evaluation.rows:
        detail.append([r["line"], r["brand"], r["ly"], r["ty"], r["ly_std"], r["ty_std"], r["expected"], r["actual"],
                       r["method"], r["reason"], "是" if r["match"] else "否"])
    summary = workbook.create_sheet("汇总")
    summary.append(["样本数", evaluation.total])
    summary.append(["一致", evaluation.matched])
    summary.append(["一致率", f"{evaluation.rate:.0%}"])
    summary.append([])
    summary.append(["人工判断 \\ 系统判断", *SYSTEM_RESULTS])
    for verdict in VERDICTS:
        summary.append([verdict, *(evaluation.matrix[(verdict, actual)] for actual in SYSTEM_RESULTS)])
    workbook.save(path)


def evaluate_standardization(rows):
    batch = str(uuid4())
    results = []
    for line, row in enumerate(rows, start=2):
        record = {"line": line, "brand": row.get("brand", ""), "text": row["text"],
                  "cn": "", "en": "", "tags": "", "flags": "", "notes": "", "promote": "", "error": ""}
        if not row["text"]:  # blank in Retail's sheet: nothing to send to the AI
            record["error"] = "原文为空，未处理"
            results.append(record)
            continue
        try:
            result = evaluate(standardize, record["brand"], row["text"], f"eval:{line}", batch)
        except AIError as exc:
            record["error"] = str(exc)
        else:
            output = result.output
            record.update(
                cn=output.standardized_cn,
                en=output.standardized_en,
                tags="、".join(output.tags),
                flags="\n".join(flag["message"] for flag in result.flags),
                notes="\n".join(output.notes),
                promote="是" if output.is_offer and output.promote else "否",
            )
        results.append(record)
    return results


def write_standardize_report(results, path):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "标准化结果"
    sheet.append(["行号", "品牌", "原文", "中文", "英文", "标签", "提示", "备注", "出 POP", "错误"])
    for r in results:
        sheet.append([r["line"], r["brand"], r["text"], r["cn"], r["en"], r["tags"], r["flags"], r["notes"], r["promote"], r["error"]])
    workbook.save(path)
