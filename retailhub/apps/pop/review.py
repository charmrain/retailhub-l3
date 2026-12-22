"""The model's look at a template's trial pages (system design 8.1): the sample page and the 8 trial
pictures go to the AI service configured in .env (apps.ai.client), which points out what measuring
can't see: copy running off the paper drawn on the background, onto the artwork, a logo too big or
too small, an unbalanced page. Its answer is advice only: confirming never waits for it.

What goes out: pictures of the template's background with the made-up trial copy (apps.pop.preview),
no real brand, price or person. The call log keeps only each picture's size and SHA-256."""

import base64
import io
import json
import logging

from django.conf import settings
from django.utils import timezone
from PIL import Image

from apps.ai.client import AIError, complete_json
from apps.ai.schemas import ReviewOutput
from apps.pop.models import PopTemplate

log = logging.getLogger(__name__)
PROMPT_NAME = "pop_review_v2"
PROMPT_FILE = settings.BASE_DIR / "prompts" / f"{PROMPT_NAME}.md"
PICTURE_WIDTH_PX = 1024  # wide enough to read the English, small enough to send 9 of them


def configured():
    """Why there is no review, or "" when the AI service is set up."""
    if settings.AI_PROVIDER not in ("openai", "stub"):
        return "没有配置大模型（.env 的 AI_PROVIDER），这次没有大模型的意见"
    if settings.AI_PROVIDER == "openai" and not (settings.AI_BASE_URL and settings.AI_MODEL):
        return "大模型的地址或型号没有配置（.env 的 AI_BASE_URL、AI_MODEL），这次没有大模型的意见"
    return ""


def run(template):
    """Review the template's trial pictures and keep the answer on template.review."""
    note = configured()
    if note:
        return _save(template, {"status": "off", "note": note})
    pictures = _pictures(template)
    if not pictures:
        return _save(template, {"status": "off", "note": "没有试排图，大模型无从检查"})
    _save(template, {"status": "pending", "started_at": timezone.now().isoformat()})
    try:
        result = complete_json(
            "pop_template_review", messages(template, pictures), ReviewOutput,
            prompt_version=PROMPT_NAME, object_ref=f"pop_template:{template.pk}",
        )
    except AIError as exc:
        return _save(template, {"status": "failed", "note": str(exc)})
    except Exception:
        log.exception("Reviewing POP template %s failed", template.pk)
        return _save(template, {"status": "failed", "note": "大模型检查失败，可以稍后重新检查"})
    answer = result.data
    return _save(template, {
        "status": "ready", "model": result.model, "call_log_id": result.call_log_id,
        "at": timezone.now().isoformat(), "overall": answer.overall.strip(),
        "problems": [problem.model_dump() for problem in answer.problems if problem.page <= len(template.trial or [])],
    })


def messages(template, pictures):
    """The prompt, then one user message: what each page is (text), then the pictures, each named."""
    logos = {"wide": "宽 Logo", "square": "方 Logo", "sample": "样张自己的 Logo"}
    about = [{"page": 0, "name": "样张", "about": "Retail 设计师做的样张页"}]
    for row in template.trial or []:
        about.append({
            "page": row["page"], "name": f"试排第 {row['page']} 页", "case": row.get("case", ""),
            "copy_cn": row.get("cn", ""), "copy_en": row.get("en", ""),
            "logo": logos.get(row.get("logo"), "没有 Logo，印品牌名"), "code_checks": row.get("labels", []),
        })
    content = [{"type": "text", "text": json.dumps({"template": template.name, "pages": about}, ensure_ascii=False)}]
    for number, data in pictures:
        content.append({"type": "text", "text": "样张" if number == 0 else f"试排第 {number} 页"})
        content.append({"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(data).decode()}})
    return [
        {"role": "system", "content": PROMPT_FILE.read_text(encoding="utf-8")},
        {"role": "user", "content": content},
    ]


def _pictures(template):
    """[(0 for the sample, else the trial page number), JPEG bytes] as sent: PICTURE_WIDTH_PX wide."""
    found = []
    for number, name in enumerate(["sample", *(str(row["page"]) for row in template.trial or [])]):
        path = template.preview_dir / f"{name}.jpg"
        if not path.is_file():
            continue
        with Image.open(path) as image:
            image = image.convert("RGB")
            if image.width > PICTURE_WIDTH_PX:
                image = image.resize((PICTURE_WIDTH_PX, round(image.height * PICTURE_WIDTH_PX / image.width)), Image.LANCZOS)
            buffer = io.BytesIO()
            image.save(buffer, format="JPEG", quality=80)
        found.append((number, buffer.getvalue()))
    return found if any(number for number, _ in found) else []


def _save(template, review):
    queryset=PopTemplate.objects.filter(pk=template.pk)
    if template.preview_at is not None:
        queryset=queryset.filter(preview_at=template.preview_at)
    queryset.update(review=review)
    template.review = review
    return review
