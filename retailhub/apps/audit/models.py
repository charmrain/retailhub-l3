from django.db import models
from django.utils import timezone


class AuditLog(models.Model):
    """One user action (system design 13.1).

    Append-only: triggers reject UPDATE and DELETE within retention (migration 0002).
    MySQL TRUNCATE is prevented by withholding DROP from runtime users, not triggers.
    The user is kept
    as plain id + name, not a foreign key, so records survive user deletion.
    """

    class Category(models.TextChoices):
        AUTH = "auth", "登录"
        VIEW = "view", "浏览"
        EXPORT = "export", "导出和下载"
        CHANGE = "change", "数据修改"
        ADMIN = "admin", "管理操作"

    class Result(models.TextChoices):
        SUCCESS = "success", "成功"
        DENIED = "denied", "拒绝"
        ERROR = "error", "出错"

    occurred_at = models.DateTimeField("时间", default=timezone.now, db_index=True)
    user_id = models.BigIntegerField("用户 ID", null=True, blank=True)
    username = models.CharField("用户名", max_length=150, blank=True)
    user_groups = models.JSONField("角色", default=list, blank=True)
    session_hash = models.CharField("会话", max_length=64, blank=True)
    ip = models.GenericIPAddressField("IP", null=True, blank=True)
    user_agent = models.CharField("浏览器", max_length=512, blank=True)
    category = models.CharField("类别", max_length=16, choices=Category.choices)
    event_type = models.CharField("事件", max_length=64)
    method = models.CharField("请求方法", max_length=8, blank=True)
    path = models.CharField("路径", max_length=1024, blank=True)
    view_name = models.CharField("页面", max_length=200, blank=True)
    params = models.JSONField("查询参数", default=dict, blank=True)
    object_type = models.CharField("对象类型", max_length=64, blank=True)
    object_id = models.CharField("对象 ID", max_length=64, blank=True)
    detail = models.JSONField("详细信息", default=dict, blank=True)
    result = models.CharField("结果", max_length=16, choices=Result.choices, default=Result.SUCCESS)
    status_code = models.PositiveSmallIntegerField("HTTP 状态码", null=True, blank=True)
    duration_ms = models.PositiveIntegerField("耗时（毫秒）", null=True, blank=True)
    request_id = models.CharField("请求编号", max_length=32, blank=True)

    class Meta:
        verbose_name = "审计日志"
        verbose_name_plural = "审计日志"
        ordering = ["-occurred_at"]
        default_permissions = ("view",)
        indexes = [
            models.Index(fields=["user_id", "occurred_at"]),
            models.Index(fields=["event_type", "occurred_at"]),
        ]

    def __str__(self):
        return f"{self.occurred_at:%Y-%m-%d %H:%M:%S} {self.username or '-'} {self.event_type}"
