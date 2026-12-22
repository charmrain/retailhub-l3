"""Winner publication and effective-copy snapshots through normal HTTP generation."""
from pathlib import Path
import pytest
from django.urls import reverse
from PIL import Image
from pptx import Presentation

from apps.pop import jobs, render, tasks
from apps.pop.models import PopJob,PopEdit
from apps.pop.tests.helpers import WEEK,make_store,make_offer,user_in

pytestmark=pytest.mark.django_db


@pytest.fixture
def scenario(client,django_user_model,village_template):
    user=user_in(django_user_model,'retail','structure-retail')
    client.force_login(user)
    make_store('E1','Ecco');offer=make_offer('E1')
    return client,village_template,offer


def renderer(monkeypatch,settings,failures=0,permanent=False):
    settings.POP_PREVIEWS=True
    monkeypatch.setattr(render,'available',lambda:True)
    calls=[]
    def draw(path,out_dir,pages=None,on_page=None,texts=None):
        job=PopJob.objects.latest('pk')
        assert not job.file_ready and not jobs.file_path(job).exists()
        slides=list(Presentation(path).slides);out_dir=Path(out_dir);out_dir.mkdir(parents=True,exist_ok=True)
        calls.append(path);made={}
        for n,slide in enumerate(slides,1):
            target=out_dir/f'{n}.jpg';Image.new('RGB',(21,30),'white').save(target);made[n]=target
            if texts is not None:
                texts[n]=[p.text for s in slide.shapes if s.has_text_frame for p in s.text_frame.paragraphs]
                if permanent or len(calls)<=failures:texts[n]=['simulated incorrect render']
            if on_page:on_page(n,len(slides))
        return made
    monkeypatch.setattr(render,'render',draw)
    return calls


def test_effective_edit_snapshot_is_separate_from_master_comparison(scenario):
    client,template,offer=scenario
    PopEdit.objects.create(week_start=WEEK,lease_id='E1',brand_name='Edited brand',text_cn='正价商品3件折上8折',text_en='REGULAR-PRICED ITEMS BUY 3 GET EXTRA 20% OFF',master_cn=offer.master_cn,master_en=offer.master_en)
    client.post(reverse('pop:generate'),{'week':WEEK.isoformat(),'template':template.slug})
    job=PopJob.objects.get();snapshot=jobs.layout_manifest(job)
    assert job.file_ready and job.items.get().text_cn==offer.master_cn
    assert snapshot['inputs'][0]['text_cn']=='正价商品3件折上8折'
    assert snapshot['inputs'][0]['brand_name']=='Edited brand'
    assert snapshot['inputs'][0]['copy_source']=='edit'
    assert snapshot['plans'][0]['source_cn']==snapshot['inputs'][0]['text_cn']
    assert snapshot['status']=='not-rendered'


def test_actual_render_failure_uses_next_frozen_candidate_before_publication(scenario,settings,monkeypatch):
    client,template,offer=scenario
    calls=renderer(monkeypatch,settings,failures=1)
    client.post(reverse('pop:generate'),{'week':WEEK.isoformat(),'template':template.slug})
    job=PopJob.objects.get();snapshot=jobs.layout_manifest(job)
    assert job.status=='done' and job.file_ready
    assert 1<len(calls)<=6
    assert snapshot['ranks'][0]>0 and snapshot['attempts'][0]['failures']
    assert snapshot['attempts'][-1]['failures']==[]
    assert snapshot['file_sha256']
    assert job.preview_dir.joinpath('1.jpg').exists()
    assert job.items.get().cn_pt==snapshot['results'][0]['cn_pt']


def test_all_candidates_failing_never_publishes_a_different_or_invalid_deck(scenario,settings,monkeypatch):
    client,template,offer=scenario
    calls=renderer(monkeypatch,settings,permanent=True)
    client.post(reverse('pop:generate'),{'week':WEEK.isoformat(),'template':template.slug})
    job=PopJob.objects.get()
    assert job.status=='failed' and not job.file_ready
    assert not jobs.file_path(job).exists() and len(calls)<=6
    assert jobs.layout_manifest(job)['status']=='render-layout-exhausted'


def test_renderer_service_failure_is_not_a_business_review_or_download(scenario,settings,monkeypatch):
    client,template,offer=scenario
    settings.POP_PREVIEWS=True;monkeypatch.setattr(render,'available',lambda:True)
    def fail(*args,**kwargs):raise render.RenderError('conversion unavailable')
    monkeypatch.setattr(render,'render',fail)
    client.post(reverse('pop:generate'),{'week':WEEK.isoformat(),'template':template.slug})
    job=PopJob.objects.get()
    assert job.status=='failed' and not job.file_ready
    assert jobs.layout_manifest(job)['status']=='render-service-failed'


def test_unchanged_quick_sketch_reuses_the_final_winner_rank(scenario,settings,monkeypatch):
    from apps.pop import delivery
    from apps.pop.generator import Page
    client,template,offer=scenario
    renderer(monkeypatch,settings,failures=1)
    client.post(reverse('pop:generate'),{'week':WEEK.isoformat(),'template':template.slug})
    job=PopJob.objects.get();state=jobs.layout_manifest(job)
    page=Page('Ecco',offer.master_cn,offer.master_en)
    assert delivery.with_winner(template,page).layout_rank==state['ranks'][0]>0
    changed=Page('Ecco','全场7折起','ALL ITEMS UP TO 30% OFF')
    assert delivery.with_winner(template,changed).layout_rank==0


def test_candidate_retry_does_not_reread_offer_changed_during_render(scenario,settings,monkeypatch):
    from apps.offers.models import Offer
    client,template,offer=scenario
    original=offer.master_cn
    renderer(monkeypatch,settings,failures=1)
    draw=render.render
    def changed(*args,**kwargs):
        Offer.objects.filter(pk=offer.pk).update(final_text_cn="全场6折起",final_text_en="ALL ITEMS UP TO 40% OFF")
        return draw(*args,**kwargs)
    monkeypatch.setattr(render,'render',changed)
    client.post(reverse('pop:generate'),{'week':WEEK.isoformat(),'template':template.slug})
    job=PopJob.objects.get();state=jobs.layout_manifest(job)
    assert job.status=='done' and state['plans'][0]['source_cn']==original
    assert job.items.get().changed


@pytest.mark.parametrize("cn_sep,en_sep,wide_numeric_punctuation", [
    ("，", ", ", False), (",", ",", False), ("，", "，", False), ("，", ", ", True),
])
def test_overview_saved_copy_prints_one_bilingual_block_per_offer(scenario, cn_sep, en_sep, wide_numeric_punctuation):
    client, template, offer = scenario
    # A previously generated job is a historical snapshot, not something an edit can update.
    generate = reverse("pop:generate")
    params = {"week": WEEK.isoformat(), "template": template.slug}
    assert client.post(generate, params).status_code == 302
    prior_job = PopJob.objects.get()
    previous = jobs.file_path(prior_job).read_bytes()
    rows = [
        ("精选商品", "SELECTED ITEMS"),
        ("2件折上9折", "BUY 2 GET EXTRA 10% OFF"),
        ("3件折上8.8折", "BUY 3 GET EXTRA 12% OFF"),
    ]
    if wide_numeric_punctuation:
        rows[-1] = ("3件折上8．8折", "BUY 3 GET EXTRA 12％ OFF")
    cn, en = cn_sep.join(c for c, _ in rows), en_sep.join(e for _, e in rows)
    response = client.post(reverse("offers:confirm", args=[offer.pk]), {
        "text_cn": cn, "text_en": en, "promote": "on", "source_version": offer.submission.source_version,
    }, HTTP_ACCEPT="application/json")
    assert response.status_code == 200
    offer.refresh_from_db()
    assert (offer.final_text_cn, offer.final_text_en) == (cn, en)
    assert client.post(generate, params).status_code == 302
    job = PopJob.objects.latest("pk")
    assert job.pk != prior_job.pk and job.file_ready
    plan = jobs.layout_manifest(job)["plans"][0]
    assert (plan["source_cn"], plan["source_en"], plan["copy_source"]) == (cn, en, "master")
    assert plan["aligned"] and plan["offer_count"] == 2
    slides = Presentation(jobs.file_path(job)).slides
    copy = next(shape for shape in slides[0].shapes if shape.name == "POP 文案")
    printed = [para.text.strip() for para in copy.text_frame.paragraphs if para.text.strip()]
    assert printed == [line for row in rows for line in row]
    assert jobs.file_path(prior_job).read_bytes() == previous
