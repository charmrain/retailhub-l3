import io

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from pptx import Presentation

from apps.audit.events import AuditWriteError
from apps.audit.models import AuditLog
from apps.offers.models import Offer
from apps.pop import jobs, library
from apps.pop.logos import store_image
from apps.pop.models import BrandLogo, PopJob, PopTemplate
from apps.pop.tests.helpers import make_offer, make_store, user_in
from apps.pop.tests.samples import make_template, png, wordmark

pytestmark = pytest.mark.django_db
PARAMS = {"week": "2026-11-02", "village": "", "rm": ""}


@pytest.fixture(autouse=True)
def week_of_offers(village_template):
    PARAMS["template"] = village_template.slug
    make_store("JOSEH1", "Joseph", brand_identity="15669")
    make_offer("JOSEH1")
    make_store("BONPS2", "Bonpoint")  # never submitted


@pytest.fixture
def retail(client, django_user_model):
    client.force_login(user_in(django_user_model, "retail", "retail1"))
    return client


def generate(client, follow=False):
    return client.post(reverse("pop:generate"), PARAMS, follow=follow)


def fail(*args, **kwargs):
    raise AuditWriteError("db down")


def test_only_retail_and_admin_can_make_pops(client, django_user_model):
    client.force_login(user_in(django_user_model, "viewer", "viewer1"))
    assert client.get(reverse("pop:index")).status_code == 403
    assert generate(client).status_code == 403


def test_page_lists_who_gets_a_pop_and_who_does_not(retail):
    content = retail.get(reverse("pop:index"), PARAMS).content.decode()
    assert "Joseph" in content and "缺少 Logo" in content
    assert "Bonpoint" in content and "未提交" in content


def test_generating_saves_the_deck_and_audits(retail):
    response = generate(retail)

    job = PopJob.objects.get()
    assert response.status_code == 302 and f"job={job.pk}" in response.url
    assert len(Presentation(jobs.file_path(job)).slides) == 1
    assert job.skipped == [{"lease_id": "BONPS2", "brand": "Bonpoint", "unit": "A1", "reason": "未填写"}]
    record = AuditLog.objects.get(event_type="pop_generate")
    assert (record.username, record.object_id, record.detail["slides"]) == ("retail1", str(job.pk), 1)


def test_download_hands_out_the_file_and_audits(retail):
    generate(retail)
    job = PopJob.objects.get()

    response = retail.get(reverse("pop:download", args=[job.pk]))

    assert response.status_code == 200
    assert response["Content-Disposition"].startswith("attachment")
    assert b"".join(response.streaming_content)[:2] == b"PK"
    assert AuditLog.objects.filter(event_type="pop_download", object_id=str(job.pk)).count() == 1


def test_no_file_without_an_audit_record(retail, monkeypatch):
    generate(retail)
    job = PopJob.objects.get()
    monkeypatch.setattr(jobs, "record_event", fail)

    response = retail.get(reverse("pop:download", args=[job.pk]))

    assert response.status_code == 302


def test_failed_audit_while_generating_leaves_no_file_behind(retail, monkeypatch, settings):
    monkeypatch.setattr(jobs, "record_event", fail)

    generate(retail)

    job = PopJob.objects.get()
    assert (job.status, job.error, job.file_ready) == ("failed", jobs.AUDIT_FAILED, False)
    assert not job.items.exists()
    assert not list((settings.MEDIA_ROOT / "pop").glob("*.pptx"))
    assert retail.get(reverse("pop:download", args=[job.pk])).status_code == 302  # nothing to hand out


def test_nothing_to_print_is_explained(retail):
    Offer.objects.update(promote=False)

    response = generate(retail, follow=True)

    assert "没有可以出 POP 的店铺" in response.content.decode()
    assert not PopJob.objects.exists()


def test_history_flags_decks_whose_offer_changed(retail):
    generate(retail)
    Offer.objects.update(final_text_cn="全场6折起")

    content = retail.get(reverse("pop:index"), PARAMS).content.decode()

    assert "1 页内容已变化" in content


def test_navigation_links_to_pop_generation(retail):
    assert reverse("pop:index") in retail.get(reverse("offers:review")).content.decode()


def test_the_brand_logo_is_used_when_there_is_one(retail):
    store_image(BrandLogo(brand="JOSEPH"), png(), "png")

    response = retail.get(reverse("pop:index"), PARAMS)
    assert response.context["logo_missing"] == 0
    generate(retail)

    assert not PopJob.objects.get().items.get().logo_missing


def test_a_disabled_template_cannot_be_used(retail, village_template):
    library.set_active(village_template, False)

    content = retail.get(reverse("pop:index"), PARAMS).content.decode()
    assert "还没有可用的 POP 模板" in content
    response = generate(retail, follow=True)

    assert "不存在或已停用" in response.content.decode()
    assert not PopJob.objects.exists()


def test_the_deck_records_the_template_it_was_made_with(retail, village_template):
    generate(retail)

    job = PopJob.objects.get()
    assert (job.template, job.template_version) == ("Village A4 POP", village_template.version)


def test_the_deck_records_each_logos_size_and_resolution(retail):
    logo = BrandLogo(brand="JOSEPH", display_scale=120)
    store_image(logo, wordmark((400, 100)), "png")

    generate(retail)

    item = PopJob.objects.get().items.get()
    assert item.logo_width_cm and item.logo_height_cm
    assert item.logo_width_cm * item.logo_height_cm == pytest.approx(18.0 * 1.2 ** 2, rel=0.05)  # the brand's display size
    assert item.logo_dpi and not item.logo_low_res


def upload_template(client, data, name="Autumn A4", **extra):
    return client.post(
        reverse("pop:template_upload"),
        {"name": name, "file": SimpleUploadedFile("autumn.pptx", data), **PARAMS, **extra}, follow=True,
    )


def test_retail_users_upload_a_template_check_it_and_generate_with_it(retail):
    page = retail.get(reverse("pop:index"), PARAMS).content.decode()
    assert reverse("pop:template_upload") in page

    response = upload_template(retail, make_template(names=None))

    template = PopTemplate.objects.get(name="Autumn A4")
    assert (template.pending, template.uploaded_by.username) == (True, "retail1")
    assert response.redirect_chain[-1][0].startswith(reverse("pop:template_check", args=[template.pk]))  # on its trial page
    content = response.content.decode()
    assert "待确认" in content and "系统读到的版式" in content and "确认启用" in content
    assert [row["case"] for row in response.context["trial"]][-1] == "没有 Logo 的长品牌名"
    assert AuditLog.objects.filter(event_type="pop_template_upload", username="retail1").exists()

    page = retail.get(reverse("pop:index"), PARAMS)  # not in the picker yet, but waiting to be checked
    assert template not in page.context["templates"] and page.context["pending_templates"] == [template]
    retail.post(reverse("pop:generate"), {**PARAMS, "template": template.slug})
    assert not PopJob.objects.exists()

    response = retail.post(reverse("pop:template_confirm", args=[template.pk]), PARAMS, follow=True)

    template.refresh_from_db()
    assert template.is_active and template.confirmed_by.username == "retail1"
    assert response.context["template"] == template.slug  # back on the POP page with it chosen
    assert AuditLog.objects.filter(event_type="pop_template_confirm", username="retail1").exists()
    retail.post(reverse("pop:generate"), {**PARAMS, "template": template.slug})
    assert PopJob.objects.get().template == "Autumn A4"


def test_a_template_that_cant_be_read_is_explained(retail):
    response = upload_template(retail, make_template(names=("图片 1", "文本框 2")))

    assert response.context["upload"]["status"] == "failed"
    assert "找不到示例 Logo" in response.content.decode()
    assert not PopTemplate.objects.filter(name="Autumn A4").exists()


def test_viewers_cannot_upload_templates(client, django_user_model):
    client.force_login(user_in(django_user_model, "viewer", "viewer2"))
    assert client.get(reverse("pop:template_upload")).status_code == 403


def test_the_preview_is_a_deck_and_is_audited(retail, village_template):
    response = retail.get(reverse("pop:template_preview", args=[village_template.pk]))

    assert response.status_code == 200 and response.content[:2] == b"PK"
    assert AuditLog.objects.filter(event_type="pop_template_preview", username="retail1").exists()


def test_only_the_uploader_or_an_admin_disables_a_template(client, django_user_model, village_template):
    uploader = user_in(django_user_model, "retail", "uploader")
    client.force_login(uploader)
    upload_template(client, make_template(names=None), name="Mine")
    mine = PopTemplate.objects.get(name="Mine")
    client.post(reverse("pop:template_confirm", args=[mine.pk]), PARAMS)

    client.force_login(user_in(django_user_model, "retail", "someone"))
    assert client.post(reverse("pop:template_disable", args=[mine.pk]), PARAMS).status_code == 403
    page = client.get(reverse("pop:index"), {**PARAMS, "template": mine.slug}).content.decode()
    assert reverse("pop:template_disable", args=[mine.pk]) not in page

    client.force_login(uploader)
    client.post(reverse("pop:template_disable", args=[mine.pk]), PARAMS)
    mine.refresh_from_db()
    assert not mine.is_active
    assert AuditLog.objects.filter(event_type="pop_template_disable", username="uploader").exists()

    admin = user_in(django_user_model, "admin", "admin3")
    client.force_login(admin)
    client.post(reverse("pop:template_disable", args=[village_template.pk]), PARAMS)
    village_template.refresh_from_db()
    assert not village_template.is_active


def test_a_learned_template_shows_its_re_layouts_and_can_be_relearned(client, django_user_model):
    from apps.pop.tests.test_learn import FINISHED

    uploader = user_in(django_user_model, "retail", "designer")
    client.force_login(uploader)
    response = upload_template(client, make_template(names=None, pages=3, variants=FINISHED), name="Finished")
    template = PopTemplate.objects.get(name="Finished")
    assert "学习自" in response.content.decode()  # on the trial page
    client.post(reverse("pop:template_confirm", args=[template.pk]), PARAMS)
    content = client.get(reverse("pop:index"), {**PARAMS, "template": template.slug}).content.decode()
    assert "学习自" in content and "成品重排对照 3 页" in content

    comparison = client.get(reverse("pop:template_comparison", args=[template.pk]))
    assert comparison.status_code == 200 and len(Presentation(io.BytesIO(comparison.content)).slides) == 6
    assert AuditLog.objects.filter(event_type="pop_template_comparison", username="designer").exists()

    client.force_login(user_in(django_user_model, "retail", "colleague"))
    assert client.post(reverse("pop:template_relearn", args=[template.pk]), {**PARAMS, "exclude": "2"}).status_code == 403

    client.force_login(uploader)
    client.post(reverse("pop:template_relearn", args=[template.pk]), {**PARAMS, "exclude": "2"}, follow=True)
    template.refresh_from_db()
    assert template.excluded_pages == [2] and not template.learned


def test_one_deck_covers_the_ticked_villages_and_rms(retail):
    make_store("ERDOS9", "Erdos", village_id="SZ1", rm="")
    make_offer("ERDOS9")
    make_store("AIGLE2", "Aigle", village_id="SZ1", rm="RM Two")
    make_offer("AIGLE2")

    retail.post(reverse("pop:generate"), {**PARAMS, "village": ["SH1", "SZ1"], "rm": ["RM One", "未分配"]})

    job = PopJob.objects.get()
    assert (job.village_id, job.villages, job.rms) == ("SH1,SZ1", ("SH1", "SZ1"), ("RM One", "未分配"))
    assert [item.brand_name for item in job.items.all()] == ["Erdos", "Joseph"]  # Aigle's RM isn't ticked
    assert jobs.download_name(job).endswith("_SH1+SZ1_RM One+未分配.pptx")
    page = retail.get(reverse("pop:index"), {**PARAMS, "village": ["SH1", "SZ1"], "rm": ["RM One", "未分配"]})
    assert page.context["shown_job"] == job  # back on the page with the same ticks: this deck's pages on the cards



# --- the trial check (system design 8.1) ---------------------------------------------------------

def pending_template(client, name="New A4"):
    upload_template(client, make_template(names=None), name=name)
    return PopTemplate.objects.get(name=name)


def test_only_the_uploader_or_an_admin_sees_a_template_waiting_for_its_check(client, django_user_model):
    client.force_login(user_in(django_user_model, "retail", "maker"))
    template = pending_template(client)

    client.force_login(user_in(django_user_model, "retail", "other"))
    assert client.get(reverse("pop:template_check", args=[template.pk])).status_code == 404
    assert client.get(reverse("pop:template_picture", args=[template.pk, "sample"])).status_code == 404
    assert client.post(reverse("pop:template_confirm", args=[template.pk]), PARAMS).status_code == 404
    assert client.get(reverse("pop:index"), PARAMS).context["pending_templates"] == []

    client.force_login(user_in(django_user_model, "admin", "admin9"))
    assert client.get(reverse("pop:template_check", args=[template.pk])).status_code == 200
    assert client.get(reverse("pop:index"), PARAMS).context["pending_templates"] == [template]


def test_the_trial_page_draws_what_was_read_and_lists_each_trial_page(retail, village_template):
    response = retail.get(reverse("pop:template_check", args=[village_template.pk]))

    frame = response.context["frame"]
    assert set(frame) >= {"logo", "copy", "line"} and 0 < frame["copy"]["width"] <= 100
    assert response.context["read"]["area"]["copy_width_cm"] > 0
    rows = response.context["trial"]
    assert len(rows) == 9 and rows[0]["sizes"] and rows[0]["case"] == "样张文案" and rows[1]["case"] == "单个短折扣"
    assert response.context["verdict"]["state"] in ("ok", "adjust", "checking")
    content = response.content.decode()
    assert "确认启用" not in content and "仍然启用" not in content  # already enabled
    assert "保存并重新检查" not in content and "data-locked" in content  # only its uploader or an admin adjusts


def test_adjusting_redraws_the_trial_and_is_audited(client, django_user_model):
    client.force_login(user_in(django_user_model, "retail", "maker"))
    template = pending_template(client)
    before = [row["sizes"] for row in template.trial]

    response = client.post(reverse("pop:template_adjust", args=[template.pk]),
                           {**PARAMS, "copy_width_cm": "9", "text": "small", "logo": "normal", "then": "check"}, follow=True)

    template.refresh_from_db()
    assert template.adjust == {"copy_width_cm": 9.0, "text": "small"}
    assert [row["sizes"] for row in template.trial] != before
    assert "设置已保存" in response.content.decode()
    event = AuditLog.objects.get(event_type="pop_template_adjust")
    assert event.detail["adjust"] == {"copy_width_cm": 9.0, "text": "small"}

    response = client.post(reverse("pop:template_adjust", args=[template.pk]), {**PARAMS, "copy_width_cm": "1"}, follow=True)
    assert "宽度要在" in response.content.decode()
    client.post(reverse("pop:template_adjust", args=[template.pk]), {**PARAMS, "copy_width_cm": "", "text": "normal"})
    template.refresh_from_db()
    assert template.adjust == {}


def test_a_template_waiting_for_its_check_can_be_discarded_and_a_confirmed_one_cannot(client, django_user_model, village_template):
    client.force_login(user_in(django_user_model, "retail", "maker"))
    template = pending_template(client)
    path = template.path

    client.post(reverse("pop:template_discard", args=[template.pk]), PARAMS)

    assert not PopTemplate.objects.filter(pk=template.pk).exists() and not path.exists()
    assert AuditLog.objects.filter(event_type="pop_template_discard", username="maker").exists()
    client.force_login(user_in(django_user_model, "admin", "admin8"))
    client.post(reverse("pop:template_discard", args=[village_template.pk]), PARAMS)
    assert PopTemplate.objects.filter(pk=village_template.pk).exists()


def test_the_model_can_be_asked_again(client, django_user_model):
    client.force_login(user_in(django_user_model, "retail", "maker"))
    template = pending_template(client)
    PopTemplate.objects.filter(pk=template.pk).update(review={"status": "failed", "note": "HTTP 500"})

    client.post(reverse("pop:template_review", args=[template.pk]), PARAMS)

    template.refresh_from_db()
    assert template.review["status"] in ("ready", "off")  # off: no trial pictures without LibreOffice


def test_the_limits_can_be_moved_on_the_trial_page(client, django_user_model):
    client.force_login(user_in(django_user_model, "retail", "maker"))
    template = pending_template(client)
    top, bottom = library.defaults(template)["limits"]

    client.post(reverse("pop:template_adjust", args=[template.pk]), {**PARAMS, "top_cm": str(top + 1), "bottom_cm": ""})

    template.refresh_from_db()
    assert template.adjust == {"top_cm": round(top + 1, 1)}
    page = client.get(reverse("pop:template_check", args=[template.pk]))
    assert page.context["frame"]["top_cm"] == round(top + 1, 1) and page.context["frame"]["bottom_cm"] == bottom
    response = client.post(reverse("pop:template_adjust", args=[template.pk]), {**PARAMS, "top_cm": str(bottom)}, follow=True)
    assert "上边在下边上面" in response.content.decode()



def test_saving_the_settings_can_confirm_at_once(client, django_user_model):
    client.force_login(user_in(django_user_model, "retail", "maker"))
    template = pending_template(client)

    response = client.post(reverse("pop:template_adjust", args=[template.pk]),
                           {**PARAMS, "text": "large", "logo": "normal", "then": "confirm"}, follow=True)

    template.refresh_from_db()
    assert template.is_active and template.adjust == {"text": "large"}
    assert response.context["template"] == template.slug  # on the POP page with it chosen


def test_help_me_fix_and_feedback_on_the_trial_page(client, django_user_model):
    client.force_login(user_in(django_user_model, "retail", "maker"))
    template = pending_template(client)

    response = client.post(reverse("pop:template_fix", args=[template.pk]), {**PARAMS, "fix": "logo_smaller"}, follow=True)
    template.refresh_from_db()
    assert template.adjust == {"logo": "small"} and "已Logo 小一档" in response.content.decode()

    response = client.post(reverse("pop:template_feedback", args=[template.pk]), {**PARAMS, "note": "SALE 被挡住"}, follow=True)
    assert "已反馈给管理员" in response.content.decode() and template.feedback.get().note == "SALE 被挡住"

    client.force_login(user_in(django_user_model, "retail", "other"))
    assert client.post(reverse("pop:template_fix", args=[template.pk]), {**PARAMS, "fix": "logo_smaller"}).status_code == 404


def test_sketches_follow_the_settings_asked_for(client, django_user_model):
    client.force_login(user_in(django_user_model, "retail", "maker"))
    template = pending_template(client)

    first = client.get(reverse("pop:template_sketch", args=[template.pk, 1]), {"top_cm": "8", "text": "large"})
    other = client.get(reverse("pop:template_sketch", args=[template.pk, 1]), {"top_cm": "10", "text": "large"})

    assert first.status_code == 200 and first["Content-Type"] == "image/jpeg" and first.content != other.content
    assert client.get(reverse("pop:template_sketch", args=[template.pk, 42])).status_code == 404


def test_every_template_on_the_pop_page_opens_its_settings(client, django_user_model, village_template):
    check = reverse("pop:template_check", args=[village_template.pk])
    client.force_login(user_in(django_user_model, "admin", "admin7"))

    page = client.get(reverse("pop:index"), PARAMS)

    tile = next(tile for tile in page.context["tiles"] if tile["template"] == village_template)
    content = page.content.decode()
    assert tile["can_change"] and f'class="edit-btn" href="{check}?' in content and "调整模板" in content
    assert "调整模板 · Village A4 POP" in client.get(check).content.decode()  # enabled: 调整模板, not 试排确认

    client.force_login(user_in(django_user_model, "retail", "colleague"))
    tile = next(tile for tile in client.get(reverse("pop:index"), PARAMS).context["tiles"] if tile["template"] == village_template)
    assert not tile["can_change"]  # someone else's template: only its trial to look at
