"""Quick pictures of a template's trial pages while Retail drags the area on the trial page (system
design 8.1, v0.39): the template's background alone (blank.jpg, drawn with the trial pictures),
with the logo and the copy drawn where the layout puts them, in the measuring fonts. A second or
so, no LibreOffice: close to the real preview, not the same (the template's own fonts differ)."""

import io
import re
import threading

from django.conf import settings
from PIL import Image, ImageDraw, ImageFont

from apps.pop import layout, textfit as tf, delivery, composition, logo_contrast
from apps.pop.generator import plan_page, template_sample
from apps.pop.preview import trials,apply_winners
from apps.pop.textfit import BODY, CM_PER_PT, NOTE, line_height_cm, space_before

WIDTH_PX = 620
_samples, _lock = {}, threading.Lock()


def _sample(template):
    """The template's sample with what was learned (no settings): read once per template version."""
    key = (template.pk, template.version, template.page, repr(sorted((template.learned or {}).items())), composition.policy_fingerprint())
    with _lock:
        if key not in _samples:
            if len(_samples) > 8:
                _samples.clear()
            _samples[key] = template_sample(layout.open_presentation(template.path), template.page, template.learned or None)
        return _samples[key]


def draw(template, number, adjust):
    """JPEG bytes of trial page `number` (1-based) with the trial page's settings `adjust`."""
    base = _sample(template)
    cases = trials(base)
    usable=adjust==template.layout_adjust and template.preview_status=="ready" and (template.summary or {}).get("layout_policy")==composition.policy_fingerprint() and (template.summary or {}).get("trial_adjust")==adjust
    cases=apply_winners(cases,template.trial,usable)
    if not 1 <= number <= len(cases):
        raise LookupError(f"no trial page {number}")
    return _draw(template, layout.adjusted(base, adjust), cases[number - 1].page, adjust.get("logo_color", "auto"))


def draw_page(template, page):
    """JPEG bytes of any POP page (a generator Page) in the template, with its saved settings: Edit POP's preview."""
    return _draw(template, layout.adjusted(_sample(template), template.layout_adjust), delivery.with_winner(template,page),
                 template.layout_adjust.get("logo_color", "auto"))


def _draw(template, sample, page, logo_mode):
    background = logo_contrast.load_background(template.preview_dir / "blank.jpg")
    plan = plan_page(sample, page, logo_mode=logo_mode, logo_background=background)
    image = background if background is not None else Image.new(
        "RGB", (WIDTH_PX, round(WIDTH_PX * sample.page_height / sample.page_width)), "#757575" if plan.logo_color == "FFFFFF" else "white")
    image = image.resize((WIDTH_PX, round(WIDTH_PX * image.height / image.width)))
    per_cm = WIDTH_PX / sample.page_width
    pen = ImageDraw.Draw(image)
    centre = sample.column_x * per_cm
    spec = plan.spec

    def line(text, script, size_pt, bold, color, top_cm, tracking_pt=0.0, alignment="ctr"):
        height = line_height_cm(size_pt, spec)
        font = _font(script, bold, max(1, round(size_pt * CM_PER_PT * per_cm)))
        track = tracking_pt * CM_PER_PT * per_cm
        autospace = tf.AUTOSPACE_EM * size_pt * CM_PER_PT * per_cm if script == "cn" else 0
        width = font.getlength(text) + max(0, len(text) - 1) * track + len(tf._CJK_LATIN.findall(text)) * autospace
        left = centre - width / 2
        if alignment == "l":
            left = centre - sample.copy_width * per_cm / 2
        elif alignment == "r":
            left = centre + sample.copy_width * per_cm / 2 - width
        y = (top_cm + height / 2) * per_cm
        if not track and not autospace:
            pen.text((left, y), text, font=font, fill=_colour(color), anchor="lm")
        else:
            for i, char in enumerate(text):
                x = left + font.getlength(text[:i]) + i * track + len(tf._CJK_LATIN.findall(text[:i+1])) * autospace
                pen.text((x, y), char, font=font, fill=_colour(color), anchor="lm")
        return height

    logo = plan.logo
    if logo.png is not None:
        with Image.open(io.BytesIO(logo.png)) as picture:
            mark = picture.convert("RGBA").resize((max(1, round(logo.width * per_cm)), max(1, round(logo.height * per_cm))))
        image.paste(mark, (round(centre - mark.width / 2), round(plan.top * per_cm)), mark)
    else:
        top = plan.top
        for text in logo.lines:
            top += line(text, "latin", logo.size_pt, sample.en.bold, plan.logo_color, top)

    top = plan.copy_top
    for index, block in enumerate(plan.fit.blocks):
        top += space_before(plan.fit.blocks, index, spec)
        role = BODY if block.role == NOTE else block.role
        cn, en = sample.level_texts(role)
        level = spec.level(role)
        for text in block.cn_lines:
            top += line(text, "cn", block.cn_pt, level.cn_bold, cn.color, top, level.cn_tracking_pt, cn.alignment)
        if block.en_lines:
            top += spec.inner_gap_cm
        for text in block.en_lines:
            top += line(text, "latin", block.en_pt, level.en_bold, en.color, top, level.en_tracking_pt, en.alignment)
    out = io.BytesIO()
    image.save(out, format="JPEG", quality=82)
    return out.getvalue()


def _colour(value):
    """Use the resolved template colour; fall back only for an unknown fill."""
    return f"#{value}" if re.fullmatch(r"[0-9A-Fa-f]{6}", value or "") else "#222222"


def _font(script, bold, size_px):
    path, index = settings.POP_MEASURE_FONTS[f"{script}_bold" if bold else script]
    return ImageFont.truetype(path, size=size_px, index=index)
