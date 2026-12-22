"""Local-mode login must not depend on the optional LDAP client being installed."""
import os
import subprocess
import sys
from textwrap import dedent
from unittest.mock import Mock

import pytest
from django.conf import settings
from django.urls import reverse


CHILD = r"""
import importlib.abc
import os
import sys

class MissingLDAP(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "ldap3" or fullname.startswith("ldap3."):
            raise ModuleNotFoundError("ldap3 intentionally unavailable", name=fullname)

sys.meta_path.insert(0, MissingLDAP())
os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"
import django
django.setup()
from django.contrib.auth import get_backends
backends = get_backends()
assert any(type(b).__name__ == "RetailHubBackend" for b in backends)
assert "apps.accounts.directory" not in sys.modules
print("local-backend-loaded-without-ldap")
"""


def test_disabled_ldap_backend_loads_without_ldap3_in_fresh_process():
    result = subprocess.run([sys.executable, "-B", "-c", dedent(CHILD)], cwd=settings.BASE_DIR,
                            env={**os.environ, "LDAP_ENABLED": "false"}, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert "local-backend-loaded-without-ldap" in result.stdout


def test_enabled_ldap_does_not_silently_fall_back_when_library_is_missing():
    result = subprocess.run([sys.executable, "-B", "-c", dedent(CHILD)], cwd=settings.BASE_DIR,
                            env={**os.environ, "LDAP_ENABLED": "true"}, capture_output=True, text=True, timeout=30)
    assert result.returncode != 0
    assert "ldap3 intentionally unavailable" in result.stderr


@pytest.mark.django_db
def test_local_admin_login_and_admin_page_do_not_use_ldap(client, settings, django_user_model, monkeypatch):
    settings.LDAP_ENABLED = False
    no_ldap = Mock(side_effect=AssertionError("Local administrator must not load LDAP"))
    monkeypatch.setattr("apps.accounts.backends.get_directory", no_ldap)
    user = django_user_model.objects.create_superuser(username="local-import-test", password="Fictional-local-login-only")
    response = client.post(reverse("login"), {"username": user.username, "password": "Fictional-local-login-only",
                                               "next": reverse("admin:index")}, follow=True)
    assert response.status_code == 200 and response.request["PATH_INFO"] == reverse("admin:index")
    assert int(client.session["_auth_user_id"]) == user.pk
    no_ldap.assert_not_called()
