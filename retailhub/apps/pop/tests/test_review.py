"""The trial check of a template (system design 8.1): the model's look at the trial pictures, the
preview's broken lines, Retail's adjustments."""

import io

import pytest
from PIL import Image

from apps.ai.client import AIError
from apps.ai.models import AICallLog
from apps.pop import area, layout, library, render, review, sketch
from apps.pop.generator import build_deck
from apps.pop.models import PopTemplate, PopTemplateFeedback
from apps.pop.preview import CASES, SAMPLE_CASE, pages, trials
from apps.pop.tests.samples import VILLAGE_A4

pytestmark = pytest.mark.django_db


@pytest.fixture
def waiting(media):
    """A new upload, waiting for its trial check, with pictures of its sample and trial pages."""
    template = library.add(VILLAGE_A4.read_bytes(), "New A4")
    template.preview_dir.mkdir(parents=True, exist_ok=True)
    for name in library.PREVIEW_NAMES:
        Image.new("RGB", (1240, 1754), "white").save(template.preview_dir / f"{name}.jpg", "JPEG")
    cases = trials(layout.read(VILLAGE_A4))
    template.trial = [{"page": n, "case": trial.case, "cn": trial.cn, "en": trial.en, "logo": trial.logo,
                       "labels": ["行尾孤字"] if n == 3 else []} for n, trial in enumerate(cases, start=1)]
    template.save(update_fields=["trial"])
    return template


def test_a_new_upload_waits_and_the_bundled_template_does_not(media):
    new = library.add(VILLAGE_A4.read_bytes(), "New A4")
    bundled = library.add(VILLAGE_A4.read_bytes(), "Village A4 POP", activate=True)

    assert new.pending and not new.is_active and library.available() == [bundled]
    assert not bundled.pending and bundled.confirmed_at is not None
    library.set_active(new, True)  # an admin enabling it confirms it
    new.refresh_from_db()
    assert not new.pending and new.confirmed_at is not None


def test_the_model_gets_the_sample_and_the_trial_pictures_with_what_each_page_is(waiting, monkeypatch):
    sent = {}

    def answer(purpose, messages, schema, **kwargs):
        sent.update(purpose=purpose, messages=messages, ref=kwargs["object_ref"])
        data = schema.model_validate({"problems": [
            {"page": 3, "level": "需要改", "where": "底部", "problem": "英文压到条款"},
            {"page": 0, "level": "可以看看", "problem": "Logo 偏小"},
        ], "overall": "整体整齐"})
        return type("Result", (), {"data": data, "model": "test-model", "call_log_id": 7})()

    monkeypatch.setattr(review, "complete_json", answer)

    result = review.run(waiting)

    assert sent["purpose"] == "pop_template_review" and sent["ref"] == f"pop_template:{waiting.pk}"
    system, user = sent["messages"]
    assert "POP" in system["content"] and user["role"] == "user"
    pictures = [part for part in user["content"] if part["type"] == "image_url"]
    labels = [part["text"] for part in user["content"] if part["type"] == "text"][1:]
    assert len(pictures) == 10 and labels[:2] == ["样张", "试排第 1 页"]  # the sample, then 9 trial pages
    assert pictures[0]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    about = user["content"][0]["text"]
    assert "五档并列" in about and "行尾孤字" in about and SAMPLE_CASE in about  # each page's case and what measuring found
    waiting.refresh_from_db()
    assert result["status"] == waiting.review["status"] == "ready"
    assert waiting.review["overall"] == "整体整齐" and len(waiting.review["problems"]) == 2


def test_the_pictures_are_sent_smaller_and_the_call_log_keeps_only_their_fingerprints(waiting):
    review.run(waiting)  # the offline stand-in (tests never call a real service)

    waiting.refresh_from_db()
    assert waiting.review["status"] == "ready"
    log = AICallLog.objects.get(purpose="pop_template_review")
    parts = log.request[-1]["content"]
    kept = [part["image_url"]["url"] for part in parts if part["type"] == "image_url"]
    assert len(kept) == 10 and all(url.startswith("图片 ") and "sha256:" in url for url in kept)
    assert "base64" not in str(log.request)
    width = review.PICTURE_WIDTH_PX
    assert width < 1240  # the 1240-pixel previews go out at 1024


def test_without_a_model_or_when_it_fails_the_page_says_why(waiting, settings, monkeypatch):
    settings.AI_PROVIDER = ""
    assert review.run(waiting)["status"] == "off" and "AI_PROVIDER" in waiting.review["note"]

    settings.AI_PROVIDER = "stub"

    def broken(*args, **kwargs):
        raise AIError("AI 调用失败（共尝试 2 次）：HTTP 500")

    monkeypatch.setattr(review, "complete_json", broken)
    assert review.run(waiting) == {"status": "failed", "note": "AI 调用失败（共尝试 2 次）：HTTP 500"}


def test_lines_the_preview_breaks_are_found():
    shown = ["", "  精选商品 4 折", "起", "SELECTED ITEMS", "2 件折上 9 折"]

    assert render.broken_lines(["精选商品4折起", "2件折上9折"], shown) == ["精选商品4折起"]


def test_the_trial_rows_name_each_case_its_sizes_and_checks(media):
    template = library.add(VILLAGE_A4.read_bytes(), "Village A4 POP", activate=True)
    library.render_previews(template)  # no LibreOffice in tests: laid out and measured, no pictures

    template.refresh_from_db()
    assert [row["case"] for row in template.trial] == [SAMPLE_CASE, *(case for case, *_ in CASES)]
    assert template.trial[0]["cn"] and template.trial[0]["logo"] in ("sample", "wide")  # the sample's own copy first
    assert all(row["sizes"] and not row["preview_checked"] for row in template.trial)
    assert template.preview_status == "unavailable" and template.review["status"] == "off"


def test_the_area_and_the_steps_change_the_sample():
    sample = layout.read(VILLAGE_A4)

    narrow = layout.adjusted(sample, {"copy_width_cm": 10.0, "text": "large", "logo": "small"})

    assert narrow.copy_width == 10.0 and narrow.spec.line_cm <= 10.0 and layout.adjusted(sample, {}) is sample
    assert narrow.spec.cn_max_pt == round(sample.spec.cn_max_pt * 1.15)
    assert narrow.logo.area_cm2 == pytest.approx(sample.logo.area_cm2 * 0.75)
    lower = layout.adjusted(sample, {"top_cm": sample.top_limit + 1.5})
    assert (lower.top_limit, lower.bottom_limit) == (sample.top_limit + 1.5, sample.bottom_limit)
    assert layout.adjusted(sample, {"text": "normal", "logo": "normal"}) is sample


def test_set_adjust_refuses_what_makes_no_sense(media):
    template = library.add(VILLAGE_A4.read_bytes(), "New A4")

    with pytest.raises(library.PopError, match="宽度"):
        library.set_adjust(template, copy_width_cm=50)
    with pytest.raises(library.PopError, match="三档"):
        library.set_adjust(template, text="huge")
    with pytest.raises(library.PopError, match="上边在下边上面"):
        library.set_adjust(template, top_cm=20, bottom_cm=10)
    with pytest.raises(library.PopError, match="至少要 6 cm"):
        library.set_adjust(template, top_cm=10, bottom_cm=14)
    with pytest.raises(library.PopError, match="页面以内"):
        library.set_adjust(template, bottom_cm=40)
    assert not library.set_adjust(template, text="normal", logo="normal")  # nothing changed
    assert PopTemplate.objects.get(pk=template.pk).adjust == {}


def test_a_template_from_before_the_trial_check_gets_it_when_its_trial_page_opens(media, settings, monkeypatch):
    template = library.add(VILLAGE_A4.read_bytes(), "Village A4 POP", activate=True)
    PopTemplate.objects.filter(pk=template.pk).update(preview_status="ready", trial=[])
    drawn = []
    monkeypatch.setattr(library.tasks, "start", lambda work, pk, *request_identity: drawn.append(pk))

    assert not library.start_previews(template)  # the POP page: its old previews are there
    assert library.start_previews(template, trial=True) and drawn == [template.pk]  # its trial page

    measured = {**template.summary, "auto_area": {}}
    PopTemplate.objects.filter(pk=template.pk).update(preview_status="ready", trial=[{"page": 1}], summary=measured)
    assert not library.start_previews(template, trial=True)  # tried and measured already
    PopTemplate.objects.filter(pk=template.pk).update(summary={key: value for key, value in measured.items() if key != "auto_area"})
    assert library.start_previews(template, trial=True)  # tried before the area was measured (v0.39)



def test_tighter_limits_keep_logo_and_copy_between_them(media):
    sample = layout.read(VILLAGE_A4)
    top, bottom = sample.top_limit + 2, sample.bottom_limit - 2

    results = build_deck(VILLAGE_A4, pages(), io.BytesIO(), adjust={"top_cm": top, "bottom_cm": bottom})

    assert all(top - 0.01 <= result.top_cm and result.bottom_cm <= bottom + 0.01 for result in results)



def _picture(path, band=None, page_cm=(21.0, 29.7)):
    """A white A4 picture, with a striped band (artwork) between band[0] and band[1] cm from the top."""
    image = Image.new("RGB", (840, 1188), "white")
    if band:
        per_cm = image.height / page_cm[1]
        for y in range(round(band[0] * per_cm), round(band[1] * per_cm)):
            for x in range(0, image.width, 2):
                image.putpixel((x, y), (200, 0, 40) if (x // 20) % 2 else (255, 255, 255))
    image.save(path, "JPEG")
    return path


def test_artwork_above_the_logo_and_below_the_copy_is_kept_clear_of(tmp_path):
    title = _picture(tmp_path / "title.jpg", band=(3.6, 6.8))  # a title drawn into the background
    found = area.measure(title, (21.0, 29.7), 10.5, 17.0, logo_top=9.3, copy_bottom=20.0, limits=(2.5, 24.4))
    assert found == {"top_cm": pytest.approx(7.6, abs=0.15)}

    footer = _picture(tmp_path / "footer.jpg", band=(23.0, 26.0))
    found = area.measure(footer, (21.0, 29.7), 10.5, 17.0, logo_top=5.0, copy_bottom=18.0, limits=(2.5, 24.4))
    assert found == {"bottom_cm": pytest.approx(22.5, abs=0.15)}

    plain = _picture(tmp_path / "plain.jpg")
    assert area.measure(plain, (21.0, 29.7), 10.5, 17.0, logo_top=5.0, copy_bottom=18.0, limits=(2.5, 24.4)) == {}


def test_what_generating_applies_is_the_measured_area_then_retails_settings(media):
    template = library.add(VILLAGE_A4.read_bytes(), "New A4")
    template.summary = {**template.summary, "auto_area": {"top_cm": 7.6}}

    assert template.layout_adjust == {"top_cm": 7.6}
    template.adjust = {"top_cm": 6.0, "text": "small"}
    assert template.layout_adjust == {"top_cm": 6.0, "text": "small"}
    assert library.defaults(template)["auto"]["top_cm"] == 7.6 and library.defaults(template)["area"]["top_cm"] == 6.0


def test_help_me_fix_takes_one_step_from_the_settings_in_force(media):
    template = library.add(VILLAGE_A4.read_bytes(), "New A4")
    top = library.defaults(template)["area"]["top_cm"]

    library.apply_fix(template, "move_top_down")
    library.apply_fix(template, "text_smaller")
    library.apply_fix(template, "text_smaller")  # already the smallest: stays

    template.refresh_from_db()
    assert template.adjust == {"top_cm": round(top + 1.0, 1), "text": "small"}
    with pytest.raises(library.PopError):
        library.apply_fix(template, "make_it_pretty")


def test_the_verdict_says_whether_to_enable_and_why(media):
    template = library.add(VILLAGE_A4.read_bytes(), "New A4")
    template.preview_status = "ready"
    template.trial = [{"page": 1, "case": "样张文案", "notes": []}, {"page": 4, "case": "五档并列", "notes": ["small"]}]
    template.review = {"status": "ready", "problems": []}

    verdict = library.verdict(template)
    assert verdict["state"] == "ok" and verdict["notes"] == ["第 4 页（五档并列）文案多，字号到最小"]

    template.review = {"status": "ready", "problems": [
        {"page": 3, "level": "需要改", "where": "顶部", "problem": "Logo 压到活动标题", "fix": "move_top_down"},
        {"page": 0, "level": "可以看看", "where": "", "problem": "Logo 偏小", "fix": "logo_larger"}]}
    verdict = library.verdict(template)
    assert verdict["state"] == "adjust" and verdict["reasons"][0]["fix_label"] == "框的上边往下"
    assert "样张：Logo 偏小" in verdict["notes"]
    template.review = {"status": "pending"}
    assert library.verdict(template)["state"] == "ok"  # optional AI review does not gate confirmation
    template.preview_status = "pending"
    assert library.verdict(template)["state"] == "checking"


def test_feedback_keeps_the_settings_and_is_audited(media):
    from apps.audit.models import AuditLog

    template = library.add(VILLAGE_A4.read_bytes(), "New A4")
    template.adjust = {"top_cm": 6.0}

    library.add_feedback(template, "  长文案时 Logo 压到标题 ")

    feedback = PopTemplateFeedback.objects.get()
    assert (feedback.note, feedback.adjust, feedback.resolved) == ("长文案时 Logo 压到标题", {"top_cm": 6.0}, False)
    assert AuditLog.objects.filter(event_type="pop_template_feedback").exists()


def test_a_sketch_draws_the_trial_page_with_the_settings_asked_for(media):
    template = library.add(VILLAGE_A4.read_bytes(), "New A4")

    plain = sketch.draw(template, 1, {})
    lower = sketch.draw(template, 1, {"top_cm": 8.0})

    with Image.open(io.BytesIO(plain)) as picture:
        assert picture.width == sketch.WIDTH_PX and picture.format == "JPEG"
    assert plain != lower
    with pytest.raises(LookupError):
        sketch.draw(template, 99, {})
    assert sketch._colour("跟随模板") == "#222222" and sketch._colour("34501E") == "#34501E"  # a theme colour has no hex


def test_the_trial_deck_can_end_with_the_background_alone(media):
    out = io.BytesIO()

    build_deck(VILLAGE_A4, pages()[:2], out, blank=True)

    from pptx import Presentation
    slides = list(Presentation(io.BytesIO(out.getvalue())).slides)
    assert len(slides) == 3 and not any("POP 文案" == shape.name for shape in slides[-1].shapes)
