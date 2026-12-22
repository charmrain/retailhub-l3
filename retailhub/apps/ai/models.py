import uuid

from django.db import models
from django.utils import timezone


class AICallLog(models.Model):
    """One attempt at one AI call (system design 5.9). Holds brand and offer text only, never people."""

    class Status(models.TextChoices):
        SUCCESS = "success", "成功"
        INVALID = "invalid", "返回不合格"
        ERROR = "error", "调用失败"

    created_at = models.DateTimeField("时间", default=timezone.now, db_index=True)
    purpose = models.CharField("用途", max_length=32)
    model = models.CharField("模型", max_length=100)
    prompt_version = models.CharField("提示词版本", max_length=64, blank=True)
    object_ref = models.CharField("处理对象", max_length=64, blank=True, db_index=True)
    run_id = models.UUIDField("处理编号", null=True, blank=True)
    attempt = models.PositiveSmallIntegerField("第几次")
    request = models.JSONField("请求")
    response = models.TextField("返回", blank=True)
    status = models.CharField("结果", max_length=16, choices=Status.choices)
    error = models.TextField("错误", blank=True)
    tokens_in = models.PositiveIntegerField("输入 tokens", null=True, blank=True)
    tokens_out = models.PositiveIntegerField("输出 tokens", null=True, blank=True)
    latency_ms = models.PositiveIntegerField("耗时（毫秒）", null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["run_id", "attempt"])]
        verbose_name = "AI 调用记录"
        verbose_name_plural = "AI 调用记录"
        ordering = ["-created_at"]


class StandardizationEvent(models.Model):
    """One completed run or review action. Historical identifiers are not cascading FKs."""
    event_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(default=timezone.now)
    kind = models.CharField(max_length=16, choices=[('run', '标准化'), ('review', '人工复核')])
    origin = models.CharField(max_length=20)
    outcome = models.CharField(max_length=32)
    offer_id = models.BigIntegerField(null=True)
    submission_id = models.BigIntegerField(null=True)
    source_version = models.PositiveIntegerField(null=True)
    source_id = models.CharField(max_length=64, blank=True, db_index=True)
    lease_id = models.CharField(max_length=64, blank=True)
    brand = models.CharField(max_length=255, blank=True)
    village_id = models.CharField(max_length=32, blank=True)
    period_id = models.BigIntegerField(null=True)
    content_hash = models.CharField(max_length=64, blank=True)
    prior_event_id = models.UUIDField(null=True)
    draft_run_id = models.UUIDField(null=True)
    prompt_version = models.CharField(max_length=64, blank=True)
    bundle_id = models.CharField(max_length=64, blank=True)
    category = models.CharField(max_length=32, blank=True)
    eligible = models.BooleanField(default=False)
    payload = models.JSONField(default=dict)
    schema_version = models.PositiveSmallIntegerField(default=1)

    class Meta:
        default_permissions = ()
        ordering = ['-created_at', '-pk']
        indexes = [models.Index(fields=['offer_id', 'created_at', 'id']),
                   models.Index(fields=['submission_id', 'source_version']),
                   models.Index(fields=['kind', 'created_at'])]


class RuleSuggestion(models.Model):
    class Analysis(models.TextChoices):
        MANUAL = 'manual', '人工登记'
        PENDING = 'pending', '等待执行'
        RUNNING = 'analyzing', '分析中'
        READY = 'ready', '已归纳'
        FAILED = 'failed', '归纳失败'

    class Decision(models.TextChoices):
        OPEN = 'open', '待判断'
        ACCEPT = 'accept', '采纳待验证'
        CASE = 'case', '仅本例'
        MERGE = 'merge', '已合并'
        HOLD = 'hold', '暂缓'
        REJECT = 'reject', '不采纳'

    created_at = models.DateTimeField(default=timezone.now)
    fingerprint = models.CharField(max_length=64, unique=True)
    bundle_id = models.CharField(max_length=64)
    rule = models.CharField(max_length=64, blank=True)
    topic = models.TextField()
    evidence = models.JSONField(default=list)
    analysis = models.CharField(max_length=16, choices=Analysis.choices)
    analysis_id = models.UUIDField(null=True)
    report = models.JSONField(default=dict)
    decision = models.CharField(max_length=16, choices=Decision.choices, default=Decision.OPEN)
    revision = models.PositiveIntegerField(default=1)
    history = models.JSONField(default=list)

    class Meta:
        ordering = ['-created_at', '-pk']
        default_permissions = ()


class RuleRelease(models.Model):
    """Deployment receipt only. Not a switch for the runtime prompt."""
    created_at = models.DateTimeField(default=timezone.now)
    environment = models.CharField(max_length=64)
    release_id = models.CharField(max_length=96)
    bundle_id = models.CharField(max_length=64)
    prompt_version = models.CharField(max_length=64)
    system_sha256 = models.CharField(max_length=64)
    system = models.TextField()
    receipt = models.JSONField()

    class Meta:
        ordering = ['-created_at', '-pk']
        default_permissions = ()
        constraints = [models.UniqueConstraint(fields=['environment', 'release_id'], name='unique_copy_release')]
