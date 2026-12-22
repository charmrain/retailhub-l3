"""A single-page logo change is not a copy edit, a template change or a brand preference."""
from datetime import timedelta
from io import BytesIO

import pytest
from django.urls import reverse
from pptx import Presentation

from apps.audit.events import AuditWriteError
from apps.audit.models import AuditLog
from apps.offers.models import Offer, OfferPeriod
from apps.pop import edits, jobs, library, sketch
from apps.pop.logos import store_image
from apps.pop.models import BrandLogo, PopEdit, PopJob, PopLogoEdit
from apps.pop.tests.helpers import WEEK, make_offer, make_store, user_in
from apps.pop.tests.samples import VILLAGE_A4, wordmark

pytestmark = pytest.mark.django_db


@pytest.fixture
def page(client, django_user_model, village_template):
    client.force_login(user_in(django_user_model, "retail", "retail-size"))
    make_store("A1", "Joseph", village_id="SHV")
    offer = make_offer("A1")
    store_image(BrandLogo(brand="JOSEPH", display_scale=110), wordmark(), "png")
    return {"period": offer.submission.period_id, "template": village_template.slug, "lease": "A1"}


def resize(client, page, percent, **extra):
    return client.post(reverse("pop:edit_save"), {**page, "action": "logo", "logo_percent": percent, **extra},
                       HTTP_ACCEPT="application/json")


def card(client, page):
    response = client.get(reverse("pop:index"), page)
    return next(item for item in response.context["cards"] if item["entry"].store.lease_id == page["lease"])


def generate(client, page):
    client.post(reverse("pop:generate"), page)
    job = PopJob.objects.latest("pk")
    assert job.file_ready, job.error
    return job


def geometry(job, lease):
    item = job.items.get(lease_id=lease)
    slide = Presentation(BytesIO(jobs.file_path(job).read_bytes())).slides[item.page - 1]
    logo, = [shape for shape in slide.shapes if shape.name.startswith("Logo ")]
    return logo.width.cm, logo.height.cm, logo.left.cm + logo.width.cm / 2


def test_page_size_sketch_and_print_are_proportional_and_isolated(client, page, monkeypatch):
    make_store("B1", "Joseph", village_id="SZV", unit_no="B1")
    make_offer("B1")
    first = generate(client, page)
    old_bytes = jobs.file_path(first).read_bytes()
    w, h, centre = geometry(first, "A1")
    assert resize(client, page, 120, x=99, y=99).json() == {"ok": True}
    assert not PopEdit.objects.exists()
    assert card(client, page)["logo_pending"]
    assert card(client, {**page, "lease": "B1"})["logo_percent"] == 100
    assert BrandLogo.objects.get().display_scale == 110
    assert AuditLog.objects.get(event_type="pop_logo_resize").detail["percent"] == 120
    Offer.objects.filter(submission__lease_id="A1").update(final_text_cn="全场6折起", final_text_en="UP TO 40% OFF")
    active = card(client, page)
    assert active["logo_percent"] == 120 and active["pop_cn"] == "全场6折起"
    # A new Master with fewer lines has its own automatic base. Measure it without
    # the page override, not from the previous two-offer deck.
    plans = []
    plan = sketch.plan_page

    def capture(*args, **kwargs):
        result = plan(*args, **kwargs)
        plans.append(result)
        return result

    monkeypatch.setattr(sketch, "plan_page", capture)
    for override in [{"logo_percent": 100}, {"logo_percent": 85}, {}]:
        response = client.get(reverse("pop:edit_sketch"), {**page, "cn": active["pop_cn"], "en": active["pop_en"], **override})
        assert response["Content-Type"] == "image/jpeg"
    assert active["picture"].startswith(reverse("pop:edit_sketch") + "?")
    assert client.get(active["picture"])["Content-Type"] == "image/jpeg"
    assert plans[3].logo.width == plans[2].logo.width
    assert plans[3].pairs == plans[2].pairs
    assert plans[0].logo.width > w
    w, h = plans[0].logo.width, plans[0].logo.height
    assert plans[1].logo.width == pytest.approx(w * .85, abs=.001)
    second = generate(client, page)
    assert geometry(second, "A1") == pytest.approx((w * 1.2, h * 1.2, centre), abs=.001)
    assert geometry(second, "A1")[:2] == pytest.approx((plans[2].logo.width, plans[2].logo.height), abs=.001)
    assert geometry(second, "B1") == geometry(first, "B1")
    assert not card(client, page)["logo_pending"]
    assert jobs.file_path(first).read_bytes() == old_bytes
    item = second.items.get(lease_id="A1")
    frozen = jobs.layout_manifest(second)["inputs"][item.page - 1]
    assert (frozen["logo_percent"], frozen["copy_source"], frozen["text_cn"]) == (120, "master", "全场6折起")
    assert resize(client, page, 100).status_code == 200
    assert card(client, page)["logo_pending"] and not PopLogoEdit.objects.exists()
    assert geometry(generate(client, page), "A1") == pytest.approx((w, h, centre), abs=.001)


def test_template_and_same_start_period_are_distinct(client, page):
    assert resize(client, page, 95).status_code == 200
    other = library.add(VILLAGE_A4.read_bytes(), "Another layout", activate=True)
    assert card(client, {**page, "template": other.slug})["logo_percent"] == 100
    submission = Offer.objects.get().submission
    submission.period = OfferPeriod.for_dates(WEEK, WEEK + timedelta(days=3))
    submission.valid_until = submission.period.end_date
    submission.save()
    assert card(client, {**page, "period": submission.period_id})["logo_percent"] == 100


def test_copy_and_logo_can_be_saved_together_and_reset_independently(client, page):
    assert resize(client, page, 135, action="save", cn="全场6折起", en="UP TO 40% OFF").status_code == 200
    original = PopEdit.objects.get()
    assert resize(client, page, 100).status_code == 200
    assert not PopLogoEdit.objects.exists() and PopEdit.objects.get().updated_at == original.updated_at
    assert resize(client, page, 80).status_code == 200
    client.post(reverse("pop:edit_save"), {**page, "action": "remove"})
    assert not PopEdit.objects.exists() and PopLogoEdit.objects.get().percent == 80


def test_bad_input_and_audit_failure_leave_both_edits_untouched(client, page, monkeypatch):
    assert resize(client, page, 115).status_code == 200
    for bad in (0, -1, 51, 201, "abc", "1.2"):
        assert resize(client, page, bad).status_code == 400
    assert resize(client, page, 120, action="save", cn="未填英文").status_code == 400
    assert resize(client, {**page, "template": "999999"}, 120).status_code == 400
    assert PopLogoEdit.objects.get().percent == 115 and not PopEdit.objects.exists()
    assert AuditLog.objects.filter(event_type="pop_logo_resize").count() == 1

    def fail(*args, **kwargs):
        raise AuditWriteError("unavailable")

    monkeypatch.setattr(edits, "record_event", fail)
    assert resize(client, page, 100).status_code == 503
    assert PopLogoEdit.objects.get().percent == 115


def test_missing_logo_and_other_villages(client, page, django_user_model):
    make_store("C1", "No image", village_id="SZV")
    make_offer("C1")
    missing = {**page, "lease": "C1"}
    assert not card(client, missing)["has_logo"]
    assert resize(client, missing, 120).status_code == 400
    client.force_login(user_in(django_user_model, "retail", "restricted-size", villages=["SZV"]))
    assert resize(client, page, 120).status_code == 404
    assert client.get(reverse("pop:edit_sketch"), page).status_code == 404
    assert not PopLogoEdit.objects.exists()
