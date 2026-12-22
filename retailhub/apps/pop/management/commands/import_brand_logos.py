"""Import the brand logos Retail provides (apps/pop/logo_import.py): a folder or zip of one picture per brand.

    python manage.py import_brand_logos "../docs/LOGO A-Z.zip" --aliases ../docs/logo_aliases.txt --dry-run
    python manage.py import_brand_logos "../docs/LOGO A-Z.zip" --aliases ../docs/logo_aliases.txt

The logos replace the ones downloaded from the DWH and are kept as uploaded by hand, so the nightly
sync_brand_logos leaves them alone. Writes an Excel report: old and new resolution per brand, and the
files that matched no brand (add an alias and run it again; brands already imported are just saved again).
"""

from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.pop.logo_import import KEEP, LogoImportError, import_logos, parse_aliases, plan_import, read_aliases, summary_rows, write_report


class Command(BaseCommand):
    help = "导入 Retail 提供的品牌 Logo（文件夹或 zip，一个品牌一个文件，用品牌名命名），替换品牌现在的 Logo"

    def add_arguments(self, parser):
        parser.add_argument("source", help="文件夹或 zip（可以有 A-Z 子文件夹）；支持 PNG、JPG、WebP、AVIF、SVG")
        parser.add_argument("--aliases", help="别名文件：每行「文件名=店铺主数据里的品牌名」")
        parser.add_argument("--alias", action="append", default=[], help="一条别名「文件名=品牌名」，可重复")
        parser.add_argument("--report", help="报告 Excel 的路径，默认在来源旁边：<来源>_Logo导入报告.xlsx")
        parser.add_argument("--force", action="store_true", help="新文件不如原来的清楚时也替换（色块仍然不替换）")
        parser.add_argument("--dry-run", action="store_true", help="只匹配和出报告，不替换")

    def handle(self, *args, **options):
        source = Path(options["source"])
        if not source.exists():
            raise CommandError(f"找不到：{source}")
        try:
            aliases = read_aliases(options["aliases"]) if options["aliases"] else {}
            aliases.update(parse_aliases(options["alias"]))
            plan = plan_import(source, aliases, force=options["force"])
        except (LogoImportError, OSError) as exc:
            raise CommandError(str(exc)) from None

        report = Path(options["report"] or source.with_name(f"{source.stem}_Logo导入报告.xlsx"))
        write_report(plan, report, settings.POP_LOGO_MIN_DPI)
        for label, value in summary_rows(plan, settings.POP_LOGO_MIN_DPI):
            if label:
                self.stdout.write(f"{label}：{value}" if value != "" else f"\n{label}")
        if plan.unmatched:
            self.stdout.write(self.style.WARNING(f"\n{len(plan.unmatched)} 个文件没对上店铺主数据里的品牌："))
            for file_name, near in plan.unmatched:
                self.stdout.write(f"  {file_name}" + (f"（最接近：{'、'.join(near)}）" if near else ""))
        for file_name, why in plan.unreadable:
            self.stdout.write(self.style.WARNING(f"  读不出来：{file_name}：{why}"))
        self.stdout.write(f"\n报告：{report}")
        if options["dry_run"]:
            self.stdout.write("（试运行，没有替换）")
            return
        import_logos(plan, source.name)
        taken = sum(1 for match in plan.matches if match.action != KEEP)
        self.stdout.write(self.style.SUCCESS(f"已导入 {taken} 个品牌的 Logo（标为手动上传）"))
