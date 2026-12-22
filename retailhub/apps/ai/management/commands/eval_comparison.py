from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from openpyxl.utils.exceptions import InvalidFileException

from apps.ai.evaluation import evaluate_comparisons, read_rows, write_comparison_report


class Command(BaseCommand):
    help = "Run LY/TY offer pairs with Retail's judgement through the YoY comparison and write an Excel report."

    def add_arguments(self, parser):
        parser.add_argument("--file", required=True, help="Excel with columns 品牌 (optional), LY Offer, TY Offer, 人工判断")
        parser.add_argument("--out", help="Report path (default: <file>_评测结果.xlsx)")

    def handle(self, *args, **options):
        source = Path(options["file"])
        out = Path(options["out"]) if options["out"] else source.with_name(f"{source.stem}_评测结果.xlsx")
        try:
            evaluation = evaluate_comparisons(read_rows(source, ["ly", "ty", "expected"]))
            write_comparison_report(evaluation, out)
        except (OSError, ValueError, InvalidFileException) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            self.style.SUCCESS(f"样本 {evaluation.total}，一致 {evaluation.matched}，一致率 {evaluation.rate:.0%}。报告：{out}")
        )
