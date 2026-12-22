from collections import Counter
from contextlib import closing

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.stores import dwh


class Command(BaseCommand):
    help = (
        "Check the read-only DWH account: connect, run the store query, and count what it returns "
        "(stores per village, stores with a brand logo). Writes nothing anywhere."
    )

    def handle(self, *args, **options):
        try:
            connection = dwh.connect()
            with closing(connection):
                version = dwh.server_version(connection)
                rows = dwh.fetch(dwh.STORE_QUERY, connection=connection)
        except dwh.DwhError as exc:
            raise CommandError(str(exc)) from exc

        self.stdout.write(f"已连接 {dwh.where()}：{version}")
        villages = Counter(row.get("VillageID", "") or "（空）" for row in rows)
        mapped = settings.DWH_VILLAGE_CODES
        per_village = "，".join(
            f"{code}{' → ' + mapped[code] if code in mapped else '（不在 DWH_VILLAGE_CODES 里，按原代码显示）'} {count}"
            for code, count in sorted(villages.items())
        )
        leases = Counter(row.get("LeaseID", "") for row in rows)
        repeated = sum(1 for lease_id, count in leases.items() if lease_id and count > 1)
        with_logo = sum(1 for row in rows if row.get("brand_logo"))
        self.stdout.write(f"店铺查询返回 {len(rows)} 行：{per_village or '没有数据'}")
        self.stdout.write(f"有品牌 Logo 地址的 {with_logo} 行")
        if repeated:
            self.stdout.write(
                self.style.WARNING(f"{repeated} 个 LeaseID 出现不止一次（品牌表里同一个 identity 有多个 Logo），同步时以第一条为准")
            )
        self.stdout.write(self.style.SUCCESS("DWH 连接正常。"))
