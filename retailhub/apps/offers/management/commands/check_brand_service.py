"""Read-only real-contract connectivity check: no database writes, watermark or AI work."""
from django.core.management.base import BaseCommand, CommandError

from apps.offers.brand_service import BrandServiceError
from apps.offers.shop_offer_api import ShopOfferClient, parse_shanghai_time


class Command(BaseCommand):
    help = "只读检查 Brand Service 签名接口（updateTime 增量），不写入 Offer 或同步水位。"
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument("--updated-since", required=True, help="上海时间 yyyy-MM-dd HH:mm:ss")
        parser.add_argument("--village", choices=("SH1", "SZ1"), help="不传则查询两村")

    def handle(self, *args, **options):
        try:
            since = parse_shanghai_time(options["updated_since"])
        except ValueError as exc:
            raise CommandError(str(exc)) from None
        try:
            with ShopOfferClient() as client:
                result = client.fetch(updated_since=since, village_id=options["village"])
        except BrandServiceError as exc:
            raise CommandError(f"Brand Service 调用失败：{exc}") from None
        self.stdout.write(
            f"读取 {len(result.offers)} 条有效记录，{len(result.errors)} 条异常；"
            "未写入数据库，未推进同步水位，未执行 AI 处理。"
        )
        for error in result.errors:
            self.stderr.write(error)
        if result.errors:
            raise CommandError(f"接口返回 {len(result.errors)} 条异常，请核对以上记录后再接入同步。")
