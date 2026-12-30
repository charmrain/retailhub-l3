"""Offline LDAP contract: one employee bind/search, no native process or real AD."""
from unittest.mock import Mock

import pytest
from django.contrib.auth import authenticate
from django.contrib.auth.models import Group
from django.test import override_settings
from django.urls import reverse

from apps.accounts import directory
from apps.accounts.backends import RetailHubBackend
from apps.accounts.models import DirectoryIdentity, VillageAccess

SID = "S-1-5-21-101-202-303-1001"
UPN = "employee@offline.invalid"


@pytest.fixture
def ldap_settings(settings):
    settings.LDAP_ENABLED = True
    settings.LDAP_URI = "ldap://dc.offline.invalid:389"
    settings.LDAP_DOMAIN = "VRCHINA"
    settings.LDAP_UPN_SUFFIX = "offline.invalid"
    settings.LDAP_BASE_DN = "DC=offline,DC=invalid"
    settings.LDAP_DOMAIN_SID = "S-1-5-21-101-202-303"
    settings.LDAP_TIMEOUT_SECONDS = 5
    settings.LDAP_CA_FILE = ""
    directory.get_directory.cache_clear()
    yield settings
    directory.get_directory.cache_clear()


def raw_sid():
    return bytes([1, 5, 0, 0, 0, 0, 0, 5]) + b"".join(n.to_bytes(4, "little") for n in (21, 101, 202, 303, 1001))


def entry(**overrides):
    attrs = {"sAMAccountName": "employee", "userPrincipalName": UPN, "userAccountControl": 512, "displayName": "Employee Example"}
    attrs.update(overrides)
    return {"type": "searchResEntry", "attributes": attrs, "raw_attributes": {"objectSid": [raw_sid()]}}


@pytest.fixture
def connection(monkeypatch, ldap_settings):
    conn = Mock()
    conn.bind.return_value = True
    conn.search.return_value = True
    conn.response = [entry()]
    factory = Mock(return_value=conn)
    monkeypatch.setattr(directory, "Connection", factory)
    return conn, factory


@pytest.mark.parametrize("value", ["employee", "VRCHINA\\Employee", UPN])
def test_reused_account_normalization(value):
    account = directory.normalize_account(value, "VRCHINA", "offline.invalid")
    assert (account.user, account.canonical_account, account.upn) == ("employee", "vrchina\\employee", UPN)


@pytest.mark.parametrize("value", ["OTHER\\employee", "employee@other.invalid", "employee*)(", " employee", ""])
def test_other_domain_and_bad_account_are_rejected(value):
    with pytest.raises(directory.SignInFailed):
        directory.normalize_account(value, "VRCHINA", "offline.invalid")


def test_reused_sid_decode_and_filter_escape():
    assert directory.decode_sid(raw_sid()) == SID
    assert directory.escape_filter("a*(b)\\") == r"a\2a\28b\29\5c"
    with pytest.raises(directory.DirectoryUnavailable):
        directory.decode_sid(b"broken")


def test_employee_bind_and_lookup_exactly_once(connection):
    conn, factory = connection
    provider = directory.LdapDirectory()
    assert not factory.called  # configuration construction never connects/binds
    result = provider.authenticate("employee", "Fictional#Password")
    assert (result.sid, result.upn, result.display_name) == (SID, UPN, "Employee Example")
    assert conn.bind.call_count == conn.search.call_count == conn.unbind.call_count == 1
    assert factory.call_args.kwargs["user"] == "vrchina\\employee"
    assert factory.call_args.kwargs["session_security"] == "ENCRYPT"
    assert factory.call_args.kwargs["auto_referrals"] is False
    assert result.timings["bind_ms"] >= 0 and result.timings["search_ms"] >= 0
    assert "Fictional" not in str(result)


def test_wrong_password_does_not_search_or_retry(connection):
    conn, _ = connection
    conn.bind.side_effect = directory.LDAPInvalidCredentialsResult(result=49)
    with pytest.raises(directory.SignInFailed):
        directory.LdapDirectory().authenticate("employee", "wrong")
    assert conn.bind.call_count == 1
    conn.search.assert_not_called()


@pytest.mark.parametrize("attributes", [{"userAccountControl": 514}, {"userPrincipalName": "other@offline.invalid"}, {"sAMAccountName": "other"}])
def test_identity_or_disabled_status_is_checked_in_same_response(connection, attributes):
    conn, _ = connection
    conn.response = [entry(**attributes)]
    with pytest.raises(directory.SignInFailed):
        directory.LdapDirectory().authenticate("employee", "Fictional#Password")
    assert conn.bind.call_count == conn.search.call_count == 1


def test_directory_error_does_not_retry(connection):
    conn, _ = connection
    conn.bind.side_effect = directory.LDAPException("offline unavailable")
    with pytest.raises(directory.DirectoryUnavailable):
        directory.LdapDirectory().authenticate("employee", "Fictional#Password")
    assert conn.bind.call_count == 1
    conn.search.assert_not_called()


@pytest.fixture
def provider(monkeypatch, ldap_settings):
    fake = Mock()
    fake.authenticate.return_value = directory.Principal(SID, UPN, "Employee Example", {"bind_ms": 1, "search_ms": 1})
    monkeypatch.setattr("apps.accounts.backends.get_directory", lambda: fake)
    return fake


@pytest.mark.django_db
def test_first_login_creates_identity_without_password_or_roles(provider, django_user_model):
    user = authenticate(username="employee", password="Fictional#Password")
    assert user.username == UPN and not user.has_usable_password()
    assert user.is_active and not user.is_staff and not user.groups.exists()
    assert DirectoryIdentity.objects.get(sid=SID).user == user
    provider.authenticate.assert_called_once()
    again = authenticate(username=UPN, password="Fictional#Password")
    assert again.pk == user.pk and django_user_model.objects.filter(username=UPN).count() == 1


@pytest.mark.django_db
def test_rename_keeps_user_and_existing_access(provider):
    user = authenticate(username="employee", password="Fictional#Password")
    user.groups.add(Group.objects.get(name="retail"))
    VillageAccess.objects.create(user=user, villages=["SHV"])
    provider.authenticate.return_value = directory.Principal(SID, "renamed@offline.invalid", "New Name", {})
    renamed = authenticate(username="renamed", password="Fictional#Password")
    assert renamed.pk == user.pk and renamed.username == "renamed@offline.invalid"
    assert renamed.groups.filter(name="retail").exists()
    assert renamed.village_access.villages == ["SHV"]


@pytest.mark.django_db
def test_existing_unlinked_account_is_not_silently_merged(provider, django_user_model):
    original = django_user_model.objects.create_user(username=UPN, password="local-demo-password")
    assert authenticate(username="employee", password="Fictional#Password") is None
    assert not DirectoryIdentity.objects.exists()
    assert django_user_model.objects.get(pk=original.pk).has_usable_password()


@pytest.mark.django_db
def test_disabled_user_cannot_sign_in(provider):
    user = authenticate(username="employee", password="Fictional#Password")
    user.is_active = False
    user.save()
    assert authenticate(username="employee", password="Fictional#Password") is None


@pytest.mark.django_db
def test_no_ordinary_local_password_fallback(provider, django_user_model):
    django_user_model.objects.create_user(username="local", password="local-password")
    provider.authenticate.side_effect = directory.SignInFailed()
    assert authenticate(username="local", password="local-password") is None


@pytest.mark.django_db
def test_existing_emergency_superuser_still_uses_local_password(provider, django_user_model):
    root = django_user_model.objects.create_superuser(username="root", password="local-admin-password")
    assert authenticate(username="root", password="local-admin-password").pk == root.pk
    provider.authenticate.assert_not_called()


@pytest.mark.django_db
def test_session_get_user_does_not_query_directory(provider):
    user = authenticate(username="employee", password="Fictional#Password")
    provider.reset_mock()
    assert RetailHubBackend().get_user(user.pk).pk == user.pk
    provider.authenticate.assert_not_called()


@pytest.mark.django_db
def test_ldap_login_posts_once_then_routes_to_application(client, provider):
    response = client.post(reverse("login"), {"username": "employee", "password": "Fictional#Password"}, follow=True)
    assert response.status_code == 200 and response.request["PATH_INFO"] == reverse("accounts:access_request")
    provider.authenticate.assert_called_once()
    assert "Fictional#Password" not in response.content.decode()


@pytest.mark.django_db
def test_outage_message_is_not_reported_as_wrong_password(client, provider):
    provider.authenticate.side_effect = directory.DirectoryUnavailable()
    response = client.post(reverse("login"), {"username": "employee", "password": "Fictional#Password"})
    assert "登录服务暂时不可用" in response.content.decode()


def test_real_client_constructs_without_bind_or_process(ldap_settings):
    provider = directory.LdapDirectory()
    connection = directory.Connection(provider.server, user="VRCHINA\\employee", password="Fictional#Password",
                                      authentication=directory.NTLM, session_security=directory.ENCRYPT,
                                      auto_referrals=False, receive_timeout=5, raise_exceptions=True)
    assert connection.closed and not connection.bound
    assert provider.server.get_info == directory.NONE
    assert connection.session_security == directory.ENCRYPT


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("villages", "all_villages", "destination"),
    [(["SHV"], False, "offers:review"), (["SZV"], False, "home"),
     (["SHV", "SZV"], False, "home"), ([], True, "home")],
)
def test_preassigned_access_goes_directly_to_workbench(client, provider, villages, all_villages, destination):
    user = authenticate(username="employee", password="Fictional#Password")
    user.groups.add(Group.objects.get(name="viewer"))
    VillageAccess.objects.create(user=user, villages=villages, all_villages=all_villages)
    provider.reset_mock()
    response = client.post(reverse("login"), {"username": "employee", "password": "Fictional#Password"}, follow=True)
    assert response.status_code == 200 and response.request["PATH_INFO"] == reverse(destination)
    if destination == "home":
        assert response.context["campaign_url"] == reverse("offers:review")
    provider.authenticate.assert_called_once()


@pytest.mark.django_db
def test_ldap_failed_login_does_not_run_local_password_hash(provider, monkeypatch):
    provider.authenticate.side_effect = directory.SignInFailed()
    check = Mock(side_effect=AssertionError("No second password verification"))
    monkeypatch.setattr("django.contrib.auth.backends.ModelBackend.authenticate", check)
    assert authenticate(username="employee", password="bad") is None
    provider.authenticate.assert_called_once()
    check.assert_not_called()


@pytest.mark.parametrize("password", ["", "bad\x00password", "x" * 1025])
def test_bad_password_format_never_opens_connection(connection, password):
    _, factory = connection
    with pytest.raises(directory.SignInFailed):
        directory.LdapDirectory().authenticate("employee", password)
    factory.assert_not_called()


def test_ldaps_uses_normal_tls_and_still_only_one_bind_search(connection, ldap_settings):
    conn, factory = connection
    ldap_settings.LDAP_URI = "ldaps://dc.offline.invalid:636"
    provider = directory.LdapDirectory()
    assert provider.server.ssl and provider.server.port == 636
    assert provider.server.tls.validate == directory.ssl.CERT_REQUIRED
    provider.authenticate("employee", "Fictional#Password")
    assert factory.call_args.kwargs["session_security"] is None
    assert conn.bind.call_count == conn.search.call_count == 1


def test_missing_configuration_fails_locally_without_ad(connection, ldap_settings):
    _, factory = connection
    ldap_settings.LDAP_BASE_DN = ""
    with pytest.raises(directory.ImproperlyConfigured):
        directory.LdapDirectory()
    factory.assert_not_called()


@pytest.mark.django_db
def test_timing_uses_existing_login_audit_only(client, provider):
    from apps.audit.models import AuditLog
    client.post(reverse("login"), {"username": "employee", "password": "Fictional#Password"})
    events = AuditLog.objects.filter(event_type="login_success")
    assert events.count() == 1
    timings = events.get().detail["ldap_timings"]
    assert set(timings) == {"bind_ms", "search_ms", "account_ms", "backend_ms"}
    assert "Fictional" not in str(events.get().detail)

def test_matching_self_entry_allows_unfollowed_ad_references(connection):
    conn, factory = connection
    conn.response = [entry()] + [
        {"type": "searchResRef", "uri": ["ldap://other.offline.invalid/" + str(i)]}
        for i in range(3)
    ]
    principal = directory.LdapDirectory().authenticate("employee", "Fictional#Password")
    assert (principal.sid, principal.upn) == (SID, UPN)
    assert factory.call_args.kwargs["auto_referrals"] is False
    assert conn.bind.call_count == conn.search.call_count == conn.unbind.call_count == 1


@pytest.mark.parametrize("matches", [0, 2])
def test_ad_references_do_not_replace_unique_self_entry(connection, matches):
    conn, _ = connection
    conn.response = [entry() for _ in range(matches)] + [{"type": "searchResRef", "uri": ["ldap://other.offline.invalid"]}]
    with pytest.raises(directory.DirectoryUnavailable):
        directory.LdapDirectory().authenticate("employee", "Fictional#Password")
    assert conn.bind.call_count == conn.search.call_count == conn.unbind.call_count == 1


@pytest.mark.parametrize("failed_stage", ["bind", "self_search"])
def test_directory_outage_logs_stage_without_credentials(connection, caplog, failed_stage):
    conn, _ = connection
    operation = conn.bind if failed_stage == "bind" else conn.search
    operation.side_effect = directory.LDAPException("sensitive details Fictional#Password employee@offline.invalid")
    with pytest.raises(directory.DirectoryUnavailable):
        directory.LdapDirectory().authenticate("employee", "Fictional#Password")
    assert "stage=" + failed_stage in caplog.text
    assert "LDAPException" in caplog.text
    assert "Fictional#Password" not in caplog.text
    assert "employee@offline.invalid" not in caplog.text

@pytest.mark.django_db
def test_ldap_form_with_matching_entry_and_references_reaches_access_request(client, connection):
    conn, _ = connection
    conn.response = [entry(), {"type": "searchResRef", "uri": ["ldap://other.offline.invalid"]}]
    response = client.post(reverse("login"), {"username": "employee", "password": "Fictional#Password"}, follow=True)
    assert response.status_code == 200
    assert response.request["PATH_INFO"] == reverse("accounts:access_request")
    assert DirectoryIdentity.objects.filter(sid=SID, user__username=UPN).exists()
    assert conn.bind.call_count == conn.search.call_count == 1
