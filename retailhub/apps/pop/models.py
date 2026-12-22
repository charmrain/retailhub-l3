from pathlib import Path

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone

from apps.offers.models import Offer


class TaskStatus(models.TextChoices):
    RUNNING = "running", "进行中"
    DONE = "done", "已完成"
    FAILED = "failed", "失败"
    INTERRUPTED = "interrupted", "中断"


class Task(models.Model):
    """Work that runs in the background (apps/pop/tasks.py) and says how far it got. While it runs it
    reports every few seconds (heartbeat_at); one that stopped reporting was cut off by a restart."""

    status = models.CharField("状态", max_length=16, choices=TaskStatus.choices, default=TaskStatus.DONE)
    error = models.TextField("失败原因", blank=True)
    heartbeat_at = models.DateTimeField("最近一次进度", null=True, blank=True)
    finished_at = models.DateTimeField("完成时间", null=True, blank=True)

    class Meta:
        abstract = True

    @property
    def running(self):
        return self.status == TaskStatus.RUNNING


class PopTemplate(models.Model):
    """A POP design Retail made in PowerPoint (system design 5.7, 8.1). Its sample page says where
    the logo and the copy go and how the copy looks. A new design is a new upload: the file of a
    template never changes, so old decks can always say which design they were made with."""

    name = models.CharField("名称", max_length=100)
    file = models.FileField("模板文件", upload_to="pop_templates/")
    version = models.CharField("版本", max_length=16)  # first 8 characters of the file's sha256
    is_active = models.BooleanField("已启用", default=False)  # only active templates can be picked on the POP page
    page = models.PositiveSmallIntegerField("样张页", null=True, blank=True)  # blank: the first page that works
    # From finished POPs of this design (apps.pop.learn): the learned layout, how each page re-lays
    # ("deviations") and the design's pages ("group"). Empty: the sample page alone decides.
    learned = models.JSONField("从成品学到的版式", default=dict, blank=True)
    excluded_pages = models.JSONField("不参与学习的页", default=list, blank=True)
    summary = models.JSONField("样张读取结果", default=dict, blank=True)
    # Pictures of the sample page and the 4 test pages (apps.pop.library.render_previews), in
    # MEDIA_ROOT/pop/previews/template-<pk>/: "" not made yet, then pending, ready, failed, or
    # unavailable (no LibreOffice on this server).
    preview_status = models.CharField("预览图", max_length=16, blank=True)
    preview_note = models.CharField("预览图说明", max_length=300, blank=True)
    preview_at = models.DateTimeField("预览图开始生成", null=True, blank=True)
    # The trial check (system design 8.1): a new upload waits (confirmed_at empty, not active) until
    # its uploader has looked at the 8 trial pages and confirmed it.
    confirmed_at = models.DateTimeField("确认启用时间", null=True, blank=True)
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+", verbose_name="确认人"
    )
    # Trial overrides (area, size steps, logo_color white/black); omitted colour is automatic.
    adjust = models.JSONField("试排调整", default=dict, blank=True)
    trial = models.JSONField("试排结果", default=list, blank=True)  # [{case, sizes, notes, broken}] per trial page
    review = models.JSONField("大模型检查", default=dict, blank=True)  # apps.pop.review
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+", verbose_name="上传人"
    )
    uploaded_at = models.DateTimeField("上传时间", default=timezone.now)

    class Meta:
        verbose_name = "POP 模板"
        verbose_name_plural = "POP 模板"
        ordering = ["name", "-uploaded_at"]
        default_permissions = ("add", "change", "view")

    def __str__(self):
        return f"{self.name}（{self.version}）"

    @property
    def slug(self):
        """What the POP page's template picker sends back."""
        return str(self.pk)

    @property
    def path(self):
        return Path(self.file.path)

    @property
    def preview_dir(self):
        return Path(settings.MEDIA_ROOT) / "pop" / "previews" / f"template-{self.pk}"

    @property
    def pending(self):
        """Uploaded and read, not yet confirmed on the trial page: nobody can generate with it."""
        return self.confirmed_at is None and not self.is_active

    @property
    def layout_adjust(self):
        """What generating applies on top of what was read (layout.adjusted): the area measured on
        the sample picture (summary.auto_area), then whatever Retail changed on the trial page."""
        auto = (self.summary or {}).get("auto_area") or {}
        return {**{key: auto[key] for key in ("top_cm", "bottom_cm") if auto.get(key)}, **(self.adjust or {})}


class PopTemplateFeedback(models.Model):
    """「反馈给管理员」on a template's trial page (system design 8.1): a design the trial page can't
    get right. The admin looks at these now and then; recurring ones become layout rules."""

    template = models.ForeignKey(PopTemplate, on_delete=models.CASCADE, related_name="feedback", verbose_name="模板")
    note = models.TextField("说明", blank=True)
    adjust = models.JSONField("当时的设置", default=dict, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+", verbose_name="反馈人"
    )
    created_at = models.DateTimeField("反馈时间", default=timezone.now)
    resolved = models.BooleanField("已处理", default=False)

    class Meta:
        verbose_name = "POP 模板反馈"
        verbose_name_plural = "POP 模板反馈"
        ordering = ["resolved", "-created_at"]
        default_permissions = ("change", "view")

    def __str__(self):
        return f"{self.template.name} · {self.created_at:%Y-%m-%d}"


class BrandLogo(models.Model):
    """One brand's logo for POPs (system design 5.12, 8.2), uploaded by Retail on the 品牌 Logo page
    or imported from Retail's files (import_brand_logos). A brand is the store master's brand name
    without the Pop-up, Temp or A4 suffix (brand_group_key), so every store of it, in every village,
    prints the same logo. Logos aren't taken from the DWH: its pictures are too small to print well."""

    brand = models.CharField("品牌键", max_length=200, primary_key=True)  # brand_group_key(Store.brand_name)
    name = models.CharField("品牌", max_length=200, blank=True)  # as the stores spell it, when saved
    image = models.FileField("Logo 图片", upload_to="logos/", blank=True)
    manual = models.BooleanField("手动上传", default=False)  # False: a picture once downloaded from the DWH
    display_scale = models.PositiveSmallIntegerField(
        "显示大小（%）", default=100, validators=[MinValueValidator(50), MaxValueValidator(200)],
        help_text="这个品牌的 Logo 在所有模板上放大或缩小多少：100 = 和模板的示例 Logo 一样大。笔画特别细的 Logo 可以调大，特别粗重的调小",
    )
    suspect = models.BooleanField("可能是色块", default=False)  # turned black, it fills its frame: needs a look
    # Of the image as saved: the visible size gives the print resolution without opening the file, and
    # the digest names the page's preview picture.
    digest = models.CharField("图片指纹", max_length=64, blank=True)
    width_px = models.PositiveIntegerField("Logo 宽（像素）", null=True, blank=True)
    height_px = models.PositiveIntegerField("Logo 高（像素）", null=True, blank=True)
    updated_at = models.DateTimeField("图片更新时间", null=True, blank=True)

    class Meta:
        verbose_name = "品牌 Logo"
        verbose_name_plural = "品牌 Logo"
        ordering = ["brand"]
        default_permissions = ("add", "change", "view")

    def __str__(self):
        return self.name or self.brand


class PopJob(Task):
    """One generated POP deck (system design 5.8), made in the background (8.2): laid out page by
    page, saved as a PPT (from then on it can be downloaded), then one preview picture per page."""

    class Stage(models.TextChoices):
        LAYOUT = "layout", "排版"
        FILE = "file", "生成 PPT 文件"
        PREVIEWS = "previews", "生成预览图"
        DONE = "done", "完成"

    period = models.ForeignKey("offers.OfferPeriod", on_delete=models.PROTECT, null=True, blank=True)
    period_end = models.DateField("生成时有效结束日期", null=True, blank=True)
    week_start = models.DateField("期（第一周的周一）")
    # The villages and RMs the deck covers, comma-separated (system design 5.8). Blank village: every
    # village (made by someone who sees them all); blank RM: every RM; 未分配: stores without one.
    village_id = models.CharField("Village", max_length=100, blank=True)
    retail_manager = models.CharField("RM", max_length=500, blank=True)
    template = models.CharField("模板", max_length=100)  # the template's name when the deck was made
    template_version = models.CharField("模板版本", max_length=16)
    file = models.CharField("文件", max_length=255)  # relative to MEDIA_ROOT
    slide_count = models.PositiveIntegerField("页数")
    skipped = models.JSONField("未出 POP 的店铺", default=list, blank=True)
    source_template = models.ForeignKey(
        PopTemplate, on_delete=models.SET_NULL, null=True, blank=True, related_name="+", verbose_name="用的模板"
    )
    stage = models.CharField("阶段", max_length=16, choices=Stage.choices, default=Stage.DONE)
    laid_out = models.PositiveIntegerField("已排版页数", default=0)
    previews_done = models.PositiveIntegerField("已生成预览图", default=0)
    preview_note = models.CharField("预览图说明", max_length=300, blank=True)  # why there are none
    file_ready_at = models.DateTimeField("PPT 生成时间", null=True, blank=True)  # from then on it can be downloaded
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+", verbose_name="生成人"
    )
    created_at = models.DateTimeField("生成时间", default=timezone.now)

    class Meta:
        verbose_name = "POP 生成记录"
        verbose_name_plural = "POP 生成记录"
        ordering = ["-created_at"]
        default_permissions = ("view",)
        permissions = [("generate_pop", "可以生成和下载 POP")]

    def __str__(self):
        return f"{self.week_start} {self.village_id or '全部园区'} {self.slide_count} 页"

    @property
    def villages(self):
        return tuple(village for village in self.village_id.split(",") if village)

    @property
    def rms(self):
        # Decks made before RMs could be ticked several at a time wrote "__unassigned__" for 未分配.
        return tuple("未分配" if rm == "__unassigned__" else rm for rm in self.retail_manager.split(",") if rm)

    @property
    def file_ready(self):
        return self.file_ready_at is not None

    @property
    def preview_dir(self):
        return Path(settings.MEDIA_ROOT) / "pop" / "previews" / f"job-{self.pk}"


class PopJobItem(models.Model):
    """One slide of a generated deck and the copy it carried (system design 5.8)."""

    job = models.ForeignKey(PopJob, on_delete=models.CASCADE, related_name="items")
    page = models.PositiveSmallIntegerField("第几页", default=0)  # 1-based; its preview is <page>.jpg
    offer = models.ForeignKey(Offer, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    lease_id = models.CharField("LeaseID", max_length=32)
    brand_name = models.CharField("品牌", max_length=200)
    text_cn = models.TextField("中文")
    text_en = models.TextField("英文")
    cn_pt = models.PositiveSmallIntegerField("中文字号")
    en_pt = models.PositiveSmallIntegerField("英文字号")
    overflow = models.BooleanField("最小字号仍放不下", default=False)
    itemized = models.BooleanField("按项排版", default=True)
    logo_missing = models.BooleanField("缺少 Logo", default=False)
    logo_percent = models.PositiveSmallIntegerField("本页 Logo 比例（%）", default=100)
    logo_width_cm = models.FloatField("Logo 宽（cm）", null=True, blank=True)
    logo_height_cm = models.FloatField("Logo 高（cm）", null=True, blank=True)
    logo_dpi = models.PositiveSmallIntegerField("Logo 打印分辨率（dpi）", null=True, blank=True)
    notes = models.JSONField("排版提示", default=list, blank=True)  # generator.page_checks: small, long, orphan, scope
    edited = models.BooleanField("用了 Edit POP", default=False)  # printed with the store's PopEdit, not the Master Offer

    class Meta:
        verbose_name = "POP 页面"
        verbose_name_plural = "POP 页面"
        ordering = ["job", "id"]
        default_permissions = ("view",)

    @property
    def logo_low_res(self):
        """The logo file is too coarse for the size it printed at: a sharper one should be uploaded."""
        return bool(self.logo_dpi) and self.logo_dpi < settings.POP_LOGO_MIN_DPI

    @property
    def changed(self):
        """The offer changed after the deck was made, so a printed POP is out of date."""
        offer = self.offer
        return (
            offer is None
            or not offer.promote
            or (offer.master_cn, offer.master_en) != (self.text_cn, self.text_en)
        )


class PopUpload(Task):
    """A template upload being read in the background (system design 8.1): the file waits in
    MEDIA_ROOT/pop/uploads/ until it has been checked and kept with its template(s)."""

    class Stage(models.TextChoices):
        UPLOADED = "uploaded", "上传"
        READING = "reading", "读取样张"
        TESTING = "testing", "试生成"
        PREVIEWS = "previews", "生成预览图"
        DONE = "done", "完成"

    name = models.CharField("模板名称", max_length=100)
    page = models.PositiveSmallIntegerField("样张页", null=True, blank=True)
    file = models.CharField("上传的文件", max_length=255, blank=True)  # relative to MEDIA_ROOT; removed when done
    stage = models.CharField("阶段", max_length=16, choices=Stage.choices, default=Stage.UPLOADED)
    designs = models.PositiveSmallIntegerField("设计套数", default=1)
    designs_done = models.PositiveSmallIntegerField("已读取套数", default=0)
    templates = models.JSONField("得到的模板", default=list, blank=True)  # [PopTemplate pk, ...]
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+", verbose_name="上传人"
    )
    created_at = models.DateTimeField("上传时间", default=timezone.now)

    class Meta:
        verbose_name = "POP 模板上传"
        verbose_name_plural = "POP 模板上传"
        ordering = ["-created_at"]
        default_permissions = ()


class PopLogoEdit(models.Model):
    """One page's proportional adjustment, independent of copy and the brand library."""

    period = models.ForeignKey("offers.OfferPeriod", on_delete=models.CASCADE)
    template = models.ForeignKey(PopTemplate, on_delete=models.CASCADE)
    lease_id = models.CharField("LeaseID", max_length=32)
    percent = models.PositiveSmallIntegerField("本页 Logo 比例（%）", validators=[MinValueValidator(50), MaxValueValidator(200)])

    class Meta:
        constraints = [models.UniqueConstraint(fields=["period", "template", "lease_id"], name="unique_pop_page_logo_size")]
        default_permissions = ()


class PopEdit(models.Model):
    """Edit POP (Cassandra's v11 design 6.5, system design 8.2): one store's POP page for one period, its
    brand name and copy changed for the POP only. The Master Offer and Offer Strength Review keep the
    confirmed offer; generating uses this instead (PopEdit > Master Offer). `master_*` is the Master
    Offer when the edit was saved: when it changes later, the POP page says so."""

    period = models.ForeignKey("offers.OfferPeriod", on_delete=models.PROTECT, null=True, blank=True)
    week_start = models.DateField("期")
    lease_id = models.CharField("LeaseID", max_length=32)
    brand_name = models.CharField("POP 上的品牌名", max_length=200, blank=True)  # printed only when there is no logo
    text_cn = models.TextField("POP 中文")
    text_en = models.TextField("POP 英文")
    master_cn = models.TextField("保存时的 Master Offer 中文", blank=True)
    master_en = models.TextField("保存时的 Master Offer 英文", blank=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+", verbose_name="修改人"
    )
    updated_at = models.DateTimeField("修改时间", default=timezone.now)

    class Meta:
        verbose_name = "POP 单独修改"
        verbose_name_plural = "POP 单独修改"
        constraints = [models.UniqueConstraint(fields=["period", "lease_id"], name="one_pop_edit_per_store_and_period")]
        default_permissions = ("view",)

    def master_changed(self, offer):
        """The confirmed offer changed after this edit was saved."""
        return offer is not None and (offer.master_cn, offer.master_en) != (self.master_cn, self.master_en)
