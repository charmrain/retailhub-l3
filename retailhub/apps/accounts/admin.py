"""Village access in the admin: edited on the user page and with bulk actions in the user list
(the user admin itself is in apps/audit/admin.py). Changes are audited by apps/audit/signals.py."""

from django import forms
from django.conf import settings
from django.contrib import admin, messages
from django.core.exceptions import ValidationError
from django.shortcuts import redirect
from django.db.models import Q
from unfold.admin import ModelAdmin, StackedInline
from unfold.widgets import UnfoldAdminCheckboxSelectMultipleWidget

from apps.accounts.access import village_choices
from apps.accounts.models import AccessRequest, DirectoryIdentity, PopupRole, VillageAccess
from apps.accounts.services import OFFER_ROLES, review_request, validate_popup_scope
from apps.audit.events import AuditWriteError

# Business roles need a village to see data. Auditors only read the audit log.
VILLAGE_ROLES = ("admin", "retail", "viewer", *PopupRole.values)


class VillageAccessForm(forms.ModelForm):
    villages = forms.MultipleChoiceField(
        label="购物村", choices=village_choices, required=False, widget=UnfoldAdminCheckboxSelectMultipleWidget,
        help_text="只看勾选的购物村。打开「全部购物村」时不用再勾选。",
    )

    class Meta:
        model = VillageAccess
        fields = ("all_villages", "villages")


class VillageAccessInline(StackedInline):
    model = VillageAccess
    form = VillageAccessForm
    can_delete = False
    max_num = 1
    verbose_name = verbose_name_plural = "购物村"


def missing_village(users):
    """Users who work with Offer data but were given no village yet."""
    return users.filter(is_active=True, is_superuser=False, groups__name__in=VILLAGE_ROLES).filter(
        Q(village_access__isnull=True) | Q(village_access__all_villages=False, village_access__villages=[])
    ).distinct()


class VillageFilter(admin.SimpleListFilter):
    title = "购物村"
    parameter_name = "village"

    def lookups(self, request, model_admin):
        return [("none", "未分配购物村"), ("all", "全部购物村"), *village_choices()]

    def queryset(self, request, queryset):
        value = self.value()
        if value == "none":
            return missing_village(queryset)
        if value == "all":
            return queryset.filter(village_access__all_villages=True)
        if value:
            return queryset.filter(village_access__villages__contains=[value])
        return queryset


def villages_label(user):
    """(variant, text) for the user list."""
    access = getattr(user, "village_access", None)
    if user.is_superuser or (access and access.all_villages):
        return "info", "全部购物村"
    if access and access.villages:
        return "primary", "、".join(sorted(access.villages))
    if not any(group.name in VILLAGE_ROLES for group in user.groups.all()):
        return "", "不需要"  # auditors and users without a role don't see Offer data anyway
    return "warning", "未分配"


def _access(user):
    return VillageAccess.objects.get_or_create(user=user)[0]


def grant_village(code):
    def change(user):
        access = _access(user)
        if code not in access.villages:
            access.villages = sorted({*access.villages, code})
            access.save()
    return change


def grant_all_villages(user):
    access = _access(user)
    if not access.all_villages:
        access.all_villages = True
        access.save()


def clear_villages(user):
    access = _access(user)
    if access.all_villages or access.villages:
        access.all_villages, access.villages = False, []
        access.save()


def village_actions():
    """Bulk actions for the user list: one per configured village, all villages, and clearing."""
    def make(name, description, change):
        def act(modeladmin, request, queryset):
            modeladmin.change_users(request, queryset, f"已给 {{count}} 个用户{description}", change)
        act.__name__ = name
        return admin.action(description=f"购物村：{description}")(act)

    return [
        *(make(f"grant_village_{code}", f"加上 {code}", grant_village(code)) for code in settings.VILLAGES),
        make("grant_all_villages", "设为全部购物村", grant_all_villages),
        make("clear_villages", "清除购物村", clear_villages),
    ]


class DirectoryIdentityInline(StackedInline):
    model = DirectoryIdentity
    fields = ("sid",)
    extra = 0
    max_num = 1
    verbose_name = verbose_name_plural = "AD 身份关联（关联已有用户时填写 SID）"


class AccessRequestAdminForm(forms.ModelForm):
    role = forms.ChoiceField(
        label="授予角色", choices=[("", "请选择"), *((role, role) for role in OFFER_ROLES), *PopupRole.choices],
        required=False,
    )
    villages = forms.MultipleChoiceField(label="授予购物村", required=False, widget=UnfoldAdminCheckboxSelectMultipleWidget)
    all_villages = forms.BooleanField(label="全部购物村", required=False)

    class Meta:
        model = AccessRequest
        fields = ("status", "review_note")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if "villages" in self.fields:
            self.fields["villages"].choices = village_choices()
        if "status" in self.fields:
            self.fields["status"].choices = [("", "请选择处理结果"), ("approved", "批准"), ("rejected", "拒绝")]
        self.initial.setdefault("villages", self.instance.requested_villages if self.instance.pk else [])
        if self.instance.status == "pending":
            self.initial["status"] = ""
            self.initial.setdefault("role", self.instance.requested_popup_role or "retail")
            if self.instance.requested_popup_role and "role" in self.fields:
                self.fields["role"].choices = [("", "请选择"), *PopupRole.choices]

    def clean(self):
        data = super().clean()
        if data.get("status") == "approved":
            if not self.instance.user.is_active:
                self.add_error("status", "账号已停用，请先在用户管理中处理。")
            if not data.get("role"):
                self.add_error("role", "批准时请选择角色。")
            elif data["role"] in PopupRole.values:
                try:
                    validate_popup_scope(self.instance.user, data.get("villages", []), data.get("all_villages", False))
                except ValidationError as error:
                    self.add_error("villages", error)
            elif data["role"] != "auditor" and not (data.get("villages") or data.get("all_villages")):
                self.add_error("villages", "请选择购物村或全部购物村。")
        if data.get("status") == "rejected" and not data.get("review_note", "").strip():
            self.add_error("review_note", "拒绝时请填写处理意见。")
        return data


@admin.register(AccessRequest)
class AccessRequestAdmin(ModelAdmin):
    form = AccessRequestAdminForm
    list_display = ("user", "status", "submitted_at", "reviewed_by", "reviewed_at")
    list_filter = ("status",)
    search_fields = ("user__username", "reason")
    readonly_fields = ("user", "reason", "requested_villages", "requested_popup_role", "submitted_at", "reviewed_by", "reviewed_at")
    fields = ("user", "reason", "requested_villages", "requested_popup_role", "submitted_at", "status", "role", "villages", "all_villages",
              "review_note", "reviewed_by", "reviewed_at")
    list_select_related = ("user", "reviewed_by")

    def get_fields(self, request, obj=None):
        if obj is not None and obj.status != "pending":
            return ("user", "reason", "requested_villages", "requested_popup_role", "submitted_at",
                    "status", "review_note", "reviewed_by", "reviewed_at")
        return super().get_fields(request, obj)

    def get_readonly_fields(self, request, obj=None):
        if obj is not None and obj.status != "pending":
            return self.get_fields(request, obj)
        return super().get_readonly_fields(request, obj)

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and (obj is None or obj.status == "pending")

    def save_model(self, request, obj, form, change):
        reviewed = review_request(obj.pk, request.user, status=obj.status, role=form.cleaned_data["role"],
                                  villages=form.cleaned_data["villages"], all_villages=form.cleaned_data["all_villages"], note=obj.review_note)
        obj.reviewed_by, obj.reviewed_at = reviewed.reviewed_by, reviewed.reviewed_at

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        try:
            return super().changeform_view(request, object_id, form_url, extra_context)
        except (ValidationError, AuditWriteError) as error:
            message = "审计记录保存失败，审批未生效，请重试。" if isinstance(error, AuditWriteError) else "；".join(error.messages)
            self.message_user(request, message, messages.ERROR)
            return redirect(request.path)
