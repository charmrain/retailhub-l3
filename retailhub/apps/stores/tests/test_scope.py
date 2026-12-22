"""The Village and RM filters every page shares (apps/stores/scope.py, system design 9)."""

from django.http import QueryDict

from apps.stores.scope import UNASSIGNED_RM, Scope, choices

PAIRS = [("SHV", "Ellen Ye"), ("SHV", UNASSIGNED_RM), ("SZV", "Ken Li"), ("SZV", "Ellen Ye")]


def test_villages_a_user_may_not_see_are_never_applied():
    query = QueryDict("village=SHV&village=SZV&village=SHV&rm=Ken%20Li&rm=")

    assert Scope.from_query(query) == Scope(("SHV", "SZV"), ("Ken Li",))
    assert Scope.from_query(query, frozenset({"SZV"})) == Scope(("SZV",), ("Ken Li",))


def test_rm_follows_village():
    scope, (villages, rms) = choices(PAIRS, Scope(("SZV",), ("Ken Li", UNASSIGNED_RM)))

    assert [o["value"] for o in villages["options"]] == ["SHV", "SZV"]
    assert [(o["value"], o["villages"], o["hidden"]) for o in rms["options"]] == [
        ("Ellen Ye", "SHV SZV", False), ("Ken Li", "SZV", False), (UNASSIGNED_RM, "SHV", True),  # 未分配 last
    ]
    assert scope == Scope(("SZV",), ("Ken Li",))  # 未分配 is only in SHV: dropped, not applied unseen
    assert (rms["selected"], rms["text"]) == (("Ken Li",), "Ken Li")


def test_nothing_ticked_is_everything():
    scope, (villages, rms) = choices(PAIRS, Scope())

    assert not scope and villages["text"] == rms["text"] == "全部"
    assert all(scope.matches(village, rm) for village, rm in PAIRS)
    assert Scope(rms=("Ellen Ye",)).matches("SZV", "Ellen Ye") and not Scope(("SHV",)).matches("SZV", "Ken Li")
