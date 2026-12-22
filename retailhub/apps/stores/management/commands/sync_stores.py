from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.stores import dwh
from apps.stores.sync import StoreSyncError, read_csv, sync_stores


class Command(BaseCommand):
    help = (
        "Sync the store master from the DWH store table (read-only account, DWH_* settings). Runs daily in "
        "production. --csv reads a CSV export of the same query instead; with no DWH configured, so does "
        "STORE_CSV_PATH."
    )

    def add_arguments(self, parser):
        parser.add_argument("--csv", help="CSV export of the DWH store query, with a header row")
        parser.add_argument("--encoding", help="File encoding, e.g. gbk for some Excel exports (default: STORE_CSV_ENCODING)")
        parser.add_argument("--dry-run", action="store_true", help="Show what would change, without writing anything")
        parser.add_argument(
            "--force",
            action="store_true",
            help="Apply even if more than half of the active stores would be marked deleted",
        )

    def handle(self, *args, **options):
        try:
            source, rows, first_line = self.read(options)
            result = sync_stores(rows, force=options["force"], dry_run=options["dry_run"], first_line=first_line)
        except (OSError, UnicodeDecodeError, StoreSyncError, dwh.DwhError) as exc:
            raise CommandError(str(exc)) from exc

        for message in result.skipped:
            self.stderr.write(self.style.WARNING(message))
        if options["dry_run"]:
            self.stdout.write(f"试运行，没有写入（{source}，{len(rows)} 行）：{result.summary()}")
            if result.needs_force and not options["force"]:
                self.stdout.write(self.style.WARNING("正式同步会被拦下：标记删除的店铺超过一半，确认无误需要加 --force。"))
            return
        self.stdout.write(self.style.SUCCESS(f"店铺同步完成（{source}，{len(rows)} 行）：{result.summary()}"))

    def read(self, options):
        """(where the rows came from, rows, number of the first row in messages)"""
        path = options["csv"]
        if not path and dwh.configured():
            return f"DWH {dwh.where()}", dwh.fetch_stores(), 1
        path = path or settings.STORE_CSV_PATH
        if not path:
            raise CommandError(
                "没有店铺数据来源：在 .env 里配置 DWH_HOST、DWH_USER、DWH_PASSWORD，"
                "或用 --csv 指定导出文件（也可以设置 STORE_CSV_PATH）"
            )
        if not Path(path).is_file():
            raise CommandError(f"找不到店铺 CSV：{path}")
        return f"CSV {path}", read_csv(path, encoding=options["encoding"] or settings.STORE_CSV_ENCODING), 2
