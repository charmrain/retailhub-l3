from django.core.management.base import BaseCommand, CommandError

from apps.audit.events import AuditWriteError
from apps.pop import library
from apps.pop.errors import PopError


class Command(BaseCommand):
    help = "Check a POP template (.pptx with a LOGO and a 文案 on its sample page) and add it, e.g. on a new install."

    def add_arguments(self, parser):
        parser.add_argument("pptx", help="Template file, e.g. pop_templates/village_a4.pptx")
        parser.add_argument("--name", required=True, help="Name shown in the POP page's template picker")
        parser.add_argument("--activate", action="store_true", help="Enable it right away")

    def handle(self, *args, **options):
        try:
            with open(options["pptx"], "rb") as handle:
                template = library.add(handle.read(), options["name"], activate=options["activate"])
        except (OSError, PopError, AuditWriteError) as exc:
            raise CommandError(str(exc)) from exc
        for warning in template.summary["warnings"]:
            self.stderr.write(self.style.WARNING(warning))
        state = "已启用" if template.is_active else "未启用，请在后台启用"
        self.stdout.write(self.style.SUCCESS(f"已添加 POP 模板 {template}，{state}"))
