from django.core.management.base import BaseCommand, CommandError

from apps.ai.feedback import Analysis, Suggestion, analyze


class Command(BaseCommand):
    help = "只归纳已选建议的文案差异，不改写 Offer、词库或 Prompt。"

    def add_arguments(self, parser):
        parser.add_argument("--suggestion", type=int, required=True)
        parser.add_argument("--recover", action="store_true", help="仅在核实原分析进程中断后重新领取")

    def handle(self, *args, **options):
        try:
            item = analyze(options["suggestion"], recover=options["recover"])
        except (ValueError, Suggestion.DoesNotExist) as exc:
            raise CommandError(str(exc)) from exc
        if item.analysis == Analysis.FAILED:
            raise CommandError(item.report["error"])
        self.stdout.write(f"建议 #{item.pk} 已归纳，未改变生效规则。")
