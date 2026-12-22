"""Run the regular Offer standardizer on an explicitly selected historical file."""
from pathlib import PurePosixPath

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q

from apps.ai.client import AIError
from apps.ai.standardize import standardize
from apps.offers.models import LyOffer


class Command(BaseCommand):
    help = "标准化指定购物村、指定导入文件的历史 Offer 原文，不修改原文或当前 Offer。"

    def add_arguments(self, parser):
        parser.add_argument("--village", required=True, choices=sorted(settings.VILLAGES))
        parser.add_argument("--file", required=True, help="原导入文件名（包含 .xlsx）")
        parser.add_argument("--limit", type=int, help="只处理前 N 条未成功或失败的记录（不指定则处理全部）")

    def handle(self, *args, **options):
        filename = options["file"].strip()
        limit = options["limit"]
        if not filename or PurePosixPath(filename).name != filename or "\\" in filename:
            raise CommandError("请填写原导入文件名，不要填路径。")
        if limit is not None and limit < 1:
            raise CommandError("--limit 必须大于 0。")
        records = LyOffer.objects.filter(village_id=options["village"], source_file__startswith=f"{filename} · ")
        if not records.exists():
            raise CommandError("找不到该购物村和导入文件的历史 Offer。")
        # JSON-path exclusion also treats absent keys as SQL NULL on MySQL. Include those explicitly.
        due = records.filter(Q(standardized_copy__state__isnull=True) | ~Q(standardized_copy__state="ready")).order_by("pk")
        selected = list(due[:limit] if limit is not None else due)
        success = failure = stale = 0
        for row in selected:
            try:
                result = standardize(row.brand_name, row.offer_text, object_ref=f"ly_offer:{row.pk}")
                output = result.output
                copy = {"state": "ready", "cn": output.standardized_cn if output.is_offer else "",
                        "en": output.standardized_en if output.is_offer else "", "is_offer": output.is_offer,
                        "flags": result.flags, "model": result.model, "prompt_version": result.prompt_version}
            except AIError as exc:
                copy = {"state": "failed", "error": str(exc)}
                self.stderr.write(f"历史 Offer #{row.pk}（{row.brand_name}）标准化失败：{exc}")
            # If this import was replaced while processing, never attach the result to a new source row.
            if not due.filter(pk=row.pk, brand_name=row.brand_name, offer_text=row.offer_text).update(standardized_copy=copy):
                stale += 1
            elif copy["state"] == "ready":
                success += 1
            else:
                failure += 1
        self.stdout.write(f"历史 Offer 标准化：成功 {success}，失败 {failure}，记录已变更而跳过 {stale}，待处理 {due.count()}。")
        if failure:
            raise CommandError("部分记录标准化失败；已有成功结果保留，修复 AI 配置后可重跑未完成记录。")
