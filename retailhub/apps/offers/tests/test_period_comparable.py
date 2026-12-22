from datetime import date, timedelta
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook
from apps.accounts.tests.helpers import give_villages
from apps.offers import comparable, periods
from apps.offers.models import OfferPeriod, OfferSubmission, Offer, LyOffer, ComparableComparison
from apps.offers.tests.helpers import at, remote, FakeClient
from apps.offers.sync import run_incremental
from apps.stores.models import Store
from apps.stores.weeks import week_end
from apps.pop.selection import week_entries
from apps.pop.tests.conftest import media, village_template
from apps.reports.overview import selection_rows

pytestmark = pytest.mark.django_db


def store(lease="A", village="SH1", brand="Alpha"):
    return Store.objects.create(lease_id=lease, village_id=village, brand_name=brand, brand_key=brand.upper(),
        lease_type="Retail", open_date=date(2020,1,1), synced_at=at(1))


def group(start="2026-11-16", end="2026-11-22", name="", kind="collection", key=""):
    return OfferPeriod.for_dates(date.fromisoformat(start), date.fromisoformat(end), name=name, kind=kind, key=key)


def offer(g, lease="A", source="source-A", text="30% OFF"):
    sub = OfferSubmission.objects.create(source_id=source, lease_id=lease, week_start=g.start_date,
        valid_until=g.end_date, period=g, status="active", source_version=1, updated_at=at(16), synced_at=at(16), content_hash="x")
    return Offer.objects.create(submission=sub, review_status="confirmed", final_text_cn="七折", final_text_en=text)


def history(g, text="20% OFF", village="SH1", brand="Alpha", lease=""):
    return LyOffer.objects.create(period=g, village_id=village, brand_name=brand, brand_key=brand.upper(), lease_id=lease,
        period_type="range", period_start=g.start_date, period_end=g.end_date, period_name=g.name, offer_text=text)


@pytest.fixture
def user(django_user_model):
    u=django_user_model.objects.create_user(username="retail-test",password="testing")
    u.groups.add(Group.objects.get(name="retail"));give_villages(u,None)
    return u


@pytest.fixture
def current():
    store();return offer(group())


@pytest.mark.parametrize("days", [7,14,21,10])
def test_actual_dates_do_not_follow_changed_n(settings, days, user):
    g=group(end=(date(2026,11,16)+timedelta(days=days-1)).isoformat());o=offer(g)
    settings.OFFER_PERIOD_WEEKS=3;o.submission.save();o.submission.refresh_from_db()
    assert o.submission.valid_until==g.end_date
    assert periods.current_selection({"period":str(g.pk)},user).end==g.end_date


def test_arbitrary_non_monday_dates(user):
    store();g=group("2026-11-18","2026-11-27");offer(g)
    sel=periods.current_selection({"period":str(g.pk)},user)
    assert (sel.start,sel.end)==(date(2026,11,18),date(2026,11,27))


@pytest.mark.parametrize("start,end,count",[("2026-11-22","2026-11-23",2),("2026-11-23","2026-11-23",1),("2026-11-30","2026-12-01",0)])
def test_overlap_inclusive_without_cross_period_dedup(user,start,end,count):
    store();offer(group());offer(group("2026-11-23","2026-11-29"),source="next")
    sel=periods.current_selection({"from":start,"to":end},user)
    assert len(selection_rows(sel,None))==count


def test_latest_version_of_same_source_retains_period():
    store();g=group()
    first=remote(id="A1",lease_id="A",week_start=g.start_date,end_date=g.end_date)
    run_incremental(FakeClient([first]));run_incremental(FakeClient([remote(id="A1",lease_id="A",week_start=g.start_date,end_date=g.end_date,version=2,offer_text="new")]))
    assert OfferSubmission.objects.count()==1
    assert OfferSubmission.objects.get().offer_text=="new"


def test_independent_source_records_are_not_collapsed():
    g=group();store()
    run_incremental(FakeClient([remote(id="X",lease_id="A",week_start=g.start_date,end_date=g.end_date),remote(id="Y",lease_id="A",week_start=g.start_date,end_date=g.end_date)]))
    assert OfferSubmission.objects.count()==2
    assert not week_entries(g.start_date,period=g)[0].included


def test_empty_period_can_be_selected(user):
    store();g=group("2026-12-01","2026-12-09")
    rows=selection_rows(periods.current_selection({"period":str(g.pk)},user),None)
    assert len(rows)==1 and rows[0].result=="missing"


def test_group_search_does_not_select_or_change_baseline(user,current):
    g=group("2025-11-19","2025-11-29","EOY","history");history(g)
    query={"comparable":str(g.pk),"comp_from":"2025-01-01","comp_to":"2025-01-10"}
    assert not periods.candidates(query,user)
    assert periods.selected_baseline(query,user)==g


def test_same_name_different_year_or_origin_is_different_group():
    a=group("2025-11-19","2025-11-29","EOY","history")
    b=group("2024-11-19","2024-11-29","EOY","history")
    assert a.pk!=b.pk
    c=OfferPeriod.for_dates(a.start_date,a.end_date,kind="history",name="EOY",origin="other-file")
    assert c.pk!=a.pk


def test_no_fallback_to_another_group(current):
    a=group("2025-11-19","2025-11-29","EOY","history")
    b=group("2025-11-01","2025-11-15","Other","history");history(b)
    assert comparable.lookup(current,a).result=="no_ly"


def test_ambiguity_requires_choice_even_for_same_lease(current):
    g=group("2025-11-19","2025-11-29","EOY","history")
    a=history(g,lease="A");history(g,"40% OFF",lease="A")
    assert comparable.lookup(current,g).result=="needs_review"
    assert comparable.lookup(current,g,f"ly_offer:{a.pk}").result=="pending_compare"


def test_chosen_record_must_belong_to_group_and_brand(current):
    a=group("2025-11-19","2025-11-29","EOY","history")
    b=group("2025-11-01","2025-11-15","Other","history");h=history(b)
    with pytest.raises(ValidationError):comparable.lookup(current,a,f"ly_offer:{h.pk}")
    h=history(a,brand="Beta")
    with pytest.raises(ValidationError):comparable.lookup(current,a,f"ly_offer:{h.pk}")


def test_cache_is_scoped_and_invalidated_by_identity_and_content(current):
    a=group("2025-11-19","2025-11-29","EOY","history");h=history(a)
    b=group("2026-10-19","2026-10-29","October","history");history(b)
    x=comparable.refresh(current,a);y=comparable.refresh(current,b)
    assert x.pk!=y.pk and ComparableComparison.objects.count()==2
    assert comparable.refresh(current,a).pk==x.pk
    current.final_text_en="50% OFF";current.save()
    assert comparable.lookup(current,a).result=="pending_compare"
    current.refresh_from_db();h.offer_text="60% OFF";h.save()
    assert comparable.lookup(current,a).result=="pending_compare"


def test_scoped_catalog_preview_and_report_cannot_select_forbidden(client,user,current):
    give_villages(user,["SH1"])
    g=group("2025-11-19","2025-11-29","SZ only","history");history(g,village="SZ1")
    client.force_login(user)
    assert client.get(reverse("reports:overview"),{"comparable":g.pk}).status_code==404
    assert g not in periods.visible_periods(user)


def test_get_never_calls_ai_and_post_calculates(client,user,current):
    g=group("2025-11-19","2025-11-29","EOY","history");history(g)
    client.force_login(user);query=f"?period={current.submission.period_id}&comparable={g.pk}"
    with patch("apps.offers.comparable.compare_offers") as ai:
        response=client.get(reverse("reports:overview")+query)
        assert response.status_code==200;ai.assert_not_called()
    response=client.post(reverse("reports:compare")+query)
    assert response.status_code==302 and ComparableComparison.objects.count()==1
    response=client.get(reverse("reports:overview")+query)
    assert response.context["rows"][0].comparison.pk


def test_cross_period_pop_requires_one_period(client,user,current):
    offer(group("2026-11-23","2026-11-29"),source="next")
    client.force_login(user)
    response=client.get(reverse("pop:index"),{"from":"2026-11-16","to":"2026-11-29"})
    assert response.status_code==200 and "pop/choose_period.html" in [t.name for t in response.templates]
    assert client.post(reverse("pop:generate"),{"from":"2026-11-16","to":"2026-11-29"}).status_code==400


def test_export_has_same_group_and_actual_dates(client,user,current):
    g=group("2025-11-19","2025-11-29","EOY","history");history(g)
    comparable.refresh(current,g);client.force_login(user)
    response=client.get(reverse("reports:overview_export"),{"period":current.submission.period_id,"comparable":g.pk})
    assert response.status_code==200
    wb=load_workbook(BytesIO(response.content));values=list(wb.worksheets[0].values)
    assert current.submission.validity in str(values[1]) and "EOY" in str(values[1])
    assert f"CP-{g.pk}" in response["Content-Disposition"]


@pytest.mark.parametrize("query",[{"from":"2026-11-29"},{"from":"bad","to":"2026-11-29"},{"from":"2026-11-29","to":"2026-11-01"}])
def test_invalid_range_returns_400(client,user,query):
    client.force_login(user)
    assert client.get(reverse("reports:overview"),query).status_code==400
    assert client.get(reverse("offers:review"),query).status_code==400


def test_cross_period_overview_lists_both_actual_ranges(client,user,current):
    offer(group("2026-11-23","2026-11-29"),source="next")
    client.force_login(user)
    response=client.get(reverse("offers:review"),{"from":"2026-11-16","to":"2026-11-29"})
    assert response.status_code==200 and len(response.context["rows"])==2
    assert response.context["summary"]["total"]==1


def test_non_monday_jump_finds_registered_period(user):
    store();g=group("2026-11-18","2026-11-27");offer(g)
    assert periods.current_selection({"week":"2026-11-20"},user).period==g


def test_same_start_different_groups_require_pop_choice(client,user,current):
    other=group(end="2026-11-29",name="Separate");offer(other,source="other")
    client.force_login(user)
    response=client.get(reverse("pop:index"),{"week":"2026-11-16"})
    assert response.context["selection"].custom
    response=client.get(reverse("pop:index"),{"period":other.pk})
    assert response.context["selection"].period==other
    assert {c["entry"].offer.submission.source_id for c in response.context["included"]}=={"other"}


@pytest.mark.parametrize("period_type", ["AUTO", "CUSTOM"])
def test_native_update_time_local_revision_and_actual_dates(period_type):
    from apps.offers.shop_offer_api import parse_shop_offer, ShopOfferResult
    from apps.offers.sync import NativeSyncClient
    store()
    raw={"id":"1001","leaseId":"A","villageId":"SH1","periodType":period_type,"startDate":"2026-11-18","endDate":"2026-11-27",
        "content":"A","createTime":"2026-11-16 09:00:00","updateTime":"2026-11-17 09:00:00"}
    class Transport:
        def fetch(self,**kwargs): return ShopOfferResult(offers=[parse_shop_offer(raw)])
    client=NativeSyncClient(Transport())
    assert run_incremental(client).inserted==1
    sub=OfferSubmission.objects.get();assert sub.source_metadata["endDate"]=="2026-11-27"
    assert sub.source_metadata["periodType"] == period_type
    assert sub.week_start==date(2026,11,18) and sub.valid_until==date(2026,11,27)
    assert run_incremental(client).ignored==1
    raw["content"]="B"  # second edit within the same timestamp second is not discarded
    assert run_incremental(client).updated==1
    sub.refresh_from_db();assert sub.source_version==2 and sub.versions.count()==2
    assert sub.versions.order_by("source_version").last().valid_until==date(2026,11,27)
    raw["updateTime"]="2026-11-16 09:00:00";raw["content"]="old"
    assert run_incremental(client).ignored==1


def test_scope_and_choice_isolation_between_two_users(client,user,django_user_model,current):
    a=group("2025-11-19","2025-11-29","EOY","history");history(a)
    b=group("2026-10-19","2026-10-29","Other","history");history(b,"40% OFF")
    other=django_user_model.objects.create_user(username="second",password="testing")
    other.groups.add(Group.objects.get(name="retail"));give_villages(other,None)
    client.force_login(user)
    first=client.post(reverse("reports:compare")+f"?period={current.submission.period_id}&comparable={a.pk}")
    client.force_login(other)
    second=client.post(reverse("reports:compare")+f"?period={current.submission.period_id}&comparable={b.pk}")
    assert ComparableComparison.objects.count()==2
    from apps.offers.models import ComparableRun
    first_run=ComparableRun.objects.get(user=user)
    assert client.get(reverse("reports:compare_status",args=[first_run.pk])).status_code==404
    assert comparable.lookup(current,a).period==a
    assert comparable.lookup(current,b).period==b


def test_failed_background_compare_is_visible_and_retryable(client,user,current):
    from apps.ai.client import AIError
    from apps.offers.models import ComparableRun
    g=group("2025-11-19","2025-11-29","EOY","history");history(g)
    client.force_login(user);q=f"?period={current.submission.period_id}&comparable={g.pk}"
    with patch("apps.offers.comparable.compare_offers",side_effect=AIError("offline failure")):
        response=client.post(reverse("reports:compare")+q)
    run=ComparableRun.objects.get();assert run.status=="failed" and "offline failure" in run.error
    assert ComparableComparison.objects.count()==0
    response=client.get(response.url);assert "offline failure" in response.content.decode()
    client.post(reverse("reports:compare")+q)
    assert ComparableRun.objects.order_by("pk").last().status=="done"
    assert ComparableComparison.objects.count()==1


def test_audit_failure_does_not_leave_a_new_comparison(client,user,current):
    from apps.audit.events import AuditWriteError
    from apps.offers.models import ComparableRun
    g=group("2025-11-19","2025-11-29","EOY","history");history(g)
    client.force_login(user)
    with patch("apps.audit.events.record_event",side_effect=AuditWriteError("audit unavailable")):
        client.post(reverse("reports:compare")+f"?period={current.submission.period_id}&comparable={g.pk}")
    assert ComparableComparison.objects.count()==0
    assert ComparableRun.objects.get().status=="failed"


def test_comparison_keeps_input_snapshot_and_reference_dates(current):
    g=group("2025-11-19","2025-11-29","EOY","history");history(g)
    result=comparable.refresh(current,g)
    assert result.input_snapshot["current"]["en"]=="30% OFF"
    assert result.reference_dates=="2025-11-19–2025-11-29"


def test_pop_tasks_and_edits_keep_same_start_groups_separate(client,user,current,village_template):
    from apps.pop.models import PopJob, PopEdit
    from apps.pop import edits
    first=current.submission.period
    other=group(end="2026-11-29",name="Separate");offer(other,source="other",text="40% OFF")
    entry1=week_entries(first.start_date,period=first)[0]
    entry2=week_entries(other.start_date,period=other)[0]
    edits.save(first.start_date,entry1,user,brand_name="Alpha",text_cn="编辑一",text_en="EDIT ONE")
    edits.save(other.start_date,entry2,user,brand_name="Alpha",text_cn="编辑二",text_en="EDIT TWO")
    assert PopEdit.objects.count()==2
    assert edits.edits_for(first.start_date,["A"],period=first)["A"].text_en=="EDIT ONE"
    client.force_login(user)
    with patch("apps.pop.jobs.tasks.start"):
        a=client.post(reverse("pop:generate"),{"period":first.pk,"template":village_template.pk})
        b=client.post(reverse("pop:generate"),{"period":other.pk,"template":village_template.pk})
    assert a.status_code==b.status_code==302
    jobs=list(PopJob.objects.order_by("pk"));assert [j.period_id for j in jobs]==[first.pk,other.pk]
    assert [j.period_end for j in jobs]==[first.end_date,other.end_date]
    assert f"period={first.pk}" in a.url and f"period={other.pk}" in b.url


@pytest.mark.django_db(transaction=True)
def test_forward_migration_freezes_legacy_dates_and_links_tasks(settings):
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor
    executor=MigrationExecutor(connection);leaves=executor.loader.graph.leaf_nodes()
    targets=[("offers","0008_collection_period"),("pop","0016_pop_edits")]
    try:
        executor.migrate(targets)
        old=executor.loader.project_state(targets).apps
        Sub=old.get_model("offers","OfferSubmission")
        Sub.objects.create(source_id="legacy",lease_id="legacy",week_start=date(2026,11,2),source_version=1,
            offer_text="old",status="active",updated_at=at(2),synced_at=at(2),content_hash="x")
        Job=old.get_model("pop","PopJob")
        job=Job.objects.create(week_start=date(2026,11,2),template="legacy",template_version="v1",file="legacy.pptx",slide_count=1)
        settings.OFFER_PERIOD_WEEKS=3
        executor=MigrationExecutor(connection);executor.migrate(leaves)
        sub=OfferSubmission.objects.get(source_id="legacy")
        assert sub.valid_until==date(2026,11,15) and sub.period.end_date==date(2026,11,15)
        from apps.pop.models import PopJob
        assert PopJob.objects.get(pk=job.pk).period_id==sub.period_id
    finally:
        MigrationExecutor(connection).migrate(leaves)


def test_parse_error_does_not_advance_watermark_past_unreadable_record():
    from apps.offers.brand_service import FetchResult
    first=run_incremental(FakeClient([remote()]))
    run=run_incremental(FakeClient(FetchResult(offers=[remote(id="next",lease_id="B",updated_at=at(17))],errors=["bad date"])))
    assert run.watermark_to==first.watermark_to and run.errors==["bad date"]


def test_legacy_record_explicitly_moving_period_does_not_keep_expired_end():
    store("GGOOH3","SH1","Golden Goose")
    initial=run_incremental(FakeClient([remote()]))
    assert initial.inserted==1
    old=OfferSubmission.objects.get();old_period=old.period_id
    moved=run_incremental(FakeClient([remote(week_start=date(2026,11,16),version=2,updated_at=at(17))]))
    assert moved.updated==1 and not moved.errors
    old.refresh_from_db()
    assert old.valid_until==date(2026,11,29) and old.period_id!=old_period
    assert old.versions.order_by("source_version").first().valid_until==date(2026,11,15)


def test_native_dates_reuse_unique_pre_registered_named_collection_period():
    store("GGOOH3","SH1","Golden Goose")
    registered=group("2026-11-18","2026-11-27",name="Pre-registered campaign")
    synced=run_incremental(FakeClient([remote(week_start=registered.start_date,end_date=registered.end_date)]))
    assert synced.inserted==1
    assert OfferSubmission.objects.get().period_id==registered.pk
    assert OfferPeriod.objects.filter(kind="collection").count()==1


def test_preview_scope_reuse_never_crosses_same_start_periods(current, village_template):
    from apps.pop import jobs
    from apps.pop.models import PopJob
    first = current.submission.period
    second = group(end="2026-11-29", name="Other period")
    common = dict(week_start=first.start_date, source_template=village_template,
                  template="test", template_version="v1", slide_count=1)
    broad = PopJob.objects.create(period=first, period_end=first.end_date,
                                  village_id="", retail_manager="", file="first.pptx", **common)
    wrong = PopJob.objects.create(period=second, period_end=second.end_date,
                                  village_id="SHV", retail_manager="", file="second.pptx", **common)
    PopJob.objects.create(village_id="SHV", retail_manager="", file="legacy.pptx", **common)
    scope = jobs.Scope(("SHV",), ())
    assert jobs.latest_for_scope(PopJob.objects.all(), first.start_date, scope, None,
                                village_template, period=first) == broad
    assert jobs.latest_for_scope(PopJob.objects.all(), first.start_date, scope, None,
                                village_template, period=second) == wrong


def test_draft_filename_keeps_actual_period_identity(current, village_template):
    from apps.pop import jobs
    from apps.pop.models import PopJob
    period = current.submission.period
    job = PopJob.objects.create(period=period, period_end=period.end_date,
        week_start=period.start_date, source_template=village_template,
        template="test", template_version="v1", slide_count=1, file="draft.pptx")
    with patch("apps.pop.jobs.review_pages", return_value=[{"page": 1}]):
        name = jobs.download_name(job)
    assert f"20261116-20261122_P{period.pk}" in name
    assert name.endswith("_DRAFT_NEEDS_ADJUSTMENT.pptx")


def test_report_baseline_queries_and_prompt_reads_do_not_grow_per_offer(client, user, current):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    selected = group("2025-11-19", "2025-11-29", "EOY", "history")
    history(selected, lease="A")
    # The worker reloads stored timestamps before calculating the fingerprint.
    saved = comparable.refresh(Offer.objects.select_related("submission").get(pk=current.pk), selected)
    client.force_login(user)
    query = {"period": current.submission.period_id, "comparable": selected.pk}

    def report():
        with CaptureQueriesContext(connection) as captured, patch(
            "pathlib.Path.read_bytes", autospec=True, side_effect=original_read,
        ) as reads, patch("apps.offers.comparable.compare_offers") as ai:
            response = client.get(reverse("reports:overview"), query)
            assert response.status_code == 200
            ai.assert_not_called()
        prompt_reads = [call for call in reads.call_args_list if
                        call.args[0].name == "rules.py" or call.args[0].name.startswith("compar")]
        return {row.lease_id: row.comparison for row in response.context["rows"]}, len(captured), len(prompt_reads)

    original_read = Path.read_bytes
    first, queries, reads = report()
    assert first["A"].pk == saved.pk and reads > 0
    for i in range(12):
        lease = f"B{i}"
        store(lease)
        offer(current.submission.period, lease, source=f"source-{lease}")
    many, many_queries, many_reads = report()
    assert len(many) == 13 and many["A"].pk == saved.pk
    assert many["B0"].result == "pending_compare"
    assert many_queries == queries
    assert many_reads == reads

    changed = LyOffer.objects.get(period=selected, lease_id="A")
    changed.offer_text = "45% OFF"
    changed.save()
    refreshed, _, _ = report()
    assert refreshed["A"].pk is None and refreshed["A"].result == "pending_compare"


def test_batch_collection_match_keeps_lease_priority_scope_and_input_hash(current, user):
    baseline = group("2026-11-02", "2026-11-15")
    same_lease = offer(baseline, source="same-lease", text="20% OFF")
    store("B", village="SH1")
    same_brand = offer(baseline, "B", source="same-brand", text="50% OFF")
    store("C", village="SZ1")
    wrong_village = offer(baseline, "C", source="wrong-village", text="60% OFF")
    selection = periods.current_selection({"period": str(current.submission.period_id)}, user)

    def current_row(picks=None):
        return next(row for row in selection_rows(selection, baseline=baseline, picks=picks)
                    if row.lease_id == "A")

    row = current_row()
    assert row.comparison.ref_id == f"offer:{same_lease.pk}"
    assert row.comparison.input_hash == comparable.lookup(row.offer, baseline).input_hash
    chosen = current_row({f"pick_{current.pk}": f"offer:{same_brand.pk}"})
    assert chosen.comparison.ref_id == f"offer:{same_brand.pk}"
    assert chosen.comparison.input_hash == comparable.lookup(chosen.offer, baseline, chosen.comparison.ref_id).input_hash
    with pytest.raises(ValidationError):
        current_row({f"pick_{current.pk}": f"offer:{wrong_village.pk}"})

    saved = comparable.refresh(row.offer, baseline)
    assert current_row().comparison.pk == saved.pk
    with patch.object(comparable, "rule_versions", return_value={"compare_v1.md": "new-version"}):
        stale = current_row().comparison
        assert stale.pk is None and stale.result == "pending_compare"
