from unittest import mock

import pytest
from django.contrib.auth.models import Group
from django.urls import reverse

from apps.audit.events import AuditWriteError, record_event
from apps.audit.models import AuditLog

pytestmark = pytest.mark.django_db


@pytest.fixture
def retail_user(django_user_model):
    user = django_user_model.objects.create_user(username="retail1", password="a-long-password-1")
    user.groups.add(Group.objects.get(name="retail"))
    return user


def test_page_view_is_recorded_with_user_and_clean_params(client, retail_user):
    client.force_login(retail_user)

    response = client.get(reverse("offers:review"), {"week": "2026-11-02", "api_key": "abc", "password": "x"})

    record = AuditLog.objects.filter(event_type="page_view").latest("occurred_at")
    assert record.username == "retail1"
    assert record.user_groups == ["retail"]
    assert record.category == AuditLog.Category.VIEW
    assert record.view_name == "offers:review"
    assert record.params == {"week": "2026-11-02"}
    assert record.status_code == 200
    assert record.ip == "127.0.0.1"
    assert record.request_id == response["X-Request-ID"]
    assert record.session_hash and record.session_hash != client.session.session_key


def test_anonymous_access_is_recorded(client):
    client.get(reverse("home"))

    record = AuditLog.objects.get(event_type="page_view", path="/")
    assert record.username == ""
    assert record.status_code == 302


def test_health_checks_and_static_files_are_not_recorded(client):
    client.get(reverse("healthz"))
    client.get("/static/admin/css/base.css")

    assert not AuditLog.objects.filter(path__in=["/healthz", "/static/admin/css/base.css"]).exists()


def test_post_is_recorded_as_change(client, retail_user):
    client.force_login(retail_user)

    client.post(reverse("home"))

    assert AuditLog.objects.filter(category=AuditLog.Category.CHANGE, event_type="form_submit").exists()


def test_proxy_header_is_ignored_unless_trusted(client, settings):
    client.get(reverse("home"), HTTP_X_REAL_IP="10.1.2.3")
    assert AuditLog.objects.latest("occurred_at").ip == "127.0.0.1"

    settings.AUDIT_TRUST_PROXY_HEADERS = True
    client.get(reverse("home"), HTTP_X_REAL_IP="10.1.2.3")
    assert AuditLog.objects.latest("occurred_at").ip == "10.1.2.3"


def test_required_event_fails_closed():
    with mock.patch.object(AuditLog.objects, "create", side_effect=RuntimeError("db down")):
        with pytest.raises(AuditWriteError):
            record_event(AuditLog.Category.EXPORT, "excel_export")


def test_page_view_logging_failure_does_not_break_the_page(client, retail_user):
    client.force_login(retail_user)
    with mock.patch.object(AuditLog.objects, "create", side_effect=RuntimeError("db down")):
        response = client.get(reverse("offers:review"))
    assert response.status_code == 200
