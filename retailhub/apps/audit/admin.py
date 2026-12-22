import hashlib
import json
from io import BytesIO

from django.contrib import admin, messages
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import GroupAdmin as BaseGroupAdmin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.contrib.auth.models import Group
from django.db import transaction
from django.http import HttpResponse
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.safestring import mark_safe
from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from unfold.admin import ModelAdmin
from unfold.decorators import display
from unfold.forms import AdminPasswordChangeForm, UserChangeForm, UserCreationForm
from unfold.widgets import UnfoldAdminCheckboxSelectMultipleWidget

from apps.accounts.admin import DirectoryIdentityInline
from apps.accounts.admin import VillageAccessInline, VillageFilter, village_actions, villages_label
from apps.audit.events import AUDITOR_GROUP, AuditWriteError, clean_params, is_auditor, record_event
from apps.audit.models import AuditLog
from apps.reports.excel import append_text

User = get_user_model()

ROLES = ("admin", "retail", "viewer", "auditor")
STAFF_ROLES = ("admin", AUDITOR_GROUP)  # these roles work in the admin site, so they need staff status
AUDIT_FAILED = "审计记录写入失败，这次操作没有执行，请稍后再试"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
EXPORT_LIMIT = 50_000
EXPORT_COLUMNS = (
    ("时间", 20), ("用户名", 16), ("用户 ID", 8), ("角色", 14), ("类别", 10), ("事件", 20), ("结果", 8),
    ("请求方法", 8), ("路径", 36), ("页面", 24), ("对象类型", 12), ("对象 ID", 12), ("IP", 15),
    ("HTTP 状态码", 10), ("查询参数", 30), ("详细信息", 50), ("请求编号", 34),
)


@admin.register(AuditLog)
class AuditLogAdmin(ModelAdmin):
    """Read-only, and only for the auditor role: superusers don't see it unless they are auditors.

    Opening these pages is itself recorded (event audit_log_view), and so is every export.
    """

    list_display = ("occurred", "username", "category", "event_type", "path", "object_type", "object_id", "result_label", "ip")
    list_filter = ("category", "result", "event_type")
    search_fields = ("username", "path", "object_id", "request_id")
    date_hierarchy = "occurred_at"
    list_per_page = 100
    actions = ["export_excel"]

    @display(description="时间", ordering="occurred_at")
    def occurred(self, obj):
        return timezone.localtime(obj.occurred_at).strftime("%Y-%m-%d %H:%M:%S")

    @display(description="结果", ordering="result", label={"success": "success", "denied": "warning", "error": "danger"})
    def result_label(self, obj):
        return obj.result, obj.get_result_display()

    def has_module_permission(self, request):
        return is_auditor(request.user)

    def has_view_permission(self, request, obj=None):
        return is_auditor(request.user)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.action(description="导出所选的审计日志（Excel）", permissions=["view"])
    def export_excel(self, request, queryset):
        count = queryset.count()
        if count > EXPORT_LIMIT:
            self.message_user(request, f"一次最多导出 {EXPORT_LIMIT:,} 条，这次选了 {count:,} 条。请先按时间或类别筛选。", messages.ERROR)
            return None
        content = audit_workbook(queryset, request)
        file_name = f"Audit_Log_{timezone.localtime():%Y%m%d_%H%M%S}.xlsx"
        try:
            record_event(
                AuditLog.Category.EXPORT, "audit_log_export", object_type="audit_log",
                detail={"rows": count, "filters": clean_params(request.GET), "file_name": file_name,
                        "sha256": hashlib.sha256(content).hexdigest()},
            )
        except AuditWriteError:  # no audit record, no file
            self.message_user(request, AUDIT_FAILED, messages.ERROR)
            return None
        response = HttpResponse(content, content_type=XLSX)
        response["Content-Disposition"] = f'attachment; filename="{file_name}"'
        return response


def audit_workbook(queryset, request):
    """The selected records, plus a sheet saying who exported them, when and with which filters."""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "审计日志"
    sheet.append([title for title, _ in EXPORT_COLUMNS])
    for index, (_, width) in enumerate(EXPORT_COLUMNS, start=1):
        sheet.cell(row=1, column=index).font = Font(bold=True)
        sheet.column_dimensions[get_column_letter(index)].width = width
    sheet.freeze_panes = "A2"
    for log in queryset.order_by("occurred_at").iterator():
        append_text(sheet, [
            timezone.localtime(log.occurred_at).strftime("%Y-%m-%d %H:%M:%S"), log.username, log.user_id,
            "、".join(log.user_groups), log.get_category_display(), log.event_type, log.get_result_display(),
            log.method, log.path, log.view_name, log.object_type, log.object_id, log.ip, log.status_code,
            json.dumps(log.params, ensure_ascii=False) if log.params else "",
            json.dumps(log.detail, ensure_ascii=False) if log.detail else "", log.request_id,
        ])
    info = workbook.create_sheet("导出信息")
    for label, value in (
        ("导出人", request.user.get_username()),
        ("导出时间", timezone.localtime().strftime("%Y-%m-%d %H:%M:%S")),
        ("筛选条件", json.dumps(clean_params(request.GET), ensure_ascii=False) or "无"),
        ("行数", queryset.count()),
    ):
        append_text(info, [label, value])
    info.column_dimensions["A"].width = 10
    info.column_dimensions["B"].width = 60
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


class RoleFilter(admin.SimpleListFilter):
    title = "角色"
    parameter_name = "role"

    def lookups(self, request, model_admin):
        return [("none", "未分配角色"), *((role, role) for role in ROLES)]

    def queryset(self, request, queryset):
        if self.value() == "none":  # superusers need no role
            return queryset.filter(groups__isnull=True, is_superuser=False)
        if self.value() in ROLES:
            return queryset.filter(groups__name=self.value())
        return queryset


def _role_action(role):
    def grant(modeladmin, request, queryset):
        modeladmin.change_users(request, queryset, f"已给 {{count}} 个用户加上角色 {role}", lambda user: _grant(user, role))

    grant.__name__ = f"grant_{role}"
    staff = "，并允许进入后台" if role in STAFF_ROLES else ""
    return admin.action(description=f"加上角色：{role}{staff}")(grant)


def _grant(user, role):
    user.groups.add(Group.objects.get(name=role))
    if role in STAFF_ROLES and not user.is_staff:
        user.is_staff = True
        user.save()


def _clear_roles(user):
    user.groups.clear()
    if user.is_staff and not user.is_superuser:
        user.is_staff = False
        user.save()


def _set_active(active):
    def change(user):
        if user.is_active != active:
            user.is_active = active
            user.save()
    return change


def _labels(*pairs):
    """Unfold labels side by side: pairs of (text, variant)."""
    return mark_safe("".join(
        render_to_string("unfold/helpers/label.html", {"text": text, "variant": variant, "class": "mr-1"})
        for text, variant in pairs
    ))


admin.site.unregister(User)
admin.site.unregister(Group)


@admin.register(Group)
class RoleAdmin(BaseGroupAdmin, ModelAdmin):
    pass


@admin.register(User)
class RetailHubUserAdmin(BaseUserAdmin, ModelAdmin):
    """Users and their roles (system design 9). Users are deactivated, never deleted, so their history stays.

    Every change goes through save() or groups.add/clear, so the audit signals record it.
    """

    list_display = ("username", "full_name", "email", "roles", "villages", "is_active", "is_staff", "last_login")
    list_filter = (RoleFilter, VillageFilter, "is_active", "is_staff", "is_superuser")
    actions = [*(_role_action(role) for role in ROLES), "clear_roles", *village_actions(), "deactivate", "activate"]
    inlines = [VillageAccessInline, DirectoryIdentityInline]
    form = UserChangeForm
    add_form = UserCreationForm
    change_password_form = AdminPasswordChangeForm
    # Access comes from roles only (system design 9), so per-user permissions aren't offered.
    fieldsets = (
        (None, {"fields": ("username", "password")}),
        ("个人信息", {"fields": ("first_name", "last_name", "email")}),
        ("角色和状态", {"fields": ("groups", "is_active", "is_staff", "is_superuser")}),
        ("时间", {"fields": ("last_login", "date_joined")}),
    )
    filter_horizontal = ()

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        if db_field.name == "groups":  # four roles: tick boxes, not the two-list picker
            kwargs["widget"] = UnfoldAdminCheckboxSelectMultipleWidget
            kwargs["label"] = "角色"
            kwargs["help_text"] = "admin、auditor 需要同时打开「工作人员状态」才能进入后台；审计员不应由系统管理员兼任。"
        return super().formfield_for_manytomany(db_field, request, **kwargs)

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("groups").select_related("village_access")

    @display(description="姓名")
    def full_name(self, obj):
        return obj.get_full_name() or "—"

    @display(description="购物村")
    def villages(self, obj):
        variant, text = villages_label(obj)
        return _labels((text, variant))

    @display(description="角色")
    def roles(self, obj):
        names = [group.name for group in obj.groups.all()]
        if names:
            return _labels(*((name, "primary") for name in names))
        return _labels(("超级管理员", "info") if obj.is_superuser else ("未分配", "warning"))

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.action(description="移除所有角色（并取消后台权限）")
    def clear_roles(self, request, queryset):
        self.change_users(request, queryset, "已移除 {count} 个用户的角色", _clear_roles)

    @admin.action(description="停用账号（不能再登录，历史记录保留）")
    def deactivate(self, request, queryset):
        if queryset.filter(pk=request.user.pk).exists():
            self.message_user(request, "不能停用自己的账号", messages.ERROR)
            return
        self.change_users(request, queryset, "已停用 {count} 个账号", _set_active(False))

    @admin.action(description="启用账号")
    def activate(self, request, queryset):
        self.change_users(request, queryset, "已启用 {count} 个账号", _set_active(True))

    def change_users(self, request, queryset, done, change):
        users = list(queryset)
        try:
            with transaction.atomic():  # an audit record that can't be written undoes the whole action
                for user in users:
                    change(user)
        except AuditWriteError:
            self.message_user(request, AUDIT_FAILED, messages.ERROR)
            return
        self.message_user(request, done.format(count=len(users)), messages.SUCCESS)
        both = [user.get_username() for user in users if {"admin", AUDITOR_GROUP} <= {g.name for g in user.groups.all()}]
        if both:
            self.message_user(
                request, f"审计员不应由系统管理员兼任（设计 13.1、17 #14）：{'、'.join(both)} 同时有 admin 和 auditor 角色", messages.WARNING,
            )
