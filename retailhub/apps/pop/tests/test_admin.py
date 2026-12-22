"""POP templates in the admin (apps/pop/admin.py). Brand logos are kept on the 品牌 Logo page."""

from io import BytesIO

import pytest
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from pptx import Presentation

from apps.audit.models import AuditLog
from apps.pop import admin as pop_admin
from apps.pop.models import PopTemplate
from apps.pop.tests.samples import VILLAGE_A4, make_template

pytestmark = pytest.mark.django_db


@pytest.fixture
def admin_client(client, django_user_model, media):
    user = django_user_model.objects.create_user(username="admin1", password="a-long-password-1", is_staff=True)
    user.groups.add(Group.objects.get(name="admin"))
    client.force_login(user)
    return client


def upload(client, data, name="Christmas A4", filename="christmas.pptx"):
    return client.post(
        reverse("admin:pop_poptemplate_add"), {"name": name, "file": SimpleUploadedFile(filename, data)}, follow=True,
    )


def test_an_uploaded_template_is_usable_right_away(admin_client):
    response = upload(admin_client, VILLAGE_A4.read_bytes())

    template = PopTemplate.objects.get()
    assert (template.name, template.is_active, template.uploaded_by.username) == ("Christmas A4", True, "admin1")
    content = response.content.decode()
    assert "马上可以选用" in content and "Noto Sans SC Regular 44pt" in content
    assert AuditLog.objects.filter(event_type="pop_template_upload", username="admin1").exists()


def test_a_template_without_a_sample_page_is_explained(admin_client):
    response = upload(admin_client, make_template(names=("图片 1", "文本框 2")))

    assert "找不到示例 Logo" in response.content.decode()
    assert not PopTemplate.objects.exists()


def test_only_pptx_files_are_taken(admin_client):
    response = upload(admin_client, b"hello", filename="notes.txt")

    assert "请上传 PowerPoint 的 .pptx 文件" in response.content.decode()


def test_preview_is_a_deck_of_test_pages_and_is_audited(admin_client):
    upload(admin_client, VILLAGE_A4.read_bytes())
    template = PopTemplate.objects.get()

    response = admin_client.get(reverse("admin:pop_poptemplate_preview", args=[template.pk]))

    assert response.status_code == 200
    assert len(Presentation(BytesIO(response.content)).slides) == 9  # the sample copy, then the 8 hard cases
    assert AuditLog.objects.filter(event_type="pop_template_preview", object_id=str(template.pk)).exists()


def test_enabling_a_template_is_audited(admin_client):
    upload(admin_client, VILLAGE_A4.read_bytes())
    template = PopTemplate.objects.get()

    admin_client.post(
        reverse("admin:pop_poptemplate_changelist"), {"action": "enable", "_selected_action": [template.pk]}, follow=True,
    )

    template.refresh_from_db()
    assert template.is_active
    assert AuditLog.objects.filter(event_type="pop_template_enable", username="admin1").exists()


def test_failed_audit_keeps_the_template_out(admin_client, monkeypatch):
    def fail(*args, **kwargs):
        raise pop_admin.AuditWriteError("db down")

    monkeypatch.setattr("apps.pop.library.record_event", fail)

    response = upload(admin_client, VILLAGE_A4.read_bytes())

    assert pop_admin.AUDIT_FAILED in response.content.decode()
    assert not PopTemplate.objects.exists()


def test_a_page_of_a_many_page_file_can_be_the_template(admin_client):
    response = admin_client.post(
        reverse("admin:pop_poptemplate_add"),
        {"name": "Autumn", "file": SimpleUploadedFile("autumn.pptx", make_template(names=None, pages=3)), "page": 2},
        follow=True,
    )

    template = PopTemplate.objects.get()
    # Three pages of one design: finished POPs to learn from, page 2 the base page.
    assert (template.page, template.summary["page"], template.summary["learned_from"]) == (2, 2, [1, 2, 3])
    assert template.learned["group"] == [1, 2, 3] and len(template.learned["deviations"]) == 3
    assert "学习自" in response.content.decode()


def test_rereading_brings_an_older_reading_up_to_date(admin_client):
    upload(admin_client, VILLAGE_A4.read_bytes())
    template = PopTemplate.objects.get()
    PopTemplate.objects.update(summary={"page": 1, "logo_box": [6, 4.5, 9, 4]})  # as the first version stored it

    assert "需要重新读取样张" in admin_client.get(reverse("admin:pop_poptemplate_changelist")).content.decode()
    admin_client.post(
        reverse("admin:pop_poptemplate_changelist"), {"action": "reread", "_selected_action": [template.pk]}, follow=True,
    )

    template.refresh_from_db()
    assert template.summary["logo"]["area_cm2"] == 18.0
    assert AuditLog.objects.filter(event_type="pop_template_reread", object_id=str(template.pk)).exists()
