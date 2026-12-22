"""POP templates (system design 8.1): uploaded by Retail users on the POP page (or in the admin),
checked on the way in and usable right away; disabled ones can't be picked any more. Uploading,
previewing, disabling and enabling are written to the audit log."""

import hashlib
import io
import logging
import shutil
import tempfile
import uuid
import zipfile
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from apps.audit.events import AuditWriteError, record_event
from apps.audit.models import AuditLog
from apps.pop import area, layout, learn, relayout, render, review, tasks, validation, composition, delivery, logo_contrast
from apps.pop.errors import PopError
from apps.pop.generator import CHECK_LABELS, build_deck, prepare_logo_background, template_sample
from apps.pop.models import PopTemplate, PopTemplateFeedback, PopUpload, TaskStatus
from apps.pop.preview import CASES, trials, apply_winners
from apps.pop.preview import pages as preview_pages

log = logging.getLogger(__name__)
# The sample page, then the trial pages: the sample's own copy and the hard cases.
PREVIEW_NAMES = ("sample", *(str(number) for number in range(1, len(CASES) + 2)))
TRIAL_LABELS = {"overflow": gettext_lazy("Doesn't fit even at the smallest size"), **CHECK_LABELS,
                "broken": gettext_lazy("A line breaks in the preview")}
# The trial pages (preview.CASES), named in the page's language; stored by their Chinese names.
CASE_NAMES = {
    "单个短折扣": gettext_lazy("One short discount"), "范围加三档": gettext_lazy("A scope and three tiers"),
    "五档并列": gettext_lazy("Five tiers"), "长短不一": gettext_lazy("Items of different lengths"),
    "括号限定": gettext_lazy("A bracketed scope"), "总述加范围": gettext_lazy("A heading and a scope"),
    "一项很长的赠品": gettext_lazy("One very long gift"),
}


def case_name(case):
    return CASE_NAMES.get(case, case)
COPY_WIDTH_MIN_CM = 4.0  # what the trial page accepts
STEPS = ("small", "normal", "large")  # 文字大小, Logo 大小
FIX_STEP_CM, NARROW_STEP_CM = 1.0, 1.5  # 帮我改: the frame moves this much a click

COLOURS = {"000000": gettext_lazy("black"), "FFFFFF": gettext_lazy("white")}
MAX_UNPACKED_MB, MAX_PARTS = 500, 5000  # a small upload can unpack into far more: refuse that


def available():
    return list(PopTemplate.objects.filter(is_active=True).select_related("uploaded_by"))


def get(slug):
    template = PopTemplate.objects.filter(pk=slug, is_active=True).first() if str(slug).isdigit() else None
    if template is None:
        raise PopError("这个 POP 模板不存在或已停用，请重新选择")
    return template


def check(data, page=None, excluded=(), progress=None):
    """(summary, learned) for template bytes. The sample page is page `page`, or the first that
    works. When its design (its background) has at least learn.MIN_PAGES finished pages in the
    file, the layout is learned from them (pages in `excluded` left out) and each is re-laid to
    see how close it comes; else `learned` is empty and the sample page alone decides. A test
    deck is made either way: whatever generating would trip over shows up at upload; progress
    ("testing") is called before it. Raises PopError saying what to fix."""
    if len(data) > settings.POP_TEMPLATE_MAX_MB * 1024 * 1024:
        raise PopError(f"模板文件超过 {settings.POP_TEMPLATE_MAX_MB} MB")
    _check_package(data)
    prs = layout.open_presentation(io.BytesIO(data))
    sample = layout.inspect(prs, page)
    group = learn.group_of(prs, sample.page)
    learned = learn.learn(prs, group, excluded) or {}
    if learned:
        learned["group"] = group
        learned["deviations"] = relayout.compare(io.BytesIO(data), learned["pages"], sample.page, learned)
    if progress:
        progress("testing")
    build_deck(io.BytesIO(data), preview_pages()[:2], io.BytesIO(), sample.page, learned or None)
    summary = (learn.apply(sample, learned) if learned else sample).summary()
    readable = [number for number, problem in layout.survey(prs) if not problem]
    summary["other_pages"] = [number for number in readable if number != sample.page and number not in group]
    summary["learned_from"] = learned.get("pages", [])
    return summary, learned


def designs(data):
    """The first readable page of each design in template bytes, in page order."""
    prs = layout.open_presentation(io.BytesIO(data))
    readable = {number for number, problem in layout.survey(prs) if not problem}
    return [min(set(group) & readable) for group in learn.design_groups(prs) if set(group) & readable]


def _check_package(data):
    """A .pptx is a zip: refuse one that unpacks into an unreasonable amount (a zip bomb)."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as package:
            parts = package.infolist()
    except zipfile.BadZipFile:
        raise PopError("文件打不开：请上传 PowerPoint 的 .pptx 文件") from None
    if len(parts) > MAX_PARTS or sum(part.file_size for part in parts) > MAX_UNPACKED_MB * 1024 * 1024:
        raise PopError("模板文件解压后太大，请检查文件")


def add(data, name, user=None, activate=False, page=None, progress=None):
    """A template from uploaded bytes: enabled right away with `activate` (the bundled template, the
    admin), else waiting for its trial check (system design 8.1)."""
    template = PopTemplate(name=name, is_active=activate, page=page)
    if activate:
        template.confirmed_at, template.confirmed_by = timezone.now(), user
    return store(template, data, user, progress)


def add_all(data, name, user=None, activate=False):
    """One template per design in the file (a file may hold several, e.g. Retail's collection of
    campaign designs): each learned from its own finished pages, or read from its one page."""
    starts = designs(data)
    if len(starts) <= 1:
        return [add(data, name, user, activate)]
    return [add(data, f"{name}（第 {page} 页的设计）", user, activate, page) for page in starts]


def store(template, data, user=None, progress=None):
    """Check the file, then keep it with the template record. The file is never changed afterwards."""
    summary, learned = check(data, template.page, template.excluded_pages, progress)
    digest = hashlib.sha256(data).hexdigest()
    template.version, template.summary, template.uploaded_by = digest[:8], summary, user
    template.learned, template.page = learned, template.page or summary["page"]
    template.file.save(f"{digest[:8]}.pptx", ContentFile(data), save=False)
    try:
        with transaction.atomic():
            template.save()
            _audit("pop_template_upload", template, user, sha256=digest)
    except Exception:
        template.file.delete(save=False)
        raise
    return template


def reread(template, user=None):
    """Read a stored template again (after the reading rules changed): its sample page, and what
    its finished pages teach."""
    template.summary, template.learned = check(template.path.read_bytes(), template.page, template.excluded_pages)
    with transaction.atomic():
        template.save(update_fields=["summary", "learned"])
        _audit("pop_template_reread", template, user)
    start_previews(template, again=True)
    return template


def relearn(template, excluded, user=None):
    """Learn again without the pages in `excluded` (pages that don't follow the design). With
    fewer than learn.MIN_PAGES left, the sample page alone decides."""
    group = (template.learned or {}).get("group") or learn.group_of(layout.open_presentation(template.path), template.page)
    template.excluded_pages = sorted({int(page) for page in excluded} & set(group))
    template.summary, template.learned = check(template.path.read_bytes(), template.page, template.excluded_pages)
    with transaction.atomic():
        template.save(update_fields=["summary", "learned", "excluded_pages"])
        _audit("pop_template_relearn", template, user, excluded=template.excluded_pages)
    start_previews(template, again=True)  # the test pages follow what was learned
    return template


def comparison(template, user=None):
    """The comparison deck as bytes: each finished page next to its re-layout. Written to the
    audit log first: no audit record, no file."""
    learned = template.learned
    out = io.BytesIO()
    relayout.compare(template.path, learned["pages"], template.page, learned, out)
    content = out.getvalue()
    record_event(
        AuditLog.Category.EXPORT, "pop_template_comparison", user=user, object_type="pop_template", object_id=template.pk,
        detail={"name": template.name, "version": template.version, "pages": learned["pages"],
                "sha256": hashlib.sha256(content).hexdigest()},
    )
    return content


def set_active(template, active, user=None):
    with transaction.atomic():
        template.is_active = active
        if active and template.confirmed_at is None:  # an admin enabling it confirms it
            template.confirmed_at, template.confirmed_by = timezone.now(), user
        template.save(update_fields=["is_active", "confirmed_at", "confirmed_by"])
        _audit("pop_template_enable" if active else "pop_template_disable", template, user)


# --- the trial check (system design 8.1) ----------------------------------------------------------

def pending_for(user):
    """Templates waiting for their trial check that `user` may confirm, newest first."""
    waiting = PopTemplate.objects.filter(confirmed_at__isnull=True, is_active=False).order_by("-uploaded_at")
    return list(waiting if user.has_perm("pop.change_poptemplate") else waiting.filter(uploaded_by=user))


def confirm(template, user=None):
    """Enable a readable template; the trial preview is advice, not a prerequisite."""
    with transaction.atomic():
        template.refresh_from_db(from_queryset=PopTemplate.objects.select_for_update())
        if not template.pending:
            return
        if not frame(template, defaults(template)):
            raise PopError(_("The template's copy area could not be read."))
        detail = {"adjust": template.adjust, "preview_status": template.preview_status}
        warnings = []
        # Old rows may remain visible while the new settings are being checked. Do not
        # treat those as results of the configuration the user is enabling.
        if template.preview_status == "ready":
            for row in template.trial or []:
                notes = [key for key in row.get("notes", []) if key == "overflow" or
                         (key == "broken" and row.get("preview_checked"))]
                if notes:
                    warnings.append({"page": row.get("page"), "notes": notes})
        if warnings:
            detail["accepted_trial_warnings"] = warnings
        template.is_active, template.confirmed_at, template.confirmed_by = True, timezone.now(), user
        template.save(update_fields=["is_active", "confirmed_at", "confirmed_by"])
        _audit("pop_template_confirm", template, user, **detail)


def discard(template, user=None):
    """Drop a template that was never confirmed (no deck was made with it): record and file."""
    if not template.pending:
        raise PopError("这个模板已经确认启用过，不能放弃；不再使用请停用")
    folder = template.preview_dir
    with transaction.atomic():
        _audit("pop_template_discard", template, user)
        template.delete()
    template.file.delete(save=False)
    shutil.rmtree(folder, ignore_errors=True)


def set_adjust(template, top_cm=None, bottom_cm=None, copy_width_cm=None, text=None, logo=None, user=None, *, logo_color=None):
    """The trial page's settings (system design 8.1): the area (cm; empty: as measured) and the text
    and logo steps. The trial is drawn and checked again when they change. Returns whether they did."""
    read = defaults(template)
    page_width, page_height = read["page_size"]
    adjust = {}
    if top_cm or bottom_cm:
        top, bottom = top_cm or read["area"]["top_cm"], bottom_cm or read["area"]["bottom_cm"]
        if not 0 <= top < bottom <= page_height:
            raise PopError(f"文案区要在页面以内（0 到 {page_height:g} cm），上边在下边上面")
        if bottom - top < layout.MIN_ROOM_CM:
            raise PopError(f"文案区至少要 {layout.MIN_ROOM_CM:g} cm 高，放得下 Logo 和文案")
        if top_cm:
            adjust["top_cm"] = round(float(top_cm), 1)
        if bottom_cm:
            adjust["bottom_cm"] = round(float(bottom_cm), 1)
    if copy_width_cm:
        if copy_width_cm < COPY_WIDTH_MIN_CM or (page_width and copy_width_cm > page_width):
            raise PopError(f"文案区宽度要在 {COPY_WIDTH_MIN_CM:g} cm 到页面宽度 {page_width:g} cm 之间")
        adjust["copy_width_cm"] = round(float(copy_width_cm), 1)
    for key, value in (("text", text), ("logo", logo)):
        if value and value not in STEPS:
            raise PopError("文字大小、Logo 大小只有小、标准、大三档")
        if value and value != "normal":
            adjust[key] = value
    if logo_color is not None and logo_color not in logo_contrast.MODES:
        raise PopError(_("Choose Automatic, White or Black for the logo colour."))
    color = (template.adjust or {}).get("logo_color") if logo_color is None else logo_color
    if color in logo_contrast.MANUAL:
        adjust["logo_color"] = color
    if adjust == (template.adjust or {}):
        return False
    with transaction.atomic():
        template.adjust = adjust
        template.save(update_fields=["adjust"])
        _audit("pop_template_adjust", template, user, adjust=adjust)
    start_previews(template, again=True)
    return True


FIXES = {  # 帮我改: what the model's suggested change does (review.FIXES says it in words), in the page's language
    "move_top_down": gettext_lazy("move the box's top down"),
    "move_bottom_up": gettext_lazy("move the box's bottom up"),
    "narrower": gettext_lazy("make the box narrower"),
    "text_smaller": gettext_lazy("text one step smaller"),
    "text_larger": gettext_lazy("text one step larger"),
    "logo_smaller": gettext_lazy("logo one step smaller"),
    "logo_larger": gettext_lazy("logo one step larger"),
}


def apply_fix(template, fix, user=None):
    """One step of a suggested change, from the settings now in force; then checked again."""
    if fix not in FIXES:
        raise PopError("不认识的改法")
    now = defaults(template)["area"]
    settings_now = {"top_cm": template.adjust.get("top_cm"), "bottom_cm": template.adjust.get("bottom_cm"),
                    "copy_width_cm": template.adjust.get("copy_width_cm"),
                    "text": template.adjust.get("text", "normal"), "logo": template.adjust.get("logo", "normal")}
    if fix == "move_top_down":
        settings_now["top_cm"] = now["top_cm"] + FIX_STEP_CM
    elif fix == "move_bottom_up":
        settings_now["bottom_cm"] = now["bottom_cm"] - FIX_STEP_CM
    elif fix == "narrower":
        settings_now["copy_width_cm"] = max(COPY_WIDTH_MIN_CM, now["copy_width_cm"] - NARROW_STEP_CM)
    else:
        key, way = fix.split("_")
        index = STEPS.index(settings_now[key]) + (1 if way == "larger" else -1)
        settings_now[key] = STEPS[max(0, min(len(STEPS) - 1, index))]
    return set_adjust(template, user=user, **settings_now)


def add_feedback(template, note="", user=None):
    """「反馈给管理员」: a design the trial page can't get right, with the settings of the moment."""
    with transaction.atomic():
        feedback = PopTemplateFeedback.objects.create(template=template, note=note.strip()[:1000], adjust=template.adjust or {},
                                                      created_by=user)
        _audit("pop_template_feedback", template, user, note=feedback.note, adjust=feedback.adjust)
    return feedback


def defaults(template):
    """What the template does: as read (the copy box width, Retail's widest line, the limits logo +
    copy stay within, cm from the top of the page), the area measured on its picture (auto), and
    the area in force now with the trial page's settings (area: top, bottom, width; text; logo)."""
    sample = template_sample(layout.open_presentation(template.path), template.page, template.learned or None)
    auto = (template.summary or {}).get("auto_area") or {}
    adjust = template.layout_adjust
    top, bottom = round(sample.top_limit, 1), round(sample.bottom_limit, 1)
    return {
        "copy_width_cm": round(sample.copy_width, 1), "line_cm": round(sample.spec.line_cm, 1),
        "page_size": [round(sample.page_width, 2), round(sample.page_height, 2)],
        "column_x": sample.column_x, "limits": [top, bottom], "logo": sample.logo.visible.rounded(),
        "auto": {"top_cm": auto.get("top_cm") or top, "bottom_cm": auto.get("bottom_cm") or bottom,
                 "copy_width_cm": round(sample.copy_width, 1)},
        "area": {"top_cm": adjust.get("top_cm") or top, "bottom_cm": adjust.get("bottom_cm") or bottom,
                 "copy_width_cm": min(adjust.get("copy_width_cm") or sample.copy_width, sample.copy_width)},
        "text": (template.adjust or {}).get("text", "normal"), "logo_step": (template.adjust or {}).get("logo", "normal"),
        "logo_color": (template.adjust or {}).get("logo_color", "auto"),
    }


def frame(template, read):
    """Where the trial page draws the area on the sample picture, as shares of the page (%), with the
    sample logo and Retail's widest line."""
    width, height = read["page_size"]
    if not (width and height):
        return {}
    copy, top, bottom = read["area"]["copy_width_cm"], read["area"]["top_cm"], read["area"]["bottom_cm"]
    line = min(read["line_cm"] or copy, copy)
    left, logo_top, logo_width, logo_height = read["logo"]

    def box(x, y, w, h):
        return {"left": round(100 * x / width, 2), "top": round(100 * y / height, 2),
                "width": round(100 * w / width, 2), "height": round(100 * h / height, 2)}

    return {
        "logo": box(left, logo_top, logo_width, logo_height),
        "copy": box(read["column_x"] - copy / 2, top, copy, bottom - top),
        "line": box(read["column_x"] - line / 2, top, line, bottom - top),
        "copy_cm": round(copy, 1), "line_cm": round(line, 1), "top_cm": round(top, 1), "bottom_cm": round(bottom, 1),
    }


def trial_rows(cases, results, texts=None):
    """What the trial check keeps for each trial page: what it is about, sizes, the page checks and,
    with the preview's text (render.render's texts), the lines the preview broke."""
    rows = []
    for number, (trial, result) in enumerate(zip(cases, results), start=1):
        shown = texts.get(number) if texts else None
        broken = render.broken_lines(result.cn_lines, shown) if shown is not None else []
        actual = validation.check_rendered(result.plan,shown) if shown is not None and result.plan else []
        geometry_failed=any(key.startswith(("render-bounds","render-visible-bounds","render-overlap")) for key in actual)
        if actual and not broken:
            broken=[result.plan["lines"][int(key.split(":")[1])]["text"] for key in actual if key.startswith("render-line:")]
            if not broken:broken=["实际渲染结构与计划不一致"]
        keys = (["overflow"] if result.overflow or geometry_failed else []) + list(result.notes) + (["broken"] if broken else [])
        rows.append({
            "page": number, "case": trial.case, "cn": trial.cn, "en": trial.en, "logo": trial.logo,
            "sizes": [size for _, size, _ in result.sizes],
            "notes": keys, "labels": [str(TRIAL_LABELS[key]) for key in keys if key in TRIAL_LABELS], "broken": broken,
            "preview_checked": shown is not None, "candidate_id": result.plan.get("candidate_id",""),
            "candidate_rank": result.plan.get("rank",0),
            "logo_color": result.plan.get("logo_color"), "logo_color_reason": result.plan.get("logo_color_reason"),
        })
    return rows


def verdict(template):
    """The one line on top of the trial page (system design 8.1): checking, ok (可以启用) or adjust
    (建议先调整), with the reasons: what the model says needs changing (with its fix), pages whose
    copy doesn't fit or that the preview breaks; softer notes beside."""
    if template.preview_status in ("", "pending"):
        return {"state": "checking", "reasons": [], "notes": []}
    if template.preview_status == "failed":
        return {"state": "failed", "reasons": [], "notes": []}
    reasons, notes = [], []
    for row in template.trial or []:
        page = {"page": row["page"], "case": case_name(row["case"])}
        if "overflow" in row["notes"]:
            reasons.append({"page": row["page"], "text": _("Page %(page)s (%(case)s) doesn't fit even at the smallest size") % page, "fix": ""})
        if "broken" in row["notes"]:
            reasons.append({"page": row["page"], "text": _("Page %(page)s (%(case)s): a line breaks in the preview") % page, "fix": ""})
        if "small" in row["notes"]:
            notes.append(_("page %(page)s (%(case)s) has a lot of copy and is at the smallest size") % page)
    for problem in (template.review or {}).get("problems") or []:
        where = _("Sample page") if problem["page"] == 0 else _("Page %(page)s") % {"page": problem["page"]}
        place = _("%(place)s, ") % {"place": problem["where"]} if problem.get("where") else ""
        text = _("%(where)s: %(problem)s") % {"where": where, "problem": place + problem["problem"]}
        if problem["level"] == "需要改":
            fix = problem.get("fix") if problem.get("fix") in FIXES else ""
            reasons.append({"page": problem["page"], "text": text, "fix": fix, "fix_label": str(FIXES.get(fix, ""))})
        else:
            notes.append(text)
    return {"state": "adjust" if reasons else "ok", "reasons": reasons, "notes": notes}


def _audit(event_type, template, user, **extra):
    record_event(
        AuditLog.Category.ADMIN, event_type, user=user, object_type="pop_template", object_id=template.pk,
        detail={"name": template.name, "version": template.version, "active": template.is_active, **extra},
    )


def preview(template, user=None):
    """The template's test deck (preview.PAGES) as bytes, written to the audit log first: no
    audit record, no file."""
    out = io.BytesIO()
    cases = trials(layout.inspect(layout.open_presentation(template.path), template.page))
    usable=template.preview_status=="ready" and (template.summary or {}).get("layout_policy")==composition.policy_fingerprint() and (template.summary or {}).get("trial_adjust")==template.layout_adjust
    cases=apply_winners(cases,template.trial,usable)
    background = trial_background(template, template.layout_adjust, prepare=True)
    build_deck(template.path, [trial.page for trial in cases], out, template.page, template.learned or None,
               adjust=template.layout_adjust, logo_background=background)
    content = out.getvalue()
    record_event(
        AuditLog.Category.EXPORT, "pop_template_preview", user=user, object_type="pop_template", object_id=template.pk,
        detail={"name": template.name, "version": template.version, "sha256": hashlib.sha256(content).hexdigest()},
    )
    return content


def describe(summary):
    """What was read from the sample page, as (label, text) rows for people."""
    if "logo" not in summary:  # read with older rules
        return [(_("Sample page"), _("Needs reading again with the new rules: ask the administrator to select it in the admin's POP templates and use “重新读取样张”"))]
    cn, en, logo = summary["cn"], summary["en"], summary["logo"]

    def text(style):
        weight = _(", bold") if style["bold"] else ""
        return _("%(font)s %(size)spt%(bold)s, colour %(color)s") % {"font": style["font"], "size": f"{style['size_pt']:g}", "bold": weight, "color": style["color"]}

    width, height = logo["visible"][2:]
    top, bottom = summary["limits"]
    found = _("found by itself") if summary["found"] else _("named LOGO / 文案")
    rows = [
        (_("Sample page"), _("page %(page)s (%(found)s)") % {"page": summary["page"], "found": found}),
        (_("Sample logo"), _("“%(name)s” %(kind)s, visible part %(width)s × %(height)s cm") % {
            "name": logo["name"], "kind": logo["kind"], "width": f"{width:g}", "height": f"{height:g}"}),
        (_("Logo size"), _("area %(area)s cm²: every brand's logo is scaled to this area; at most %(w)s cm wide and %(h)s cm high") % {
            "area": f"{logo['area_cm2']:g}", "w": f"{logo['max'][0]:g}", "h": f"{logo['max'][1]:g}"}),
        (_("Logo colour"), f"{COLOURS.get(logo['color'], logo['color'])} ({logo['color_source']})"),
        (_("Position"), _("logo and copy are centred at %(centre)s of the page height, within %(top)s–%(bottom)s cm") % {
            "centre": f"{summary['centre']:.0%}", "top": f"{top:g}", "bottom": f"{bottom:g}"}),
        (_("Copy width"), _("%(width)s cm; %(gap)s cm between logo and copy") % {"width": f"{summary['copy_width']:g}", "gap": f"{summary['gap_cm']:g}"}),
        (_("Chinese (body)"), text(cn)),
        (_("English (body)"), text(en)),
    ]
    if summary.get("levels"):
        rows.append((_("Font size levels"), describe_levels(summary["levels"])))
    if summary.get("learned_from"):
        pages = _(", ").join(str(number) for number in summary["learned_from"])
        rows.insert(1, (_("Learned from"), _("finished pages %(pages)s: logo size and position, size levels and spacing are their middle values") % {"pages": pages}))
    if summary.get("other_pages"):
        pages = _(", ").join(str(number) for number in summary["other_pages"])
        rows.append((_("Other usable pages"), _("pages %(pages)s can be templates too: upload the file again with that number as the sample page") % {"pages": pages}))
    return rows


def describe_levels(levels):
    """主标题 115 / 24pt（正文的 1.74 倍） · 小标题 — · 正文 66 / 24pt"""
    parts = []
    for key, label in (("hero", _("Headline")), ("heading", _("Subheading")), ("body", _("Body"))):
        level = levels.get(key)
        if not level:
            parts.append(_("%(label)s as body") % {"label": label} if key != "body" else f"{label} —")
            continue
        sizes = f"{level['cn_pt']:g}" + (f" / {level['en_pt']:g}" if level.get("en_pt") else "") + "pt"
        share = _(" (%(ratio)s × body)") % {"ratio": f"{level['ratio']:g}"} if key != "body" and level["ratio"] != 1 else ""
        parts.append(f"{label} {sizes}{share}")
    return " · ".join(parts)


def describe_deviations(template):
    """The re-laid finished pages, one row each: how far the template's layout is from the page."""
    learned = template.learned or {}
    rows = []
    for row in learned.get("deviations", []):
        area = row["logo_area"]
        rows.append({
            "page": row["page"],
            "logo_area": "—" if area is None else f"{area:+.0%}",
            "size": f"{row['size']:.0%}",
            "position": f"{row['position_cm']:+.1f} cm",
            "flag": row["flag"],
            "notes": row["notes"],
        })
    for page in template.excluded_pages:
        rows.append({"page": page, "excluded": True})
    return sorted(rows, key=lambda row: row["page"])


# --- uploading in the background (system design 8.1): upload, read, test, previews -----------------

def start_upload(data, name, page, user):
    """Keep the uploaded file and read it in the background. Returns the PopUpload to follow."""
    relative = f"pop/uploads/{uuid.uuid4().hex}.pptx"
    path = Path(settings.MEDIA_ROOT) / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    upload = PopUpload.objects.create(
        name=name, page=page, file=relative, created_by=user, status=TaskStatus.RUNNING, heartbeat_at=timezone.now(),
    )
    tasks.start(read_upload, upload.pk)
    return upload


def read_upload(upload_id):
    """Read the sample page(s) and test-generate (each design of the file becomes a template, usable
    right away), then draw the previews. A template is on the POP page as soon as it is read."""
    upload = PopUpload.objects.select_related("created_by").get(pk=upload_id)
    path = Path(settings.MEDIA_ROOT) / upload.file
    made = []
    preview_stamps={}
    with tasks.heartbeat(PopUpload, upload.pk):
        try:
            data = path.read_bytes()
            tasks.report(PopUpload, upload.pk, stage=PopUpload.Stage.READING)
            _check_package(data)
            starts = [upload.page] if upload.page else designs(data)
            starts = starts if len(starts) > 1 else [upload.page]
            tasks.report(PopUpload, upload.pk, designs=len(starts))
            for index, page in enumerate(starts):
                name = upload.name if len(starts) == 1 else f"{upload.name}（第 {page} 页的设计）"
                tasks.report(PopUpload, upload.pk, stage=PopUpload.Stage.READING, designs_done=index)
                template = add(data, name, upload.created_by, page=page,
                               progress=lambda _: tasks.report(PopUpload, upload.pk, stage=PopUpload.Stage.TESTING))
                made.append(template.pk)
                # Its previews follow below: the trial page (open from now on) must not draw them too.
                stamp=timezone.now()
                preview_stamps[template.pk]=stamp
                PopTemplate.objects.filter(pk=template.pk).update(preview_status="pending", preview_at=stamp)
                tasks.report(PopUpload, upload.pk, templates=made, designs_done=index + 1)
        except Exception as exc:
            if isinstance(exc, PopError):
                message = str(exc)
            elif isinstance(exc, AuditWriteError):
                message = "审计记录写入失败，模板没有上传，请稍后再试"
            else:
                log.exception("Reading POP template upload %s failed", upload.pk)
                message = "读取模板失败，请检查文件后重新上传"
            if made:
                message += f"（前 {len(made)} 套设计已上传）"
            upload.templates = made
            upload.save(update_fields=["templates"])
            tasks.finish(upload, TaskStatus.FAILED, message)
            return
        finally:
            path.unlink(missing_ok=True)
        tasks.report(PopUpload, upload.pk, stage=PopUpload.Stage.PREVIEWS)
        for template in PopTemplate.objects.filter(pk__in=made):
            render_previews(template,request_stamp=preview_stamps.get(template.pk))
    upload.stage, upload.templates = PopUpload.Stage.DONE, made
    upload.save(update_fields=["stage", "templates"])
    tasks.finish(upload)


def upload_progress(upload):
    """The upload's stages for the page: done, now, or still to come."""
    stages = [choice for choice in PopUpload.Stage if choice != PopUpload.Stage.DONE]
    reached = stages.index(upload.stage) if upload.stage in stages else len(stages)
    design = f"（第 {min(upload.designs_done + 1, upload.designs)}/{upload.designs} 套设计）" if upload.designs > 1 else ""

    def state(index):
        if upload.status == TaskStatus.DONE or index < reached:
            return "done"
        if index == reached:
            return "now" if upload.status == TaskStatus.RUNNING else "failed"
        return "todo"

    return {
        "id": upload.pk,
        "status": upload.status,
        "stage": upload.stage,
        "stages": [
            {"key": stage.value, "state": state(index),
             "label": stage.label + (design if stage in (PopUpload.Stage.READING, PopUpload.Stage.TESTING) else "")}
            for index, stage in enumerate(stages)
        ],
        "templates": upload.templates,
        "error": upload.error,
    }


# --- preview pictures of a template ---------------------------------------------------------------

def start_previews(template, again=False, trial=False):
    """Draw the template's previews (and its trial check) in the background, unless they are there
    or being drawn (a draw that has been going on far too long is taken as cut off). With `trial`
    (its trial page opened), a template from before the trial check, or from before the area was
    measured on its picture (v0.39), gets its trial and the model's look too. Returns whether it started."""
    policy_changed = template.preview_status=="ready" and (template.summary or {}).get("layout_policy")!=composition.policy_fingerprint()
    renderer_added = template.preview_status=="unavailable" and render.available()
    stale = timezone.now() - timedelta(seconds=3 * settings.POP_RENDER_TIMEOUT)
    todo = PopTemplate.objects.filter(pk=template.pk)
    if not again:
        missing = Q(preview_status__in=["", "pending"])
        if policy_changed or renderer_added:
            missing |= Q(pk=template.pk)
        if trial:
            missing |= Q(preview_status="ready", trial=[]) | (Q(preview_status="ready") & ~Q(summary__has_key="auto_area"))
        todo = todo.filter(missing).exclude(preview_status="pending", preview_at__gt=stale)
    stamp=timezone.now()
    if not todo.update(preview_status="pending", preview_note="", preview_at=stamp):
        return False
    template.preview_status = "pending"
    template.preview_at=stamp
    # Automatic code/renderer refresh is render-only; old advisory reviews are invalidated,
    # not silently reused or automatically requested for a different layout.
    tasks.start(_render_previews_by_pk, template.pk, again or not (policy_changed or renderer_added),stamp)
    return True


def _render_previews_by_pk(pk, review_model=True, request_stamp=None):
    render_previews(PopTemplate.objects.get(pk=pk),review_model=review_model,request_stamp=request_stamp)


def trial_background(template, adjust, *, prepare=False, snapshot=None):
    """The blank image belongs to the immutable sample, not to the last selected colour."""
    if adjust.get("logo_color") in logo_contrast.MANUAL:
        return None
    path = template.preview_dir / "blank.jpg"
    if snapshot is not None:
        try:
            shutil.copyfile(path, snapshot)
        except OSError:
            path = None  # an absent/replaced optional cache is not a preview failure
        else:
            path = snapshot
    background = logo_contrast.load_background(path)
    if background is None and prepare:
        return prepare_logo_background(template.path, template.page, template.learned,
                                       mode=adjust.get("logo_color", "auto"), snapshot=snapshot)
    return background


def render_previews(template, *, review_model=True, request_stamp=None):
    """Verify bounded trial candidates and publish only the latest requested configuration."""
    stamp=request_stamp or timezone.now()
    if request_stamp is None:
        PopTemplate.objects.filter(pk=template.pk).update(preview_status="pending",preview_note="",preview_at=stamp)
    elif not PopTemplate.objects.filter(pk=template.pk,preview_at=stamp).exists():
        return
    template.preview_at=stamp
    PopTemplate.objects.filter(pk=template.pk,preview_at=stamp).update(review={"status":"pending"})
    folder=template.preview_dir
    try:
        sample=layout.inspect(layout.open_presentation(template.path),template.page)
        with tempfile.TemporaryDirectory(prefix="pop-template-") as work:
            work=Path(work);deck=work/"test.pptx"
            available=render.available()
            if available:
                sample_pictures=render.render(template.path,work/"sample",pages=[template.page or 1])
                _measure_area(template,sample,sample_pictures[template.page or 1],persist=False)
            cases=trials(sample)
            adjust=template.layout_adjust
            if available:
                blank_snapshot = work / "blank.jpg"
                background = trial_background(template, adjust, prepare=True, snapshot=blank_snapshot)
                results,pages,texts=delivery.render_trial_candidates(template.path,[case.page for case in cases],deck,
                    template.page,template.learned or None,adjust,work,logo_background=background,blank_snapshot=blank_snapshot)
            else:
                results=build_deck(template.path,[case.page for case in cases],deck,template.page,template.learned or None,
                                   adjust=adjust,logo_background=trial_background(template, adjust))
                pages,texts={},None
            rows=trial_rows(cases,results,texts)
            summary={**(template.summary or {}),"layout_policy":composition.policy_fingerprint(),"trial_adjust":adjust}
            with transaction.atomic():
                current=PopTemplate.objects.select_for_update().get(pk=template.pk)
                if current.preview_at!=stamp or current.adjust!=template.adjust or current.learned!=template.learned:
                    return  # source/configuration changed while this attempt was rendering
                if available:
                    shutil.rmtree(folder,ignore_errors=True);folder.mkdir(parents=True,exist_ok=True)
                    for picture in sample_pictures.values():shutil.copyfile(picture,folder/"sample.jpg")
                    for number,picture in pages.items():shutil.copyfile(picture,folder/("blank.jpg" if number>len(cases) else f"{number}.jpg"))
                template.summary=summary;template.trial=rows
                template.preview_status="ready" if available else "unavailable"
                template.preview_note="" if available else render.unavailable_note()
                template.save(update_fields=["summary","trial","preview_status","preview_note"])
    except Exception as exc:
        log.exception("Previews of POP template %s failed",template.pk)
        note=str(exc) if isinstance(exc,render.RenderError) else "预览图生成失败，可以下载预览 PPT 查看"
        PopTemplate.objects.filter(pk=template.pk,preview_at=stamp).update(preview_status="failed",preview_note=note,review={"status":"off","note":"实际试排未完成"})
        return
    if available and review_model:
        review.run(template)
    else:
        PopTemplate.objects.filter(pk=template.pk,preview_at=stamp).update(review={"status":"off","note":"实际试排版本已更新，旧审美意见不沿用" if available else "这台服务器没有试排图，大模型无从检查"})


def _measure_area(template, sample, picture, *, persist=True):
    """summary.auto_area from the sample page's picture: clear of the background's artwork."""
    read = template_sample(layout.open_presentation(template.path), template.page, template.learned or None)
    copy_bottom = 2 * sample.centre_y - sample.logo.visible.top  # the sample copy's bottom (its centre line)
    found = area.measure(picture, (sample.page_width, sample.page_height), sample.column_x, sample.copy_width,
                         sample.logo.visible.top, copy_bottom, (read.top_limit, read.bottom_limit))
    summary = {**(template.summary or {}), "auto_area": found}
    if persist:
        PopTemplate.objects.filter(pk=template.pk).update(summary=summary)
    template.summary = summary


def start_review(template):
    """Ask the model again (after it failed, or to see what it says now)."""
    _save_review(template, {"status": "pending"})
    tasks.start(_review_by_pk, template.pk)


def _review_by_pk(pk):
    review.run(PopTemplate.objects.get(pk=pk))


def _save_trial(template, rows):
    PopTemplate.objects.filter(pk=template.pk).update(trial=rows)
    template.trial = rows


def _save_review(template, value):
    PopTemplate.objects.filter(pk=template.pk).update(review=value)
    template.review = value


def _previews_done(template, status, note):
    PopTemplate.objects.filter(pk=template.pk).update(preview_status=status, preview_note=note)
    template.preview_status, template.preview_note = status, note


def preview_picture(template, name):
    if name not in PREVIEW_NAMES:
        return None
    if name != "sample" and (template.preview_status != "ready" or
                            (template.summary or {}).get("trial_adjust") != template.layout_adjust or
                            (template.summary or {}).get("layout_policy") != composition.policy_fingerprint()):
        return None  # never attach the current version URL to a previous trial picture
    path = template.preview_dir / f"{name}.jpg"
    return path if path.is_file() else None
