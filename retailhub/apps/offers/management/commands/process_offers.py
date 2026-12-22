from django.core.management.base import BaseCommand

from apps.offers.comparison import compare_due
from apps.offers.processing import MAX_ATTEMPTS, process_due


class Command(BaseCommand):
    help = "AI-standardize new and changed offers, then refresh their YoY comparisons. Runs after sync_offers."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, help="Process at most this many offers")

    def handle(self, *args, **options):
        summary = process_due(limit=options["limit"])
        if summary.failed:
            self.stderr.write(
                self.style.WARNING(f"{summary.failed} 条 AI 处理失败，会自动重试，同一内容最多处理 {MAX_ATTEMPTS} 次")
            )
        self.stdout.write(self.style.SUCCESS(f"Offer 处理完成：{summary.text()}"))

        comparisons = compare_due()
        if comparisons.failed:
            self.stderr.write(self.style.WARNING(f"{comparisons.failed} 条同比判定失败，下次运行时重试"))
        self.stdout.write(self.style.SUCCESS(f"同比：{comparisons.text()}"))
