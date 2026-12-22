from django.core.management.base import BaseCommand

from apps.offers.management.commands.sync_offers import report
from apps.offers.shop_offer_sync import run_reconcile


class Command(BaseCommand):
    help = "按共享成功水位重读增量；新接口不支持按期全量对账，不做删除推断。"

    def add_arguments(self, parser):
        parser.add_argument("--trigger", choices=("command", "scheduled"), default="command")

    def handle(self, *args, **options):
        report(self, run_reconcile(trigger=options["trigger"]), "源 Offer 增量重读完成")
