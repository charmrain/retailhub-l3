"""Edit POP (Cassandra's v11 design 6.5): one store's POP page changed for one period only."""

import io

import pytest
from django.urls import reverse
from pptx import Presentation

from apps.audit.events import AuditWriteError
from apps.audit.models import AuditLog
from apps.offers.models import Offer
from apps.pop import edits, jobs
from apps.pop.models import PopEdit, PopJob
from apps.pop.tests.helpers import JOSEPH_CN, WEEK, make_offer, make_store, user_in

pytestmark = pytest.mark.django_db
EDITED_CN, EDITED_EN = "全场5折起", "UP TO 50% OFF"


@pytest.fixture(autouse=True)
def joseph(village_template):
    make_store("JOSEH1", "Joseph", village_id="SHV", brand_identity="15669")
    make_offer("JOSEH1")
    return village_template


@pytest.fixture
def retail(client, django_user_model):
    client.force_login(user_in(django_user_model, "retail", "retail1"))
    return client


def save(client, lease="JOSEH1", **data):
    return client.post(reverse("pop:edit_save"), {"week": WEEK.isoformat(), "lease": lease, "brand": "Joseph",
                                                   "cn": EDITED_CN, "en": EDITED_EN, **data},
                       HTTP_ACCEPT="application/json")


def test_an_edit_is_kept_apart_from_the_master_offer(retail):
    response = save(retail)

    assert response.json() == {"ok": True}
    edit = PopEdit.objects.get()
    assert (edit.week_start, edit.lease_id, edit.text_cn, edit.text_en, edit.brand_name) == (WEEK, "JOSEH1", EDITED_CN, EDITED_EN, "")
    assert edit.master_cn == JOSEPH_CN
    assert Offer.objects.get().final_text_cn == JOSEPH_CN  # the Master Offer stays as confirmed
    assert AuditLog.objects.get(event_type="pop_edit_save").detail["text_cn"] == EDITED_CN


def test_both_languages_are_needed(retail):
    response = save(retail, en=" ")

    assert response.status_code == 400 and "中文和英文都要填写" in response.json()["error"]
    assert not PopEdit.objects.exists()


def test_the_generated_deck_prints_the_edit(retail, joseph):
    save(retail)

    retail.post(reverse("pop:generate"), {"week": WEEK.isoformat(), "template": joseph.slug})

    job = PopJob.objects.get()
    item = job.items.get()
    assert item.edited and item.text_cn == JOSEPH_CN  # the item keeps the Master Offer, so "changed" still works
    deck = Presentation(io.BytesIO(jobs.file_path(job).read_bytes()))
    texts = " ".join(shape.text_frame.text for shape in deck.slides[0].shapes if shape.has_text_frame)
    assert "5折起" in texts and JOSEPH_CN[:4] not in texts


def test_removing_an_edit_goes_back_to_the_master_offer(retail):
    save(retail)

    save(retail, action="remove")

    assert not PopEdit.objects.exists()
    assert AuditLog.objects.filter(event_type="pop_edit_remove").exists()


def test_the_card_says_when_the_offer_changed_after_the_edit(retail, joseph):
    save(retail)
    Offer.objects.update(final_text_cn="全场6折起", final_text_en="UP TO 40% OFF")

    card = next(card for card in retail.get(reverse("pop:index"), {"week": WEEK.isoformat(), "template": joseph.slug}).context["cards"]
                if card["entry"].store.lease_id == "JOSEH1")

    assert card["edit"] and card["edit_stale"] and card["pop_cn"] == EDITED_CN


def test_the_sketch_is_drawn_with_the_copy_being_typed(retail, joseph):
    response = retail.get(reverse("pop:edit_sketch"), {"week": WEEK.isoformat(), "lease": "JOSEH1", "template": joseph.slug,
                                                        "brand": "Joseph", "cn": EDITED_CN, "en": EDITED_EN})

    assert response["Content-Type"] == "image/jpeg" and response.content[:2] == b"\xff\xd8"


def test_only_stores_in_my_villages_whose_pop_is_printed(client, django_user_model):
    make_store("BONPS2", "Bonpoint", village_id="SZV", unit_no="B2")  # never submitted: no POP
    client.force_login(user_in(django_user_model, "retail", "suzhou1", villages=["SZV"]))

    assert save(client).status_code == 404  # Joseph is in Shanghai
    assert save(client, lease="BONPS2").status_code == 404
    assert not PopEdit.objects.exists()


def test_nothing_is_saved_when_the_audit_fails(retail, monkeypatch):
    def fail(*args, **kwargs):
        raise AuditWriteError("db down")

    monkeypatch.setattr(edits, "record_event", fail)

    assert save(retail).status_code == 503
    assert not PopEdit.objects.exists()


def test_viewers_cannot_edit(client, django_user_model):
    client.force_login(user_in(django_user_model, "viewer", "viewer1"))

    assert save(client).status_code == 403
