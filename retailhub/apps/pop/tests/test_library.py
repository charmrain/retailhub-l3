import pytest

from apps.audit.events import AuditWriteError
from apps.audit.models import AuditLog
from apps.pop import library
from apps.pop.errors import PopError
from apps.pop.models import PopTemplate
from apps.pop.tests.samples import VILLAGE_A4, make_template

pytestmark = pytest.mark.django_db


def test_an_upload_is_checked_kept_and_audited(media):
    template = library.add(VILLAGE_A4.read_bytes(), "Village A4 POP")

    assert (template.name, template.is_active, len(template.version)) == ("Village A4 POP", False, 8)
    assert template.path.read_bytes() == VILLAGE_A4.read_bytes()
    assert template.summary["cn"]["size_pt"] == 44
    event = AuditLog.objects.get(event_type="pop_template_upload")
    assert event.detail["version"] == template.version


def test_only_enabled_templates_can_be_picked(media):
    old = library.add(make_template(), "Old")
    new = library.add(VILLAGE_A4.read_bytes(), "New")

    library.set_active(new, True)

    assert library.available() == [new]
    assert library.get(new.slug) == new
    with pytest.raises(PopError, match="不存在或已停用"):
        library.get(old.slug)
    with pytest.raises(PopError):
        library.get("village_a4")
    assert AuditLog.objects.filter(event_type="pop_template_enable", object_id=str(new.pk)).exists()


def test_a_template_with_problems_is_not_kept(media):
    with pytest.raises(PopError, match="找不到示例 Logo"):
        library.add(make_template(names=("Logo 图片", "Text")), "Broken")
    assert not PopTemplate.objects.exists()


def test_a_template_that_cannot_make_a_deck_is_refused_at_upload(media):
    with pytest.raises(PopError, match="转成图片"):
        library.add(make_template(chart=True), "With a chart")
    assert not PopTemplate.objects.exists()


def test_no_template_without_an_audit_record(media, monkeypatch):
    def fail(*args, **kwargs):
        raise AuditWriteError("db down")

    monkeypatch.setattr(library, "record_event", fail)
    with pytest.raises(AuditWriteError):
        library.add(VILLAGE_A4.read_bytes(), "Village A4 POP")
    assert not PopTemplate.objects.exists()
    assert not list((media / "pop_templates").glob("*.pptx"))


def test_a_file_that_unpacks_into_too_much_is_refused(media, monkeypatch):
    monkeypatch.setattr(library, "MAX_UNPACKED_MB", 0)
    with pytest.raises(PopError, match="解压后太大"):
        library.add(VILLAGE_A4.read_bytes(), "Bomb")


def test_the_reading_lists_the_size_levels(media):
    lines = [("全场2折起", 60, False, "112233", "X"), ("UP TO 80% OFF", 24, False, "112233", "X"),
             ("2件折上8折", 40, False, "112233", "X"), ("BUY 2 GET 20% OFF", 16, False, "112233", "X")]
    template = library.add(make_template(names=None, lines=lines), "Tiered")

    rows = dict(library.describe(template.summary))
    assert rows["字号层级"] == "主标题 60 / 24pt（正文的 1.5 倍） · 小标题 同正文 · 正文 40 / 16pt"


def test_a_file_of_finished_pops_is_learned_and_pages_can_be_left_out(media):
    from apps.pop.tests.test_learn import FINISHED

    data = make_template(names=None, pages=3, variants=FINISHED)
    template = library.add(data, "Autumn")
    assert template.learned["pages"] == [1, 2, 3] and template.summary["learned_from"] == [1, 2, 3]

    library.relearn(template, ["2"])  # two pages left: the sample page alone decides
    assert (template.learned, template.excluded_pages) == ({}, [2])
    assert AuditLog.objects.filter(event_type="pop_template_relearn").exists()

    library.relearn(template, [])  # and back
    assert template.learned["pages"] == [1, 2, 3]


def test_each_design_in_a_file_becomes_a_template(media):
    data = make_template(names=None, pages=4, backgrounds=["white", "white", "white", "orange"])

    made = library.add_all(data, "Collection")

    assert [(t.name, t.page, bool(t.learned)) for t in made] == [
        ("Collection（第 1 页的设计）", 1, True), ("Collection（第 4 页的设计）", 4, False),
    ]
