from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _


class PopupRole(models.TextChoices):
    VIEWER = "popup_viewer", _("Pop-up Viewer")
    BOOKER = "popup_booker", _("Pop-up Booker")
    APPROVER = "popup_approver", _("Pop-up Approver")


class VillageAccess(models.Model):
    """Which shopping villages a user works with (system design 9).

    The workbench (home, review, Overview, export, POP) shows only these villages'
    stores. No row, or no village ticked, means no Offer data at all. Superusers
    and the admin site are not limited.
    """

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, primary_key=True, related_name="village_access", verbose_name="用户"
    )
    all_villages = models.BooleanField("全部购物村", default=False, help_text="总部、Management 用：以后新增的购物村也自动包含")
    villages = models.JSONField("购物村", default=list, blank=True)  # VillageIDs, e.g. ["SHV"]

    class Meta:
        verbose_name = "购物村权限"
        verbose_name_plural = "购物村权限"

    def __str__(self):
        return "全部购物村" if self.all_villages else ("、".join(self.villages) or "未分配")


class DirectoryIdentity(models.Model):
    """A stable AD SID mapped to the existing User, not another user/permission system."""
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="directory_identity")
    sid = models.CharField("AD SID", max_length=100, unique=True)

    class Meta:
        verbose_name = "AD 身份关联"
        verbose_name_plural = "AD 身份关联"


class AccessRequest(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "待审批"
        APPROVED = "approved", "已批准"
        REJECTED = "rejected", "已拒绝"

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="access_request", verbose_name="申请人")
    reason = models.TextField("申请理由", max_length=1000)
    requested_villages = models.JSONField("申请购物村", default=list, blank=True)
    requested_popup_role = models.CharField("申请 Pop-up 角色", max_length=16, choices=PopupRole.choices, blank=True)
    status = models.CharField("状态", max_length=12, choices=Status.choices, default=Status.PENDING)
    submitted_at = models.DateTimeField("申请时间")
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                    related_name="reviewed_access_requests", verbose_name="处理人")
    reviewed_at = models.DateTimeField("处理时间", null=True, blank=True)
    review_note = models.TextField("处理意见", max_length=1000, blank=True)

    class Meta:
        ordering = ("-submitted_at",)
        verbose_name = "权限申请"
        verbose_name_plural = "权限申请"

    def __str__(self):
        return f"{self.user} · {self.get_status_display()}"
