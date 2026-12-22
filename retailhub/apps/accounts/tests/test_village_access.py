"""Users see only their shopping villages in the workbench (apps/accounts)."""

from datetime import timedelta
from io import BytesIO

import pytest
from django.contrib.auth.models import Group
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from apps.accounts.access import allowed_villages
from apps.accounts.models import PopupRole, VillageAccess
from apps.accounts.tests.helpers import give_villages
from apps.audit.models import AuditLog
from apps.events.models import Booking
from apps.offers.models import Offer
from apps.pop.models import PopJob
from apps.pop.tests.helpers import WEEK, make_offer, make_store, user_in
from apps.stores.models import BusinessCalendarWeek

pytestmark = pytest.mark.django_db
Status = Offer.ReviewStatus


@pytest.fixture(autouse=True)
def two_villages():
    make_store("SHV001", "Coach", village_id="SHV", rm="Ellen Ye")
    make_offer("SHV001", review_status=Status.PENDING_REVIEW)
    make_store("SZV001", "Sandro", village_id="SZV", rm="Mia Xu")
    make_offer("SZV001", review_status=Status.PENDING_REVIEW)


@pytest.fixture
def shv(client, django_user_model):
    client.force_login(user_in(django_user_model, "retail", "shv1", villages=["SHV"]))
    return client


def offer(lease_id):
    return Offer.objects.get(submission__lease_id=lease_id)


def test_who_sees_which_villages(django_user_model):
    assert allowed_villages(django_user_model.objects.create_superuser(username="root")) is None
    assert allowed_villages(django_user_model.objects.create_user(username="new")) == frozenset()  # never given any
    assert allowed_villages(user_in(django_user_model, "retail", "hq")) is None  # 全部购物村
    assert allowed_villages(user_in(django_user_model, "retail", "shv1", villages=["SHV"])) == {"SHV"}
    assert allowed_villages(user_in(django_user_model, "retail", "none", villages=[])) == frozenset()


def test_review_page_shows_only_my_village(shv):
    response = shv.get(reverse("offers:review"), {"week": WEEK, "village": "SZV"})  # asking for another village

    assert [row.brand for row in response.context["rows"]] == ["Coach"]
    assert response.context["summary"]["expected"] == 1
    village, rm = response.context["lists"]
    assert ([o["value"] for o in village["options"]], village["selected"]) == (["SHV"], ())  # SZV: not on offer, not applied
    assert [o["value"] for o in rm["options"]] == ["Ellen Ye"]


def test_other_villages_offers_cannot_be_changed(shv):
    target = offer("SZV001")

    response = shv.post(reverse("offers:confirm", args=[target.pk]), {"text_cn": "全场7折", "text_en": "30% OFF"})

    assert response.status_code == 404
    assert offer("SZV001").review_status == Status.PENDING_REVIEW


@pytest.mark.parametrize("own_village,other_village,own_brand", [
    ("SHV", "SZV", "Coach"),
    ("SZV", "SHV", "Sandro"),
])
def test_retail_managers_are_isolated_in_offer_and_popup(client, django_user_model, own_village, other_village, own_brand):
    manager = user_in(django_user_model, "retail", "manager", villages=[own_village])
    # A manually assigned Pop-up group still cannot bypass the Suzhou scope check.
    manager.groups.add(Group.objects.get(name=PopupRole.APPROVER))
    client.force_login(manager)
    filters = {"week": WEEK, "village": other_village}
    offer_page = client.get(reverse("offers:review"), filters)
    assert [row.brand for row in offer_page.context["rows"]] == [own_brand]
    offer_export = client.get(reverse("offers:review_export"), filters)
    workbook = load_workbook(BytesIO(offer_export.content))
    assert [row[1] for row in workbook["Offer Overview"].iter_rows(min_row=2, values_only=True)] == [own_brand]
    report = client.get(reverse("reports:overview"), filters)
    assert [row.brand for row in report.context["rows"]] == [own_brand]
    workbook = load_workbook(BytesIO(client.get(reverse("reports:overview_export"), filters).content))
    assert [row[1] for row in workbook["Offer Strength Review"].iter_rows(min_row=2, values_only=True)] == [own_brand]
    other_offer = offer(f"{other_village}001")
    assert client.post(reverse("offers:confirm", args=[other_offer.pk]), {"text_en": "30% OFF"}).status_code == 404

    today = timezone.localdate()
    monday = today - timedelta(days=today.weekday())
    year, number, _ = monday.isocalendar()
    week = BusinessCalendarWeek.objects.create(monday=monday, week_year=year, week_number=number)
    booking = Booking.objects.create(week=week, requested_by=manager, brand="Suzhou-only proposal")
    booking.units.create(code="M5.1")
    calendar = client.get(reverse("events:calendar"), {"village": other_village})
    detail = reverse("events:detail", args=[booking.pk])
    if own_village == "SHV":
        assert calendar.status_code == client.get(reverse("maintain")).status_code == 403
        assert client.get(detail).status_code == 403
        assert client.get(reverse("events:merchandise", args=[booking.pk])).status_code == 403
        assert client.get(reverse("events:request", args=[monday.isoformat(), "M5.1"])).status_code == 403
        for action in ("approve", "contract", "resubmit"):
            assert client.post(reverse(f"events:{action}", args=[booking.pk])).status_code == 403
    else:
        assert calendar.status_code == 200
        assert b"Suzhou-only proposal" in calendar.content
        assert b"Shanghai" not in calendar.content
        assert client.get(detail).status_code == 200
        suggestions = client.get(reverse("events:request", args=[monday.isoformat(), "M5.1"])).content
        assert b'<option value="Sandro">' in suggestions
        assert b'<option value="Coach">' not in suggestions


def test_overview_and_export_show_only_my_village(client, django_user_model):
    client.force_login(user_in(django_user_model, "viewer", "viewer1", villages=["SZV"]))

    rows = client.get(reverse("reports:overview"), {"week": WEEK}).context["rows"]
    sheet = load_workbook(BytesIO(client.get(reverse("reports:overview_export"), {"week": WEEK}).content))["Offer Strength Review"]

    assert [row.brand for row in rows] == ["Sandro"]
    assert [row[1] for row in sheet.iter_rows(min_row=2, values_only=True)] == ["Sandro"]  # brand: second column


def test_pop_page_is_per_village(shv):
    PopJob.objects.create(week_start=WEEK, village_id="SZV", template="village_a4", template_version="1", file="x.pptx", slide_count=1)
    PopJob.objects.create(week_start=WEEK, village_id="", template="village_a4", template_version="1", file="y.pptx", slide_count=2)

    response = shv.get(reverse("pop:index"), {"week": WEEK})

    assert [o["value"] for o in response.context["lists"][0]["options"]] == ["SHV"]
    assert [card["entry"].store.brand_name for card in response.context["included"]] == ["Coach"]  # the AI's copy counts (v0.43)
    assert response.context["jobs"] == []  # neither the other village's deck nor the all-villages one


def test_pop_cannot_be_made_or_downloaded_for_other_villages(shv):
    shv.post(reverse("pop:generate"), {"week": WEEK, "village": "SZV", "template": "village_a4"}, follow=True)
    assert not PopJob.objects.filter(village_id__contains="SZV").exists()  # another village is never applied

    other = PopJob.objects.create(week_start=WEEK, village_id="SZV", template="village_a4", template_version="1", file="x.pptx", slide_count=1)
    assert shv.get(reverse("pop:download", args=[other.pk])).status_code == 404


def test_offer_overview_counts_only_my_village(shv):
    summary = shv.get(reverse("offers:review"), {"week": WEEK}).context["summary"]

    assert summary["expected"] == 1
    assert summary["total"] == 1


def test_no_village_no_data(client, django_user_model):
    client.force_login(user_in(django_user_model, "retail", "new1", villages=[]))

    review = client.get(reverse("offers:review"), {"week": WEEK})

    assert "还没有分配购物村" in review.content.decode()
    assert review.context["rows"] == [] and review.context["summary"]["expected"] == 0


@pytest.fixture
def superuser_client(client, django_user_model):
    client.force_login(django_user_model.objects.create_superuser(username="root", password="a-long-password-1"))
    return client


def act(client, action, *users):
    return client.post(
        reverse("admin:auth_user_changelist"), {"action": action, "_selected_action": [user.pk for user in users]}, follow=True,
    )


def test_admin_gives_villages_and_it_is_audited(superuser_client, django_user_model):
    user = user_in(django_user_model, "retail", "cassandra", villages=[])

    act(superuser_client, "grant_village_SHV", user)
    act(superuser_client, "grant_village_SZV", user)
    assert VillageAccess.objects.get(user=user).villages == ["SHV", "SZV"]

    act(superuser_client, "grant_all_villages", user)
    act(superuser_client, "clear_villages", user)
    access = VillageAccess.objects.get(user=user)
    assert (access.all_villages, access.villages) == (False, [])

    changes = AuditLog.objects.filter(event_type="user_village_change", object_id=str(user.pk)).order_by("occurred_at")
    assert [change.detail["after"] for change in changes] == [
        {"all_villages": False, "villages": ["SHV"]},
        {"all_villages": False, "villages": ["SHV", "SZV"]},
        {"all_villages": True, "villages": ["SHV", "SZV"]},
        {"all_villages": False, "villages": []},
    ]


def test_admin_lists_users_without_a_village(superuser_client, django_user_model):
    user_in(django_user_model, "retail", "waiting", villages=[])
    user_in(django_user_model, "viewer", "hq")
    user_in(django_user_model, "auditor", "auditor1", villages=[])  # auditors don't work with Offer data

    listed = superuser_client.get(reverse("admin:auth_user_changelist"), {"village": "none"}).context["cl"].result_list
    cards = {card["title"]: card for card in superuser_client.get(reverse("admin:index")).context["rh_cards"]}

    assert [user.username for user in listed] == ["waiting"]
    assert cards["未分配购物村的用户"]["value"] == 1


def test_user_form_has_village_boxes(superuser_client, django_user_model):
    user = give_villages(django_user_model.objects.create_user(username="cassandra"), ["SHV"])

    form = superuser_client.get(reverse("admin:auth_user_change", args=[user.pk])).content.decode()

    assert 'name="village_access-0-all_villages"' in form
    assert 'value="SHV"' in form and 'value="SZV"' in form


def test_a_deck_covers_the_ticked_villages_and_only_their_users_see_it(django_user_model):
    from apps.pop.jobs import deck_villages, visible_jobs
    from apps.stores.scope import Scope

    both = PopJob.objects.create(week_start=WEEK, village_id="SHV,SZV", template="t", template_version="1", file="a.pptx", slide_count=2)
    shv_only = PopJob.objects.create(week_start=WEEK, village_id="SHV", template="t", template_version="1", file="b.pptx", slide_count=1)
    every = PopJob.objects.create(week_start=WEEK, village_id="", template="t", template_version="1", file="c.pptx", slide_count=3)

    assert set(visible_jobs(frozenset({"SHV"}))) == {shv_only}
    assert set(visible_jobs(frozenset({"SHV", "SZV"}))) == {both, shv_only}
    assert set(visible_jobs(None)) == {both, shv_only, every}
    # Nothing ticked: a limited user's deck covers all of their villages, someone who sees all: every village.
    assert deck_villages(Scope(), frozenset({"SZV", "SHV"})) == ("SHV", "SZV")
    assert deck_villages(Scope(), None) == ()
    assert deck_villages(Scope(("SZV",)), None) == ("SZV",)


def test_decks_from_before_keep_their_unassigned_rm():
    job = PopJob(village_id="SHV", retail_manager="__unassigned__")

    assert job.rms == ("未分配",)
