from datetime import date, timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.stores import dwh
from apps.stores.calendar import complete_weeks
from apps.stores.models import BusinessCalendarWeek


class Command(BaseCommand):
    help = "只读拉取 DWH 日期维表并同步业务周到 RetailHub。按公历年指定范围，补齐两端的跨年周。"

    def add_arguments(self, parser):
        parser.add_argument("--from-year", required=True, type=int)
        parser.add_argument("--to-year", required=True, type=int)
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *, from_year, to_year, dry_run, **options):
        if not 2 <= from_year <= to_year <= 9998:
            raise CommandError("请填写有效的公历起止年，起始年不能晚于结束年。")
        first, last = date(from_year, 1, 1), date(to_year, 12, 31)
        first -= timedelta(days=first.weekday())
        last += timedelta(days=6 - last.weekday())
        try:
            weeks, skipped = complete_weeks(dwh.fetch_calendar_days(first, last), first, last)
        except (dwh.DwhError, ValueError) as exc:
            raise CommandError(f"业务周同步失败，未写入本地数据：{exc}") from exc
        if not weeks:
            raise CommandError(f"DWH 在 {first} 至 {last} 没有任何完整且一致的业务周，未写入本地数据。")
        if skipped:
            examples = "、".join(day.isoformat() for day in skipped[:10])
            self.stderr.write(f"{len(skipped)} 周数据不完整或不一致，未覆盖这些周。周一日期（最多 10 项）：{examples}")
        if dry_run:
            self.stdout.write(f"DRY RUN：{first} 至 {last} 可同步 {len(weeks)} 周，跳过 {len(skipped)} 周，未写入。")
            return
        with transaction.atomic():
            for week in weeks:
                BusinessCalendarWeek.objects.update_or_create(monday=week.monday, defaults={
                    "week_year": week.week_year, "week_number": week.week_number,
                })
        self.stdout.write(f"业务周同步完成：{first} 至 {last} 写入或更新 {len(weeks)} 周，跳过 {len(skipped)} 周。")
