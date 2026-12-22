"""The manual Brand Service run: one durable receipt, then background work."""
import logging
from threading import Thread

from django.db import connections, transaction
from django.utils import timezone

from apps.ai.tracing import collect_gaps
from apps.audit.events import record_event
from apps.audit.models import AuditLog
from apps.offers import processing, shop_offer_sync
from apps.offers.models import SyncRun

logger = logging.getLogger(__name__)
STEPS = (("fetch", "Brand Service 同步"), ("master", "更新业务 Offer / Master"), ("ai", "AI 文案处理"))
STATUS_LABELS = {"pending": "待运行", "running": "运行中", "success": "成功", "failed": "失败", "skipped": "未执行", "partial": "部分未完成"}


def start(user, initial_since):
    with transaction.atomic():
        record_event(AuditLog.Category.ADMIN, "manual_job", object_type="job", object_id="sync",
                     detail={"job": "Brand Service 全链路"}, user=user)
        run = SyncRun.objects.create(
            source=SyncRun.Source.SHOP_OFFER, trigger=SyncRun.Trigger.MANUAL, kind=SyncRun.Kind.INCREMENTAL,
            triggered_by=user, started_at=timezone.now(), pipeline_steps={key: {"status": "pending"} for key, _ in STEPS},
        )
        transaction.on_commit(lambda: _launch(run.pk, initial_since))
    return run


def _launch(run_id, initial_since):
    try:
        Thread(target=_worker, args=(run_id, initial_since), name=f"offer-pipeline-{run_id}", daemon=True).start()
    except RuntimeError:
        logger.exception("Could not start manual pipeline %s", run_id)
        run = SyncRun.objects.get(pk=run_id)
        _stop(run, "后台任务未能启动，请重新发起全链路。")


def _worker(run_id, initial_since):
    try:
        execute(run_id, initial_since)
    finally:
        connections.close_all()


def execute(run_id, initial_since):
    run = SyncRun.objects.get(pk=run_id)
    try:
        run.pipeline_steps["fetch"] = {"status": "running"}
        run.save(update_fields=["pipeline_steps"])
        source_ids = shop_offer_sync.sync_pipeline(run, initial_since)
        if run.status == SyncRun.Status.FAILED:
            return
        _process_ai(run, source_ids)
    except Exception:
        logger.exception("Manual Offer pipeline %s failed", run_id)
        # Re-read committed receipts, not in-memory step state from a rolled-back transaction.
        _stop(SyncRun.objects.get(pk=run_id), "链路执行中断，请检查后台日志。已提交的同步不会回滚。")


def _process_ai(run, source_ids):
    step = {"status": "running", "target": 0, "processed": 0, "no_offer": 0, "failed": 0, "deferred": 0}
    run.pipeline_steps["ai"] = step
    run.save(update_fields=["pipeline_steps"])
    if source_ids:
        processing.queue_changed(source_ids=source_ids)
        due = list(processing.due_offers().filter(submission__source_id__in=source_ids).order_by("pk").values_list("pk", flat=True))
        step["target"] = len(due)
        run.save(update_fields=["pipeline_steps"])
        for offer_id in due:
            with collect_gaps() as gaps:
                outcome = processing.process_one(offer_id, only_due=True, trigger="pipeline", batch=run.pk)
            if gaps:
                step["trace_gaps"] = step.get("trace_gaps", 0) + len(gaps)
            step[outcome or "deferred"] += 1
            run.save(update_fields=["pipeline_steps"])
    if step["failed"] or step["deferred"]:
        step["status"] = "partial" if step["processed"] or step["no_offer"] or step["deferred"] else "failed"
        run.status = SyncRun.Status.FAILED
        run.errors.append("AI 有失败或未完成项；源数据、Master 行和水位已提交。请在 Offer 处理结果／需要关注中查看详情。")
    else:
        step["status"] = "success" if step["target"] else "skipped"
        run.status = SyncRun.Status.SUCCESS
    run.finished_at = timezone.now()
    run.save(update_fields=["status", "finished_at", "pipeline_steps", "errors"])


def _stop(run, error):
    failed = False
    for key, _ in STEPS:
        step = run.pipeline_steps[key]
        if step["status"] in {"pending", "running"}:
            step["status"] = "skipped" if failed else "failed"
            failed = True
    run.errors.append(error)
    run.status = SyncRun.Status.FAILED
    run.finished_at = timezone.now()
    run.save(update_fields=["status", "finished_at", "pipeline_steps", "errors"])


def steps_for_display(run):
    steps = []
    for key, label in STEPS:
        step = run.pipeline_steps.get(key, {})
        status = step.get("status", "pending")
        text = ""
        if key == "fetch" and "fetched" in step:
            text = f"接口返回 {step['fetched']} 条"
        if key == "master" and status == "success":
            text = f"新增 {step['inserted']} · 更新 {step['updated']} · 未变化 {step['unchanged']} · 忽略旧记录 {step['ignored']}"
        if key == "ai" and "target" in step:
            text = (f"待处理 {step['target']} · 成功 {step['processed']} · 无需处理 {step['no_offer']}"
                    f" · 失败 {step['failed']} · 未完成 {step['deferred']}") if step['target'] or status != 'skipped' else "本轮没有需要 AI 处理的数据"
        if step.get("trace_gaps"):
            text += f" · 追溯不完整 {step['trace_gaps']}，请查 trace_gap 日志"
        steps.append({"key": key, "label": label, "status": status, "status_label": STATUS_LABELS[status], "summary": text})
    return steps
