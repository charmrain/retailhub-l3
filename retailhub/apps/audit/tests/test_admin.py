"""User and role management, and exporting the audit log, in the admin (apps/audit/admin.py)."""

from io import BytesIO

import pytest
from django.contrib.auth.models import Group
from django.urls import reverse
from openpyxl import load_workbook

from apps.audit.events import record_event
from apps.audit.models import AuditLog

pytestmark = pytest.mark.django_db
USERS = reverse("admin:auth_user_changelist")


@pytest.fixture
def superuser_client(client, django_user_model):
    client.force_login(django_user_model.objects.create_superuser(username="root", password="a-long-password-1"))
    return client


def act(client, action, *users):
    return client.post(USERS, {"action": action, "_selected_action": [user.pk for user in users]}, follow=True)


def roles(user):
    return set(user.groups.values_list("name", flat=True))


def test_users_without_a_role_can_be_listed(superuser_client, django_user_model):
    django_user_model.objects.create_user(username="new-o365-user")
    viewer = django_user_model.objects.create_user(username="viewer1")
    viewer.groups.add(Group.objects.get(name="viewer"))

    listed = [user.username for user in superuser_client.get(USERS, {"role": "none"}).context["cl"].result_list]

    assert listed == ["new-o365-user"]


def test_granting_a_role_is_audited_and_admin_roles_get_staff(superuser_client, django_user_model):
    user = django_user_model.objects.create_user(username="cassandra")

    act(superuser_client, "grant_retail", user)
    user.refresh_from_db()
    assert (roles(user), user.is_staff) == ({"retail"}, False)

    act(superuser_client, "grant_auditor", user)
    user.refresh_from_db()
    assert (roles(user), user.is_staff) == ({"retail", "auditor"}, True)
    assert AuditLog.objects.filter(event_type="user_role_change", object_id=str(user.pk)).count() == 2


def test_admin_and_auditor_together_gets_a_warning(superuser_client, django_user_model):
    user = django_user_model.objects.create_user(username="it1")
    user.groups.add(Group.objects.get(name="admin"))

    response = act(superuser_client, "grant_auditor", user)

    assert any("审计员不应由系统管理员兼任" in str(message) for message in response.context["messages"])


def test_clearing_roles_takes_away_staff(superuser_client, django_user_model):
    user = django_user_model.objects.create_user(username="it1", is_staff=True)
    user.groups.add(Group.objects.get(name="admin"))

    act(superuser_client, "clear_roles", user)

    user.refresh_from_db()
    assert (roles(user), user.is_staff) == (set(), False)


def test_users_are_deactivated_not_deleted(superuser_client, django_user_model):
    user = django_user_model.objects.create_user(username="leaver")

    act(superuser_client, "deactivate", user)

    user.refresh_from_db()
    assert user.is_active is False
    assert AuditLog.objects.get(event_type="user_update", object_id=str(user.pk)).detail["changes"] == {"is_active": [True, False]}
    assert superuser_client.get(reverse("admin:auth_user_delete", args=[user.pk])).status_code == 403
    assert "delete_selected" not in superuser_client.get(USERS).context["action_form"].fields["action"].choices.__str__()


def test_cannot_deactivate_yourself(superuser_client, django_user_model):
    me = django_user_model.objects.get(username="root")

    act(superuser_client, "deactivate", me)

    me.refresh_from_db()
    assert me.is_active is True


@pytest.fixture
def auditor_client(client, django_user_model):
    auditor = django_user_model.objects.create_user(username="auditor1", password="a-long-password-1", is_staff=True)
    auditor.groups.add(Group.objects.get(name="auditor"))
    client.force_login(auditor)
    return client


def test_auditor_exports_the_filtered_log_and_the_export_is_audited(auditor_client):
    record_event(AuditLog.Category.EXPORT, "excel_export", username="viewer1", detail={"rows": 3})
    record_event(AuditLog.Category.CHANGE, "offer_confirm", username="retail1", object_id="7")

    response = auditor_client.post(
        f"{reverse('admin:audit_auditlog_changelist')}?category__exact=change",
        {"action": "export_excel", "select_across": "1", "index": "0", "_selected_action": ["0"]},
    )

    assert response["Content-Type"].startswith("application/vnd.openxmlformats")
    workbook = load_workbook(BytesIO(response.content))
    rows = list(workbook["审计日志"].values)
    assert [row[5] for row in rows[1:]] == ["offer_confirm"]  # only the filtered category
    assert workbook["导出信息"]["B1"].value == "auditor1"
    export = AuditLog.objects.get(event_type="audit_log_export")
    assert (export.username, export.detail["rows"], export.detail["filters"]) == ("auditor1", 1, {"category__exact": "change"})


def test_others_cannot_open_or_export_the_log(superuser_client):
    assert superuser_client.get(reverse("admin:audit_auditlog_changelist")).status_code == 403
