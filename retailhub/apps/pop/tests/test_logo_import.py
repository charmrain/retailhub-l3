import io
import zipfile
from types import SimpleNamespace

import pytest
from django.core.management import call_command
from openpyxl import load_workbook
from PIL import Image

from apps.audit.models import AuditLog
from apps.pop.logo_import import (
    ADD, KEEP, REPLACE, SVG_LONG_SIDE_PX, _drop_noise, _zip_name, candidates, import_logos, name_key, parse_aliases,
    plan_import, read_source, svg_to_png,
)
from apps.pop.logos import store_image
from apps.pop.models import BrandLogo
from apps.pop.tests.helpers import make_store
from apps.pop.tests.samples import png, wordmark

pytestmark = pytest.mark.django_db
WHITE_SVG = (
    b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 72 33"><style>.a{fill:#fff;}</style>'
    b'<rect class="a" x="2" y="2" width="20" height="29"/><rect class="a" x="30" y="2" width="40" height="12"/></svg>'
)


@pytest.fixture
def brands(db):
    make_store("UGGS01", "UGG", brand_identity="100")
    make_store("JOSEH1", "Joseph", brand_identity="200")
    make_store("JOSEP2", "Joseph Pop-up", brand_identity="200")
    make_store("RAYBN1", "Ray-Ban", brand_identity="300")
    make_store("GFORE1", "G/Fore", brand_identity="400")
    make_store("FJALL1", "Fjallraven", brand_identity="500")
    make_store("HAGLO1", "Haglöfs", brand_identity="600")


def make_zip(tmp_path, files):
    path = tmp_path / "LOGO A-Z.zip"
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return path


# ---------- Names ----------


@pytest.mark.parametrize(
    "file_name, brand",
    [
        ("rayban.svg", "Ray-Ban"),
        ("G:Fore.png", "G/Fore"),  # macOS keeps "G/Fore" as "G:Fore"
        ("Klättermusen.png", "Klattermusen"),
        ("adidas.svg", "ADIDAS"),
    ],
)
def test_names_match_ignoring_case_spaces_punctuation_and_accents(file_name, brand):
    assert candidates(file_name)[0][0] == name_key(brand)


@pytest.mark.parametrize(
    "name, cleaned",
    [
        ("MACKAGE_Logo_Large", "MACKAGE"),
        ("FPA_logo 官网600_375", "FPA"),
        ("MFG logo-600375透明底白色", "MFG"),
        ("Miniature_Logo_cmyk_2021_7x7cm_negativ_3bd15bb0-be5a-4935-9ad4-7d3132355b9a", "Miniature"),
        ("Fila FUSION logo-2", "Fila FUSION"),
        ("1436", "1436"),  # a name that is only a number stays
    ],
)
def test_words_describing_the_file_are_dropped(name, cleaned):
    assert _drop_noise(name) == cleaned


def test_a_name_in_two_scripts_is_tried_one_at_a_time():
    keys = [key for key, _ in candidates("Haglofs火柴棍.png")]
    assert name_key("Haglofs") in keys and "火柴棍" in keys


def test_aliases_come_first():
    aliases = parse_aliases(["北极狐=Fjallraven"])
    assert candidates("北极狐.png", aliases)[0] == ("FJALLRAVEN", "别名")


def test_mac_zip_names_are_utf8_and_windows_ones_gbk():
    mac = SimpleNamespace(flag_bits=0, filename="北极狐.png".encode("utf-8").decode("cp437"))
    windows = SimpleNamespace(flag_bits=0, filename="北极狐.png".encode("gbk").decode("cp437"))
    assert _zip_name(mac) == _zip_name(windows) == "北极狐.png"


def test_mac_and_windows_extras_are_skipped(tmp_path):
    path = make_zip(tmp_path, {
        "LOGO A-Z/U/UGG.svg": WHITE_SVG, "LOGO A-Z/.DS_Store": b"x", "__MACOSX/LOGO A-Z/U/._UGG.svg": b"x",
        "LOGO A-Z/U/Thumbs.db": b"x", "LOGO A-Z/U/readme.txt": b"x",
    })
    assert [name for name, _ in read_source(path)] == ["LOGO A-Z/U/UGG.svg"]


# ---------- Pictures ----------


def test_svg_is_drawn_transparent_and_large():
    image = Image.open(io.BytesIO(svg_to_png(WHITE_SVG)))
    assert max(image.size) in (SVG_LONG_SIDE_PX - 1, SVG_LONG_SIDE_PX, SVG_LONG_SIDE_PX + 1)
    assert image.mode == "RGBA" and image.getchannel("A").getextrema() == (0, 255)  # white logo, see-through around it


def test_svg_with_external_files_is_not_followed():
    hostile = b'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="10" height="10"><image xlink:href="file:///etc/passwd" width="10" height="10"/></svg>'
    svg_to_png(hostile)  # draws without reading the file (CairoSVG's unsafe=False)


# ---------- Importing ----------


def test_files_replace_or_add_brand_logos(brands, media, tmp_path):
    old = BrandLogo(brand="JOSEPH")
    store_image(old, png((80, 20), "black"), "png")
    BrandLogo.objects.filter(pk="JOSEPH").update(manual=False)  # a picture once downloaded from the DWH
    path = make_zip(tmp_path, {
        "LOGO A-Z/U/UGG.svg": WHITE_SVG,
        "LOGO A-Z/J/joseph.png": wordmark((800, 200)),
        "LOGO A-Z/R/rayban.svg": WHITE_SVG,
        "LOGO A-Z/G/G:Fore.png": wordmark((400, 100)),
        "LOGO A-Z/N/Nobody.png": wordmark((400, 100)),
    })

    plan = plan_import(path)
    import_logos(plan, path.name)

    actions = {match.brand: match.action for match in plan.matches}
    assert actions == {"G/Fore": ADD, "Joseph": REPLACE, "Ray-Ban": ADD, "UGG": ADD}
    assert [name for name, _ in plan.unmatched] == ["LOGO A-Z/N/Nobody.png"]
    joseph = BrandLogo.objects.get(brand="JOSEPH")
    assert (joseph.manual, joseph.name) == (True, "Joseph")
    assert Image.open(joseph.image.path).size[0] > 80
    assert BrandLogo.objects.get(brand="UGG").image.name.endswith(".png")  # the SVG, drawn
    event = AuditLog.objects.get(event_type="brand_logo_import")
    assert sorted(event.detail["brand_names"]) == ["G/Fore", "Joseph", "Ray-Ban", "UGG"]


def test_a_solid_box_or_a_less_sharp_file_keeps_the_current_logo(brands, media, tmp_path):
    store_image(BrandLogo(brand="JOSEPH"), wordmark((1600, 400)), "png")
    path = make_zip(tmp_path, {
        "J/joseph.png": wordmark((400, 100)),
        "U/UGG.png": png((400, 300), "black"),  # opaque black: one solid box once made one colour
    })

    plan = plan_import(path)

    assert {match.brand: match.action for match in plan.matches} == {"Joseph": KEEP, "UGG": KEEP}
    assert "原来的更清楚" in plan.matches[0].reason and "色块" in plan.matches[1].reason
    assert {match.brand: match.action for match in plan_import(path, force=True).matches}["Joseph"] == REPLACE


def test_a_pop_up_store_shares_the_logo_through_its_brand(brands, media, tmp_path):
    plan = plan_import(make_zip(tmp_path, {"Joseph.png": wordmark()}))
    assert plan.matches[0].keys == ["JOSEPH"]  # Joseph and Joseph Pop-up


def test_command_dry_run_reports_and_changes_nothing(brands, media, tmp_path, capsys):
    path = make_zip(tmp_path, {"U/UGG.svg": WHITE_SVG, "F/北极狐.png": wordmark(), "X/Nobody.png": png()})
    aliases = tmp_path / "aliases.txt"
    aliases.write_text("# 别名\n北极狐=Fjallraven\n", encoding="utf-8")

    call_command("import_brand_logos", str(path), "--aliases", str(aliases), "--dry-run")

    output = capsys.readouterr().out
    assert "对上的品牌：2 个品牌" in output and "Nobody" in output and "试运行" in output
    assert not BrandLogo.objects.exclude(image="").exists()
    book = load_workbook(tmp_path / "LOGO A-Z_Logo导入报告.xlsx")
    assert book.sheetnames == ["汇总", "品牌", "没对上的文件"]
    assert [row[0] for row in book["品牌"].iter_rows(min_row=2, values_only=True)] == ["Fjallraven", "UGG"]

    call_command("import_brand_logos", str(path), "--aliases", str(aliases))
    assert set(BrandLogo.objects.exclude(image="").values_list("brand", flat=True)) == {"UGG", "FJALLRAVEN"}


def test_brands_sharing_a_dwh_identity_get_their_own_files(brands, media, tmp_path):
    make_store("FILAS1", "Fila", brand_identity="700")
    make_store("FILAF1", "Fila Fusion", brand_identity="700", unit_no="B1")  # the store master's mix-up

    plan = plan_import(make_zip(tmp_path, {"fila.png": wordmark(), "Fila FUSION logo-2.png": wordmark()}))

    assert {match.brand: match.keys for match in plan.matches} == {"Fila": ["FILA"], "Fila Fusion": ["FILA FUSION"]}
