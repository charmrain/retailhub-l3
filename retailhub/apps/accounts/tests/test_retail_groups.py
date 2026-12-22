"""No real AD: conditional group payload, first-use grants and unchanged authorized users."""
from unittest.mock import Mock

import pytest
from django.contrib.auth import authenticate
from django.contrib.auth.models import Group
from django.urls import reverse

from apps.accounts import directory
from apps.accounts.access import can_enter_workbench
from apps.accounts.models import AccessRequest, DirectoryIdentity, VillageAccess
from apps.accounts.services import auto_grant_retail_access, submit_request
from apps.audit.models import AuditLog
from .test_ldap import entry, raw_sid

pytestmark = pytest.mark.django_db
SID = "S-1-5-21-101-202-303-1001"
UPN = "employee@offline.invalid"
SHV = "CN=Retail SHV,OU=Groups,DC=offline,DC=invalid"
SZV = "CN=Retail SZV,OU=Groups,DC=offline,DC=invalid"


@pytest.fixture
def ldap_config(settings):
    settings.LDAP_ENABLED = True
    settings.LDAP_URI = "ldap://dc.offline.invalid:389"
    settings.LDAP_DOMAIN = "VRCHINA"
    settings.LDAP_UPN_SUFFIX = "offline.invalid"
    settings.LDAP_BASE_DN = "DC=offline,DC=invalid"
    settings.LDAP_DOMAIN_SID = "S-1-5-21-101-202-303"
    settings.LDAP_TIMEOUT_SECONDS = 5
    settings.LDAP_CA_FILE = ""
    settings.LDAP_RETAIL_GROUP_VILLAGES = {SHV: "SHV", SZV: "SZV"}
    directory.get_directory.cache_clear()
    yield settings
    directory.get_directory.cache_clear()


@pytest.fixture
def provider(monkeypatch, ldap_config):
    fake = Mock()
    fake.authenticate.return_value = directory.Principal(SID, UPN, "Employee", {}, member_of=(SHV,))
    monkeypatch.setattr("apps.accounts.backends.get_directory", lambda: fake)
    return fake


def existing_user(User, *, role=None, villages=None, staff=False, active=True, all_villages=False):
    user = User.objects.create_user(username=UPN, is_staff=staff, is_active=active)
    DirectoryIdentity.objects.create(user=user, sid=SID)
    if role:
        user.groups.add(Group.objects.get(name=role))
    if villages is not None or all_villages:
        VillageAccess.objects.create(user=user, villages=villages or [], all_villages=all_villages)
    return user


@pytest.mark.parametrize("members,expected", [((SHV,), ["SHV"]), ((SZV,), ["SZV"]), ((SHV, SZV), ["SHV", "SZV"])])
def test_first_unprivileged_login_grants_matching_villages(provider, members, expected):
    provider.authenticate.return_value = directory.Principal(SID, UPN, "Employee", {}, member_of=members)
    user = authenticate(username="employee", password="Fictional#Password")
    assert user.groups.filter(name="retail").exists()
    assert user.village_access.villages == expected and not user.village_access.all_villages
    assert not user.is_staff and not user.is_superuser and not user.has_usable_password()
    assert not AccessRequest.objects.exists()
    assert can_enter_workbench(user)
    assert provider.authenticate.call_args.kwargs["include_groups"] is True


def test_cyang_example_uses_real_login_name_not_email_alias(provider):
    provider.authenticate.return_value = directory.Principal(SID, "cyang@offline.invalid", "Fictional CYang", {}, member_of=(SZV,))
    user = authenticate(username="CYang", password="Fictional#Password")
    assert user.username == "cyang@offline.invalid"
    assert user.groups.filter(name="retail").exists() and user.village_access.villages == ["SZV"]


def test_nonmember_keeps_existing_application_path(client, provider):
    provider.authenticate.return_value = directory.Principal(SID, UPN, "Employee", {}, member_of=())
    response = client.post(reverse("login"), {"username": "employee", "password": "Fictional#Password"}, follow=True)
    assert response.request["PATH_INFO"] == reverse("accounts:access_request")
    assert not Group.objects.get(name="retail").user_set.exists()


def test_existing_effective_permissions_skip_groups_and_never_expand_scope(provider, django_user_model):
    original = existing_user(django_user_model, role="viewer", villages=["SHV"])
    provider.authenticate.return_value = directory.Principal(SID, UPN, "Employee", {}, member_of=(SZV,))
    user = authenticate(username="employee", password="Fictional#Password")
    assert user.pk == original.pk
    assert provider.authenticate.call_args.kwargs["include_groups"] is False
    assert list(user.groups.values_list("name", flat=True)) == ["viewer"]
    assert user.village_access.villages == ["SHV"]


def test_staff_account_without_workbench_is_not_upgraded(provider, django_user_model):
    existing_user(django_user_model, role="auditor", staff=True)
    user = authenticate(username="employee", password="Fictional#Password")
    assert provider.authenticate.call_args.kwargs["include_groups"] is False
    assert list(user.groups.values_list("name", flat=True)) == ["auditor"]
    assert not VillageAccess.objects.filter(user=user).exists()


def test_role_without_villages_is_still_eligible(provider, django_user_model):
    existing_user(django_user_model, role="viewer", villages=[])
    user = authenticate(username="employee", password="Fictional#Password")
    assert provider.authenticate.call_args.kwargs["include_groups"] is True
    assert set(user.groups.values_list("name", flat=True)) == {"retail", "viewer"}
    assert user.village_access.villages == ["SHV"] and can_enter_workbench(user)


@pytest.mark.parametrize("all_villages", [False, True])
def test_grant_preserves_existing_scope_and_clears_cached_permissions(provider, django_user_model, all_villages):
    user = existing_user(django_user_model, villages=["SZV"], all_villages=all_villages)
    assert not can_enter_workbench(user)
    assert auto_grant_retail_access(user, (SHV,)) == ["SHV"]
    assert can_enter_workbench(user)
    access = VillageAccess.objects.get(user=user)
    assert access.villages == ["SHV", "SZV"] and access.all_villages == all_villages


def test_pending_application_closes_without_human_approval(provider, django_user_model):
    original = existing_user(django_user_model)
    application = submit_request(original, "Need retail access", ["SHV"])
    user = authenticate(username="employee", password="Fictional#Password")
    application.refresh_from_db()
    assert application.status == "approved" and application.reviewed_by is None and application.reviewed_at
    assert "自动" in application.review_note
    assert AccessRequest.objects.count() == 1 and can_enter_workbench(user)


def test_no_permanent_checked_flag_user_can_join_after_first_login(provider):
    provider.authenticate.return_value = directory.Principal(SID, UPN, "Employee", {}, member_of=())
    first = authenticate(username="employee", password="Fictional#Password")
    assert not can_enter_workbench(first)
    provider.authenticate.return_value = directory.Principal(SID, UPN, "Employee", {}, member_of=(SZV,))
    second = authenticate(username="employee", password="Fictional#Password")
    assert second.pk == first.pk and second.village_access.villages == ["SZV"]
    assert can_enter_workbench(second)


def test_leaving_group_does_not_revoke_granted_permissions(provider):
    first = authenticate(username="employee", password="Fictional#Password")
    provider.authenticate.return_value = directory.Principal(SID, UPN, "Employee", {}, member_of=())
    second = authenticate(username="employee", password="Fictional#Password")
    assert second.pk == first.pk and can_enter_workbench(second)
    assert second.village_access.villages == ["SHV"]
    assert provider.authenticate.call_args.kwargs["include_groups"] is False


def test_local_deactivation_still_blocks_access(provider, django_user_model):
    original = existing_user(django_user_model, active=False)
    assert authenticate(username="employee", password="Fictional#Password") is None
    assert provider.authenticate.call_args.kwargs["include_groups"] is False
    assert not original.groups.exists()


def test_case_insensitive_exact_dn_match_only(provider, django_user_model):
    user = existing_user(django_user_model)
    assert auto_grant_retail_access(user, ("CN=Not Retail," + SHV,)) == []
    assert auto_grant_retail_access(user, (SHV.upper(),)) == ["SHV"]


def test_renamed_existing_authorized_user_keeps_scope(provider, django_user_model):
    original = existing_user(django_user_model, role="viewer", villages=["SHV"])
    provider.authenticate.return_value = directory.Principal(SID, "renamed@offline.invalid", "Renamed", {}, member_of=(SZV,))
    user = authenticate(username="renamed", password="Fictional#Password")
    assert user.pk == original.pk and user.username == "renamed@offline.invalid"
    assert list(user.groups.values_list("name", flat=True)) == ["viewer"]
    assert user.village_access.villages == ["SHV"]


@pytest.mark.parametrize("include_groups", [False, True])
def test_optional_group_payload_uses_one_bind_one_search(ldap_config, monkeypatch, include_groups):
    connection = Mock()
    connection.bind.return_value = connection.search.return_value = True
    connection.response = [entry(memberOf=SHV)]  # ldap3 may return a scalar for a single DN
    monkeypatch.setattr(directory, "Connection", Mock(return_value=connection))
    principal = directory.LdapDirectory().authenticate("employee", "Fictional#Password", include_groups=include_groups)
    assert connection.bind.call_count == connection.search.call_count == 1
    assert ("memberOf" in connection.search.call_args.kwargs["attributes"]) == include_groups
    assert principal.member_of == ((SHV,) if include_groups else ())


def test_full_login_immediately_enters_workbench_without_second_ad_call(ldap_config, monkeypatch, client):
    connection = Mock()
    connection.bind.return_value = connection.search.return_value = True
    connection.response = [entry(memberOf=[SZV])]
    monkeypatch.setattr(directory, "Connection", Mock(return_value=connection))
    response = client.post(reverse("login"), {"username": "employee", "password": "Fictional#Password"}, follow=True)
    assert response.status_code == 200 and response.request["PATH_INFO"] == reverse("home")
    assert response.context["campaign_url"] == reverse("offers:review")
    assert connection.bind.call_count == connection.search.call_count == 1
    event = AuditLog.objects.get(event_type="login_success")
    assert event.detail["retail_auto_grant"] == {"role": "retail", "villages": ["SZV"]}
    assert "Fictional" not in str(event.detail)


def test_authorized_real_directory_path_does_not_request_groups(ldap_config, monkeypatch, client, django_user_model):
    existing_user(django_user_model, role="viewer", villages=["SHV"])
    connection = Mock()
    connection.bind.return_value = connection.search.return_value = True
    connection.response = [entry(memberOf=[SZV])]
    monkeypatch.setattr(directory, "Connection", Mock(return_value=connection))
    response = client.post(reverse("login"), {"username": "employee", "password": "Fictional#Password"}, follow=True)
    assert response.status_code == 200 and response.request["PATH_INFO"] == reverse("home")
    assert response.context["campaign_url"] == reverse("offers:review")
    assert "memberOf" not in connection.search.call_args.kwargs["attributes"]
    assert connection.bind.call_count == connection.search.call_count == 1
    assert "retail_auto_grant" not in AuditLog.objects.get(event_type="login_success").detail


@pytest.mark.parametrize("missing", [None, []])
def test_empty_membership_payload_does_not_block_identity(ldap_config, monkeypatch, missing):
    connection = Mock()
    connection.bind.return_value = connection.search.return_value = True
    connection.response = [entry(memberOf=missing)]
    monkeypatch.setattr(directory, "Connection", Mock(return_value=connection))
    principal = directory.LdapDirectory().authenticate("employee", "Fictional#Password", include_groups=True)
    assert principal.member_of == ()
    assert connection.bind.call_count == connection.search.call_count == 1


def test_empty_group_configuration_keeps_manual_access_path(provider, ldap_config):
    ldap_config.LDAP_RETAIL_GROUP_VILLAGES = {}
    user = authenticate(username="employee", password="Fictional#Password")
    assert provider.authenticate.call_args.kwargs["include_groups"] is False
    assert not user.groups.exists() and not can_enter_workbench(user)


def test_repeat_login_does_not_repeat_grants_or_audit_writes(client, provider):
    for _ in range(2):
        response = client.post(reverse("login"), {"username": "employee", "password": "Fictional#Password"})
        assert response.status_code == 302
    assert AuditLog.objects.filter(event_type="login_success").count() == 2
    assert AuditLog.objects.filter(event_type="user_role_change").count() == 1
    assert AuditLog.objects.filter(event_type="user_village_change").count() == 1
    assert provider.authenticate.call_args.kwargs["include_groups"] is False


def test_automatic_opening_requires_no_schema_migration():
    from django.core.management import call_command
    call_command("makemigrations", check=True, dry_run=True, verbosity=0)


def test_existing_local_deactivation_during_bind_is_still_honored(provider, django_user_model):
    original = existing_user(django_user_model)
    def bind_result(*args, **kwargs):
        django_user_model.objects.filter(pk=original.pk).update(is_active=False)
        return directory.Principal(SID, UPN, "Employee", {}, member_of=(SHV,))
    provider.authenticate.side_effect = bind_result
    assert authenticate(username="employee", password="Fictional#Password") is None
    assert not original.groups.exists() and not VillageAccess.objects.filter(user=original).exists()


def test_permissions_assigned_during_bind_are_not_expanded(provider, django_user_model):
    original = existing_user(django_user_model)
    def bind_result(*args, **kwargs):
        original.groups.add(Group.objects.get(name="viewer"))
        VillageAccess.objects.create(user=original, villages=["SHV"])
        return directory.Principal(SID, UPN, "Employee", {}, member_of=(SZV,))
    provider.authenticate.side_effect = bind_result
    user = authenticate(username="employee", password="Fictional#Password")
    assert list(user.groups.values_list("name", flat=True)) == ["viewer"]
    assert user.village_access.villages == ["SHV"]
