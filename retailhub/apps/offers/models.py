import hashlib
import uuid

from django.conf import settings
from django.db import models
from django.db.models import Case, F, Value, When
from django.utils import timezone


class OfferPeriod(models.Model):
    """Stable collection/campaign identity; dates are business data, never re-bucketed."""
    class Kind(models.TextChoices):
        COLLECTION = "collection", "收集期"
        HISTORY = "history", "历史活动组"

    key = models.CharField("来源组键", max_length=200, unique=True, default=uuid.uuid4)
    kind = models.CharField("类型", max_length=16, choices=Kind.choices)
    name = models.CharField("名称", max_length=200, blank=True)
    start_date = models.DateField("开始日期")
    end_date = models.DateField("结束日期")
    origin = models.CharField("来源", max_length=255, blank=True)

    class Meta:
        ordering = ["-start_date", "name", "pk"]
        constraints = [models.CheckConstraint(condition=models.Q(end_date__gte=models.F("start_date")), name="offer_period_dates_ordered")]

    def __str__(self):
        return f"{self.name + ' · ' if self.name else ''}{self.start_date:%Y/%m/%d}–{self.end_date:%Y/%m/%d}"

    def clean(self):
        from django.core.exceptions import ValidationError
        if self.start_date and self.end_date and self.start_date > self.end_date:
            raise ValidationError({"end_date": "结束日期不能早于开始日期"})

    @classmethod
    def for_dates(cls, start, end, *, kind="collection", name="", origin="", key=""):
        import json
        identity = json.dumps([kind, str(start), str(end), name, origin], ensure_ascii=False)
        if not key and kind == "collection":
            existing = cls.objects.filter(kind=kind, start_date=start, end_date=end)
            if name:
                existing = existing.filter(name=name)
            if existing.count() == 1:
                return existing.get()
        key = key or hashlib.sha256(identity.encode()).hexdigest()
        period, created = cls.objects.get_or_create(key=key, defaults={"kind": kind, "name": name,
            "start_date": start, "end_date": end, "origin": origin})
        if (period.start_date, period.end_date, period.kind, period.name) != (start, end, kind, name):
            period.start_date, period.end_date, period.kind, period.name = start, end, kind, name
            period.save(update_fields=["start_date", "end_date", "kind", "name"])
        return period


class OfferSubmission(models.Model):
    """One store's offer for one week, as submitted in the Brand Service mini-program (design 5.2).

    Mirrors Brand Service: one row per LeaseID + week, overwritten when the store edits it.
    lease_id is plain text, not a foreign key, so offers from leases missing in the store
    master are still kept (the sync reports them).
    """

    class Status(models.TextChoices):
        ACTIVE = "active", "已填写"
        NO_OFFER = "no_offer", "本期无 Offer"
        WITHDRAWN = "withdrawn", "已撤回"

    source_id = models.CharField("Brand Service 记录 ID", max_length=64, unique=True)
    lease_id = models.CharField("LeaseID", max_length=32, db_index=True)
    week_start = models.DateField("有效开始日期")
    valid_until = models.DateField("有效结束日期", null=True, blank=True)
    period = models.ForeignKey(OfferPeriod, on_delete=models.PROTECT, null=True, blank=True, related_name="submissions")
    offer_text = models.TextField("原始 Offer", blank=True)
    status = models.CharField("状态", max_length=16, choices=Status.choices)
    source_version = models.PositiveIntegerField("版本号")
    submitted_by = models.CharField("提交人", max_length=64, blank=True)
    submitted_at = models.DateTimeField("提交时间", null=True, blank=True)
    updated_by = models.CharField("最后修改人", max_length=64, blank=True)
    updated_at = models.DateTimeField("最后修改时间")
    source_metadata = models.JSONField("上游原始元数据", default=dict, blank=True)
    content_hash = models.CharField("内容哈希", max_length=64)
    synced_at = models.DateTimeField("同步时间")

    class Meta:
        verbose_name = "Offer 提交"
        verbose_name_plural = "Offer 提交"
        ordering = ["-week_start", "lease_id"]
        constraints = [
            models.CheckConstraint(condition=models.Q(valid_until__gte=models.F("week_start")), name="submission_dates_ordered"),
        ]

    def __str__(self):
        return f"{self.lease_id} {self.week_start} v{self.source_version}"

    def prepare_period(self):
        from datetime import timedelta
        if self.valid_until is None:
            self.valid_until = self.period.end_date if self.period_id else self.week_start + timedelta(weeks=settings.OFFER_PERIOD_WEEKS, days=-1)
        if not self.period_id:
            self.period = OfferPeriod.for_dates(self.week_start, self.valid_until)
    def save(self, *args, **kwargs):
        self.prepare_period()
        if kwargs.get("update_fields") is not None:
            kwargs["update_fields"] = set(kwargs["update_fields"]) | {"period", "valid_until"}
        super().save(*args, **kwargs)

    @property
    def validity(self):
        return f"{self.week_start:%Y/%m/%d}–{self.valid_until:%Y/%m/%d}"

    @staticmethod
    def compute_hash(offer_text, status):
        return hashlib.sha256(f"{status}\n{offer_text}".encode()).hexdigest()


class OfferSubmissionVersion(models.Model):
    """Each distinct content a submission has had, kept for tracing (design 5.3)."""

    submission = models.ForeignKey(OfferSubmission, on_delete=models.CASCADE, related_name="versions")
    source_version = models.PositiveIntegerField("版本号")
    valid_from = models.DateField(null=True, blank=True)
    valid_until = models.DateField(null=True, blank=True)
    source_metadata = models.JSONField(default=dict, blank=True)
    offer_text = models.TextField("原始 Offer", blank=True)
    status = models.CharField("状态", max_length=16, choices=OfferSubmission.Status.choices)
    updated_by = models.CharField("修改人", max_length=64, blank=True)
    updated_at = models.DateTimeField("修改时间")
    synced_at = models.DateTimeField("同步时间")

    class Meta:
        verbose_name = "Offer 修改历史"
        verbose_name_plural = "Offer 修改历史"
        ordering = ["submission", "source_version"]
        constraints = [
            models.UniqueConstraint(fields=["submission", "source_version"], name="unique_submission_version"),
        ]


class SyncRun(models.Model):
    """One run of sync_offers or reconcile_offers (design 5.9)."""

    class Kind(models.TextChoices):
        INCREMENTAL = "incremental", "增量同步"
        RECONCILE = "reconcile", "对账"
        REPLAY = "replay", "增量重读"

    class Status(models.TextChoices):
        RUNNING = "running", "运行中"
        SUCCESS = "success", "成功"
        FAILED = "failed", "失败"

    class Source(models.TextChoices):
        LEGACY = "legacy", "旧接口 / 历史记录"
        SHOP_OFFER = "shop_offer", "Brand Service v1.1"

    class Trigger(models.TextChoices):
        UNKNOWN = "unknown", "历史来源未记录"
        SCHEDULED = "scheduled", "系统自动"
        MANUAL = "manual", "管理员手动"
        COMMAND = "command", "命令行"

    source = models.CharField("数据来源", max_length=16, choices=Source.choices, default=Source.LEGACY)
    trigger = models.CharField("触发来源", max_length=16, choices=Trigger.choices, default=Trigger.UNKNOWN)
    triggered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="+", verbose_name="操作人",
    )

    kind = models.CharField("类型", max_length=16, choices=Kind.choices)
    status = models.CharField("状态", max_length=16, choices=Status.choices, default=Status.RUNNING)
    started_at = models.DateTimeField("开始时间")
    finished_at = models.DateTimeField("结束时间", null=True, blank=True)
    watermark_from = models.DateTimeField("增量起点", null=True, blank=True)
    watermark_to = models.DateTimeField("增量终点", null=True, blank=True)
    fetched = models.PositiveIntegerField("拉取", default=0)
    inserted = models.PositiveIntegerField("新增", default=0)
    updated = models.PositiveIntegerField("更新", default=0)
    unchanged = models.PositiveIntegerField("未变化", default=0)
    ignored = models.PositiveIntegerField("旧版本忽略", default=0)
    unknown_leases = models.JSONField("未知店铺", default=list, blank=True)
    errors = models.JSONField("错误", default=list, blank=True)
    pipeline_steps = models.JSONField("全链路步骤", default=dict, blank=True)

    class Meta:
        verbose_name = "同步记录"
        verbose_name_plural = "同步记录"
        ordering = ["-started_at"]
        permissions = [("run_jobs", "可以在后台手动运行同步和 AI 处理")]

    def __str__(self):
        return f"{self.get_kind_display()} {self.started_at:%Y-%m-%d %H:%M} {self.get_status_display()}"

    def summary(self):
        return (
            f"拉取 {self.fetched}，新增 {self.inserted}，更新 {self.updated}，未变化 {self.unchanged}，"
            f"旧版本忽略 {self.ignored}，未知店铺 {len(self.unknown_leases)}，错误 {len(self.errors)}"
        )


class Offer(models.Model):
    """AI processing and review state of one submission (design 4.5, 5.4).

    processed_hash is the submission content last processed successfully; when the store
    edits the offer, the submission's content_hash moves on and the offer is processed again.
    """

    class ReviewStatus(models.TextChoices):
        PENDING_PROCESS = "pending_process", "待处理"
        PENDING_REVIEW = "pending_review", "待校对"
        CONFIRMED = "confirmed", "已确认"
        AI_FAILED = "ai_failed", "AI 失败"
        NO_OFFER = "no_offer", "无需处理"

    submission = models.OneToOneField(OfferSubmission, on_delete=models.CASCADE, related_name="offer")
    review_status = models.CharField(
        "处理状态", max_length=20, choices=ReviewStatus.choices, default=ReviewStatus.PENDING_PROCESS, db_index=True
    )
    copy_event_id = models.UUIDField("生效文案来源", null=True, blank=True)
    upstream_review = models.JSONField("上游变更复核", default=dict, blank=True)
    processed_hash = models.CharField("已处理内容的哈希", max_length=64, blank=True)
    attempted_hash = models.CharField("最近一次尝试的内容哈希", max_length=64, blank=True)
    std_text_en = models.TextField("AI 标准化（英文）", blank=True)
    std_text_cn = models.TextField("AI 标准化（中文）", blank=True)
    mechanics = models.JSONField("折扣结构", default=list, blank=True)
    tags = models.JSONField("标签", default=list, blank=True)
    flags = models.JSONField("提示", default=list, blank=True)
    notes = models.JSONField("备注", default=list, blank=True)  # dates and internal remarks kept out of the POP copy
    promote = models.BooleanField("出 POP", default=True)  # False for offers marked 不宣传
    final_text_en = models.TextField("Master Offer（英文）", blank=True)
    final_text_cn = models.TextField("Master Offer（中文）", blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+", verbose_name="确认人"
    )
    reviewed_at = models.DateTimeField("确认时间", null=True, blank=True)
    ai_model = models.CharField("模型", max_length=100, blank=True)
    prompt_version = models.CharField("提示词版本", max_length=64, blank=True)
    processed_at = models.DateTimeField("处理时间", null=True, blank=True)
    retry_count = models.PositiveSmallIntegerField("失败次数", default=0)
    last_error = models.TextField("最近错误", blank=True)

    class Meta:
        verbose_name = "Offer 处理结果"
        verbose_name_plural = "Offer 处理结果"

    def __str__(self):
        return f"{self.submission} {self.get_review_status_display()}"

    # The copy that counts (the Master Offer, design 4.5): from v0.43 nobody has to confirm the AI's copy.
    # Retail's saved copy when someone saved it, else the AI's; empty with no offer or no AI copy yet.
    @property
    def master_cn(self):
        return self._master(self.final_text_cn, self.std_text_cn)

    @property
    def master_en(self):
        return self._master(self.final_text_en, self.std_text_en)

    def _master(self, saved, ai):
        if self.review_status == self.ReviewStatus.CONFIRMED:
            return saved
        if self.review_status == self.ReviewStatus.PENDING_REVIEW:
            return ai
        return ""


class LyOffer(models.Model):
    """Last year's offers imported from Retail's history files, for YoY comparison (design 5.5)."""

    class PeriodType(models.TextChoices):
        WEEK = "week", "按周"
        RANGE = "range", "按活动期"  # a campaign's own dates, e.g. 11/6-11/15 (about two weeks)
        MONTH = "month", "按月"

    period = models.ForeignKey(OfferPeriod, on_delete=models.PROTECT, null=True, blank=True, related_name="history")
    village_id = models.CharField("园区", max_length=16)
    brand_name = models.CharField("品牌", max_length=200)
    brand_key = models.CharField("品牌匹配键", max_length=200)
    lease_id = models.CharField("LeaseID", max_length=32, blank=True)
    period_type = models.CharField("周期", max_length=8, choices=PeriodType.choices)
    period_start = models.DateField("开始日期")
    period_end = models.DateField("结束日期")
    period_name = models.CharField("活动", max_length=100, blank=True)  # e.g. "Ski Season Campaign offer"
    offer_text = models.TextField("原始 Offer")
    std_text_en = models.TextField("标准化（英文）", blank=True)
    standardized_copy = models.JSONField("标准化文案", default=dict, blank=True)
    mechanics = models.JSONField("折扣结构", default=list, blank=True)
    source_file = models.CharField("来源文件", max_length=255, blank=True)
    imported_at = models.DateTimeField("导入时间", default=timezone.now)

    class Meta:
        verbose_name = "历史 Offer"
        verbose_name_plural = "历史 Offer"
        indexes = [models.Index(fields=["village_id", "brand_key", "period_start"])]

    def __str__(self):
        return f"{self.brand_name} {self.period_start}~{self.period_end}"

    def ensure_period(self):
        if not self.period_id:
            self.period = OfferPeriod.for_dates(self.period_start, self.period_end, kind="history",
                name=self.period_name, origin=self.source_file)

    def save(self, *args, **kwargs):
        self.ensure_period()
        super().save(*args, **kwargs)

    @property
    def text(self):
        return self.std_text_en or self.offer_text


class OfferComparison(models.Model):
    """One TY vs LY judgement for an offer (design 5.6). Earlier judgements are kept with is_current=False."""

    class Result(models.TextChoices):
        STRONGER = "stronger", "Stronger"
        SIMILAR = "similar", "Similar"
        WEAKER = "weaker", "Weaker"
        NEEDS_REVIEW = "needs_review", "需人工确认"
        NO_LY = "no_ly", "无 LY"

    class Source(models.TextChoices):
        OFFER = "offer", "系统内已确认"
        LY_WEEK = "ly_offer_week", "历史数据（按周）"
        LY_RANGE = "ly_offer_range", "历史数据（按活动期）"
        LY_MONTH = "ly_offer_month", "历史数据（按月）"
        NONE = "none", "无"

    class Method(models.TextChoices):
        RULE = "rule", "规则"
        AI = "ai", "AI"
        NONE = "none", "无"

    offer = models.ForeignKey(Offer, on_delete=models.CASCADE, related_name="comparisons")
    ly_source = models.CharField("去年 Offer 来源", max_length=16, choices=Source.choices)
    ly_ref_id = models.CharField("去年 Offer 记录", max_length=64, blank=True)
    ly_week_start = models.DateField("去年同期")
    ly_text = models.TextField("去年 Offer", blank=True)
    candidates = models.JSONField("待选的去年 Offer", default=list, blank=True)
    result = models.CharField("判定结果", max_length=16, choices=Result.choices)
    reason = models.TextField("理由", blank=True)
    method = models.CharField("判定方式", max_length=8, choices=Method.choices)
    input_hash = models.CharField("输入哈希", max_length=64)
    ai_model = models.CharField("模型", max_length=100, blank=True)
    prompt_version = models.CharField("提示词版本", max_length=64, blank=True)
    created_at = models.DateTimeField("判定时间", default=timezone.now)
    is_current = models.BooleanField("当前结果", default=True)
    current_offer_key = models.GeneratedField(
        expression=Case(When(is_current=True, then=F("offer_id")), default=Value(None)),
        output_field=models.BigIntegerField(),
        db_persist=True,
        null=True,
        unique=True,
    )

    class Meta:
        verbose_name = "同比结果"
        verbose_name_plural = "同比结果"
        ordering = ["-created_at"]


class ComparableComparison(models.Model):
    """Immutable result for a specific current offer, selected group and exact inputs."""
    offer = models.ForeignKey(Offer, on_delete=models.CASCADE, related_name="comparable_results")
    period = models.ForeignKey(OfferPeriod, on_delete=models.PROTECT)
    input_hash = models.CharField(max_length=64)
    input_snapshot = models.JSONField(default=dict, blank=True)
    reference_dates = models.CharField(max_length=64, blank=True)
    ref_id = models.CharField(max_length=64, blank=True)
    text = models.TextField(blank=True)
    result = models.CharField(max_length=24)
    reason = models.TextField(blank=True)
    candidates = models.JSONField(default=list, blank=True)
    ai_model = models.CharField(max_length=100, blank=True)
    prompt_version = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["offer", "period", "input_hash"], name="unique_comparable_input")]

    @property
    def ly_text(self):
        return self.text

    @property
    def ly_ref_id(self):
        return self.ref_id

    @property
    def ly_week_start(self):
        return self.period.start_date


class ComparableRun(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    period = models.ForeignKey(OfferPeriod, on_delete=models.PROTECT)
    offer_ids = models.JSONField(default=list)
    picks = models.JSONField(default=dict)
    context = models.JSONField(default=dict)
    status = models.CharField(max_length=16, default="running")
    done = models.PositiveIntegerField(default=0)
    errors = models.JSONField(default=list)
    error = models.TextField(blank=True)
    heartbeat_at = models.DateTimeField(default=timezone.now)
    created_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)


class ShopOffer(models.Model):
    """Native v1.1 source mirror. No guessed store/period merge into Master Offers."""

    class PeriodType(models.TextChoices):
        AUTO = "AUTO", "自动周期"
        CUSTOM = "CUSTOM", "自定义日期"

    source_id = models.CharField("来源 ID", max_length=64, primary_key=True)
    lease_id = models.CharField("LeaseID", max_length=32, db_index=True)
    village_id = models.CharField("来源园区", max_length=16, db_index=True)
    period_type = models.CharField("来源周期类型", max_length=8, choices=PeriodType.choices)
    start_date = models.DateField("来源开始日期")
    end_date = models.DateField("来源结束日期")
    content = models.TextField("来源 Offer 原文", blank=True)
    source_created_at = models.DateTimeField("来源创建时间")
    source_updated_at = models.DateTimeField("来源更新时间", db_index=True)
    raw_payload = models.JSONField("上游原始数据")
    payload_hash = models.CharField("业务字段哈希", max_length=64)
    revision = models.PositiveIntegerField("本地观察版本", default=1)
    synced_at = models.DateTimeField("最近同步时间")

    class Meta:
        verbose_name = "Brand Service 源 Offer"
        verbose_name_plural = "Brand Service 源 Offer"
        ordering = ["-source_updated_at", "source_id"]

    def __str__(self):
        return f"{self.source_id} / {self.lease_id}"


class ShopOfferRevision(models.Model):
    """Local observation history, not an upstream version number."""

    offer = models.ForeignKey(ShopOffer, on_delete=models.CASCADE, related_name="revisions")
    revision = models.PositiveIntegerField("本地观察版本")
    raw_payload = models.JSONField("上游原始数据快照")
    source_updated_at = models.DateTimeField("来源更新时间")
    observed_at = models.DateTimeField("观察时间")

    class Meta:
        verbose_name = "源 Offer 观察版本"
        verbose_name_plural = "源 Offer 观察版本"
        ordering = ["offer", "revision"]
        constraints = [models.UniqueConstraint(fields=["offer", "revision"], name="unique_shop_offer_revision")]


class ShopOfferSyncState(models.Model):
    """One shared checkpoint/row lock for all-village manual and scheduled ingestion."""

    key = models.CharField("来源", max_length=32, primary_key=True)
    initial_since = models.DateTimeField("明确的初始化起点", null=True, blank=True)
    master_initialized = models.BooleanField("历史源数据已接入业务表", default=False)
    watermark = models.DateTimeField("最后成功的来源更新时间", null=True, blank=True)

    class Meta:
        verbose_name = "源 Offer 同步水位"
        verbose_name_plural = "源 Offer 同步水位"
