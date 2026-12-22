from django.core.management.base import BaseCommand, CommandError

from apps.accounts.translations import DOMAINS, compile_po, missing, po_path


class Command(BaseCommand):
    help = (
        "Rebuild the Chinese .mo files from locale/zh_Hans/LC_MESSAGES/*.po (no GNU gettext needed), after "
        "listing the texts in the code that have no Chinese yet. --check only lists them and fails if any."
    )

    def add_arguments(self, parser):
        parser.add_argument("--check", action="store_true", help="Only check; write nothing")

    def handle(self, *args, **options):
        gaps = missing()
        for domain in DOMAINS:
            for msgid in gaps[domain]:
                self.stdout.write(f"{domain}: 没有中文：{msgid}")
        if options["check"]:
            stale = [domain for domain in DOMAINS if po_path(domain).with_suffix(".mo").read_bytes() != compile_po(po_path(domain))]
            if any(gaps.values()) or stale:
                raise CommandError(f"缺少中文 {sum(map(len, gaps.values()))} 条；需要重新编译：{'、'.join(stale) or '无'}")
            self.stdout.write(self.style.SUCCESS("中文齐全，.mo 是最新的"))
            return
        for domain in DOMAINS:
            path = po_path(domain)
            path.with_suffix(".mo").write_bytes(compile_po(path))
            self.stdout.write(self.style.SUCCESS(f"已生成 {path.with_suffix('.mo').name}"))
