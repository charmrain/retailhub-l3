from django import forms
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import path, reverse
from django.template.loader import render_to_string
from django.utils.html import format_html, format_html_join
from django.utils.safestring import mark_safe
from unfold.admin import ModelAdmin, TabularInline
from unfold.decorators import display

from apps.audit.events import AuditWriteError, record_event
from apps.audit.models import AuditLog
from apps.pop import library
from apps.pop.errors import PopError
from apps.pop.layout import HOW_TO_NAME
from apps.pop.models import PopJob, PopJobItem, PopTemplate, PopTemplateFeedback

AUDIT_FAILED = "审计记录写入失败，这次操作没有执行，请稍后再试"
PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
TEMPLATE_HELP = (
    "PowerPoint 的 .pptx 文件：照常做一页样张，摆好背景、一个品牌的示例 Logo 和示例优惠文案（中文在上、英文在下），不用改名。"
    "系统认出示例 Logo 和文案：其他品牌的 Logo 和示例 Logo 一样大（按面积）、同样颜色；Logo 加文案整体的中心和样张一样；"
    "最上面的一段中文、英文决定字体、颜色和最大字号。样张上其他内容（背景、标题、装饰）会出现在每一页 POP 上。"
    "认错时，" + HOW_TO_NAME
)


def _labels(*pairs):
    """Unfold labels side by side: pairs of (text, variant)."""
    return mark_safe("".join(
        render_to_string("unfold/helpers/label.html", {"text": text, "variant": variant, "class": "mr-1"})
        for text, variant in pairs
    ))


class ItemInline(TabularInline):
    model = PopJobItem
    extra = 0
    fields = ("brand_name", "text_cn", "text_en", "cn_pt", "en_pt", "overflow", "itemized", "logo_missing",
              "logo_width_cm", "logo_height_cm", "logo_dpi")
    readonly_fields = fields
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(PopJob)
class PopJobAdmin(ModelAdmin):
    list_display = ("created_at", "week_start", "village_id", "retail_manager", "template", "slide_count", "status", "created_by", "download")
    list_filter = ("week_start", "village_id", "template")
    list_select_related = ("created_by",)
    inlines = [ItemInline]

    @display(description="")
    def download(self, obj):
        # Through the POP page's download view, so the download is audited the same way.
        return format_html('<a class="text-primary-600 underline" href="{}">下载</a>', reverse("pop:download", args=[obj.pk]))

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class TemplateUploadForm(forms.ModelForm):
    class Meta:
        model = PopTemplate
        fields = ("name", "file", "page")
        help_texts = {
            "name": "POP 页面选模板时看到的名字，例如「2026 圣诞 A4」",
            "file": TEMPLATE_HELP,
            "page": "文件里有好几页设计时，用第几页做样张。不填：用第一张能认出来的页。同一个文件的其他页，可以再上传一次、填别的页码",
        }

    def clean_file(self):
        upload = self.cleaned_data["file"]
        if not upload.name.lower().endswith(".pptx"):
            raise ValidationError("请上传 PowerPoint 的 .pptx 文件")
        self.content = upload.read()
        return upload

    def clean(self):
        cleaned = super().clean()
        if getattr(self, "content", None) is not None:
            try:
                library.check(self.content, cleaned.get("page"))
            except PopError as exc:
                self.add_error("file", str(exc))
        return cleaned


COLOURS, _describe = library.COLOURS, library.describe


@admin.register(PopTemplate)
class PopTemplateAdmin(ModelAdmin):
    """Upload (checked against the sample-page rules), preview with test copy, then enable (system design 8.1)."""

    list_display = ("name", "version", "state", "styles", "uploaded_by", "uploaded_at", "preview_link")
    list_filter = ("is_active",)
    list_select_related = ("uploaded_by",)
    actions = ["enable", "disable", "reread"]
    readonly_fields = ("name", "version", "page", "state", "reading", "relayout", "uploaded_by", "uploaded_at", "preview_link")

    def get_form(self, request, obj=None, change=False, **kwargs):
        if obj is None:
            kwargs["form"] = TemplateUploadForm
        return super().get_form(request, obj, change=change, **kwargs)

    def get_fields(self, request, obj=None):
        return ("name", "file", "page") if obj is None else self.readonly_fields

    def get_readonly_fields(self, request, obj=None):
        return () if obj is None else self.readonly_fields

    @display(description="状态", ordering="is_active")
    def state(self, obj):
        return _labels(("已启用", "success") if obj.is_active else ("未启用", "default"))

    @display(description="读到的样式")
    def styles(self, obj):
        summary = obj.summary
        if "logo" not in summary:
            return _labels(("需要重新读取样张", "warning"))
        cn, en, logo = summary["cn"], summary["en"], summary["logo"]
        warnings = summary.get("warnings") or []
        colour = COLOURS.get(logo["color"], logo["color"])
        text = f"中文 {cn['font']} {cn['size_pt']:g}pt · 英文 {en['font']} {en['size_pt']:g}pt · Logo {logo['area_cm2']:g} cm² {colour}"
        return format_html("{} {}", text, _labels((f"{len(warnings)} 条提示", "warning"))) if warnings else text

    @display(description="从样张读到的内容")
    def reading(self, obj):
        rows = format_html_join(
            "", '<tr><th style="text-align:left; padding:2px 16px 2px 0; font-weight:600">{}</th><td>{}</td></tr>',
            _describe(obj.summary),
        )
        warnings = format_html_join("", "<li>{}</li>", ((w,) for w in obj.summary.get("warnings") or []))
        return format_html('<table>{}</table>{}', rows, format_html("<ul>{}</ul>", warnings) if warnings else "")

    @display(description="")
    def relayout(self, obj):
        rows = library.describe_deviations(obj)
        if not rows:
            return "—（只有一页样张，没有成品可以对照）"
        cells = format_html_join("", "<tr><td>第 {} 页</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>", (
            (row["page"], "已排除" if row.get("excluded") else row["logo_area"], row.get("size", ""), row.get("position", ""),
             "偏差大" if row.get("flag") else "")
            for row in rows
        ))
        link = ""
        if obj.learned:
            link = format_html('<p><a class="text-primary-600 underline" href="{}">下载对照 PPT（原稿 / 系统重排）</a></p>',
                               reverse("pop:template_comparison", args=[obj.pk]))
        head = "<tr><th>页</th><th>Logo 面积</th><th>字号</th><th>位置</th><th></th></tr>"
        return format_html('<table class="rh-facts">{}{}</table>{}', mark_safe(head), cells, link)

    relayout.short_description = "成品重排对照"

    def preview_link(self, obj):
        url = reverse("admin:pop_poptemplate_preview", args=[obj.pk])
        return format_html('<a class="text-primary-600 underline" href="{}">下载预览（4 页测试文案）</a>', url)

    def save_model(self, request, obj, form, change):
        if not change:  # an existing template's file and reading never change; disabling is an action
            obj.is_active = True  # usable right away, as uploads on the POP page
            library.store(obj, form.content, request.user)

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        if object_id:  # nothing to save on an uploaded template
            extra_context = {**(extra_context or {}), "show_save": False, "show_save_and_continue": False,
                             "show_save_and_add_another": False}
        try:
            return super().changeform_view(request, object_id, form_url, extra_context)
        except AuditWriteError:  # nothing was kept: the save ran in a transaction
            self.message_user(request, AUDIT_FAILED, messages.ERROR)
            return redirect("admin:pop_poptemplate_changelist")

    def response_add(self, request, obj, post_url_continue=None):
        for warning in obj.summary.get("warnings") or []:
            self.message_user(request, warning, messages.WARNING)
        self.message_user(request, "模板已上传，POP 页面马上可以选用；建议先下载预览看一下，不合适就在列表里停用", messages.INFO)
        return redirect("admin:pop_poptemplate_change", obj.pk)

    @admin.action(description="启用所选模板（POP 页面可以选）", permissions=["change"])
    def enable(self, request, queryset):
        self._set_active(request, queryset, True)

    @admin.action(description="停用所选模板", permissions=["change"])
    def disable(self, request, queryset):
        self._set_active(request, queryset, False)

    @admin.action(description="重新读取样张（读取规则更新后用）", permissions=["change"])
    def reread(self, request, queryset):
        done, failed = 0, []
        for template in queryset:
            try:
                library.reread(template, request.user)
                done += 1
            except PopError as exc:
                failed.append(f"{template.name}：{exc}")
            except AuditWriteError:
                self.message_user(request, AUDIT_FAILED, messages.ERROR)
                return
        if done:
            self.message_user(request, f"已重新读取 {done} 个模板", messages.SUCCESS)
        for message in failed:
            self.message_user(request, message, messages.ERROR)

    def _set_active(self, request, queryset, active):
        try:
            with transaction.atomic():
                for template in queryset:
                    library.set_active(template, active, request.user)
        except AuditWriteError:
            self.message_user(request, AUDIT_FAILED, messages.ERROR)
            return
        self.message_user(request, f"已{'启用' if active else '停用'} {queryset.count()} 个模板", messages.SUCCESS)

    def get_urls(self):
        view = self.admin_site.admin_view(self.preview_view)
        return [path("<int:pk>/preview/", view, name="pop_poptemplate_preview"), *super().get_urls()]

    def preview_view(self, request, pk):
        if not self.has_view_permission(request):
            raise PermissionDenied
        template = get_object_or_404(PopTemplate, pk=pk)
        try:
            content = library.preview(template, request.user)
        except AuditWriteError:  # no audit record, no file
            self.message_user(request, AUDIT_FAILED, messages.ERROR)
            return redirect("admin:pop_poptemplate_change", template.pk)
        response = HttpResponse(content, content_type=PPTX)
        response["Content-Disposition"] = f'attachment; filename="POP_template_preview_{template.version}.pptx"'
        return response

    def has_delete_permission(self, request, obj=None):
        return False  # old decks name the template they were made with


@admin.register(PopTemplateFeedback)
class PopTemplateFeedbackAdmin(ModelAdmin):
    """「反馈给管理员」from the trial pages (system design 8.1): designs the trial page couldn't get
    right. Look at the template's trial page, then mark it handled."""

    list_display = ("template", "note", "created_by", "created_at", "resolved", "trial_page")
    list_filter = ("resolved",)
    list_editable = ("resolved",)
    readonly_fields = ("template", "note", "adjust", "created_by", "created_at", "trial_page")
    fields = ("template", "note", "adjust", "created_by", "created_at", "resolved", "trial_page")

    @display(description="试排确认页")
    def trial_page(self, obj):
        return format_html('<a href="{}">打开</a>', reverse("pop:template_check", args=[obj.template_id]))

    def has_add_permission(self, request):
        return False
