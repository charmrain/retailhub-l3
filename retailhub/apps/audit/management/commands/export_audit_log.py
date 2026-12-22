from datetime import date, timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.audit.retention import export_day


class Command(BaseCommand):
    help = "Export one day of audit records (default: yesterday) to AUDIT_EXPORT_DIR as gzipped JSON Lines."

    def add_arguments(self, parser):
        parser.add_argument("--date", type=date.fromisoformat, help="Day to export, YYYY-MM-DD (local time)")

    def handle(self, *args, **options):
        day = options["date"] or timezone.localdate() - timedelta(days=1)
        try:
            path, count = export_day(day)
        except FileExistsError:
            self.stdout.write(f"{day} 的审计日志已导出过，跳过。")
            return
        except OSError as exc:
            raise CommandError(f"无法写入 {settings.AUDIT_EXPORT_DIR}：{exc}") from exc
        self.stdout.write(self.style.SUCCESS(f"已导出 {day} 的审计日志 {count} 条：{path}"))
