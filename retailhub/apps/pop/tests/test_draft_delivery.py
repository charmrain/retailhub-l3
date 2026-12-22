"""C020: complete editable drafts for layout-only exceptions, never for failed content/I/O."""
import pytest
from django.urls import reverse
from pptx import Presentation

from apps.audit.events import AuditWriteError
from apps.pop import composition, delivery, jobs, validation
from apps.pop.models import PopJob
from apps.pop.tests.test_layout_delivery import scenario, renderer
from apps.pop.tests.helpers import WEEK
from apps.pop.textfit import Spec

pytestmark = pytest.mark.django_db


def generate(scenario):
    client, template, _ = scenario
    client.post(reverse("pop:generate"), {"week": WEEK.isoformat(), "template": template.slug})
    return PopJob.objects.latest("pk")


def long_copy(offer):
    offer.final_text_cn = "超长商品名称" * 80 + "满1,000元减100元"
    offer.final_text_en = "ITEMS WITH A VERY LONG DESCRIPTION " * 60 + "SPEND 1,000 RMB AND SAVE 100 RMB"
    offer.save(update_fields=["final_text_cn", "final_text_en"])


def test_overflow_publishes_complete_editable_draft_with_persistent_warnings(scenario):
    client, template, offer = scenario
    long_copy(offer)
    job = generate(scenario)
    assert job.status == "done" and job.file_ready, job.error
    state = jobs.layout_manifest(job)
    assert state["status"] == "needs-review" and not state["geometry_checked"]
    assert state["review_pages"][0]["page"] == 1
    assert "review" in job.items.get().notes
    assert validation.check_written(jobs.file_path(job), state["plans"]) == []
    prs = Presentation(jobs.file_path(job))
    assert "DRAFT" in prs.core_properties.title
    assert "Ecco" in prs.slides[0].notes_slide.notes_text_frame.text
    assert "DRAFT" in jobs.download_name(job)
    status = client.get(reverse("pop:job_status", args=[job.pk])).json()
    assert status["needs_review"] and status["review_pages"][0]["brand"] == "Ecco"
    assert ["review", "打印前需调整"] in status["items"]["E1"]["flags"]
    page = client.get(reverse("pop:index"), {"week": WEEK.isoformat(), "template": template.slug})
    html = page.content.decode()
    assert "待调整稿" in html and "Ecco" in html
    assert "data-review-pages" in html
    # Reload must not hide the finished draft warning/download panel.
    panel = html.split('data-progress', 1)[0].rsplit('<div', 1)[-1]
    assert ' hidden' not in panel
    download = client.get(reverse("pop:download", args=[job.pk]))
    assert download.status_code == 200 and "DRAFT" in download["Content-Disposition"]


def test_layout_only_render_exhaustion_is_a_draft_not_a_failed_deck(scenario, settings, monkeypatch):
    calls = renderer(monkeypatch, settings)
    monkeypatch.setattr(validation, "check_rendered", lambda *a, **k: ["render-visible-bounds"])
    job = generate(scenario)
    assert job.status == "done" and job.file_ready and len(calls) <= composition.MAX_CANDIDATES
    assert jobs.layout_manifest(job)["status"] == "needs-review"
    assert jobs.progress(job)["needs_review"]
    assert job.preview_dir.joinpath("1.jpg").is_file()


def test_overflow_still_generates_previews_and_keeps_full_ppt_text(scenario, settings, monkeypatch):
    long_copy(scenario[2])
    renderer(monkeypatch, settings)
    job = generate(scenario)
    assert job.file_ready and job.previews_done == 1, job.error
    assert jobs.progress(job)["needs_review"]
    assert validation.check_written(jobs.file_path(job), jobs.layout_manifest(job)["plans"]) == []


def test_missing_written_content_is_not_publishable_as_a_draft(scenario, monkeypatch):
    long_copy(scenario[2])
    monkeypatch.setattr(validation, "check_written", lambda *a: [{"page": 1, "errors": ["source-coverage:cn"]}])
    job = generate(scenario)
    assert job.status == "failed" and not job.file_ready and not jobs.file_path(job).exists()


def test_missing_rendered_content_is_still_a_failure(scenario, settings, monkeypatch):
    renderer(monkeypatch, settings, permanent=True)
    job = generate(scenario)
    assert job.status == "failed" and not job.file_ready


@pytest.mark.parametrize("failure", ["copy", "manifest", "audit"])
def test_failed_publication_never_reports_a_ready_draft(scenario, monkeypatch, failure):
    long_copy(scenario[2])
    if failure == "copy":
        monkeypatch.setattr(delivery.shutil, "copyfile", lambda *a, **k: (_ for _ in ()).throw(OSError("disk write failed")))
    elif failure == "manifest":
        original = delivery._save
        def fail_final(job, state):
            if state.get("published_at"):
                raise OSError("manifest write failed")
            return original(job, state)
        monkeypatch.setattr(delivery, "_save", fail_final)
    else:
        monkeypatch.setattr(jobs, "_audit", lambda *a: (_ for _ in ()).throw(AuditWriteError("audit failed")))
    job = generate(scenario)
    assert job.status == "failed" and not job.file_ready
    assert not jobs.file_path(job).exists()


def test_normal_delivery_is_not_mislabeled_as_draft(scenario):
    job = generate(scenario)
    assert job.file_ready and job.status == "done"
    assert not jobs.progress(job)["needs_review"]
    assert "DRAFT" not in jobs.download_name(job)


def test_finished_template_tries_tighter_spacing_before_exporting_a_draft():
    pairs = [("指定商品", "SELECTED ITEMS"), ("2件7.5折", "BUY 2 GET 25% OFF"),
             ("3件6.5折", "BUY 3 GET 35% OFF"), ("4件5.5折", "BUY 4 GET 45% OFF"),
             ("部分商品4折起", "SELECTED ITEMS UP TO 60% OFF")]
    spec = Spec(88, .315, from_finished_pages=True, pair_gap_ratio=.78, inner_gap_cm=.2)
    plans = composition.candidates(pairs, 17, 15.65, spec, 2.73, 1.37)
    assert any(not plan.fit.overflow for plan in plans)
    assert plans[0].fit.cn_pt >= spec.cn_min_pt


def test_impossible_draft_prefers_compact_full_copy_not_an_88pt_overflow():
    pairs = [("精选商品满1,000元减100元" * 20, "SELECTED ITEMS SPEND 1,000 RMB SAVE 100 RMB " * 20)]
    spec = Spec(88, .315, from_finished_pages=True, pair_gap_ratio=.78, inner_gap_cm=.2)
    plan = composition.candidates(pairs, 17, 8, spec, 3, 1.37)[0]
    assert plan.fit.overflow and plan.fit.cn_pt == spec.cn_min_pt
    from apps.pop.structure import content_key
    assert all(content_key("".join(row[language] for row in plan.pairs)) == content_key(pairs[0][language])
               for language in (0, 1))
