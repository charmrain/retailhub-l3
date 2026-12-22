"""Generating and uploading in the background (system design 8.2, 8.1): progress, previews,
interrupted work, and who may follow it."""

from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from PIL import Image
from pptx import Presentation

from apps.audit.models import AuditLog
from apps.pop import jobs, library, render, tasks
from apps.pop.models import PopJob, PopTemplate, PopUpload, TaskStatus
from apps.pop.tests.helpers import WEEK, make_offer, make_store, user_in
from apps.pop.tests.samples import make_template

pytestmark = pytest.mark.django_db
PARAMS = {"week": WEEK.isoformat(), "village": "", "rm": ""}
JSON = {"HTTP_ACCEPT": "application/json"}


@pytest.fixture(autouse=True)
def week_of_offers(village_template):
    PARAMS["template"] = village_template.slug
    make_store("JOSEH1", "Joseph", brand_identity="15669")
    make_offer("JOSEH1")
    make_store("CHLOE1", "Chloé", unit_no="B2")
    make_offer("CHLOE1")


@pytest.fixture
def retail(client, django_user_model):
    client.force_login(user_in(django_user_model, "retail", "retail1"))
    return client


@pytest.fixture
def pictures(settings, monkeypatch):
    """LibreOffice stand-in: one small picture per page of the deck, reported one by one."""
    settings.POP_PREVIEWS = True
    monkeypatch.setattr(render, "available", lambda: True)

    def draw(pptx_path, out_dir, pages=None, on_page=None, texts=None):
        slides = list(Presentation(pptx_path).slides)
        count = len(slides)
        wanted = [page for page in (pages or range(1, count + 1)) if 1 <= page <= count]
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        made = {}
        for index, page in enumerate(wanted, start=1):
            made[page] = out_dir / f"{page}.jpg"
            Image.new("RGB", (21, 30), "white").save(made[page], "JPEG")
            if texts is not None:  # every line shown as laid out: nothing broken
                texts[page] = [paragraph.text for shape in slides[page - 1].shapes if shape.has_text_frame
                               for paragraph in shape.text_frame.paragraphs]
            if on_page:
                on_page(index, len(wanted))
        return made

    monkeypatch.setattr(render, "render", draw)


def running_job(**fields):
    defaults = dict(
        week_start=WEEK, template="Village A4 POP", template_version="1", file="pop/x.pptx", slide_count=4,
        status=TaskStatus.RUNNING, stage=PopJob.Stage.LAYOUT, heartbeat_at=timezone.now(),
    )
    return PopJob.objects.create(**{**defaults, **fields})


def test_generating_reports_back_and_fills_the_cards_page_by_page(retail, pictures):
    data = retail.post(reverse("pop:generate"), PARAMS, **JSON).json()

    job = PopJob.objects.get()
    assert (data["id"], data["status"], data["percent"], data["file_ready"]) == (job.pk, "done", 100, True)
    assert data["download_url"] == reverse("pop:download", args=[job.pk])
    assert sorted(data["items"]) == ["CHLOE1", "JOSEH1"]  # brands A-Z: Chloé is page 1
    assert data["items"]["CHLOE1"]["page"] == 1 and data["items"]["JOSEH1"]["flags"] == [["logo", "缺少 Logo"]]
    picture = retail.get(data["items"]["JOSEH1"]["picture"])
    assert picture.status_code == 200 and picture["Content-Type"] == "image/jpeg"
    assert job.previews_done == 2 and AuditLog.objects.filter(event_type="pop_generate").count() == 1

    page = retail.get(reverse("pop:index"), PARAMS)  # coming back: the cards show the pages
    assert [card["picture"] for card in page.context["cards"]] == [
        reverse("pop:job_picture", args=[job.pk, 1]), reverse("pop:job_picture", args=[job.pk, 2]),
    ]


def test_without_libreoffice_the_deck_is_made_without_pictures(retail):
    retail.post(reverse("pop:generate"), PARAMS)

    job = PopJob.objects.get()
    assert (job.status, job.file_ready, job.previews_done) == ("done", True, 0)
    assert job.preview_note == "预览图已关闭"
    assert retail.get(reverse("pop:job_picture", args=[job.pk, 1])).status_code == 404


def test_progress_says_the_stage_and_the_time_left(settings):
    settings.POP_PREVIEWS = False  # no previews to wait for: the time left is the layout's
    job = running_job(laid_out=2)
    PopJob.objects.filter(pk=job.pk).update(created_at=timezone.now() - timedelta(seconds=10))
    job.refresh_from_db()

    progress = jobs.progress(job)

    assert progress["text"] == "排版（2/4 页）" and not progress["file_ready"]
    assert progress["seconds_left"] == pytest.approx(10, abs=1)  # 5 s a page, 2 pages to go
    job.stage, job.file_ready_at, job.previews_done = PopJob.Stage.PREVIEWS, timezone.now(), 1
    assert jobs.progress(job)["text"] == "生成预览图（1/4）" and jobs.progress(job)["file_ready"]


def test_a_job_cut_off_by_a_restart_is_interrupted_and_can_be_retried(retail, village_template):
    job = running_job(source_template=village_template, heartbeat_at=timezone.now() - timedelta(minutes=5))

    status = retail.get(reverse("pop:job_status", args=[job.pk])).json()

    assert (status["status"], status["text"]) == ("interrupted", "中断，请重试")
    assert "中断，请重试" in retail.get(reverse("pop:index"), PARAMS).content.decode()
    retail.post(reverse("pop:retry", args=[job.pk]))
    again = PopJob.objects.exclude(pk=job.pk).get()
    assert (again.status, again.slide_count, again.source_template) == ("done", 2, village_template)


def test_a_running_job_that_still_reports_is_left_alone():
    job = running_job(heartbeat_at=timezone.now() - timedelta(seconds=5))

    assert tasks.mark_interrupted(PopJob.objects.all()) == 0
    job.refresh_from_db()
    assert job.status == "running"


def test_the_deck_is_only_handed_out_once_it_is_made(retail):
    job = running_job()

    response = retail.get(reverse("pop:download", args=[job.pk]), follow=True)

    assert "PPT 还没有生成好" in response.content.decode()
    assert not AuditLog.objects.filter(event_type="pop_download").exists()


def test_progress_and_pictures_of_another_village_are_not_shown(client, django_user_model):
    job = running_job(village_id="SZV")
    client.force_login(user_in(django_user_model, "retail", "shv1", villages=["SHV"]))

    for name in ("pop:job_status", "pop:download"):
        assert client.get(reverse(name, args=[job.pk])).status_code == 404
    assert client.get(reverse("pop:job_picture", args=[job.pk, 1])).status_code == 404
    assert client.post(reverse("pop:retry", args=[job.pk])).status_code == 404


def test_viewers_follow_nothing(client, django_user_model):
    job = running_job()
    client.force_login(user_in(django_user_model, "viewer", "viewer1"))

    assert client.get(reverse("pop:job_status", args=[job.pk])).status_code == 403
    assert client.get(reverse("pop:job_picture", args=[job.pk, 1])).status_code == 403


def upload(client, data, **extra):
    return client.post(
        reverse("pop:template_upload"), {"name": "Autumn A4", "file": SimpleUploadedFile("autumn.pptx", data), **PARAMS}, **extra,
    )


def test_an_upload_goes_through_its_stages_and_draws_the_previews(retail, pictures):
    data = upload(retail, make_template(names=None), **JSON).json()

    template = PopTemplate.objects.get(name="Autumn A4")
    assert [stage["state"] for stage in data["stages"]] == ["done"] * 4 and data["status"] == "done"
    assert [stage["label"] for stage in data["stages"]] == ["上传", "读取样张", "试生成", "生成预览图"]
    assert data["templates"] == [{"id": template.pk, "name": "Autumn A4", "url": data["templates"][0]["url"]}]
    assert data["next"].startswith(reverse("pop:template_check", args=[template.pk]))  # on to its trial page
    assert template.pending and not template.is_active
    assert template.preview_status == "ready"
    assert [row["case"] for row in template.trial][:2] == ["样张文案", "单个短折扣"] and len(template.trial) == 9
    assert all(row["preview_checked"] and not row["broken"] for row in template.trial)
    assert template.review["status"] == "ready"  # the offline stand-in for the model
    previews = retail.get(reverse("pop:template_previews", args=[template.pk])).json()
    assert previews["status"] == "ready" and len(previews["pages"]) == 9
    assert (template.preview_dir / "blank.jpg").is_file()  # the background alone, for the sketches
    assert retail.get(previews["sample"])["Content-Type"] == "image/jpeg"
    assert not list(Path(PopUpload.objects.get().file).parent.glob("*.pptx"))  # the uploaded file waits no longer


def test_a_broken_upload_says_why_and_leaves_no_template(retail):
    data = upload(retail, make_template(names=("图片 1", "文本框 2")), **JSON).json()

    assert data["status"] == "failed" and "找不到示例 Logo" in data["error"]
    assert [stage["state"] for stage in data["stages"]][:2] == ["done", "failed"]
    assert not PopTemplate.objects.filter(name="Autumn A4").exists()


def test_a_wrong_file_is_refused_before_anything_starts(retail):
    response = retail.post(
        reverse("pop:template_upload"), {"name": "X", "file": SimpleUploadedFile("x.pdf", b"%PDF"), **PARAMS}, **JSON,
    )

    assert response.status_code == 400 and "file" in response.json()["errors"]
    assert not PopUpload.objects.exists()


def test_only_the_uploader_follows_an_upload(retail, django_user_model):
    upload(retail, make_template(names=None))
    mine = PopUpload.objects.get()

    colleague = Client()
    colleague.force_login(user_in(django_user_model, "retail", "colleague"))

    assert colleague.get(reverse("pop:upload_status", args=[mine.pk])).status_code == 404
    assert retail.get(reverse("pop:upload_status", args=[mine.pk])).status_code == 200


def test_templates_from_before_previews_get_them_when_the_page_opens(retail, village_template, pictures):
    PopTemplate.objects.filter(pk=village_template.pk).update(preview_status="")

    retail.get(reverse("pop:index"), PARAMS)

    village_template.refresh_from_db()
    assert village_template.preview_status == "ready"
    assert library.preview_picture(village_template, "sample") is not None


def test_outside_tests_the_work_runs_in_a_thread_of_its_own(settings):
    import threading

    settings.POP_TASKS_INLINE = False
    ran = threading.Event()
    where = []

    def work(value):
        where.append((value, threading.current_thread().name))
        ran.set()

    tasks.start(work, 7)

    assert ran.wait(5)
    assert where == [(7, "pop-work")]


def test_every_preview_on_the_page_opens_in_the_viewer(retail, pictures, village_template):
    library.render_previews(village_template)
    retail.post(reverse("pop:generate"), PARAMS)
    job = PopJob.objects.get()

    content = retail.get(reverse("pop:index"), PARAMS).content.decode()

    assert 'id="lightbox"' in content
    assert f'data-zoom="{reverse("pop:job_picture", args=[job.pk, 1])}" data-zoom-group="cards"' in content  # the cards
    data=retail.get(reverse("pop:template_previews",args=[village_template.pk])).json()
    sample = data["sample"]
    assert "?v=" in sample
    assert f'data-zoom="{sample}" data-zoom-group="template-{village_template.pk}"' in content  # the template tile
    for page in range(1, 9):  # its 8 trial pages, after the sample in the same set
        picture = data["pages"][page-1]
        assert f'data-zoom="{picture}" data-zoom-group="template-{village_template.pk}"' in content


def test_page_checks_reach_the_cards_and_the_history(retail):
    # An unverified prefix is not silently reinterpreted: the existing scope warning still reaches UI/history.
    from apps.offers.models import Offer

    Offer.objects.filter(submission__lease_id="JOSEH1").update(
        final_text_cn="精选服饰商品2件折上9折，3件折上8.5折", final_text_en="SELECTED CLOTHING BUY 2 GET EXTRA 10% OFF, BUY 3 GET EXTRA 15% OFF",
    )

    data = retail.post(reverse("pop:generate"), PARAMS, **JSON).json()

    assert ["scope", "范围建议单独成行"] in data["items"]["JOSEH1"]["flags"]
    job = PopJob.objects.get()
    assert job.items.get(lease_id="JOSEH1").notes == ["scope"]
    page = retail.get(reverse("pop:index"), PARAMS).content.decode()
    assert "范围建议单独成行" in page and "1 页排版提示" in page


def test_status_caption_and_default_history_are_bound_to_template(retail, village_template):
    retail.post(reverse("pop:generate"), PARAMS)
    old = PopJob.objects.get()
    other = PopTemplate.objects.create(name="Other template", version="different", is_active=True, file=village_template.file.name, preview_status="ready")
    newer = running_job(source_template=other, template=other.name)
    page = retail.get(reverse("pop:index"), PARAMS)
    assert page.context["shown_job"].pk == old.pk
    explicit = retail.get(reverse("pop:index"), {**PARAMS, "job": newer.pk})
    assert explicit.context["shown_job"].pk == newer.pk
    payload = retail.get(reverse("pop:job_status", args=[old.pk])).json()
    assert payload["template_slug"] == village_template.slug
    assert village_template.name in payload["preview_caption"]
    assert 'data-preview-job' in page.content.decode()


def test_real_preview_reflow_is_reported_on_the_matching_item(retail, pictures, monkeypatch):
    draw = render.render
    def broken(*args, texts=None, on_page=None, **kwargs):
        def report(done, total):
            if texts is not None and done == 1:
                texts[1] = ["missing text simulates unexpected renderer reflow"]
            if on_page:
                on_page(done, total)
        return draw(*args, texts=texts, on_page=report, **kwargs)
    monkeypatch.setattr(render, "render", broken)
    retail.post(reverse("pop:generate"), PARAMS)
    job = PopJob.objects.get()
    # A permanently broken first page must not become a downloadable "done" deck.
    assert job.status == "failed" and not job.file_ready
    assert not jobs.file_path(job).exists()
    snapshot = jobs.layout_manifest(job)
    assert snapshot["attempts"][-1]["failures"][0]["page"] == 1
    assert all(f["page"] != 2 for f in snapshot["attempts"][-1]["failures"])
    assert "第1页" in job.error


def test_direct_confirmation_does_not_require_a_trial_preview(retail, village_template):
    village_template.is_active = False
    village_template.confirmed_at = None
    village_template.uploaded_by_id = int(retail.session["_auth_user_id"])
    village_template.preview_status = "pending"
    village_template.save()
    response = retail.post(reverse("pop:template_confirm", args=[village_template.pk]), PARAMS, **JSON)
    assert response.status_code == 302
    village_template.refresh_from_db()
    assert village_template.is_active and village_template.preview_status == "pending"


def test_direct_confirmation_refuses_an_unreadable_template(retail, village_template):
    village_template.is_active = False
    village_template.confirmed_at = None
    village_template.uploaded_by_id = int(retail.session["_auth_user_id"])
    village_template.save()
    village_template.path.write_bytes(b"not a presentation")
    response = retail.post(reverse("pop:template_confirm", args=[village_template.pk]), PARAMS, **JSON)
    assert response.status_code == 400 and response.json()["error"]
    village_template.refresh_from_db()
    assert not village_template.is_active
    assert not AuditLog.objects.filter(event_type="pop_template_confirm", object_id=str(village_template.pk)).exists()


@pytest.mark.parametrize("terminal_status", [TaskStatus.DONE, TaskStatus.FAILED, TaskStatus.INTERRUPTED])
def test_status_responses_are_never_cached(retail, terminal_status):
    job = running_job(status=terminal_status, stage=PopJob.Stage.DONE)
    response = retail.get(reverse("pop:job_status", args=[job.pk]))
    assert "no-store" in response["Cache-Control"]
    assert "private" in response["Cache-Control"]
    if terminal_status == TaskStatus.DONE:
        assert response.json()["percent"] == 100


def test_generation_polls_publish_latest_pictures_and_completion_time(retail, pictures, monkeypatch):
    # Start asynchronously, then drive the worker deterministically: no real threads/LibreOffice.
    monkeypatch.setattr(tasks, "start", lambda *args: None)
    started = retail.post(reverse("pop:generate"), PARAMS, **JSON).json()
    assert started["status"] == "running"
    assert started["items"] == {} and started["preview_caption"] == ""

    job = PopJob.objects.get(pk=started["id"])
    PopJob.objects.filter(pk=job.pk).update(created_at=timezone.now() - timedelta(hours=2))
    jobs.run(job.pk)
    job.refresh_from_db()
    latest = retail.get(started["status_url"])
    data = latest.json()
    assert data["status"] == "done" and data["percent"] == 100
    assert all(item["picture"] for item in data["items"].values())
    for item in data["items"].values():
        assert retail.get(item["picture"]).status_code == 200
    finished = timezone.localtime(job.finished_at).strftime("%m/%d %H:%M")
    assert finished in data["preview_caption"]
    assert timezone.localtime(job.created_at).strftime("%m/%d %H:%M") not in data["preview_caption"]
    assert data["preview_caption"] == retail.get(
        reverse("pop:index"), {**PARAMS, "job": job.pk},
    ).context["preview_caption"]


def test_caption_uses_file_ready_time_while_previews_are_running(retail):
    ready_at = timezone.now()
    job = running_job(file_ready_at=ready_at, stage=PopJob.Stage.PREVIEWS)
    PopJob.objects.filter(pk=job.pk).update(created_at=ready_at - timedelta(hours=2))
    data = retail.get(reverse("pop:job_status", args=[job.pk])).json()
    assert timezone.localtime(ready_at).strftime("%m/%d %H:%M") in data["preview_caption"]


def test_template_adjust_tile_is_icon_only_and_accessible(retail):
    from html.parser import HTMLParser

    class Links(HTMLParser):
        def __init__(self):
            super().__init__()
            self.current = None
            self.links = []

        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            if tag == "a" and attrs.get("class") == "edit-btn":
                self.current = {"attrs": attrs, "text": ""}

        def handle_data(self, text):
            if self.current is not None:
                self.current["text"] += text

        def handle_endtag(self, tag):
            if tag == "a" and self.current is not None:
                self.links.append(self.current)
                self.current = None

    parser = Links()
    parser.feed(retail.get(reverse("pop:index"), PARAMS).content.decode())
    assert parser.links
    for link in parser.links:
        assert not link["text"].strip()
        assert link["attrs"]["aria-label"] == link["attrs"]["title"]
        assert link["attrs"]["aria-label"]


def test_changed_layout_policy_refreshes_trials_without_reusing_old_review(retail,village_template,pictures,monkeypatch):
    from apps.pop import composition,review
    PopTemplate.objects.filter(pk=village_template.pk).update(preview_status="ready",summary={**village_template.summary,"layout_policy":"old-policy"})
    requested=[]
    monkeypatch.setattr(review,"run",lambda t:requested.append(t.pk))
    retail.get(reverse("pop:index"),PARAMS)
    village_template.refresh_from_db()
    assert village_template.preview_status=="ready"
    assert village_template.summary['layout_policy']==composition.policy_fingerprint()
    assert village_template.review['status']=='off'
    assert requested==[]


def test_template_picture_identity_changes_after_regenerating_the_trial(retail,village_template,pictures):
    library.render_previews(village_template,review_model=False)
    before=retail.get(reverse("pop:template_previews",args=[village_template.pk])).json()
    library.render_previews(village_template,review_model=False)
    after=retail.get(reverse("pop:template_previews",args=[village_template.pk])).json()
    assert before["sample"]!=after["sample"] and before["pages"]!=after["pages"]
    assert all("?v=" in url for url in after["pages"])
    assert retail.get(after["pages"][0]).status_code==200


def test_trial_render_can_choose_next_candidate_and_download_reuses_it(retail,village_template,pictures,monkeypatch):
    import io
    draw=render.render
    # Give the trial a usable backdrop before injecting a bad candidate render. The separate
    # late-backdrop tests cover discarding and redrawing an unmeasured attempt.
    monkeypatch.setattr(render, "background", lambda path, folder: draw(path, folder, pages=[1])[1])
    attempts=[]
    def fail_first_trial(path,*args,texts=None,**kwargs):
        result=draw(path,*args,texts=texts,**kwargs)
        if Path(path).name=='test.pptx' and texts is not None:
            attempts.append(path)
            if len(attempts)==1:texts[2]=['wrong trial render']
        return result
    monkeypatch.setattr(render,'render',fail_first_trial)
    library.render_previews(village_template,review_model=False)
    village_template.refresh_from_db()
    assert village_template.preview_status=='ready' and len(attempts)>1
    assert village_template.trial[1]['candidate_rank']>0
    response=retail.get(reverse('pop:template_preview',args=[village_template.pk]))
    deck=Presentation(io.BytesIO(response.content))
    box=next(s for s in deck.slides[1].shapes if s.name=='POP 文案')
    assert box.text_frame.paragraphs[0].runs[0].font.size.pt==village_template.trial[1]['sizes'][0]


def test_an_older_trial_worker_cannot_publish_over_a_newer_request(village_template,pictures,monkeypatch):
    draw=render.render
    newer=timezone.now()+timedelta(seconds=5)
    def replaced(path,*args,**kwargs):
        result=draw(path,*args,**kwargs)
        PopTemplate.objects.filter(pk=village_template.pk).update(preview_at=newer,preview_status='ready',trial=[{'case':'newer-trial'}],summary={'marker':'newer'})
        return result
    monkeypatch.setattr(render,'render',replaced)
    library.render_previews(village_template,review_model=False)
    village_template.refresh_from_db()
    assert village_template.preview_at==newer and village_template.trial==[{'case':'newer-trial'}]
    assert village_template.summary=={'marker':'newer'}


# C018: filtering a shared deck must not discard its matching preview pages.
@pytest.fixture
def suzhou_only_offers(week_of_offers):
    from apps.stores.models import Store

    Store.objects.all().update(village_id="SZV")
    make_store("SHV-NO-OFFER", "Shanghai store", village_id="SHV", rm="Shanghai RM")


@pytest.mark.parametrize("generated_villages", [[], ["SHV", "SZV"]])
@pytest.mark.parametrize("selected_rm", ["", "RM One"])
def test_narrowing_all_villages_reuses_suzhou_previews(
    retail, pictures, suzhou_only_offers, generated_villages, selected_rm,
):
    retail.post(reverse("pop:generate"), {**PARAMS, "village": generated_villages})
    job = PopJob.objects.get()
    page = retail.get(reverse("pop:index"), {**PARAMS, "village": "SZV", "rm": selected_rm})

    assert page.context["shown_job"] == job
    included = [card for card in page.context["cards"] if card["entry"].included]
    assert len(included) == 2
    assert all(card["entry"].store.village_id == "SZV" for card in page.context["cards"])
    for card in included:
        assert card["picture"] == reverse("pop:job_picture", args=[job.pk, card["item"].page])
        assert retail.get(card["picture"]).status_code == 200
    # Filtering previews never regenerates or silently replaces the original download.
    assert PopJob.objects.count() == 1
    assert page.context["shown_progress"]["file_ready"]
    assert retail.get(reverse("pop:download", args=[job.pk])).status_code == 200


def test_exact_scope_still_takes_priority_over_a_newer_broad_job(retail, pictures, suzhou_only_offers):
    retail.post(reverse("pop:generate"), {**PARAMS, "village": "SZV"})
    exact = PopJob.objects.get()
    retail.post(reverse("pop:generate"), PARAMS)
    page = retail.get(reverse("pop:index"), {**PARAMS, "village": "SZV"})
    assert page.context["shown_job"] == exact


def test_narrowing_follows_a_running_broad_job(retail, village_template, suzhou_only_offers):
    from apps.offers.models import OfferPeriod
    period = OfferPeriod.objects.get(kind="collection", start_date=WEEK)
    job = running_job(source_template=village_template, period=period, period_end=period.end_date)
    page = retail.get(reverse("pop:index"), {**PARAMS, "village": "SZV"})
    assert page.context["shown_job"] == job
    assert page.context["shown_progress"]["status"] == "running"
    assert reverse("pop:job_status", args=[job.pk]) in page.content.decode()


def test_broad_fallback_keeps_template_and_period_identity(retail, pictures, suzhou_only_offers, village_template):
    retail.post(reverse("pop:generate"), PARAMS)
    original = PopJob.objects.get()
    other = PopTemplate.objects.create(
        name="Other fallback template", version="other", is_active=True,
        file=village_template.file.name, preview_status="ready",
    )
    running_job(source_template=other)
    running_job(source_template=village_template, week_start=WEEK - timedelta(days=14))
    page = retail.get(reverse("pop:index"), {**PARAMS, "village": "SZV"})
    assert page.context["shown_job"] == original


@pytest.mark.parametrize("query", [
    {"village": "SHV"}, {"village": ""}, {"village": "SZV", "rm": ""},
    {"village": "SZV", "rm": "Shanghai RM"},
])
def test_narrow_jobs_do_not_cover_broader_or_disjoint_filters(retail, village_template, suzhou_only_offers, query):
    running_job(source_template=village_template, village_id="SZV", retail_manager="RM One")
    # The SZV RM selector has only RM One; use SHV to retain its distinct RM.
    if query.get("rm") == "Shanghai RM":
        query = {**query, "village": "SHV"}
    page = retail.get(reverse("pop:index"), {**PARAMS, **query})
    assert page.context["shown_job"] is None


def test_single_village_user_cannot_reuse_an_all_village_deck(
    retail, pictures, suzhou_only_offers, django_user_model,
):
    retail.post(reverse("pop:generate"), PARAMS)
    broad = PopJob.objects.get()
    other = Client()
    other.force_login(user_in(django_user_model, "retail", "suzhou-only", villages=["SZV"]))
    page = other.get(reverse("pop:index"), {**PARAMS, "village": "SZV"})
    assert page.context["shown_job"] is None
    for name in ("pop:job_status", "pop:download"):
        assert other.get(reverse(name, args=[broad.pk])).status_code == 404
    assert other.get(reverse("pop:job_picture", args=[broad.pk, 1])).status_code == 404


@pytest.fixture
def pending_trial(retail, village_template, monkeypatch):
    from apps.pop import composition

    monkeypatch.setattr(render, "available", lambda: True)
    monkeypatch.setattr(tasks, "start", lambda *args: None)
    village_template.is_active = False
    village_template.confirmed_at = None
    village_template.uploaded_by_id = int(retail.session["_auth_user_id"])
    village_template.preview_status = "ready"
    village_template.summary = {**village_template.summary, "layout_policy": composition.policy_fingerprint(), "auto_area": {}}
    village_template.trial = [{"page": 6, "case": "bracketed scope", "notes": ["overflow", "broken"], "preview_checked": True}]
    village_template.review = {"status": "pending"}
    village_template.save()
    return village_template


def test_trial_warnings_remain_visible_without_waiting_for_ai(retail, pending_trial):
    page = retail.get(reverse("pop:template_check", args=[pending_trial.pk]))
    assert page.context["verdict"]["state"] == "adjust"
    assert 'value="confirm"' in page.content.decode()
    assert page.context["busy"]  # the optional AI opinion can still arrive later
    response = retail.post(reverse("pop:template_adjust", args=[pending_trial.pk]),
                           {**PARAMS, "period": "19", "village": "SZV", "then": "confirm"})
    query = parse_qs(urlsplit(response.url).query)
    assert (query["week"], query["period"], query["village"]) == ([WEEK.isoformat()], ["19"], ["SZV"])
    pending_trial.refresh_from_db()
    assert pending_trial.is_active and pending_trial.confirmed_by_id == pending_trial.uploaded_by_id
    assert pending_trial.trial[0]["notes"] == ["overflow", "broken"]
    audit = AuditLog.objects.get(event_type="pop_template_confirm", object_id=str(pending_trial.pk))
    assert audit.detail["accepted_trial_warnings"] == [{"page": 6, "notes": ["overflow", "broken"]}]


@pytest.mark.parametrize("status", ["pending", "failed", "unavailable"])
def test_copy_area_can_be_used_without_a_rendered_trial(retail, pending_trial, status, monkeypatch):
    pending_trial.preview_status = status
    pending_trial.preview_at = timezone.now()
    pending_trial.preview_note = "Renderer timeout" if status == "failed" else ""
    pending_trial.save(update_fields=["preview_status", "preview_at", "preview_note"])
    monkeypatch.setattr(render, "available", lambda: status != "unavailable")
    response = retail.get(reverse("pop:template_check", args=[pending_trial.pk]))
    content = response.content.decode()
    assert response.context["frame"] and not response.context["sample_picture"]
    assert 'data-area-box' in content and 'value="confirm"' in content
    if status == "failed":
        assert "Renderer timeout" in content and not response.context["busy"]
    status_response = retail.get(reverse("pop:template_check_status", args=[pending_trial.pk]))
    assert "no-store" in status_response["Cache-Control"]
    response = retail.post(reverse("pop:template_adjust", args=[pending_trial.pk]), {**PARAMS, "then": "confirm"})
    pending_trial.refresh_from_db()
    assert pending_trial.is_active and pending_trial.preview_status == status
    assert parse_qs(urlsplit(response.url).query)["template"] == [pending_trial.slug]
    audit = AuditLog.objects.get(event_type="pop_template_confirm", object_id=str(pending_trial.pk))
    assert audit.detail["preview_status"] == status
    assert "accepted_trial_warnings" not in audit.detail


def test_confirmation_saves_edited_copy_area_and_enables_in_one_submit(retail, pending_trial):
    response = retail.post(reverse("pop:template_adjust", args=[pending_trial.pk]),
                           {**PARAMS, "then": "confirm", "text": "small"})
    pending_trial.refresh_from_db()
    assert pending_trial.is_active and pending_trial.adjust == {"text": "small"}
    assert pending_trial.preview_status == "pending"
    assert parse_qs(urlsplit(response.url).query)["template"] == [pending_trial.slug]
    audit = AuditLog.objects.get(event_type="pop_template_confirm", object_id=str(pending_trial.pk))
    assert audit.detail["adjust"] == {"text": "small"} and audit.detail["preview_status"] == "pending"
    assert "accepted_trial_warnings" not in audit.detail  # old trial results are not for the new settings


def test_uploaded_template_is_usable_when_trial_rendering_fails(retail, monkeypatch):
    monkeypatch.setattr(render, "available", lambda: True)

    def fail(*args, **kwargs):
        raise render.RenderError("Renderer timeout")

    monkeypatch.setattr(render, "render", fail)
    response = upload(retail, make_template(names=None), **JSON)
    template = PopTemplate.objects.get(name="Autumn A4")
    page = retail.get(response.json()["next"])
    assert page.context["frame"] and template.preview_status == "failed" and template.pending
    assert "Renderer timeout" in page.content.decode() and 'value="confirm"' in page.content.decode()
    retail.post(reverse("pop:template_adjust", args=[template.pk]), {**PARAMS, "then": "confirm"})
    template.refresh_from_db()
    assert template.is_active and template.preview_status == "failed"
    assert template.preview_note == "Renderer timeout"


def test_confirming_without_a_preview_still_requires_audit(retail, pending_trial, monkeypatch):
    from apps.audit.events import AuditWriteError

    pending_trial.preview_status = "failed"
    pending_trial.save(update_fields=["preview_status"])

    def fail(*args, **kwargs):
        raise AuditWriteError("audit is unavailable")

    monkeypatch.setattr(library, "_audit", fail)
    response = retail.post(reverse("pop:template_adjust", args=[pending_trial.pk]),
                           {**PARAMS, "then": "confirm"}, follow=True)
    pending_trial.refresh_from_db()
    assert pending_trial.pending and pending_trial.confirmed_at is None
    assert [message.level_tag for message in response.context["messages"]] == ["error"]


def test_failed_preview_can_still_be_retried_instead_of_confirming(retail, pending_trial):
    pending_trial.preview_status, pending_trial.preview_note = "failed", "Renderer timeout"
    pending_trial.save(update_fields=["preview_status", "preview_note"])
    retail.post(reverse("pop:template_adjust", args=[pending_trial.pk]), {**PARAMS, "then": "check"})
    pending_trial.refresh_from_db()
    assert not pending_trial.is_active and pending_trial.preview_status == "pending" and pending_trial.preview_note == ""


def test_unreadable_sample_records_a_failed_preview_instead_of_staying_pending(pending_trial, monkeypatch):
    def invalid_sample(path):
        raise render.RenderError("Sample file cannot be opened")

    monkeypatch.setattr(library.layout, "open_presentation", invalid_sample)
    library.render_previews(pending_trial)
    pending_trial.refresh_from_db()
    assert pending_trial.preview_status == "failed"
    assert pending_trial.preview_note == "Sample file cannot be opened"
    assert pending_trial.review["status"] == "off"


def test_check_again_recovers_stale_preview_but_leaves_a_live_attempt_alone(retail, pending_trial, settings):
    url = reverse("pop:template_adjust", args=[pending_trial.pk])
    pending_trial.preview_status = "pending"
    pending_trial.preview_at = timezone.now()
    live_stamp = pending_trial.preview_at
    pending_trial.save(update_fields=["preview_status", "preview_at"])
    retail.post(url, {**PARAMS, "then": "check"})
    pending_trial.refresh_from_db()
    assert pending_trial.preview_at == live_stamp

    stale = live_stamp - timedelta(seconds=3 * settings.POP_RENDER_TIMEOUT + 1)
    PopTemplate.objects.filter(pk=pending_trial.pk).update(preview_at=stale)
    retail.post(url, {**PARAMS, "then": "check"})
    pending_trial.refresh_from_db()
    assert pending_trial.preview_at > live_stamp and pending_trial.preview_status == "pending"


def test_reopen_restores_generated_template_by_id_not_name_or_tile_order(retail, pictures, village_template):
    retail.post(reverse("pop:generate"), PARAMS)
    job = PopJob.objects.get()
    duplicate = PopTemplate.objects.create(name=village_template.name, version="another", is_active=True,
                                           file=village_template.file.name, preview_status="ready")
    page = retail.get(reverse("pop:index"), {"period": job.period_id})
    assert page.context["selected_template"] == village_template
    assert page.context["shown_job"] == job
    assert [c["picture"] for c in page.context["included"]] == [
        reverse("pop:job_picture", args=[job.pk, n]) for n in (1, 2)]
    other = retail.get(reverse("pop:index"), {**PARAMS, "template": duplicate.slug})
    assert other.context["selected_template"] == duplicate
    assert other.context["shown_job"] is None
    assert all(not c["item"] and c["sketch"] and parse_qs(urlsplit(c["picture"]).query)["template"] == [duplicate.slug]
               for c in other.context["included"])
    assert PopJob.objects.count() == 1


def test_reopen_missing_preview_is_labelled_saved_sketch_not_a_job_picture(retail, pictures, monkeypatch):
    retail.post(reverse("pop:generate"), PARAMS)
    job = PopJob.objects.get()
    real = jobs.preview_path
    monkeypatch.setattr(jobs, "preview_path", lambda j, n: None if n == 1 else real(j, n))
    page = retail.get(reverse("pop:index"), PARAMS)
    missing, intact = page.context["included"]
    assert missing["picture"].startswith(reverse("pop:edit_sketch") + "?")
    assert parse_qs(urlsplit(missing["picture"]).query) == {
        "lease": ["CHLOE1"], "period": [str(job.period_id)], "template": [PARAMS["template"]], "saved": ["1"]}
    assert retail.get(missing["picture"])["Content-Type"] == "image/jpeg"
    assert 'data-card-sketch>示意<' in page.content.decode()
    assert not missing["logo_pending"]
    assert intact["picture"] == reverse("pop:job_picture", args=[job.pk, 2])
    assert retail.get(reverse("pop:job_picture", args=[job.pk, 1])).status_code == 404
    assert PopJob.objects.count() == 1


def test_reopen_all_after_narrow_generation_does_not_claim_a_full_deck(retail, pictures, suzhou_only_offers):
    retail.post(reverse("pop:generate"), {**PARAMS, "village": "SZV"})
    page = retail.get(reverse("pop:index"), PARAMS)
    assert page.context["shown_job"] is None
    assert len(page.context["included"]) == 2
    assert all(c["picture"].startswith(reverse("pop:edit_sketch") + "?") for c in page.context["included"])
    assert all(not c["picture"] for c in page.context["skipped"])


def test_reopen_never_sketches_hidden_jobs_or_unprinted_stores(retail, pictures, suzhou_only_offers, django_user_model):
    retail.post(reverse("pop:generate"), PARAMS)
    other = Client()
    other.force_login(user_in(django_user_model, "retail", "restricted", villages=["SZV"]))
    page = other.get(reverse("pop:index"), {"week": WEEK.isoformat()})
    assert page.context["shown_job"] is None
    assert all(not c["picture"] for c in page.context["included"])
    make_offer("SHV-NO-OFFER")
    page = retail.get(reverse("pop:index"), PARAMS)
    extra = next(c for c in page.context["included"] if c["entry"].store.lease_id == "SHV-NO-OFFER")
    assert not extra["picture"]
