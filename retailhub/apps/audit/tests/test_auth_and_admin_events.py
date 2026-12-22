import pytest
from django.contrib.auth.models import Group, Permission
from django.urls import reverse

from apps.audit.models import AuditLog

pytestmark = pytest.mark.django_db

PASSWORD = "a-long-password-1"


@pytest.fixture
def user(django_user_model):
    return django_user_model.objects.create_user(username="rm1", password=PASSWORD)


def events(event_type):
    return AuditLog.objects.filter(event_type=event_type)


def test_login_success_failure_and_logout(client, user):
    client.post(reverse("login"), {"username": "rm1", "password": "wrong-password"})
    failed = events("login_failed").get()
    assert failed.username == "rm1"
    assert failed.result == AuditLog.Result.DENIED
    assert "wrong-password" not in str(failed.detail) + str(failed.params)

    client.post(reverse("login"), {"username": "rm1", "password": PASSWORD})
    assert events("login_success").get().user_id == user.pk

    client.post(reverse("logout"))
    assert events("logout").get().username == "rm1"

    # The login and logout POSTs are covered by these events, not repeated as form submits.
    assert not events("form_submit").exists()


def test_expired_session_is_recorded_once(client, user):
    from django.contrib.sessions.models import Session

    client.force_login(user)
    Session.objects.all().delete()  # what expiry does on the server side

    client.get(reverse("home"))
    client.get(reverse("home"))

    assert events("session_expired").count() == 1


def test_user_create_update_and_password_change(django_user_model):
    user = django_user_model.objects.create_user(username="viewer1", password=PASSWORD)
    assert events("user_create").get().object_id == str(user.pk)

    user.is_active = False
    user.save()
    update = events("user_update").get()
    assert update.detail["changes"] == {"is_active": [True, False]}

    user.set_password("another-long-password")
    user.save()
    latest = events("user_update").latest("occurred_at")
    assert latest.detail["changes"] == {"password": "changed"}
    assert user.password not in str(latest.detail)


def test_last_login_update_is_not_a_user_change(client, user):
    client.force_login(user)
    assert not events("user_update").exists()


def test_role_changes_from_both_sides(user):
    auditor = Group.objects.get(name="auditor")

    user.groups.add(auditor)
    auditor.user_set.remove(user)
    user.groups.add(Group.objects.get(name="viewer"))
    user.groups.clear()

    details = [record.detail for record in events("user_role_change").order_by("id")]
    assert details == [
        {"username": "rm1", "added": ["auditor"]},
        {"username": "rm1", "removed": ["auditor"]},
        {"username": "rm1", "added": ["viewer"]},
        {"username": "rm1", "removed": ["viewer"]},
    ]


def test_role_permission_change():
    group = Group.objects.get(name="viewer")
    permission = Permission.objects.get(codename="view_store")

    group.permissions.add(permission)

    record = events("role_permission_change").get()
    assert record.detail == {"group": "viewer", "action": "add", "permission_ids": [permission.pk]}


def test_roles_exist_and_only_auditor_can_view_audit_log(client, django_user_model):
    assert set(Group.objects.values_list("name", flat=True)) >= {"admin", "retail", "viewer", "auditor"}

    superuser = django_user_model.objects.create_superuser(username="boss", password=PASSWORD)
    client.force_login(superuser)
    assert client.get(reverse("admin:audit_auditlog_changelist")).status_code == 403

    superuser.groups.add(Group.objects.get(name="auditor"))
    assert client.get(reverse("admin:audit_auditlog_changelist")).status_code == 200
    assert events("audit_log_view").filter(username="boss").exists()
