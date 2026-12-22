from django.core.management.base import BaseCommand, CommandError

from apps.offers.models import SyncRun
from apps.offers.shop_offer_sync import run_incremental


class Command(BaseCommand):
    help = "Incremental offer sync from Brand Service. Runs every 15 minutes in production."

    def add_arguments(self, parser):
        parser.add_argument("--initial-since", help="仅首次初始化使用，上海时间 yyyy-MM-dd HH:mm:ss")
        parser.add_argument("--trigger", choices=("command", "scheduled"), default="command")

    def handle(self, *args, **options):
        run = run_incremental(trigger=options["trigger"], initial_since=options["initial_since"])
        report(self, run, "Brand Service 源 Offer 同步完成")


def report(command, run, done_message):
    if run.status == SyncRun.Status.FAILED:
        raise CommandError(f"Offer 同步失败：{'；'.join(run.errors)}")
    for message in run.errors:
        command.stderr.write(command.style.WARNING(message))
    if run.unknown_leases:
        command.stderr.write(command.style.WARNING(f"店铺主数据中没有的 LeaseID：{', '.join(run.unknown_leases)}"))
    command.stdout.write(command.style.SUCCESS(f"{done_message}：{run.summary()}"))
