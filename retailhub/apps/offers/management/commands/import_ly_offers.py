"""Import last year's offers from a Retail campaign sheet (apps/offers/history.py).

    python manage.py import_ly_offers data/nov_campaign.xlsx --village SZV --year 2025 --alias "On=On Running"

Running it again with the same file replaces what it imported before. Comparisons pick the new history up
on their next run (process_offers / the scheduled compare).
"""

from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.offers.history import HistoryError, import_campaign_sheet, parse_aliases


class Command(BaseCommand):
    help = "导入 Retail 的历史活动表（品牌 + 各活动期的 Offer），作为去年同期的 Offer"

    def add_arguments(self, parser):
        parser.add_argument("file", help="Excel 文件，第一个工作表：品牌、RM、带日期的活动列")
        parser.add_argument("--village", required=True, choices=sorted(settings.VILLAGES), help="这张表是哪个购物村的")
        parser.add_argument("--year", required=True, type=int, help="活动日期所在的年份（表头只有月/日）")
        parser.add_argument("--alias", action="append", default=[], help="品牌名不同时：表里的品牌名=店铺主数据里的品牌名，可重复")
        parser.add_argument("--dry-run", action="store_true", help="只检查和报告，不写入")

    def handle(self, *args, **options):
        path = Path(options["file"])
        if not path.is_file():
            raise CommandError(f"找不到文件：{path}")
        try:
            report = import_campaign_sheet(
                path, village=options["village"], year=options["year"],
                aliases=parse_aliases(options["alias"]), dry_run=options["dry_run"],
            )
        except HistoryError as exc:
            raise CommandError(str(exc)) from None

        write = self.stdout.write
        for campaign in report.campaigns:
            write(f"活动：{campaign.name}  {campaign.start} ~ {campaign.end}  {campaign.offers} 条 Offer")
        write(f"品牌 {report.brands} 个；{'可以导入' if options['dry_run'] else '已导入'} {report.imported} 条，空白 {report.blank} 格")
        if report.not_offers:
            write(f"不是 Offer、没有导入 {len(report.not_offers)} 条：")
            for brand, campaign, text in report.not_offers:
                write(f"  {brand}（{campaign}）：{text}")
        if report.unmatched:
            write(self.style.WARNING(
                f"{len(report.unmatched)} 个品牌在 {options['village']} 的店铺主数据里找不到同名店铺，同比时会是「无 LY」。"
                "名字写法不同的，用 --alias 对上："
            ))
            for brand, closest in report.unmatched:
                write(f"  {brand}" + (f"（最接近：{'、'.join(closest)}）" if closest else ""))
        else:
            write(self.style.SUCCESS("所有品牌都对上了店铺主数据里的店铺"))
        if options["dry_run"]:
            write("（试运行，没有写入）")
