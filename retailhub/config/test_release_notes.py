from datetime import date

import pytest
from django.urls import reverse
from django.utils.html import escape
from django.utils.translation import override

from config.assets import asset
from config.release_notes import RELEASES
from config.tests import user_in


def test_release_history_has_unique_versions_in_reverse_date_order():
    versions = [tuple(map(int, release["version"].split("."))) for release in RELEASES]
    assert versions and versions == sorted(set(versions), reverse=True)
    for release, version in zip(RELEASES, versions):
        date(*version[:3])
        assert release["title"] and release["changes"]
        for kind, heading, description in release["changes"]:
            assert kind in {"added", "improved", "fixed"} and heading and description


@pytest.mark.django_db
@pytest.mark.parametrize("route,role", [("offers:review", "viewer"), ("reports:overview", "retail"), ("pop:index", "retail")])
def test_workbench_includes_the_same_localized_release_history(client, django_user_model, settings, route, role):
    user = user_in(django_user_model, role, "release-reader")
    client.force_login(user)
    for language, title in [("en", "Version history"), ("zh-hans", "历史版本")]:
        client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
        response = client.get(reverse(route), {"week": "2026-11-02"})
        html = response.content.decode()
        assert response.status_code == 200 and title in html
        assert html.count('id="release-trigger"') == html.count('id="release-drawer"') == 1
        assert f'data-user="{user.pk}" data-version="{RELEASES[0]["version"]}"' in html
        assert asset("js/release-notes.js") in html and asset("css/release-notes.css") in html
        with override(language):
            for index, release in enumerate(RELEASES, 1):
                assert escape(str(release["title"])) in html
                assert f'aria-controls="release-{index}"' in html
                hidden = " hidden" if index > 1 else ""
                assert f'aria-labelledby="release-name-{index}"{hidden}>' in html


@pytest.mark.django_db
def test_sign_in_does_not_include_workbench_updates(client):
    html = client.get(reverse("login")).content.decode()
    assert "release-drawer" not in html and "release-notes." not in html
