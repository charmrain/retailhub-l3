"""Logo colour shared by trial, quick sketch, download and new POPs."""
import io
from dataclasses import replace
from pathlib import Path

import pytest
from django.urls import reverse
from PIL import Image, ImageDraw
from pptx import Presentation

from apps.pop import generator, jobs, library, logo_contrast, render, sketch, tasks
from apps.pop.logos import logo_mask
from apps.pop.models import PopJob
from apps.pop.tests.helpers import WEEK, make_offer, make_store, user_in
from apps.pop.tests.samples import CN, EN, make_template, wordmark


def _page(asset=None):
    return generator.Page("TEST MARK", CN[0], EN[0], asset)


def _template(**kwargs):
    return io.BytesIO(make_template(logo_picture=True, **kwargs))


def _mark(slide):
    return next(shape for shape in slide.shapes if shape.name.startswith(("Logo ", "品牌名 ")))


def _foreground(slide):
    mark = _mark(slide)
    if mark.has_text_frame:
        return str(mark.text_frame.paragraphs[0].runs[0].font.color.rgb)
    with Image.open(io.BytesIO(mark.image.blob)) as image:
        return "%02X%02X%02X" % next(pixel[:3] for pixel in image.convert("RGBA").getdata() if pixel[3] > 200)


@pytest.mark.parametrize(("mode", "effect", "background", "expected"), [
    ("auto", None, "#101a44", ("FFFFFF", "background-dark")),
    ("auto", None, "#eeeeee", ("000000", "background-light")),
    ("auto", "black", "#101a44", ("000000", "powerpoint-brightness")),
    ("auto", "white", "#eeeeee", ("FFFFFF", "powerpoint-brightness")),
    ("white", "black", None, ("FFFFFF", "manual")),
    ("black", "white", None, ("000000", "manual")),
    ("auto", None, None, ("000000", "background-unavailable")),
])
def test_picture_and_missing_logo_have_the_same_precedence(mode, effect, background, expected, tmp_path):
    source = _template(logo_effect=effect)
    original = source.getvalue()
    raster = Image.new("RGB", (420, 594), background) if background else None
    path = tmp_path / "brand.png"
    asset = wordmark()
    path.write_bytes(asset)
    broken = tmp_path / "unreadable.png"
    broken.write_bytes(b"not an image")
    output = io.BytesIO()
    results = generator.build_deck(source, [_page(path), _page(), _page(broken)], output,
                                   adjust={"logo_color": mode}, logo_background=raster)
    assert [(p.plan["logo_color"], p.plan["logo_color_reason"]) for p in results] == [expected] * 3
    slides = Presentation(output).slides
    assert [_foreground(slide) for slide in slides] == [expected[0]] * 3
    mask = logo_mask(path)
    assert _mark(slides[0]).width / _mark(slides[0]).height == pytest.approx(mask.width / mask.height, rel=1e-5)
    assert path.read_bytes() == asset and source.getvalue() == original
    embedded = Image.open(io.BytesIO(_mark(slides[0]).image.blob)).convert("RGBA")
    assert embedded.getchannel("A").getextrema() == (0, 255)
    assert {p[:3] for p in embedded.getdata() if p[3] > 0} == {(255, 255, 255) if expected[0] == "FFFFFF" else (0, 0, 0)}


def test_only_final_local_position_counts_and_mixed_area_falls_back():
    sample = generator.template_sample(Presentation(_template()))
    sample = replace(sample, centre_y=8)
    page = _page(io.BytesIO(wordmark()))
    raster = Image.new("RGB", (420, 594), "white")
    pen = ImageDraw.Draw(raster)
    pen.rectangle((0, 0, 419, 185), fill="#101a44")  # rest of the page is white
    assert generator.plan_page(sample, page, logo_background=raster).logo_color == "FFFFFF"
    assert generator.plan_page(replace(sample, centre_y=19), page, logo_background=raster).logo_color == "000000"
    pen.rectangle((210, 0, 419, 185), fill="white")
    mixed = generator.plan_page(sample, page, logo_background=raster)
    assert (mixed.logo_color, mixed.logo_color_reason) == (sample.logo.color, "background-mixed")


def test_blue_gradient_keeps_the_same_white_foreground_for_different_logo_positions():
    # These sky colours approximate the reported cards near the old black/white crossover.
    sample = generator.template_sample(Presentation(_template(lines=[
        (CN[0], CN[1], False, "F6EBD8", CN[4]), (EN[0], EN[1], False, "FFFFFF", EN[4]),
    ])))
    assert sample.logo.color == "000000"  # the sample's ordinary logo pixels do not define the template palette
    page = _page(io.BytesIO(wordmark()))
    raster = Image.new("RGB", (420, 594), "white")
    pen = ImageDraw.Draw(raster)
    pen.rectangle((0, 0, 419, 190), fill="#3f73a5")
    pen.rectangle((0, 190, 419, 320), fill="#477fae")
    # A few highlights should not make a darker template choose a different foreground per brand.
    for y in range(10, 320, 20):
        for x in range(5, 420, 17):
            pen.point((x, y), fill="white")
    high = generator.plan_page(replace(sample, centre_y=8), page, logo_background=raster)
    low = generator.plan_page(replace(sample, centre_y=14), page, logo_background=raster)
    paper = generator.plan_page(replace(sample, centre_y=23), page, logo_background=raster)
    assert high.top < low.top < paper.top
    assert (high.logo_color, low.logo_color, paper.logo_color) == ("FFFFFF", "FFFFFF", "000000")
    assert low.logo_color_reason == "background-balanced-template"
    assert paper.logo_color_reason == "background-light"
    # Strongly mixed black/white is not a tie where both alternatives are readable.
    pen.rectangle((0, 0, 209, 593), fill="black")
    pen.rectangle((210, 0, 419, 593), fill="white")
    mixed = generator.plan_page(replace(sample, centre_y=14), page, logo_background=raster)
    assert (mixed.logo_color, mixed.logo_color_reason) == ("000000", "background-mixed")
    assert generator.plan_page(sample, page, logo_mode="white", logo_background=raster).logo_color == "FFFFFF"


@pytest.mark.parametrize("body_color, backdrop, expected", [
    ("F6EBD8", "#477fae", "FFFFFF"),  # balanced sky: light copy keeps a white logo
    ("222222", "#3f73a5", "000000"),  # balanced sky: dark copy keeps a black logo
    ("F6EBD8", "#dddddd", "000000"),  # light sky/paper: white copy cannot override local contrast
    ("222222", "#102044", "FFFFFF"),  # dark sky: dark copy cannot override local contrast
    ("C97700", "#477fae", "000000"),  # no strong neutral copy cue: existing location rule
])
def test_template_copy_colour_only_breaks_readable_contrast_ties(body_color, backdrop, expected):
    sample = generator.template_sample(Presentation(_template(lines=[
        (*CN[:3], body_color, CN[4]), (*EN[:3], body_color, EN[4]),
    ])))
    image = Image.new("RGB", (420, 594), backdrop)
    assert generator.plan_page(sample, _page(), logo_background=image).logo_color == expected


def test_extractable_white_matte_is_not_in_the_output():
    source = Image.new("RGB", (500, 190), "white")
    pen = ImageDraw.Draw(source)
    for x in range(45, 460, 40):
        pen.rectangle((x, 48, x + 20, 135), fill="black")
    asset = io.BytesIO()
    source.save(asset, "PNG")
    original = asset.getvalue()
    output = io.BytesIO()
    generator.build_deck(_template(), [_page(asset)], output, adjust={"logo_color": "white"}, logo_background=None)
    with Image.open(io.BytesIO(_mark(Presentation(output).slides[0]).image.blob)) as logo:
        pixels = logo.convert("RGBA").getdata()
        assert {pixel[:3] for pixel in pixels if pixel[3] > 0} == {(255, 255, 255)}
        assert logo.getchannel("A").getextrema() == (0, 255)
    assert asset.getvalue() == original


def test_optional_reference_uses_clean_ppt_and_renderer_failure_is_nonblocking(monkeypatch, tmp_path):
    source = _template(backgrounds=["navy"])
    monkeypatch.setattr(render, "available", lambda: True)
    seen = []

    def background(path, _):
        slides = Presentation(path).slides
        assert len(slides) == 1
        assert [shape.name for shape in slides[0].shapes] == ["背景", "装饰", "条款"]
        seen.append(path)
        path = tmp_path / "navy.jpg"
        Image.new("RGB", (420, 594), "navy").save(path)
        return path

    monkeypatch.setattr(render, "background", background)
    assert generator.build_deck(source, [_page()], io.BytesIO())[0].plan["logo_color_reason"] == "background-unavailable"
    assert not seen  # the writer has no hidden call into the renderer
    prepared = generator.prepare_logo_background(source)
    assert generator.build_deck(source, [_page()], io.BytesIO(), logo_background=prepared)[0].plan["logo_color"] == "FFFFFF"
    assert len(seen) == 1

    def unavailable(*_):
        raise render.RenderError("test renderer failure")

    monkeypatch.setattr(render, "background", unavailable)
    assert generator.prepare_logo_background(source) is None
    assert generator.build_deck(source, [_page()], io.BytesIO(), adjust={"logo_color": "white"})[0].plan["logo_color"] == "FFFFFF"
    damaged = tmp_path / "damaged.jpg"
    damaged.write_bytes(b"not a raster")
    assert logo_contrast.load_background(damaged) is None
    monkeypatch.setattr(render, "background", lambda *_: damaged)
    assert generator.prepare_logo_background(source) is None


@pytest.mark.django_db
@pytest.mark.parametrize("backdrop, expected_reason", [("navy", "background-dark"), ("#477fae", "background-balanced-template")])
def test_settings_permissions_colour_refresh_and_delivery(client, django_user_model, media, monkeypatch, backdrop, expected_reason):
    owner = user_in(django_user_model, "retail", "logo-owner")
    other = user_in(django_user_model, "retail", "logo-other")
    template = library.add(_template(backgrounds=[backdrop], lines=[
        (*CN[:3], "F6EBD8", CN[4]), (*EN[:3], "FFFFFF", EN[4]),
    ]).getvalue(), "Contrast", user=owner, activate=True)
    another = library.add(_template().getvalue(), "Another", user=owner, activate=True)
    original = template.path.read_bytes()
    make_store("C1", "TEST MARK")
    make_offer("C1", cn=CN[0], en=EN[0])
    target = lambda name, *args: reverse("pop:" + name, args=[template.pk, *args])
    adjust = target("template_adjust")
    check = target("template_check")
    client.force_login(owner)
    body = client.get(check).content.decode()
    assert 'name="logo_color" value="auto"' in body and 'data-step="logo_color"' in body
    assert "自动优先沿用" in body
    client.force_login(other)
    assert client.post(adjust, {"logo_color": "white"}).status_code == 403
    assert 'data-step="logo_color"' not in client.get(check).content.decode()
    client.force_login(owner)
    response = client.post(adjust, {"logo_color": "red"}, follow=True)
    assert "Logo 颜色请选择" in response.content.decode()
    template.refresh_from_db()
    assert "logo_color" not in template.adjust

    # Isolated renderer stand-in verifies which PPT and ink each preview/delivery actually receives.
    monkeypatch.setattr(render, "available", lambda: True)
    dark = Image.new("RGB", (420, 594), backdrop)
    clean = media / "clean.jpg"
    dark.save(clean)
    monkeypatch.setattr(render, "background", lambda *_: clean)
    rendered = []

    def render_pictures(path, folder, pages=None, on_page=None, texts=None):
        slides = Presentation(path).slides
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        filenames = {}
        for i in pages or range(1, len(slides) + 1):
            dest = folder / f"{i}.jpg"
            dark.save(dest)
            filenames[i] = dest
            if texts is not None:
                lines = render.copy_lines(path)[i]
                texts[i] = lines
        if texts is not None:
            rendered.append([_foreground(slide) for slide in slides if any(
                shape.name.startswith(("Logo ", "品牌名 ")) for shape in slide.shapes)])
        return filenames

    monkeypatch.setattr(render, "render", render_pictures)
    library.render_previews(template, review_model=False)
    template.refresh_from_db()
    assert set(rendered[-1]) == {"FFFFFF"}
    status = target("template_previews")
    old_url = client.get(status).json()["pages"][0]
    assert client.get(old_url).status_code == 200

    # Check both the unsaved preview and the same endpoint without an old caller's colour parameter.
    actual_plan = sketch.plan_page
    seen = []

    def observe(*args, **kwargs):
        plan = actual_plan(*args, **kwargs)
        seen.append(plan.logo_color)
        return plan

    monkeypatch.setattr(sketch, "plan_page", observe)
    quick = target("template_sketch", 1)
    assert client.get(quick, {"logo_color": "black"}).status_code == 200
    assert seen[-1] == "000000"
    assert client.get(quick)["Cache-Control"] == "private, no-store"
    assert seen[-1] == "FFFFFF"
    assert client.get(quick, {"logo_color": "red"}).status_code == 404

    queued = []
    with monkeypatch.context() as stop_worker:
        stop_worker.setattr(tasks, "start", lambda fn, *args: queued.append((fn, args)))
        client.post(adjust, {"logo_color": "white", "logo": "small"})
        client.post(adjust, {"logo_color": "black", "logo": "small"})
        assert client.get(status).json()["pages"] == []
        assert client.get(old_url).status_code == 404
        for fn, args in queued:
            fn(*args)
    assert set(rendered[-1]) == {"000000"}
    new_url = client.get(status).json()["pages"][0]
    assert new_url != old_url and client.get(new_url).status_code == 200
    assert client.get(old_url).status_code == 404
    template.refresh_from_db()
    assert template.adjust == {"logo_color": "black", "logo": "small"}
    assert client.get(quick).status_code == 200 and seen[-1] == "000000"
    download = client.get(target("template_preview"))
    assert download.status_code == 200
    assert set(_foreground(slide) for slide in Presentation(io.BytesIO(download.content)).slides) == {"000000"}
    client.post(reverse("pop:generate"), {"week": WEEK.isoformat(), "template": template.slug})
    job = PopJob.objects.get()
    assert job.status == "done" and job.file_ready
    assert _foreground(Presentation(jobs.file_path(job)).slides[0]) == "000000"
    assert jobs.layout_manifest(job)["plans"][0]["logo_color_reason"] == "manual"
    prior_deck = jobs.file_path(job).read_bytes()

    library.apply_fix(template, "logo_larger", owner)
    template.refresh_from_db()
    assert template.adjust["logo_color"] == "black"
    client.post(adjust, {"logo_color": "auto"})
    template.refresh_from_db()
    another.refresh_from_db()
    assert template.adjust == another.adjust == {}
    assert set(rendered[-1]) == {"FFFFFF"}
    refreshed = client.get(target("template_preview"))
    assert set(_foreground(slide) for slide in Presentation(io.BytesIO(refreshed.content)).slides) == {"FFFFFF"}
    client.post(reverse("pop:generate"), {"week": WEEK.isoformat(), "template": template.slug})
    new_job = PopJob.objects.latest("pk")
    assert new_job.pk != job.pk and new_job.file_ready
    assert _foreground(Presentation(jobs.file_path(new_job)).slides[0]) == "FFFFFF"
    state = jobs.layout_manifest(new_job)
    assert state["logo_background_picture"] and state["plans"][0]["logo_color_reason"] == expected_reason
    assert template.path.read_bytes() == original and jobs.file_path(job).read_bytes() == prior_deck


@pytest.mark.django_db
@pytest.mark.parametrize("from_prepare", [False, True])
def test_first_trial_publishes_exact_background_used_by_preview_and_download(media, monkeypatch, from_prepare):
    template = library.add(_template(backgrounds=["navy"]).getvalue(), "Trial backdrop", activate=True)
    monkeypatch.setattr(render, "available", lambda: True)
    trial_colors = []
    jpeg = Image.new("RGB", (420, 594), "navy")

    def optional_background(_path, folder):
        if not from_prepare:
            raise render.RenderError("optional blank render failed")
        folder.mkdir(parents=True, exist_ok=True)
        image = folder / "1.jpg"
        jpeg.save(image)
        return image

    def trial_render(path, folder, pages=None, on_page=None, texts=None):
        folder.mkdir(parents=True, exist_ok=True)
        deck = Presentation(path)
        if texts is not None:
            trial_colors.append(_foreground(deck.slides[0]))
            texts.update(render.copy_lines(path))
        pictures = {}
        for number in pages or range(1, len(deck.slides) + 1):
            target = folder / f"{number}.jpg"
            # After the first measurement, a different blank must not silently replace it.
            image = Image.new("RGB", jpeg.size, "white") if (from_prepare or len(trial_colors) > 1) else jpeg
            image.save(target)
            pictures[number] = target
        return pictures

    monkeypatch.setattr(render, "background", optional_background)
    monkeypatch.setattr(render, "render", trial_render)
    library.render_previews(template, review_model=False)
    template.refresh_from_db()
    assert template.preview_status == "ready"
    assert template.trial[0]["logo_color"] == "FFFFFF"
    assert template.trial[0]["logo_color_reason"] == "background-dark"
    assert trial_colors[0] == ("FFFFFF" if from_prepare else "000000")
    assert set(trial_colors[int(not from_prepare):]) == {"FFFFFF"}
    assert (template.preview_dir / "blank.jpg").read_bytes() == _jpeg_bytes(jpeg)
    assert _foreground(Presentation(io.BytesIO(library.preview(template))).slides[0]) == "FFFFFF"

    colors = []
    plan_page = sketch.plan_page

    def observe(*args, **kwargs):
        plan = plan_page(*args, **kwargs)
        colors.append(plan.logo_color)
        return plan

    monkeypatch.setattr(sketch, "plan_page", observe)
    assert sketch.draw(template, 1, template.layout_adjust)
    assert colors == ["FFFFFF"]


def _jpeg_bytes(image):
    result = io.BytesIO()
    image.save(result, "JPEG")
    return result.getvalue()
