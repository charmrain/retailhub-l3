import pytest
from django.core.management import call_command
from openpyxl import Workbook, load_workbook

from apps.ai import evaluation
from apps.ai.client import AIError
from apps.ai.compare import CompareDecision
from apps.ai.evaluation import evaluate_comparisons, read_rows
from apps.ai.models import AICallLog

pytestmark = pytest.mark.django_db
PAIR_HEADER = ["品牌", "LY Offer", "TY Offer", "人工判断"]


def make_workbook(path, header, *rows):
    workbook = Workbook()
    workbook.active.append(header)
    for row in rows:
        workbook.active.append(row)
    workbook.save(path)
    return path


def decide_by_ty_text(monkeypatch, answers):
    def fake(ty_text, ty_mechanics, ly_text, ly_mechanics, **kwargs):
        outcome = answers[ty_text]
        if isinstance(outcome, Exception):
            raise outcome
        return CompareDecision(result=outcome, reason=f"判断为 {outcome}", method="ai", model="stub")

    monkeypatch.setattr(evaluation, "compare_offers", fake)


def test_headers_are_matched_loosely(tmp_path):
    path = make_workbook(tmp_path / "pairs.xlsx", [" brand ", "LY", "今年 Offer", "Expected"], ["Coach", "x", "y", "Stronger"])

    assert read_rows(path, ["ly", "ty", "expected"]) == [{"brand": "Coach", "ly": "x", "ty": "y", "expected": "Stronger"}]


def test_missing_columns_are_named(tmp_path):
    path = make_workbook(tmp_path / "pairs.xlsx", ["LY Offer", "TY Offer"], ["x", "y"])

    with pytest.raises(ValueError, match="人工判断"):
        read_rows(path, ["ly", "ty", "expected"])


def test_agreement_rate_and_matrix(monkeypatch):
    decide_by_ty_text(monkeypatch, {"A1": "stronger", "B1": "similar", "C1": "needs_review"})
    rows = [
        {"brand": "Coach", "ly": "x", "ty": "A1", "expected": "Stronger"},
        {"brand": "", "ly": "x", "ty": "B1", "expected": "更弱"},
        {"brand": "", "ly": "x", "ty": "C1", "expected": "similar"},
    ]

    result = evaluate_comparisons(rows)

    assert (result.total, result.matched) == (3, 1)
    assert result.matrix[("weaker", "similar")] == 1
    assert result.matrix[("similar", "needs_review")] == 1


def test_unknown_labels_stop_before_any_ai_call():
    rows = [{"ly": "x", "ty": "y", "expected": "stronger"}, {"ly": "x", "ty": "y", "expected": "maybe"}]

    with pytest.raises(ValueError, match="第 3 行"):
        evaluate_comparisons(rows)
    assert not AICallLog.objects.exists()


def test_one_failed_row_does_not_stop_the_run(monkeypatch):
    decide_by_ty_text(monkeypatch, {"A1": "stronger", "B1": AIError("timeout")})

    result = evaluate_comparisons(
        [{"ly": "x", "ty": "A1", "expected": "stronger"}, {"ly": "x", "ty": "B1", "expected": "weaker"}]
    )

    assert [row["actual"] for row in result.rows] == ["stronger", "error"]
    assert result.matched == 1


def test_eval_comparison_command_writes_the_report(monkeypatch, tmp_path, capsys):
    decide_by_ty_text(monkeypatch, {"A1": "stronger", "B1": "weaker"})
    source = make_workbook(tmp_path / "pairs.xlsx", PAIR_HEADER, ["Coach", "x", "A1", "Stronger"], ["Coach", "x", "B1", "Similar"])
    out = tmp_path / "report.xlsx"

    call_command("eval_comparison", file=str(source), out=str(out))

    assert "一致率 50%" in capsys.readouterr().out
    report = load_workbook(out)
    assert report.sheetnames == ["逐条结果", "汇总"]
    assert report["逐条结果"].max_row == 3
    totals = {row[0]: row[1] for row in report["汇总"].iter_rows(values_only=True) if row[0] in ("样本数", "一致", "一致率")}
    assert totals == {"样本数": 2, "一致": 1, "一致率": "50%"}


def test_eval_standardize_command_writes_the_report(tmp_path):
    source = make_workbook(tmp_path / "samples.xlsx", ["品牌", "原文"], ["Coach", "selected items 30% off"])
    out = tmp_path / "report.xlsx"

    call_command("eval_standardize", file=str(source), out=str(out))

    rows = list(load_workbook(out).active.iter_rows(values_only=True))
    assert rows[0] == ("行号", "品牌", "原文", "中文", "英文", "标签", "提示", "备注", "出 POP", "错误")
    assert rows[1][3:5] == ("selected items 30% off", "Selected items 30% off")  # the offline stub only tidies the text
    assert rows[1][8] == "是"


def test_eval_standardize_reads_the_campaign_sheet_by_column(tmp_path):
    source = make_workbook(
        tmp_path / "campaign.xlsx",
        ["品牌", "RM", "Ski Season Campaign offer（11/6-11/15）"],
        ["Joseph", "RM One", "精选商品3折起"],
        ["Balmain", "RM One", None],
    )
    out = tmp_path / "report.xlsx"

    call_command("eval_standardize", file=str(source), out=str(out), text_column="C", brand_column="A")

    rows = list(load_workbook(out).active.iter_rows(values_only=True))
    assert rows[1][1:4] == ("Joseph", "精选商品3折起", "精选商品3折起")
    assert rows[2][1] == "Balmain"
    assert rows[2][9] == "原文为空，未处理"
    assert not AICallLog.objects.filter(object_ref="eval:3").exists()


def test_a_column_that_does_not_exist_is_named(tmp_path):
    source = make_workbook(tmp_path / "campaign.xlsx", ["品牌", "Offer"], ["Joseph", "精选商品3折起"])

    with pytest.raises(ValueError, match="Z"):
        read_rows(source, ["text"], columns={"text": "Z"})
