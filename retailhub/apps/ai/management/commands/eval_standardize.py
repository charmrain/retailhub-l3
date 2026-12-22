from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from openpyxl.utils.exceptions import InvalidFileException

from apps.ai.evaluation import evaluate_standardization, read_rows, write_standardize_report


class Command(BaseCommand):
    help = "Standardize sample offers and write an Excel report for Retail to spot-check."

    def add_arguments(self, parser):
        parser.add_argument("--file", required=True, help="Excel with columns 品牌 (optional), 原文")
        parser.add_argument("--out", help="Report path (default: <file>_标准化结果.xlsx)")
        parser.add_argument("--text-column", help="Offer column by letter or header, e.g. C for Retail's campaign sheet")
        parser.add_argument("--brand-column", help="Brand column by letter or header, e.g. A")

    def handle(self, *args, **options):
        source = Path(options["file"])
        out = Path(options["out"]) if options["out"] else source.with_name(f"{source.stem}_标准化结果.xlsx")
        columns = {name: options[f"{name}_column"] for name in ("text", "brand") if options[f"{name}_column"]}
        try:
            results = evaluate_standardization(read_rows(source, ["text"], columns=columns))
            write_standardize_report(results, out)
        except (OSError, ValueError, InvalidFileException) as exc:
            raise CommandError(str(exc)) from exc
        flagged = sum(1 for r in results if r["flags"])
        failed = sum(1 for r in results if r["error"])
        self.stdout.write(self.style.SUCCESS(f"样本 {len(results)}，有提示 {flagged}，未处理或失败 {failed}。报告：{out}"))
