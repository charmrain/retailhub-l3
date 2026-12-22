import re
from datetime import date

import pytest
from django.contrib.auth.models import Group
from django.urls import reverse

from apps.accounts.tests.helpers import give_villages
from apps.audit.events import AuditWriteError
from apps.audit.models import AuditLog
from apps.offers import review
from apps.offers.models import Offer, OfferPeriod, OfferSubmission
from apps.offers.processing import process_due
from apps.offers.sync import run_incremental
from apps.offers.tests.helpers import FakeClient, at, remote
from apps.stores.brands import brand_key
from apps.stores.models import Store

pytestmark = pytest.mark.django_db
WEEK = "2026-11-02"


def make_store(lease_id, brand_name, village_id="SH1", unit_no="A1"):
    Store.objects.create(
        lease_id=lease_id, village_id=village_id, lease_type="Retail", unit_no=unit_no, brand_name=brand_name,
        brand_key=brand_key(brand_name), open_date=date(2025, 1, 1), synced_at=at(1),
    )


def user_in(django_user_model, group, username, villages=None):
    """A user with a role; sees every village unless `villages` lists some (or none)."""
    user = django_user_model.objects.create_user(username=username, password="a-long-password-1")
    if group:
        user.groups.add(Group.objects.get(name=group))
    return give_villages(user, villages)


@pytest.fixture(autouse=True)
def week_of_offers():
    make_store("GGOOH3", "Golden Goose")
    make_store("ISMIS1", "Issey Miyake")
    make_store("ERDOS9", "Erdos", village_id="SZ1")
    make_store("BONPS2", "Bonpoint", village_id="SZ1")  # never submitted: shows as missing
    run_incremental(FakeClient([
        remote(id="OF1", lease_id="GGOOH3", offer_text="selected items 30% off"),
        remote(id="OF2", lease_id="ERDOS9", offer_text="正价商品2件9折"),
        remote(id="OF3", lease_id="ISMIS1", status="no_offer", offer_text=""),
    ]))
    process_due()


@pytest.fixture
def retail(client, django_user_model):
    client.force_login(user_in(django_user_model, "retail", "retail1"))
    return client


def offer(lease_id):
    return Offer.objects.get(submission__lease_id=lease_id)


def page(client, **params):
    return client.get(reverse("offers:review"), {"week": WEEK, **params})


def post(client, name, offer_id=None, follow=False, **data):
    return client.post(reverse(f"offers:{name}", args=[offer_id] if offer_id else []), data, follow=follow)


def messages_of(response):
    return [str(message) for message in response.context["messages"]]


def test_roles_can_review_as_designed():
    def codenames(group):
        permissions = Group.objects.get(name=group).permissions.filter(
            content_type__app_label="offers", codename__in=["view_offer", "change_offer", "add_offer", "delete_offer"]
        )
        return set(permissions.values_list("codename", flat=True))

    assert codenames("retail") == codenames("admin") == {"view_offer", "change_offer"}
    assert codenames("viewer") == {"view_offer"}
    assert codenames("auditor") == set()


def test_page_needs_login_and_a_role(client, django_user_model):
    assert page(client).status_code == 302
    client.force_login(user_in(django_user_model, None, "nobody"))
    assert page(client).status_code == 403


def test_viewer_sees_the_week_without_edit_controls(client, django_user_model):
    client.force_login(user_in(django_user_model, "viewer", "viewer1"))

    content = page(client).content.decode()

    assert "Golden Goose" in content
    assert 'name="text_cn"' not in content


def test_retail_gets_edit_forms(retail):
    content = page(retail).content.decode()
    assert 'name="text_cn"' in content
    assert "Selected items 30% off" in content


def test_week_navigation(retail):
    content = page(retail, week="2026-11-12").content.decode()  # any day maps to its two-week period

    assert "2026/11/02–2026/11/15" in content
    assert 'name="period"' in content and 'data-date-input="start"' in content and 'data-date-input="end"' in content


def test_counts_and_missing_stores(retail):
    summary = page(retail).context["summary"]

    assert (summary["expected"], summary["filled"], summary["need_review"], summary["total"]) == (4, 3, 0, 3)
    assert [store.lease_id for store in summary["missing"]] == ["BONPS2"]


def test_flagged_offers_come_first(retail):
    Offer.objects.filter(submission__lease_id="GGOOH3").update(flags=[{"code": "too_long", "message": "中文太长"}])

    brands = [row.brand for row in page(retail).context["rows"]]

    assert brands == ["Golden Goose", "Erdos", "Issey Miyake"]


def test_village_and_status_filters(retail):
    in_suzhou = page(retail, village="SZ1")
    assert [row.brand for row in in_suzhou.context["rows"]] == ["Erdos"]
    assert in_suzhou.context["summary"]["expected"] == 2

    Offer.objects.filter(submission__lease_id="ERDOS9").update(flags=[{"code": "ambiguous", "message": "?"}])
    need_review = page(retail, status="need_review")
    assert [row.brand for row in need_review.context["rows"]] == ["Erdos"] and need_review.context["missing"] == []


def test_confirm_stores_the_master_offer_and_audits(retail):
    target = offer("GGOOH3")
    back = f"{reverse('offers:review')}?week={WEEK}"

    response = post(retail, "confirm", target.pk, text_cn="精选商品7折", text_en="SELECTED ITEMS 30% OFF", promote="on", next=back)

    assert (response.status_code, response.url) == (302, back)
    target.refresh_from_db()
    assert (target.review_status, target.final_text_cn, target.final_text_en) == ("confirmed", "精选商品7折", "SELECTED ITEMS 30% OFF")
    assert target.reviewed_by.username == "retail1"
    event = AuditLog.objects.get(event_type="offer_confirm")
    assert event.object_id == str(target.pk)
    assert event.detail["changes"]["final_text_en"] == ["", "SELECTED ITEMS 30% OFF"]
    assert event.detail["edited_from_ai"] is True


def test_changing_a_confirmed_offer_is_an_edit(retail):
    target = offer("GGOOH3")
    post(retail, "confirm", target.pk, text_cn="精选商品7折", text_en="SELECTED ITEMS 30% OFF", promote="on")

    post(retail, "confirm", target.pk, text_cn="精选商品7折", text_en="SELECTED ITEMS 30% OFF", promote="")

    assert offer("GGOOH3").promote is False
    assert AuditLog.objects.get(event_type="offer_edit").detail["changes"] == {"promote": [True, False]}


def test_one_language_alone_is_refused(retail):
    response = post(retail, "confirm", offer("GGOOH3").pk, follow=True, text_cn="精选商品7折", text_en=" ")

    assert offer("GGOOH3").review_status == "pending_review"
    assert any("中文和英文要都填写；本期没有 Offer 就都留空" in message for message in messages_of(response))


def test_changed_numbers_are_saved_with_a_warning(retail):
    response = post(retail, "confirm", offer("GGOOH3").pk, follow=True, text_cn="精选商品6折", text_en="SELECTED ITEMS 40% OFF", promote="on")

    assert offer("GGOOH3").review_status == "confirmed"
    assert any("数字和原文对不上" in message for message in messages_of(response))
    assert AuditLog.objects.get(event_type="offer_confirm").detail["warnings"]


def test_viewer_cannot_change_anything(client, django_user_model):
    client.force_login(user_in(django_user_model, "viewer", "viewer1"))

    assert post(client, "confirm", offer("GGOOH3").pk, text_cn="x", text_en="y").status_code == 403
    assert offer("GGOOH3").review_status == "pending_review"


def test_saving_without_copy_is_no_offer(retail):
    target = offer("GGOOH3")

    response = post(retail, "confirm", target.pk, follow=True, text_cn=" ", text_en="", promote="on")

    target.refresh_from_db()
    assert (target.review_status, target.final_text_cn, target.final_text_en) == ("no_offer", "", "")
    assert AuditLog.objects.filter(event_type="offer_mark_no_offer", object_id=str(target.pk)).exists()
    assert any("已保存：Golden Goose 本期无 Offer（没有文案）" in message for message in messages_of(response))


def test_a_no_offer_can_get_copy_again(retail):
    target = offer("GGOOH3")
    post(retail, "confirm", target.pk, text_cn="", text_en="")
    row = next(row for row in page(retail).context["rows"] if row.offer.pk == target.pk)
    assert (row.reviewable, row.text_cn, row.text_en) == (True, "", "")  # nothing to save back by accident

    post(retail, "confirm", target.pk, text_cn="精选商品7折", text_en="SELECTED ITEMS 30% OFF", promote="on")

    assert offer("GGOOH3").review_status == "confirmed"


def test_an_older_not_an_offer_notice_says_what_to_do_now(retail):
    Offer.objects.filter(submission__lease_id="GGOOH3").update(
        flags=[{"code": "not_an_offer", "message": "原文不是有效的 Offer（如 TBD、关店、装修），请确认是否改为本期无 Offer"}])

    content = page(retail).content.decode()

    assert "把文案清空保存，就是本期无 Offer" in content and "请确认是否改为本期无 Offer" not in content


def test_there_is_no_separate_no_offer_button(retail):
    content = page(retail).content.decode()

    assert "/no-offer" not in content and "选中的标为无 Offer" not in content
    assert "把文案清空保存，本期就是无 Offer" in content


def test_nothing_needs_confirming(retail):
    """v0.43: the AI's copy counts as soon as it is processed; each row only has Edit (Leo 2026-11-11)."""
    response = page(retail)
    content = response.content.decode()

    assert "review/picked" not in content and "batch-confirm" not in content and re.search(r"\sdata-pick(?:\s|=|>)", content) is None
    goose = next(row for row in response.context["rows"] if row.brand == "Golden Goose")
    assert (str(goose.status_label), goose.offer.master_cn) == ("AI 文案", goose.offer.std_text_cn)
    assert f'data-edit-copy="{goose.offer.pk}"' in content


def test_saving_a_need_review_offer_unchanged_marks_it_reviewed(retail):
    Offer.objects.filter(submission__lease_id="GGOOH3").update(flags=[{"code": "ambiguous", "message": "?"}])
    goose = offer("GGOOH3")
    assert page(retail).context["summary"]["need_review"] == 1

    post(retail, "confirm", goose.pk, text_cn=goose.std_text_cn, text_en=goose.std_text_en, promote="on")

    row = next(row for row in page(retail).context["rows"] if row.brand == "Golden Goose")
    assert (row.needs_review, str(row.status_label)) == (False, "已查看")
    assert AuditLog.objects.get(event_type="offer_confirm").detail["edited_from_ai"] is False


def test_failed_audit_write_leaves_the_offer_untouched(retail, monkeypatch):
    def fail(*args, **kwargs):
        raise AuditWriteError("db down")

    monkeypatch.setattr(review, "record_event", fail)

    response = post(retail, "confirm", offer("GGOOH3").pk, follow=True, text_cn="精选商品7折", text_en="SELECTED ITEMS 30% OFF", promote="on")

    assert offer("GGOOH3").review_status == "pending_review"
    assert any("没有保存" in message for message in messages_of(response))


def test_only_reviewable_offers_can_be_confirmed(retail):
    response = post(retail, "confirm", offer("ISMIS1").pk, follow=True, text_cn="x", text_en="y")

    assert offer("ISMIS1").review_status == "no_offer"
    assert any("不能修改" in message for message in messages_of(response))


def test_redirect_target_must_be_local(retail):
    response = post(retail, "confirm", offer("GGOOH3").pk, text_cn="精选商品7折", text_en="SELECTED ITEMS 30% OFF", next="https://evil.example/")
    assert response.url == reverse("offers:review")


def test_home_links_to_offer_overview(retail):
    response = retail.get(reverse("home"))
    assert response.status_code == 200
    assert response.context["campaign_url"] == reverse("offers:review")
    assert retail.get(response.context["campaign_url"]).status_code == 200


def test_home_hides_the_link_without_permission(client, django_user_model):
    client.force_login(user_in(django_user_model, None, "nobody"))
    assert reverse("offers:review") not in client.get(reverse("home")).content.decode()


def test_status_counts_filter_the_page(retail):
    everything = page(retail)
    assert [row.brand for row in everything.context["rows"]] == ["Erdos", "Golden Goose", "Issey Miyake"]
    assert [store.lease_id for store in everything.context["missing"]] == ["BONPS2"]

    chips = {chip["key"]: chip for chip in page(retail, status="submitted").context["chips"]}

    assert {key: chip["count"] for key, chip in chips.items()} == {"submitted": 3, "need_review": 0, "missing": 1}  # v11's three
    assert [key for key, chip in chips.items() if chip["active"]] == ["submitted"]
    assert chips["submitted"]["query"] == f"week={WEEK}"  # a second click shows everything again
    assert chips["missing"]["query"] == f"week={WEEK}&status=missing"
    assert page(retail, status="submitted").context["missing"] == []


def test_not_submitted_stores_are_listed_last_and_greyed(retail):
    content = page(retail).content.decode()
    assert content.index('id="offer-') < content.index('<tr class="quiet">') and "BONPS2" not in content  # names, not leases

    missing = page(retail, status="missing")
    assert missing.context["rows"] == [] and [store.lease_id for store in missing.context["missing"]] == ["BONPS2"]


def test_offer_overview_downloads_as_excel(retail):
    from io import BytesIO

    from openpyxl import load_workbook

    response = retail.get(reverse("offers:review_export"), {"week": WEEK})

    sheet = load_workbook(BytesIO(response.content))["Offer Overview"]
    rows = list(sheet.iter_rows(values_only=True))
    assert rows[0][:2] == ("Offer 周期", "品牌") and len(rows) == 1 + 3 + 1  # three offers, one store without
    assert rows[-1][9] == "未提交" and rows[-1][10] is None  # status stays in J; POP column appended
    assert AuditLog.objects.filter(event_type="excel_export", object_type="offer_overview").exists()


def test_confirm_scrolls_on_to_the_next_card(retail):
    first, second = offer("GGOOH3"), offer("ERDOS9")
    back = f"{reverse('offers:review')}?week={WEEK}"

    response = post(retail, "confirm", first.pk, text_cn="精选商品7折", text_en="SELECTED ITEMS 30% OFF",
                    next=f"{back}#offer-{first.pk}", then=f"offer-{second.pk}")

    assert response.url == f"{back}#offer-{second.pk}"


def test_confirm_with_warnings_stays_on_the_card(retail):
    first, second = offer("GGOOH3"), offer("ERDOS9")
    back = f"{reverse('offers:review')}?week={WEEK}#offer-{first.pk}"

    response = post(retail, "confirm", first.pk, text_cn="精选商品6折", text_en="SELECTED ITEMS 40% OFF",
                    next=back, then=f"offer-{second.pk}")

    assert response.url == back


LI_NING_SOURCE = "全场5折起，部分商品折后满800元再折上8折（特例品除外）"
LI_NING_FULL_EN = "ALL ITEMS UP TO 50% OFF, SELECTED ITEMS SPEND 800 RMB AFTER DISCOUNT AND GET EXTRA 20% OFF (EXCLUDING EXCEPTION ITEMS)"
LI_NING_SHORT_EN = "UP TO 50% OFF, SELECTED ITEMS SPEND 800 RMB GET EXTRA 20% OFF"


@pytest.fixture
def li_ning_offer():
    target = offer("GGOOH3")
    target.submission.offer_text = LI_NING_SOURCE
    target.submission.source_version = 2
    target.submission.save(update_fields=["offer_text", "source_version"])
    target.std_text_cn, target.std_text_en = LI_NING_SOURCE, LI_NING_FULL_EN
    target.save(update_fields=["std_text_cn", "std_text_en"])
    return target


@pytest.mark.parametrize(("copy", "missing"), [
    ("全场5折起，满800元折上8折", ("折后", "特例品除外")),
    ("全场5折起，部分商品满800元折上8折（特例品除外）", ("折后",)),
    ("全场5折起，部分商品折后满800元折上8折", ("特例品除外",)),
])
def test_condensing_copy_warns_without_changing_the_saved_copy(retail, li_ning_offer, copy, missing):
    target = li_ning_offer
    current = f"{reverse('offers:review')}?week={WEEK}#offer-{target.pk}"
    response = retail.post(reverse("offers:confirm", args=[target.pk]), {
        "text_cn": copy, "text_en": LI_NING_SHORT_EN, "promote": "on", "source_version": 2,
        "next": current, "then": f"offer-{offer('ERDOS9').pk}",
    }, HTTP_ACCEPT="application/json")

    assert response.status_code == 200 and response.json() == {"redirect": current}
    target.refresh_from_db()
    assert (target.master_cn, target.master_en, target.promote) == (copy, LI_NING_SHORT_EN, True)
    event = AuditLog.objects.get(event_type="offer_confirm", object_id=str(target.pk))
    assert event.detail["source_version"] == 2
    warnings = event.detail["warnings"]
    assert len(warnings) == len(missing)
    for reason, warning in zip(missing, warnings):
        assert "满800元折上8折" in warning and f"「{reason}」" in warning and "全场5折起" not in warning
    messages = messages_of(retail.get(current))
    assert all(any(warning in message and "已保存，请核对" in message for message in messages) for warning in warnings)


def test_copy_shortened_and_wrapped_with_both_conditions_does_not_warn(retail, li_ning_offer):
    target = li_ning_offer
    copy = "全场5折起；部分商品折后\n满８００元 折上８折\n（特例品除外）"
    post(retail, "confirm", target.pk, text_cn=copy, text_en=LI_NING_FULL_EN, source_version=2)

    event = AuditLog.objects.get(event_type="offer_confirm", object_id=str(target.pk))
    assert "source_version" not in event.detail
    assert not any("特例品除外" in warning or "「折后」" in warning for warning in event.detail["warnings"])


def test_revised_store_source_does_not_inherit_conditions_from_earlier_draft(retail, li_ning_offer):
    target = li_ning_offer
    updated = "全场5折起，部分商品满800元折上8折"
    target.submission.offer_text, target.submission.source_version = updated, 3
    target.submission.save(update_fields=["offer_text", "source_version"])

    post(retail, "confirm", target.pk, text_cn=updated, text_en=LI_NING_SHORT_EN, source_version=3)

    event = AuditLog.objects.get(event_type="offer_confirm", object_id=str(target.pk))
    assert event.detail["warnings"] == []


def test_toggling_pop_does_not_repeat_the_copy_condition_warning(retail, li_ning_offer):
    target = li_ning_offer
    copy = "全场5折起，满800元折上8折"
    post(retail, "confirm", target.pk, text_cn=copy, text_en=LI_NING_SHORT_EN, promote="on", source_version=2)
    post(retail, "confirm", target.pk, text_cn=copy, text_en=LI_NING_SHORT_EN, source_version=2)

    event = AuditLog.objects.get(event_type="offer_edit", object_id=str(target.pk))
    assert event.detail["changes"] == {"promote": [True, False]}
    assert event.detail["warnings"] == []


def test_next_card_must_be_a_card(retail):
    back = f"{reverse('offers:review')}?week={WEEK}#offer-1"

    response = post(retail, "confirm", offer("GGOOH3").pk, text_cn="", text_en="", next=back, then="x\r\nLocation: https://evil.example/")

    assert response.url == back


def test_search_by_brand_and_rm(retail):
    Store.objects.filter(lease_id="GGOOH3").update(retail_manager="Ellen Ye")

    by_rm = page(retail, rm="Ellen Ye")
    assert [row.brand for row in by_rm.context["rows"]] == ["Golden Goose"]
    assert by_rm.context["summary"]["expected"] == 1
    assert [o["value"] for o in by_rm.context["lists"][1]["options"]] == ["Ellen Ye", "未分配"]

    both = page(retail, rm=["Ellen Ye", "未分配"])  # several RMs ticked: any of them
    assert [row.brand for row in both.context["rows"]] == ["Erdos", "Golden Goose", "Issey Miyake"]

    unassigned = page(retail, rm="未分配")
    assert [row.brand for row in unassigned.context["rows"]] == ["Erdos", "Issey Miyake"]
    assert [store.lease_id for store in unassigned.context["summary"]["missing"]] == ["BONPS2"]

    by_brand = page(retail, search=" GOOSE ")  # any case, spaces trimmed
    assert [row.brand for row in by_brand.context["rows"]] == ["Golden Goose"]
    assert by_brand.context["summary"]["expected"] == 1
    assert {chip["key"]: chip["query"] for chip in by_brand.context["chips"]}["need_review"] == f"week={WEEK}&search=GOOSE&status=need_review"


def test_rm_follows_village(retail):
    Store.objects.filter(lease_id="GGOOH3").update(retail_manager="Ellen Ye")

    response = page(retail, village="SZ1", rm="Ellen Ye")  # Ellen Ye's store is in SH1

    village, rm = response.context["lists"]
    assert [o["value"] for o in rm["options"] if not o["hidden"]] == ["未分配"]
    assert rm["selected"] == ()  # dropped, rather than an empty page while the list shows 全部
    assert [row.brand for row in response.context["rows"]] == ["Erdos"]


def test_period_rm_list_includes_brands_that_have_not_submitted(retail):
    period = OfferPeriod.for_dates(date(2026, 11, 30), date(2026, 12, 6))
    OfferSubmission.objects.filter(lease_id="GGOOH3").update(
        period=period, week_start=period.start_date, valid_until=period.end_date,
    )
    Store.objects.filter(lease_id="GGOOH3").update(retail_manager="Submitted RM")
    Store.objects.filter(lease_id__in=["BONPS2", "ERDOS9"]).update(retail_manager="Waiting RM")
    make_store("LASTDAY", "Last Day", village_id="SZ1")
    Store.objects.filter(lease_id="LASTDAY").update(open_date=period.end_date, retail_manager="Last Day RM")
    make_store("NEXTWEEK", "Next Week", village_id="SZ1")
    Store.objects.filter(lease_id="NEXTWEEK").update(open_date=date(2026, 12, 7), retail_manager="Future RM")
    make_store("POPPED", "Pop-up store", village_id="SZ1")
    Store.objects.filter(lease_id="POPPED").update(contract_type="Pop-up", retail_manager="Pop-up RM")

    response = page(retail, period=period.pk)
    assert response.status_code == 200
    assert [o["value"] for o in response.context["lists"][1]["options"]] == [
        "Last Day RM", "Submitted RM", "Waiting RM", "未分配",
    ]
    response = page(retail, period=period.pk, village="SZ1", rm="Waiting RM", status="missing")
    rm = response.context["lists"][1]
    assert rm["selected"] == ("Waiting RM",)
    assert [o["value"] for o in rm["options"] if not o["hidden"]] == ["Last Day RM", "Waiting RM"]
    assert response.context["summary"]["filled"] == 0
    assert response.context["summary"]["expected"] == 2
    assert {store.lease_id for store in response.context["missing"]} == {"BONPS2", "ERDOS9"}


def test_period_rm_list_works_before_any_submissions_and_respects_village_access(retail, django_user_model):
    period = OfferPeriod.for_dates(date(2026, 11, 30), date(2026, 12, 6))
    give_villages(django_user_model.objects.get(username="retail1"), {"SZ1"})
    Store.objects.filter(village_id="SZ1").update(retail_manager="Visible RM")
    Store.objects.filter(village_id="SH1").update(retail_manager="Private RM")
    assert not period.submissions.exists()

    response = page(retail, period=period.pk, rm="Visible RM")
    assert response.status_code == 200
    village, rm = response.context["lists"]
    assert [o["value"] for o in village["options"]] == ["SZ1"]
    assert [o["value"] for o in rm["options"]] == ["Visible RM"]
    assert rm["selected"] == ("Visible RM",)
    assert response.context["rows"] == []
    assert response.context["summary"]["missing_count"] == 2


def test_each_row_has_an_edit_button(retail):
    content = page(retail).content.decode()
    target = offer("GGOOH3").pk

    assert f'<form id="review-{target}"' in content
    assert f'data-edit-copy="{target}"' in content and 'id="copy-dialog"' in content  # one Edit dialog
    assert 'name="promote" hidden checked' in content  # Include in POP is changed in the dialog


def test_results_show_as_pop_lines_chinese_above_english(retail):
    target = offer("ERDOS9")
    target.std_text_cn, target.std_text_en = "正价商品2件9折，满3,000元减300元", "REGULAR-PRICED ITEMS BUY 2 GET 10% OFF, SPEND 3,000 RMB AND SAVE 300 RMB"
    target.save()

    content = page(retail).content.decode()

    assert ('<span class="cn">正价商品2件9折</span><span class="en">REGULAR-PRICED ITEMS BUY 2 GET 10% OFF</span>' in content)
    assert ('<span class="cn">满3,000元减300元</span><span class="en">SPEND 3,000 RMB AND SAVE 300 RMB</span>' in content)


def test_copy_that_does_not_pair_item_by_item_is_pointed_out(retail):
    target = offer("ERDOS9")
    target.std_text_cn, target.std_text_en = "正价商品2件9折，满3,000元减300元", "REGULAR-PRICED ITEMS BUY 2 GET 10% OFF"
    target.flags = [{"code": "items_mismatch", "message": "中文 2 项、英文 1 项，对不上"}]
    target.save()

    content = page(retail).content.decode()

    assert "中文 2 项、英文 1 项，对不上：POP 上会整段排版" in content
    assert content.count("中文 2 项、英文 1 项") == 1  # the AI's flag isn't listed again


def test_confirming_copy_that_does_not_pair_warns(retail):
    response = post(retail, "confirm", offer("ERDOS9").pk, follow=True,
                    text_cn="正价商品2件9折，会员再享9.5折", text_en="REGULAR-PRICED ITEMS BUY 2 GET 10% OFF", promote="on")

    assert offer("ERDOS9").review_status == "confirmed"
    assert any("中文 2 项、英文 1 项" in message for message in messages_of(response))
