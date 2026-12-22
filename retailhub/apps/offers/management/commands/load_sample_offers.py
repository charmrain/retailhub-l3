"""Load a Retail campaign sheet as one period's store offers, to try the AI and the review page with real
copy before Brand Service sends any (apps/offers/samples.py). Local and test environments only.

    python manage.py load_sample_offers "data/Nov Campaign Offer.xlsx" --village SZV --week 2026-11-02 --alias "On=On Running"
    python manage.py process_offers           # AI standardization (and the YoY comparison)
    python manage.py load_sample_offers --remove --week 2026-11-02

Stores that already have an offer for the period are left alone. Remove the samples before syncing the
real Brand Service.
"""

from datetime import date
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.offers.history import HistoryError, parse_aliases
from apps.offers.samples import SampleError, load_samples, remove_samples
from apps.stores.weeks import parse_week, week_label


class Command(BaseCommand):
    help = "把 Retail 的活动表当作某一期店铺填写的 Offer 导入（样例数据，只用于本地和测试环境）"

    def add_arguments(self, parser):
        parser.add_argument("file", nargs="?", help="Excel 文件，第一个工作表：品牌、RM、Offer 原文")
        parser.add_argument("--village", choices=sorted(settings.VILLAGES), help="这张表是哪个购物村的")
        parser.add_argument("--week", default="", help="导入到哪一期：这一期里的任意一天 YYYY-MM-DD，默认当前这一期")
        parser.add_argument("--text-column", default="C", help="Offer 原文所在的列，默认 C")
        parser.add_argument("--brand-column", default="A", help="品牌所在的列，默认 A")
        parser.add_argument("--rm-column", default="B", help="RM 所在的列，默认 B；同一品牌有几家店时用它来对；写 - 表示没有")
        parser.add_argument("--alias", action="append", default=[], help="品牌名不同时：表里的品牌名=店铺主数据里的品牌名，可重复")
        parser.add_argument("--dry-run", action="store_true", help="只检查和报告，不写入")
        parser.add_argument("--remove", action="store_true", help="删除这一期导入的样例数据（连同 AI 结果和校对）")

    def handle(self, *args, **options):
        if options["week"]:
            try:
                date.fromisoformat(options["week"])
            except ValueError:
                raise CommandError(f"--week 要写成 YYYY-MM-DD：{options['week']}") from None
        week = parse_week(options["week"])
        try:
            if options["remove"]:
                count = remove_samples(week)
                self.stdout.write(self.style.SUCCESS(f"已删除 {week_label(week)} 的样例 Offer {count} 条"))
                return
            if not options["file"] or not options["village"]:
                raise CommandError("导入时要给出 Excel 文件和 --village")
            path = Path(options["file"])
            if not path.is_file():
                raise CommandError(f"找不到文件：{path}")
            rm_column = "" if options["rm_column"] == "-" else options["rm_column"]
            report = load_samples(
                path, village=options["village"], week=week, text_column=options["text_column"],
                brand_column=options["brand_column"], rm_column=rm_column, aliases=parse_aliases(options["alias"]),
                dry_run=options["dry_run"],
            )
        except (SampleError, HistoryError) as exc:
            raise CommandError(str(exc)) from None

        write = self.stdout.write
        verb = "可以导入" if options["dry_run"] else "已导入"
        write(f"{week_label(week)}（{week}）：表里 {report.rows} 个品牌，{verb} {report.loaded} 条，原文空白 {report.blank} 个")
        if report.existing:
            write(f"这一期已经有 Offer、没有覆盖的店铺 {len(report.existing)} 家：" + "、".join(f"{brand} {unit}" for brand, unit in report.existing))
        if report.unmatched:
            write(self.style.WARNING(f"{len(report.unmatched)} 个品牌在 {options['village']} 这一期营业的店铺里找不到："))
            for brand, closest in report.unmatched:
                write(f"  {brand}" + (f"（最接近：{'、'.join(closest)}）" if closest else ""))
        if options["dry_run"]:
            write("（试运行，没有写入）")
        elif report.loaded:
            write("下一步：python manage.py process_offers，AI 处理后到「Offer 校对」页查看")
