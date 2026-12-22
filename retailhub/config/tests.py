import hashlib
import os

import pytest
from django.conf import settings
from django.contrib.auth.models import Group
from django.urls import reverse

from apps.accounts.tests.helpers import give_villages
from config.assets import asset


def user_in(django_user_model, group, username, villages=None):
    """A user with a role; sees every village unless `villages` lists some (or none)."""
    user = django_user_model.objects.create_user(username=username, password="test-password-123")
    if group:
        user.groups.add(Group.objects.get(name=group))
    return give_villages(user, villages)


@pytest.mark.django_db
def test_healthz_reports_ok_when_database_answers(client):
    response = client.get(reverse("healthz"))
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.django_db
def test_home_requires_login(client):
    response = client.get(reverse("home"))
    assert response.status_code == 302
    assert response.url.startswith(reverse("login"))


@pytest.mark.django_db
def test_home_tells_users_without_a_role_to_ask_for_one(client, django_user_model):
    client.force_login(user_in(django_user_model, None, "new-o365-user"))

    content = client.get(reverse("home")).content.decode()

    assert "还没有可以打开的页面" in content
    assert reverse("reports:overview") not in content


@pytest.mark.django_db
def test_home_links_campaign_to_the_first_page_the_user_may_use(client, django_user_model):
    client.force_login(user_in(django_user_model, "retail", "retail1"))

    response = client.get(reverse("home"), {"week": "2026-11-04", "village": "SH1"})

    assert response.status_code == 200
    assert response.context["campaign_url"] == f"{reverse('offers:review')}?week=2026-11-04&village=SH1"


@pytest.mark.django_db
def test_navigation_shows_the_pages_a_role_may_open(client, django_user_model):
    client.force_login(user_in(django_user_model, "viewer", "viewer1"))

    nav = client.get(reverse("reports:overview")).context["nav"]

    assert [entry["name"] for entry in nav] == ["Offer 总览", "Offer 强度对比"]  # no POP for viewers
    assert [entry["name"] for entry in nav if entry["active"]] == ["Offer 强度对比"]


@pytest.mark.django_db
def test_pop_generator_has_its_own_pages(client, django_user_model):
    client.force_login(user_in(django_user_model, "retail", "retail1"))

    def sub(url):
        context = client.get(url).context
        return [entry["name"] for entry in context["sub_nav"]], [entry["name"] for entry in context["sub_nav"] if entry["active"]]

    assert sub(reverse("pop:index")) == (["生成 POP", "品牌 Logo", "上传模板"], ["生成 POP"])
    assert sub(reverse("logos:index"))[1] == ["品牌 Logo"]
    assert sub(reverse("pop:template_upload"))[1] == ["上传模板"]
    assert client.get(reverse("offers:review")).context["sub_nav"] == []


@pytest.mark.django_db
def test_pages_are_in_english_until_chinese_is_picked(client, django_user_model, settings):
    settings.RETAIL_DEFAULT_LANGUAGE = "en"
    client.force_login(user_in(django_user_model, "retail", "retail1"))

    english = client.get(reverse("offers:review"), {"week": "2026-11-02"}).content.decode()
    assert "<h1>Offer Overview</h1>" in english and "2026/11/02–2026/11/15" in english

    response = client.post(reverse("set_language"), {"language": "zh-hans", "next": reverse("offers:review")})
    assert response.url == reverse("offers:review")
    chinese = client.get(reverse("offers:review"), {"week": "2026-11-02"}).content.decode()
    assert "<h1>Offer 总览</h1>" in chinese and "2026/11/02–2026/11/15" in chinese


@pytest.mark.django_db
def test_the_admin_stays_in_chinese(client, django_user_model, settings):
    settings.RETAIL_DEFAULT_LANGUAGE = "en"
    root = django_user_model.objects.create_superuser(username="root", password="a-long-password-1")
    client.force_login(root)
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en"

    assert client.get(reverse("admin:index")).headers["Content-Language"] == "zh-hans"


def test_every_text_has_chinese_and_the_catalogs_are_compiled():
    from django.core.management import call_command

    call_command("compile_translations", "--check")  # names the texts without Chinese when it fails


@pytest.mark.django_db
def test_week_and_village_travel_between_pages(client, django_user_model):
    client.force_login(user_in(django_user_model, "retail", "retail1"))

    response = client.get(reverse("offers:review"), {"week": "2026-11-04", "village": "SH1", "status": "todo"})

    links = {entry["name"]: entry["url"] for entry in response.context["nav"]}
    assert links["Offer 强度对比"] == f"{reverse('reports:overview')}?week=2026-11-04&village=SH1"
    week_nav = response.context["week_nav"]
    assert week_nav["label"] == "第 45-46 周（11/2-11/15）"
    assert week_nav["prev"] == "?week=2026-10-19&village=SH1&status=todo"  # the page's own filters stay too
    assert week_nav["next"] == "?week=2026-11-16&village=SH1&status=todo"


@pytest.mark.django_db
def test_ticked_villages_go_along_to_the_other_pages(client, django_user_model):
    client.force_login(user_in(django_user_model, "retail", "retail1"))

    response = client.get(reverse("reports:overview"), {"week": "2026-11-04", "village": ["SH1", "SZ1"]})

    links = {entry["name"]: entry["url"] for entry in response.context["nav"]}
    assert links["Offer 总览"] == f"{reverse('offers:review')}?week=2026-11-04&village=SH1&village=SZ1"
    assert links["POP 生成"] == f"{reverse('pop:index')}?week=2026-11-04&village=SH1&village=SZ1"
    assert response.context["week_nav"]["next"] == "?week=2026-11-16&village=SH1&village=SZ1"


@pytest.mark.django_db
def test_week_picker_keeps_the_page_filters(client, django_user_model):
    client.force_login(user_in(django_user_model, "retail", "retail1"))

    response = client.get(
        reverse("reports:overview"), {"week": "2026-11-04", "village": ["SH1", "SZ1"], "segment": "Kids", "job": "3"}
    )

    assert response.context["week_nav"]["keep"] == [("village", "SH1"), ("village", "SZ1"), ("segment", "Kids")]
    content = response.content.decode()
    assert 'data-iso="2026-11-02"' in content  # unified start field uses the actual selection
    assert "village=SH1&amp;village=SZ1" in content and 'name="job"' not in content


@pytest.mark.django_db
def test_admin_link_only_for_staff(client, django_user_model):
    user = user_in(django_user_model, "retail", "retail1")
    client.force_login(user)
    assert reverse("admin:index") not in client.get(reverse("offers:review")).content.decode()

    user.is_staff = True
    user.save()
    assert reverse("admin:index") in client.get(reverse("offers:review")).content.decode()


def sidebar_titles(user):
    from django.test import RequestFactory

    from config.admin_ui import sidebar

    request = RequestFactory().get("/admin/")
    request.user = user
    return {group["title"]: [item["title"] for item in group["items"]] for group in sidebar(request)}


@pytest.mark.django_db
def test_admin_sidebar_follows_the_role(django_user_model):
    auditor = user_in(django_user_model, "auditor", "auditor1")
    assert sidebar_titles(auditor) == {"运维": ["后台首页"], "审计": ["审计日志"]}

    admin = user_in(django_user_model, "admin", "admin1")
    titles = sidebar_titles(admin)
    assert titles["工作台"] == ["Offer Overview", "Offer Strength Review", "POP Generator", "品牌 Logo"]
    assert not any("品牌 Logo" in title for title in titles["运维"])  # logos are kept on the workbench page
    assert "同步与 AI 处理" in titles["运维"] and titles["用户与权限"] == ["权限申请"] and "审计" not in titles


@pytest.mark.django_db
def test_workbench_links_in_the_admin_are_never_current(django_user_model):
    from django.test import RequestFactory

    from config.admin_ui import sidebar

    request = RequestFactory().get("/admin/")
    request.user = user_in(django_user_model, "retail", "retail1")
    workbench = sidebar(request)[0]
    assert all(item["active"] is False for item in workbench["items"])  # "/" would otherwise match every admin page


@pytest.mark.django_db
def test_admin_home_counts(client, django_user_model):
    client.force_login(django_user_model.objects.create_superuser(username="root", password="a-long-password-1"))
    django_user_model.objects.create_user(username="new-o365-user")

    cards = {card["title"]: card for card in client.get(reverse("admin:index")).context["rh_cards"]}

    assert cards["未分配角色的用户"]["value"] == 1 and cards["未分配角色的用户"]["warn"]
    assert cards["等待 AI 处理"]["value"] == 0


@pytest.mark.django_db
def test_every_admin_page_renders(client, django_user_model):
    root = django_user_model.objects.create_superuser(username="root", password="a-long-password-1")
    client.force_login(root)
    pages = [
        "offers_syncrun", "offers_offer", "offers_offersubmission", "offers_offercomparison", "offers_lyoffer",
        "ai_aicalllog", "pop_popjob", "stores_store", "auth_user", "auth_group",
    ]
    for page in pages:
        assert client.get(reverse(f"admin:{page}_changelist")).status_code == 200, page

    form = client.get(reverse("admin:auth_user_change", args=[root.pk])).content.decode()
    assert 'type="checkbox" name="groups"' in form  # roles as tick boxes
    assert 'name="user_permissions"' not in form  # access comes from roles only


@pytest.mark.django_db
def test_stylesheet_and_script_links_carry_their_content_hash(client, django_user_model):
    client.force_login(user_in(django_user_model, "viewer", "viewer1"))

    content = client.get(reverse("offers:review")).content.decode()

    for name in ("css/retailhub.css", "js/retailhub.js", "css/release-notes.css", "js/release-notes.js"):
        digest = hashlib.sha256((settings.BASE_DIR / "static" / name).read_bytes()).hexdigest()[:12]
        assert f"/static/{name}?v={digest}" in content


def test_a_changed_file_gets_a_new_link(tmp_path, settings):
    settings.STATICFILES_DIRS = [tmp_path]
    css = tmp_path / "page.css"
    css.write_text("a { color: red; }")
    os.utime(css, (1, 1))  # Whole seconds: Windows rounds 1 ns and 2 ns to the same timestamp.
    before = asset("page.css")

    css.write_text("a { color: blue; }")
    os.utime(css, (2, 2))

    assert before.startswith("/static/page.css?v=")
    assert asset("page.css") != before
    assert asset("missing.css") == "/static/missing.css"

@pytest.mark.parametrize("route", ["offers:review", "reports:overview", "pop:index", "logos:index", "pop:template_upload"])
@pytest.mark.django_db
def test_workbench_pages_share_the_fluid_layout(client, django_user_model, route):
    client.force_login(user_in(django_user_model, "retail", "fluid-layout-retail"))
    response = client.get(reverse(route))
    assert response.status_code == 200
    content = response.content.decode()
    assert '<main class="page">' in content
    assert asset("css/retailhub.css") in content
    assert asset("css/wordmark.css") in content
    assert '<span class="brand-wordmark">Retail Hub</span>' in content


def test_workbench_layout_is_fluid_without_widening_the_login_form():
    import re

    css = (settings.BASE_DIR / "static/css/retailhub.css").read_text(encoding="utf-8")
    shell = re.search(r"\.page\s*\{([^}]+)\}", css).group(1)
    assert "width: 100%" in shell
    assert "max-width" not in shell
    assert "padding: 38px 48px 70px" in shell  # matches the desktop nav/header gutter
    assert ".page { padding: 24px 16px 48px; }" in css  # narrow screens retain their gutter
    assert re.search(r"\.auth > \.inner\s*\{[^}]*max-width: 400px", css)


@pytest.mark.django_db
def test_wordmark_stylesheet_is_shared_by_sign_in_and_admin(client, django_user_model):
    stylesheet = asset("css/wordmark.css")
    login = client.get(reverse("login")).content.decode()
    assert stylesheet in login
    assert '<div class="brand-wordmark">Retail Hub</div>' in login
    assert stylesheet in client.get(reverse("admin:login")).content.decode()

    admin = django_user_model.objects.create_superuser(username="wordmark-admin", password="test-password-123")
    client.force_login(admin)
    content = client.get(reverse("admin:index")).content.decode()
    assert stylesheet in content and 'id="site-name"' in content
