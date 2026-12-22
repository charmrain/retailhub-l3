"""品牌 Logo: Retail keeps one logo per brand, never seeing DWH identities or lease IDs (system design 5.12)."""

from datetime import date

import pytest
from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from apps.audit.events import AuditWriteError
from apps.audit.models import AuditLog
from apps.pop import brand_logos
from apps.pop.logos import logo_for, logo_paths, logo_scales, store_image
from apps.pop.models import BrandLogo
from apps.pop.tests.helpers import make_offer, make_store, user_in
from apps.pop.tests.samples import wordmark
from apps.stores.brands import brand_group_key, brand_group_name
from apps.stores.models import Store

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def brands_in_two_villages(media):
    make_store("GANNS1", "Ganni", village_id="SZV", brand_identity="GANNS01")
    make_store("GANNP1", "Ganni Pop-up", village_id="SHV", unit_no="P1", brand_identity="GANNH01_Pop")
    make_store("AGNES1", "Agnes B", village_id="SHV", brand_identity="AGNEH01")
    make_store("AGNES2", "Agnes B Temp", village_id="SHV", unit_no="T1", brand_identity="AGNEH01")
    make_store("FILAS1", "Fila", village_id="SZV", brand_identity="FILAS02")  # Fila Fusion's identity, by mistake
    make_store("FILAS2", "Fila Fusion", village_id="SZV", unit_no="F1", brand_identity="FILAS02")
    closed = make_store("OLDBR1", "Old Brand", village_id="SHV", brand_identity="OLDBH01")
    Store.objects.filter(pk=closed.pk).update(close_date=date(2024, 1, 31))
    popup = make_store("GUCWP1", "Gucci Watches Pop-up", village_id="SZV", unit_no="P9")
    Store.objects.filter(pk=popup.pk).update(contract_type="Pop-up")  # a pop-up contract: not listed


def logo(brand, data=None, **fields):
    found = BrandLogo(brand=brand, **fields)
    store_image(found, data or wordmark(), "png")
    return found


def by_name(name, **kwargs):
    return next(brand for brand in brand_logos.brands(**kwargs) if brand.name == name)


@pytest.fixture
def retail(client, django_user_model):
    client.force_login(user_in(django_user_model, "retail", "retail1"))
    return client


def upload_post(client, key, data, scale=100, name="logo.png"):
    return client.post(reverse("logos:brand"), {
        "b": key, "action": "upload", "display_scale": scale, "file": SimpleUploadedFile(name, data, "image/png"),
    }, follow=True)


# Brands

@pytest.mark.parametrize("name, expected", [
    ("Ganni Pop-up", "Ganni"), ("Agnes B Temp", "Agnes B"), ("Bosideng A4", "Bosideng"),
    ("  Aigle  pop-up ", "Aigle"), ("Temp", "Temp"), ("Fila Fusion", "Fila Fusion"),
])
def test_pop_up_temporary_and_a4_stores_are_the_brand(name, expected):
    assert brand_group_name(name) == expected
    assert brand_group_key(name) == expected.upper()


def test_a_brand_is_all_its_open_stores_in_every_village():
    found = {brand.name: brand for brand in brand_logos.brands()}

    assert sorted(found) == ["Agnes B", "Fila", "Fila Fusion", "Ganni"]  # Old Brand closed, Gucci Watches a pop-up contract
    assert (found["Ganni"].villages, found["Ganni"].has_popup, len(found["Ganni"].stores)) == (["上海", "苏州"], True, 2)
    assert len(found["Agnes B"].stores) == 2


def test_brand_status_missing_low_resolution_and_ok(settings):
    logo("GANNI")
    logo("FILA", wordmark((80, 10), margin=4))  # tiny

    assert by_name("Agnes B").statuses == ["missing"]
    assert by_name("Ganni").statuses == ["ok"]
    assert by_name("Fila").statuses == ["lowres"]


def test_a_village_lists_brands_with_a_store_there():
    assert [brand.name for brand in brand_logos.brands(villages={"SZV"})] == ["Fila", "Fila Fusion", "Ganni"]


# Printing

def test_every_store_of_the_brand_prints_its_logo():
    ganni = logo("GANNI", display_scale=120)
    stores = list(Store.objects.filter(lease_id__startswith="GANN")) + [make_store("GANNX1", "Ganni", unit_no="X1")]

    paths, scales = logo_paths(stores), logo_scales(stores)

    assert {logo_for(store, paths) for store in stores} == {logo_paths([stores[0]])["GANNI"]}
    assert logo_for(stores[1], scales) == 1.2
    assert ganni.image.name.split("/")[-1] == logo_for(stores[0], paths).name


def test_fila_and_fila_fusion_print_their_own_logos_whatever_identity_the_store_has():
    fila, fusion = logo("FILA", wordmark()), logo("FILA FUSION", wordmark((300, 80)))
    stores = list(Store.objects.filter(lease_id__startswith="FILA"))

    paths = logo_paths(stores)

    assert {store.brand_name: logo_for(store, paths).name for store in stores} == {
        "Fila": fila.image.name.split("/")[-1], "Fila Fusion": fusion.image.name.split("/")[-1],
    }


# The page

def test_retail_sees_brands_not_identities_or_leases(retail):
    logo("GANNI")

    page = retail.get(reverse("logos:index")).content.decode()

    assert "Ganni" in page and "Agnes B" in page and "Old Brand" not in page
    for hidden in ("GANNS01", "GANNH01_Pop", "AGNEH01", "FILAS02", "GANNS1", "GANNP1"):
        assert hidden not in page
    brand_page = retail.get(reverse("logos:brand"), {"b": "GANNI"}).content.decode()
    assert "Ganni" in brand_page and "GANNS01" not in brand_page and "GANNP1" not in brand_page


def test_list_filters_by_status_search_and_offer(retail):
    logo("GANNI")
    make_offer("FILAS2")

    def names(**params):
        return [row["brand"].name for row in retail.get(reverse("logos:index"), {"week": "2026-11-02", **params}).context["rows"]]

    assert names(status="missing") == ["Agnes B", "Fila", "Fila Fusion"]
    assert names(search="agn") == ["Agnes B"]
    assert names(offer="1") == ["Fila Fusion"]
    assert names(village="SZV") == ["Fila", "Fila Fusion", "Ganni"]


def test_upload_is_the_brands_logo(retail):
    response = upload_post(retail, "GANNI", wordmark(), scale=120)

    assert "已更新 Ganni 的 Logo" in response.content.decode()
    saved = BrandLogo.objects.get()
    assert (saved.brand, saved.name, saved.manual, saved.display_scale, bool(saved.digest)) == ("GANNI", "Ganni", True, 120, True)
    event = AuditLog.objects.get(event_type="brand_logo_upload")
    assert (event.object_id, event.detail["sha256"]) == ("Ganni", saved.digest)


def test_uploading_for_fila_leaves_fila_fusion_alone(retail):
    upload_post(retail, "FILA", wordmark())

    assert list(BrandLogo.objects.values_list("brand", flat=True)) == ["FILA"]


@pytest.mark.parametrize("data, message", [(b"not a picture", "不是能识别的图片"), (wordmark(), "图片超过 0 MB")])
def test_bad_pictures_are_refused(retail, settings, data, message):
    if message.startswith("图片超过"):
        settings.POP_LOGO_MAX_MB = 0

    response = upload_post(retail, "GANNI", data)

    assert message in response.content.decode()
    assert not BrandLogo.objects.exists()


def test_nothing_changes_when_the_audit_fails(retail, monkeypatch):
    def fail(*args, **kwargs):
        raise AuditWriteError("db down")

    monkeypatch.setattr(brand_logos, "record_event", fail)

    response = upload_post(retail, "GANNI", wordmark())

    assert "审计记录写入失败" in response.content.decode()
    assert not BrandLogo.objects.exists()


def test_display_size_is_set_for_the_brand(retail):
    logo("GANNI")

    retail.post(reverse("logos:brand"), {"b": "GANNI", "action": "scale", "display_scale": 140})

    assert BrandLogo.objects.get().display_scale == 140
    assert AuditLog.objects.get(event_type="brand_logo_scale").detail == {"display_scale": 140}


def test_pictures_are_the_logo_in_black(retail):
    ganni = logo("GANNI", wordmark())

    response = retail.get(reverse("logos:picture", args=[ganni.digest]))

    assert response["Content-Type"] == "image/png"
    assert retail.get(reverse("logos:picture", args=["0" * 64])).status_code == 404
    assert retail.get("/logos/pictures/not-a-digest.png").status_code == 404


# Who may

def test_viewers_cannot_open_it(client, django_user_model):
    client.force_login(user_in(django_user_model, "viewer", "viewer1"))

    assert client.get(reverse("logos:index")).status_code == 403
    assert "品牌 Logo" not in client.get(reverse("offers:review")).content.decode()


def test_retail_has_it_under_pop_generator(retail):
    assert "品牌 Logo" in retail.get(reverse("pop:index")).content.decode()


def test_a_village_user_sees_and_changes_brands_with_a_store_in_their_villages(client, django_user_model):
    client.force_login(user_in(django_user_model, "retail", "suzhou1", villages=["SZV"]))

    assert [row["brand"].name for row in client.get(reverse("logos:index")).context["rows"]] == ["Fila", "Fila Fusion", "Ganni"]
    assert client.get(reverse("logos:brand"), {"b": "AGNES B"}).status_code == 404
    assert upload_post(client, "AGNES B", wordmark()).status_code == 404


def test_pop_cards_without_a_logo_link_to_the_brand(retail, village_template):
    make_offer("GANNS1")

    page = retail.get(reverse("pop:index"), {"week": "2026-11-02", "template": village_template.slug}).content.decode()

    assert f'{reverse("logos:brand")}?b=GANNI' in page


# Several logos at once: the upload box on the Brand Logo page (not on POP Generator)

def batch(client, name, data, next_url="/logos/"):
    return client.post(reverse("logos:batch"), {"file": SimpleUploadedFile(name, data), "next": next_url})


def test_the_upload_box_is_on_the_brand_logo_page_not_pop_generator(retail, client, django_user_model):
    batch_url = reverse("logos:batch")

    assert batch_url in retail.get(reverse("logos:index")).content.decode()
    assert batch_url not in retail.get(reverse("pop:index")).content.decode()
    looker = user_in(django_user_model, None, "looker")
    looker.user_permissions.add(Permission.objects.get(codename="view_brandlogo"))
    client.force_login(looker)
    page = client.get(reverse("logos:index"))
    assert page.status_code == 200 and batch_url not in page.content.decode()  # may look, not change


def zipped(files):
    import io
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def test_an_uploaded_zip_is_matched_first_and_saved_on_confirm(retail):
    response = batch(retail, "logos.zip", zipped({"G/Ganni.png": wordmark(), "Agnes B logo.png": wordmark(), "Nobody.png": wordmark()}))

    assert response.status_code == 200 and not BrandLogo.objects.exists()  # nothing saved yet
    assert [row["match"].brand for row in response.context["rows"]] == ["Agnes B", "Ganni"]
    assert [name for name, _near in response.context["plan"].unmatched] == ["Nobody.png"]

    done = retail.post(reverse("logos:batch_confirm"), {"token": response.context["token"], "next": "/logos/"})

    assert done.url == "/logos/"
    assert set(BrandLogo.objects.values_list("brand", flat=True)) == {"AGNES B", "GANNI"}
    assert AuditLog.objects.filter(event_type="brand_logo_import").exists()


def test_one_picture_named_after_its_brand_works_too(retail):
    response = batch(retail, "Fila Fusion.png", wordmark())

    assert [row["match"].keys for row in response.context["rows"]] == [["FILA FUSION"]]


def test_a_village_user_only_imports_brands_with_a_store_in_their_villages(client, django_user_model):
    client.force_login(user_in(django_user_model, "retail", "suzhou1", villages=["SZV"]))

    response = batch(client, "logos.zip", zipped({"Ganni.png": wordmark(), "Agnes B.png": wordmark()}))

    assert [row["match"].brand for row in response.context["rows"]] == ["Ganni"]
    assert [match.brand for match in response.context["outside"]] == ["Agnes B"]


def test_an_upload_can_only_be_confirmed_by_who_uploaded_it(retail, client, django_user_model):
    token = batch(retail, "Ganni.png", wordmark()).context["token"]
    client.force_login(user_in(django_user_model, "retail", "other1"))

    client.post(reverse("logos:batch_confirm"), {"token": token})

    assert not BrandLogo.objects.exists()


def test_files_that_are_not_pictures_are_refused(retail):
    response = batch(retail, "notes.txt", b"hello")

    assert response.status_code == 302 and not BrandLogo.objects.exists()
