from django.conf import settings
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.db.models import OuterRef, Subquery
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import path, reverse
from django.utils import timezone
from django.utils.html import format_html, format_html_join
from django.utils.http import urlencode
from django.views.decorators.http import require_GET, require_POST
from unfold.admin import ModelAdmin, TabularInline
from unfold.decorators import display

from apps.audit.events import AuditWriteError
from apps.offers import manual_pipeline, operations
from apps.offers.models import (
    LyOffer, Offer, OfferComparison, OfferPeriod, OfferSubmission, OfferSubmissionVersion,
    ShopOffer, ShopOfferRevision, ShopOfferSyncState, SyncRun,
)
from apps.offers.shop_offer_api import parse_shanghai_time
from apps.offers.shop_offer_sync import OVERLAP, STATE_KEY
from apps.stores.models import Store

AUDIT_FAILED = "审计记录写入失败，这次操作没有执行，请稍后再试"
# Label colours (Unfold's label types); values not listed show grey.
REVIEW_LABELS = {"confirmed": "success", "pending_review": "info", "ai_failed": "danger"}
RESULT_LABELS = {"stronger": "success", "similar": "warning", "weaker": "danger", "needs_review": "info"}
SYNC_LABELS = {"success": "success", "failed": "danger", "running": "info"}


class ReadOnlyAdmin(ModelAdmin):
    """Synced data: viewable in the admin, never edited there."""

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class VersionInline(TabularInline):
    model = OfferSubmissionVersion
    extra = 0
    fields = ("source_version", "status", "offer_text", "updated_by", "updated_at")
    readonly_fields = fields
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(OfferSubmission)
class OfferSubmissionAdmin(ReadOnlyAdmin):
    list_display = ("week_start", "lease_id", "status", "offer_text", "source_version", "updated_at")
    list_filter = ("status", "week_start")
    search_fields = ("lease_id", "source_id", "offer_text")
    inlines = [VersionInline]


@admin.register(SyncRun)
class SyncRunAdmin(ReadOnlyAdmin):
    """Sync history, plus buttons to run sync and AI processing by hand (system design 9)."""

    list_display = ("started_at", "source", "execution_kind", "trigger", "actor", "status_label", "fetched", "inserted", "updated", "unchanged", "problems", "elapsed", "finished_at")
    list_filter = ("source", "trigger", "kind", "status")
    list_select_related = ("triggered_by",)
    list_before_template = "admin/offers/syncrun/run_jobs.html"
    change_form_before_template = "admin/offers/syncrun/pipeline_detail.html"
    readonly_fields = (
        "source", "execution_kind", "trigger", "actor", "status", "started_at", "finished_at", "elapsed",
        "watermark_from", "watermark_to", "fetched", "inserted", "updated", "unchanged", "ignored",
        "error_details", "unknown_lease_details",
    )
    fieldsets = (
        ("运行信息", {"fields": ("source", "execution_kind", "trigger", "actor", "status", "started_at", "finished_at", "elapsed")}),
        ("查询与结果", {"fields": ("watermark_from", "watermark_to", "fetched", "inserted", "updated", "unchanged", "ignored")}),
        ("诊断", {"fields": ("error_details", "unknown_lease_details")}),
    )

    @display(description="失败原因 / 诊断")
    def error_details(self, obj):
        errors = [self._hide_credentials(str(error)) for error in obj.errors]
        return format_html_join("", "<p>{}</p>", ((error,) for error in errors)) if errors else "—"

    @staticmethod
    def _hide_credentials(text):
        for key in sorted(filter(None, (settings.BRAND_SERVICE_APP_KEY, settings.BRAND_SERVICE_SIGN_KEY)), key=len, reverse=True):
            text = text.replace(key, "[已隐藏]")
        return text

    @display(description="店铺主数据中未匹配的 LeaseID")
    def unknown_lease_details(self, obj):
        return "、".join(str(lease) for lease in obj.unknown_leases) or "—"

    @display(description="类型", ordering="kind")
    def execution_kind(self, obj):
        return "全链路" if obj.pipeline_steps else obj.get_kind_display()

    @display(description="操作人")
    def actor(self, obj):
        if obj.triggered_by_id:
            return obj.triggered_by.get_username()
        return "系统" if obj.trigger == SyncRun.Trigger.SCHEDULED else "—"

    @display(description="耗时")
    def elapsed(self, obj):
        seconds = ((obj.finished_at or timezone.now()) - obj.started_at).total_seconds()
        return f"{seconds:.1f} 秒"

    @display(description="状态", ordering="status", label=SYNC_LABELS)
    def status_label(self, obj):
        return obj.status, obj.get_status_display()

    @display(description="错误 / 未知店铺", label={"problems": "warning"})
    def problems(self, obj):
        if not obj.errors and not obj.unknown_leases:
            return "—"
        return "problems", f"{len(obj.errors)} / {len(obj.unknown_leases)}"

    def get_urls(self):
        run = self.admin_site.admin_view(require_POST(self.run_job_view))
        return [path("run/<str:job>/", run, name="offers_syncrun_run"),
                path("<int:pk>/progress/", self.admin_site.admin_view(require_GET(self.pipeline_progress)),
                     name="offers_syncrun_progress"), *super().get_urls()]

    def pipeline_progress(self, request, pk):
        run = get_object_or_404(self.get_queryset(request), pk=pk)
        if not self.has_view_or_change_permission(request, run):
            raise PermissionDenied
        if not run.pipeline_steps:
            raise Http404
        return JsonResponse({"status": run.status, "steps": manual_pipeline.steps_for_display(run)})

    def change_view(self, request, object_id, form_url="", extra_context=None):
        run = self.get_object(request, object_id)
        context = dict(extra_context or {})
        if run and self.has_view_or_change_permission(request, run) and run.pipeline_steps:
            context["pipeline_steps"] = manual_pipeline.steps_for_display(run)
        return super().change_view(request, object_id, form_url, context)

    def changelist_view(self, request, extra_context=None):
        if not self.has_view_or_change_permission(request):
            raise PermissionDenied
        state = ShopOfferSyncState.objects.filter(pk=STATE_KEY).values("watermark", "initial_since").first() or {}
        watermark, saved_start = state.get("watermark"), state.get("initial_since")
        configured_start = None
        invalid_start = False
        if not (watermark or saved_start) and settings.BRAND_SERVICE_SYNC_START_TIME:
            try:
                configured_start = parse_shanghai_time(settings.BRAND_SERVICE_SYNC_START_TIME)
            except ValueError:
                invalid_start = True
        native = SyncRun.objects.filter(source=SyncRun.Source.SHOP_OFFER).select_related("triggered_by").order_by("-started_at", "-pk")
        latest = native.first()
        latest_pipeline = latest if latest and latest.pipeline_steps else native.filter(pipeline_steps__has_key="fetch").first()
        latest_success = latest if latest and latest.status == SyncRun.Status.SUCCESS else native.filter(status=SyncRun.Status.SUCCESS).first()
        scheduled = latest if latest and latest.trigger == SyncRun.Trigger.SCHEDULED else native.filter(trigger=SyncRun.Trigger.SCHEDULED).first()
        missing_config = [label for label, value in (
            ("接口地址", settings.BRAND_SERVICE_API_URL),
            ("App Key", settings.BRAND_SERVICE_APP_KEY),
            ("签名密钥", settings.BRAND_SERVICE_SIGN_KEY),
        ) if not value or not value.strip()]
        extra_context = {
            **(extra_context or {}),
            "can_run": request.user.has_perm("offers.run_jobs"),
            "can_view_source_offers": request.user.has_perm("offers.view_shopoffer"),
            "missing_config": missing_config,
            "source_watermark": watermark,
            "source_initial_since": saved_start,
            "source_configured_start": configured_start,
            "source_invalid_start": invalid_start,
            "next_query_from": watermark - OVERLAP if watermark else saved_start or configured_start,
            "latest_source_run": latest,
            "latest_pipeline": latest_pipeline,
            "latest_pipeline_steps": manual_pipeline.steps_for_display(latest_pipeline) if latest_pipeline else [],
            "latest_source_success": latest_success,
            "latest_scheduled_run": scheduled,

        }
        return super().changelist_view(request, extra_context)

    def run_job_view(self, request, job):
        if job != "sync":
            raise Http404
        if not request.user.has_perm("offers.run_jobs") or not self.has_view_or_change_permission(request):
            raise PermissionDenied
        try:
            initial_since = request.POST.get("initial_since", "").strip().replace("T", " ") or None
            if initial_since and len(initial_since) == 16:
                initial_since += ":00"
            run = manual_pipeline.start(request.user, initial_since)
        except AuditWriteError:
            self.message_user(request, AUDIT_FAILED, messages.ERROR)
            return redirect("admin:offers_syncrun_changelist")
        return redirect("admin:offers_syncrun_change", run.pk)


@admin.register(Offer)
class OfferAdmin(ReadOnlyAdmin):
    list_display = ("week", "brand", "lease_id", "status_label", "std_text_cn", "std_text_en", "retry_count", "processed", "review_link", "copy_history")
    list_display_links = ("brand",)
    list_filter = ("review_status", "submission__week_start", "ai_model")
    search_fields = ("submission__lease_id", "std_text_en", "std_text_cn")
    list_select_related = ("submission",)
    actions = ["reprocess"]

    def get_queryset(self, request):
        brands = Store.objects.filter(lease_id=OuterRef("submission__lease_id")).values("brand_name")[:1]
        return super().get_queryset(request).annotate(brand_name=Subquery(brands))

    @display(description="期", ordering="submission__week_start")
    def week(self, obj):
        return obj.submission.week_start.isoformat()

    @display(description="品牌", ordering="brand_name")
    def brand(self, obj):
        return obj.brand_name or "（店铺主数据中没有）"

    @display(description="LeaseID", ordering="submission__lease_id")
    def lease_id(self, obj):
        return obj.submission.lease_id

    @display(description="处理状态", ordering="review_status", label=REVIEW_LABELS)
    def status_label(self, obj):
        return obj.review_status, obj.get_review_status_display()

    @display(description="处理时间", ordering="processed_at")
    def processed(self, obj):
        return timezone.localtime(obj.processed_at).strftime("%m/%d %H:%M") if obj.processed_at else "—"

    @display(description="追溯")
    def copy_history(self, obj):
        return format_html('<a class="underline" href="{}?offer={}">处理历史</a>', reverse('admin:copy_events'), obj.pk)

    @display(description="")
    def review_link(self, obj):
        query = urlencode({"week": obj.submission.week_start.isoformat()})
        return format_html(
            '<a class="text-primary-600 underline whitespace-nowrap" href="{}?{}#offer-{}">校对页</a>',
            reverse("offers:review"), query, obj.pk,
        )

    @admin.action(description="重新 AI 处理所选的待处理 / 失败 Offer", permissions=["run_jobs"])
    def reprocess(self, request, queryset):
        try:
            outcome, skipped = operations.reprocess(list(queryset.select_related("submission")))
        except AuditWriteError:
            self.message_user(request, AUDIT_FAILED, messages.ERROR)
            return
        if outcome:
            self.message_user(request, outcome.text, getattr(messages, outcome.level.upper()))
        if skipped:
            self.message_user(
                request,
                f"{skipped} 条已处理过的 Offer 没有重新处理：重新处理会清掉 Retail 的校对结果。店铺修改 Offer 后系统会自动重新处理。",
                messages.WARNING,
            )

    def has_run_jobs_permission(self, request):
        return request.user.has_perm("offers.run_jobs")


@admin.register(OfferComparison)
class OfferComparisonAdmin(ReadOnlyAdmin):
    list_display = ("offer", "result_label", "method", "ly_source", "ly_week_start", "ly_text", "reason", "is_current", "created_at")
    list_filter = ("result", "method", "ly_source", "is_current")
    search_fields = ("ly_text", "reason", "offer__submission__lease_id")
    list_select_related = ("offer__submission",)

    @display(description="判定结果", ordering="result", label=RESULT_LABELS)
    def result_label(self, obj):
        return obj.result, obj.get_result_display()


@admin.register(LyOffer)
class LyOfferAdmin(ReadOnlyAdmin):
    list_display = ("village_id", "brand_name", "period_type", "period_name", "period_start", "period_end", "offer_text")
    list_filter = ("village_id", "period_type")
    search_fields = ("brand_name", "offer_text")


@admin.register(OfferPeriod)
class OfferPeriodAdmin(admin.ModelAdmin):
    list_display = ("name", "kind", "start_date", "end_date", "origin")
    list_filter = ("kind",)
    search_fields = ("name", "key", "origin")


class ShopOfferRevisionInline(TabularInline):
    model = ShopOfferRevision
    fields = ("revision", "source_updated_at", "observed_at", "raw_payload")
    readonly_fields = fields
    extra = 0
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(ShopOffer)
class ShopOfferAdmin(ReadOnlyAdmin):
    list_display = ("source_id", "lease_id", "village_id", "period_type", "start_date", "end_date", "source_updated_at", "revision", "synced_at")
    list_filter = ("village_id", "period_type")
    search_fields = ("source_id", "lease_id", "content")
    inlines = [ShopOfferRevisionInline]
