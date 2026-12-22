"""The rule centre is attached to the existing admin. GET never calls a model."""

import logging
import re
from collections import Counter
from difflib import SequenceMatcher, unified_diff
from itertools import islice

import yaml
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Exists, OuterRef, Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_POST

from apps.ai import feedback
from apps.ai.models import AICallLog, RuleRelease, RuleSuggestion, StandardizationEvent
from apps.ai.rule_catalog import GROUPS, bundle_id, catalog, digest
from apps.ai.standardize import build_standardization_snapshot
from apps.audit.events import AuditWriteError
from apps.offers.copy_trace import CATEGORIES, possible_fact_change
from apps.offers.models import Offer

ROOT = "admin/ai/standardization/"
logger = logging.getLogger(__name__)


def check_access(request, *, logs=False, manage=False):
    user = request.user
    if not user.has_perm("offers.view_offer") or (logs and not user.has_perm("ai.view_aicalllog")):
        raise PermissionDenied
    if manage and not user.has_perms(["offers.run_jobs", "ai.view_aicalllog"]):
        raise PermissionDenied


def screen(request, section, **context):
    request.current_app = admin.site.name
    return render(
        request,
        ROOT + section + ".html",
        {
            **admin.site.each_context(request),
            "title": "Offer 标准化规则",
            "section": section,
            "logs": request.user.has_perm("ai.view_aicalllog"),
            "manage": request.user.has_perms(["offers.run_jobs", "ai.view_aicalllog"]),
            **context,
        },
    )


def paginate(request, items):
    query = request.GET.copy()
    query.pop("page", None)
    return {"page": Paginator(items, 25).get_page(request.GET.get("page")), "filters": query.urlencode()}


def calls():
    return (
        AICallLog.objects.filter(purpose="standardize")
        .defer("request", "response", "error")
        .order_by("-created_at", "-pk")
    )


def snapshot_or_none():
    try:
        return build_standardization_snapshot()
    except (OSError, UnicodeError, yaml.YAMLError, LookupError, TypeError, ValueError):
        logger.exception("Cannot assemble standardization prompt")
        return None


@require_GET
def rules(request, rule_id=None):
    check_access(request)
    snapshot = snapshot_or_none()
    if not snapshot:
        return screen(request, "rules")
    rows, history = catalog(snapshot)
    q = request.GET.get("q", "").strip()
    tab = request.GET.get("tab", "" if q else "CN")
    selected = [r for r in rows if r["code"] == rule_id] if rule_id else rows
    if rule_id and not selected:
        raise Http404
    if not rule_id:
        if tab in GROUPS:
            selected = [r for r in selected if r["group"] == tab]
        if q:
            selected = [
                r
                for r in selected
                if any(
                    q.casefold() in str(r.get(field, "")).casefold()
                    for field in ("code", "title", "body", "aliases", "cn", "en")
                )
            ]
        for field in ("executor", "state"):
            if value := request.GET.get(field):
                selected = [r for r in selected if r[field] == value]
    latest = None
    if request.user.has_perm("ai.view_aicalllog"):
        latest = calls().filter(object_ref__regex=r"^submission:[0-9]+$").first()
    return screen(
        request,
        "rules",
        snapshot=snapshot,
        package=bundle_id(snapshot),
        latest=latest,
        groups=[(key, label, sum(row["group"] == key for row in rows)) for key, label in GROUPS.items()],
        q=q,
        tab=tab,
        single=rule_id,
        changes=[h for h in history if rule_id and rule_id in h.get("rules", "").split()],
        related=RuleSuggestion.objects.filter(rule=rule_id).only("topic", "decision")[:5] if rule_id else [],
        unmapped=sum(not r["code"] for r in rows),
        executors=sorted({r["executor"] for r in rows}),
        reason=next((h["reason"] for h in history if h["sha"] == snapshot.digest), ""),
        **paginate(request, selected),
    )


def message(ref):
    if ref == "current":
        snap = snapshot_or_none()
        return ("本进程", snap.system, snap.version) if snap else ("本进程", "", "")
    if ref.startswith("release:") and re.fullmatch(r"release:[0-9]{1,18}", ref):
        release = get_object_or_404(RuleRelease, pk=ref.split(":")[1])
        return release.release_id, release.system, release.prompt_version
    if not ref.isascii() or not ref.isdigit() or len(ref) > 18:
        raise Http404
    call = get_object_or_404(AICallLog, pk=int(ref), purpose="standardize")
    messages = call.request if isinstance(call.request, list) else []
    system = next((m.get("content") for m in messages if isinstance(m, dict) and m.get("role") == "system"), "")
    return f"调用 #{call.pk}", system if isinstance(system, str) else "", call.prompt_version


def identified(ref):
    name, text, version = message(ref)
    sha = digest(text) if text else ""
    return {
        "name": name,
        "system": text,
        "version": version,
        "sha": sha,
        "mismatch": bool(sha and version and version.split(":")[-1] != sha[:8]),
    }


@require_GET
def prompt(request):
    check_access(request, logs=True)
    detail = identified(request.GET.get("call_id", "current"))
    snap = snapshot_or_none()
    history = catalog(snap)[1] if snap else []
    reason = next((item["reason"] for item in history if item["sha"] == detail["sha"]), "")
    return screen(request, "prompt", reason=reason, **detail)


@require_GET
def compare(request):
    check_access(request, logs=True)
    left = identified(request.GET.get("left", "current"))
    right = identified(request.GET.get("right", "current"))
    diff = []
    if left["system"] and right["system"]:
        diff = list(
            unified_diff(
                left["system"].splitlines(keepends=True),
                right["system"].splitlines(keepends=True),
                fromfile=left["name"],
                tofile=right["name"],
                n=2,
            )
        )
    return screen(request, "compare", left=left, right=right, diff=diff)


@require_GET
def versions(request):
    check_access(request)
    snapshot = snapshot_or_none()
    history = catalog(snapshot)[1] if snapshot else []
    items = calls() if request.user.has_perm("ai.view_aicalllog") else AICallLog.objects.none()
    items = items.annotate(has_event=Exists(StandardizationEvent.objects.filter(event_id=OuterRef("run_id"))))
    if request.GET.get("version"):
        items = items.filter(prompt_version=request.GET["version"])
    releases = RuleRelease.objects.defer("system")
    if request.GET.get("release"):
        releases = releases.filter(release_id=request.GET["release"])
    if rule := request.GET.get("rule", "").strip():
        history = [item for item in history if rule in item.get("rules", "").split()]
        releases = releases.filter(receipt__rules__icontains=f'"{rule}"')
    receipts = Paginator(releases, 10).get_page(request.GET.get("receipts"))
    ids = {pk for receipt in receipts for pk in receipt.receipt.get("suggestions", [])}
    counts = feedback.support_counts(list(RuleSuggestion.objects.filter(pk__in=ids).only("evidence")))
    for receipt in receipts:
        saved = receipt.receipt.get("suggestion_support", {})
        receipt.support_rows = [
            (pk, saved.get(str(pk)), counts.get(pk)) for pk in receipt.receipt.get("suggestions", [])
        ]
    return screen(
        request,
        "versions",
        history=history,
        snapshot=snapshot,
        releases=receipts,
        **paginate(request, items),
    )


routes = [
    ("", rules, "rules"),
    ("rules/<str:rule_id>/", rules, "rule"),
    ("prompt/", prompt, "prompt"),
    ("versions/", versions, "versions"),
    ("versions/compare/", compare, "compare"),
]

ORIGINS = {
    "current": "当前 Offer",
    "draft": "上游草稿",
    "overview": "人工复核",
    "history": "历史导入",
    "evaluation": "评测",
}
OUTCOMES = {
    "applied": "AI 稿生效",
    "draft_ready": "生成待复核稿",
    "failed": "处理失败",
    "skipped": "无需 AI",
    "superseded": "已过期，未写入",
    "history_written": "已写历史",
    "evaluated": "评测完成",
    "source_keep": "保留当前稿",
    "source_adopt": "采用草稿",
    "source_edit": "上游变更后编辑",
    "source_retry": "草稿重试排队",
    "no_offer": "本期无 Offer",
    "restored": "恢复文案",
    "edited": "人工改稿",
    "unchanged": "原样保存",
    "promote": "仅改出 POP",
}
EVIDENCE = {
    "unknown": "打开稿或来源未核实",
    "verified": "已核对打开稿",
    "unlinked": "已记录打开稿，但没有可核实的来源事件",
    "concurrent": "打开后稿件已变化",
    "source_changed": "原始内容已变化",
}


def describe(event):
    event.label = OUTCOMES.get(event.outcome, event.outcome)
    event.source_label = ORIGINS.get(event.origin, event.origin)
    event.reason = CATEGORIES.get(event.category, "")
    return event


@require_GET
def events(request):
    check_access(request)
    params = request.GET
    items = StandardizationEvent.objects.defer("payload").annotate(
        is_current=Exists(
            Offer.objects.filter(
                pk=OuterRef("offer_id"),
                copy_event_id=OuterRef("event_id"),
                submission__source_version=OuterRef("source_version"),
                upstream_review={},
            )
        )
    )
    is_feedback = params.get("tab") == "feedback"
    if is_feedback:
        items = items.filter(kind="review", outcome__in=["edited", "source_edit"])
    for key, field in [("offer", "offer_id"), ("period", "period_id"), ("source_version", "source_version")]:
        if value := params.get(key):
            items = items.filter(**{field: int(value)}) if re.fullmatch("[0-9]{1,18}", value) else items.none()
    for key in ("source_id", "outcome", "origin", "category", "prompt_version"):
        if value := params.get(key):
            items = items.filter(**{key: value})
    if params.get("lang") in ("cn", "en"):
        lang = params["lang"]
        items = items.filter(Q(payload__changed__0=lang) | Q(payload__changed__1=lang))
    if q := params.get("q", "").strip():
        items = items.filter(Q(brand__icontains=q) | Q(lease_id__icontains=q) | Q(source_id__icontains=q))

    # C091 eligibility alone is not proof of today's status. Filter before pagination
    # for the candidate-only view. Otherwise only inspect the displayed candidates.
    def selectable(query):
        candidates = (
            query.filter(eligible=True, is_current=True)
            .defer(None)
            .only("event_id", "offer_id", "source_version", "kind", "outcome", "eligible", "payload")
        )
        stream = candidates.iterator(chunk_size=200)
        valid_ids = set()
        while chunk := list(islice(stream, 200)):
            valid_ids.update(key for key, status in feedback.statuses(chunk).items() if status == "valid")
        return valid_ids

    valid = None
    if params.get("eligible"):
        valid = selectable(items)
        items = items.filter(event_id__in=valid)
    context = paginate(request, items)
    page = list(context["page"])
    if valid is None:
        valid = selectable(items.filter(pk__in=[r.pk for r in page if r.eligible]))
    for item in page:
        describe(item)
        item.selectable = str(item.event_id) in valid
    return screen(
        request,
        "events",
        feedback=is_feedback,
        origins=ORIGINS,
        outcomes=OUTCOMES,
        categories=CATEGORIES,
        **context,
    )


@require_GET
def event_detail(request, event_id):
    check_access(request)
    event = describe(get_object_or_404(StandardizationEvent, event_id=event_id))
    logs = (
        calls().filter(run_id=event.event_id).order_by("attempt")
        if request.user.has_perm("ai.view_aicalllog")
        else []
    )
    data = event.payload
    labels = [("raw", "模型返回"), ("before", "处理前生效稿"), ("after", "后处理结果")]
    if event.kind == "review":
        labels = [("opened", "打开时文案"), ("before", "提交前生效稿"), ("after", "保存后文案")]
    see_raw = request.user.has_perm("ai.view_aicalllog")
    copies = [(label, data.get(key)) for key, label in labels if key != "raw" or see_raw]
    links = StandardizationEvent.objects.filter(
        event_id__in=[ref for ref in (event.prior_event_id, event.draft_run_id) if ref]
    )
    current = Offer.objects.filter(pk=event.offer_id).first() if event.offer_id else None
    source = None
    if current and current.copy_event_id:
        source = StandardizationEvent.objects.filter(event_id=current.copy_event_id, offer_id=current.pk).first()
        if source and (source.payload["after"]["cn"], source.payload["after"]["en"]) != (
            current.master_cn,
            current.master_en,
        ):
            source = None
    diffs = []
    for label, start in [("人工修改", "opened"), ("本次实际覆盖", "before"), ("程序后处理", "raw")]:
        if start == "raw" and not see_raw:
            continue
        if (
            not data.get(start)
            or not data.get("after")
            or (start == "before" and (event.kind == "run" or data.get("opened") == data["before"]))
        ):
            continue
        for lang in ["cn", "en"]:
            a, b = data[start][lang], data["after"][lang]
            if a != b:
                diffs.append(
                    (
                        label,
                        lang,
                        [
                            (a[i:j], b[k:end], op)
                            for op, i, j, k, end in SequenceMatcher(None, a, b).get_opcodes()
                        ],
                    )
                )
    event.selectable = feedback.sample_status(event, current) == "valid"
    if event.kind == "review":
        data = {**data, "possible_fact_change": possible_fact_change(data)}
    return screen(
        request,
        "event",
        diffs=diffs,
        event=event,
        data=data,
        copies=copies,
        attempts=logs,
        links=links,
        evidence=EVIDENCE.get(data.get("evidence")),
        current=current,
        source=source,
    )


routes.extend([("events/", events, "events"), ("events/<uuid:event_id>/", event_detail, "event")])


@require_GET
def suggestions(request):
    check_access(request)
    items = RuleSuggestion.objects.all()
    if query := request.GET.get("q"):
        items = items.filter(Q(rule__icontains=query) | Q(topic__icontains=query))
    if decision := request.GET.get("decision"):
        items = items.filter(decision=decision)
    context = paginate(request, items)
    counts = feedback.support_counts(context["page"])
    for item in context["page"]:
        item.support = counts[item.pk]
    return screen(request, "suggestions", decisions=feedback.Decision.choices, **context)


@require_GET
def suggestion(request, pk):
    check_access(request)
    item = get_object_or_404(RuleSuggestion, pk=pk)
    samples, support = feedback.assess(item)
    rows = [sample["row"] for sample in samples if sample["status"] == "valid"]
    groups = Counter(str(CATEGORIES.get(r.category, "未分类")) for r in rows)
    merged = [x for x in RuleSuggestion.objects.filter(decision="merge") if x.history[-1]["target"] == pk]
    return screen(
        request,
        "suggestion",
        item=item,
        samples=samples,
        support=support,
        decisions=feedback.Decision.choices,
        groups=groups.items(),
        merged=merged,
        stores=len({r.lease_id for r in rows}),
        periods=len({r.period_id for r in rows}),
    )


@require_POST
def propose(request):
    check_access(request, manage=True)
    data = request.POST
    try:
        if data.get("selection") == "feedback" and not data.getlist("evidence"):
            raise ValueError("请先选择可归纳的记录。")
        item, created = feedback.register(
            data.getlist("evidence"), data.get("topic", "").strip(), data.get("rule", "").strip()
        )
    except ValueError as exc:
        return HttpResponse(str(exc), status=422, content_type="text/plain")
    except AuditWriteError:
        return HttpResponse("无法写入审计，未登记。", status=500)
    if created:
        messages.success(request, "已登记建议。没有修改运行中的标准化规则。")
    else:
        messages.info(request, f"复用已有建议 #{item.pk}，未重复登记或修改原有决议。")
    return redirect("admin:copy_suggestion", pk=item.pk)


@require_POST
def decide(request, pk):
    check_access(request, manage=True)
    data = request.POST
    try:
        item = feedback.decide(
            pk,
            data.get("revision"),
            data.get("action"),
            data.get("reason", "").strip(),
            data.get("target", ""),
            independent_basis=data.get("independent_basis", ""),
        )
    except RuleSuggestion.DoesNotExist:
        raise Http404
    except feedback.Conflict as exc:
        return HttpResponse(str(exc), status=409)
    except ValueError as exc:
        return HttpResponse(str(exc), status=422, content_type="text/plain")
    except AuditWriteError:
        return HttpResponse("无法写入审计，未更改决定。", status=500)
    support = item.history[-1]["support"]
    if support["valid"] < support["total"]:
        messages.warning(
            request, f"决定已记录。当前有效支持 {support['valid']} / {support['total']}；失效证据仅作历史引用。"
        )
    return redirect("admin:copy_suggestion", pk=pk)


routes.extend(
    [
        ("suggestions/", suggestions, "suggestions"),
        ("suggestions/analyze/", propose, "propose"),
        ("suggestions/<int:pk>/", suggestion, "suggestion"),
        ("suggestions/<int:pk>/decision/", decide, "decide"),
    ]
)
