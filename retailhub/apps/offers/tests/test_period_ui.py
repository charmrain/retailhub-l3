"""Compact RH-C001 UI contract, based on the original right-aligned v11 header."""
import re
import json
from datetime import date
from html import unescape
from unittest.mock import patch
import pytest
from django.urls import reverse
from apps.offers.tests.test_period_comparable import user,current,group,history,store,offer
from apps.accounts.tests.helpers import give_villages
from apps.stores.models import BusinessCalendarWeek

pytestmark=pytest.mark.django_db

def summary(html, marker):
    hit=re.search(r'<summary[^>]*'+marker+r'[^>]*>(.*?)</summary>',html,re.S)
    assert hit, marker
    return unescape(re.sub(r'<[^>]*>','',hit.group(1))).strip()

@pytest.mark.parametrize("route",["offers:review","reports:overview","pop:index"])
def test_compact_period_is_in_original_page_header(client,user,current,route):
    client.force_login(user)
    BusinessCalendarWeek.objects.create(monday=date(2026, 12, 28), week_year=2027, week_number=1)
    with patch("apps.stores.dwh.fetch", side_effect=AssertionError("page must not call DWH")):
        response = client.get(reverse(route), {"period": current.submission.period_id})
    assert response.status_code == 200
    html = response.content.decode()
    assert 'page-head' in html and 'header-tools' in html and 'data-period-picker' in html
    assert 'period-picker.js' in html
    assert 'data-weeks-url' not in html
    scripts = re.findall(r'<script id="period-picker-data" type="application/json">(.*?)</script>', html)
    assert len(scripts) == 1
    assert json.loads(scripts[0])["businessWeeks"] == {"2026-12-28": "27 W01"}
    assert 'comparison-periods' not in html and 'period-controls' not in html
    assert 'class="lead"' not in html
    assert 'Current selection' not in html
    assert 'class="group-preview"' not in html
    assert summary(html,'data-period-display')=='2026/11/16–2026/11/22'


def test_current_summary_is_dates_not_campaign_description(client,user):
    store();g=group('2026-12-24','2026-12-31','Custom Holiday Offer');offer(g)
    client.force_login(user)
    html=client.get(reverse('offers:review'),{'period':g.pk}).content.decode()
    assert summary(html,'data-period-display')=='2026/12/24–2026/12/31'
    assert 'Apply period' not in html and 'Current selection' not in html
    assert 'data-export' in html and 'export-icon' in html and 'aria-label=' in html


def test_comparable_groups_are_dropdown_only_no_preview_queries(client,user,current):
    g=group('2025-11-19','2025-11-29','EOY','history');history(g,'PREVIEW-ONLY-SAMPLE')
    client.force_login(user)
    with patch('apps.offers.periods.members',side_effect=AssertionError('preview must not load')):
        response=client.get(reverse('reports:overview'),{'period':current.submission.period_id,'preview':g.pk},follow=True)
    html=response.content.decode()
    assert response.status_code==200 and 'data-comparable-picker' in html
    assert 'group-preview' not in html and 'PREVIEW-ONLY-SAMPLE' not in html
    assert 'preview=' not in html and 'Find groups' not in html
    assert html.count('<table')==1


def test_selected_baseline_is_date_only_and_selection_survives_search(client,user,current):
    g=group('2025-11-19','2025-11-29','EOY','history');history(g)
    client.force_login(user)
    response=client.get(reverse('reports:overview'),{'period':current.submission.period_id,'comparable':g.pk,
        'comp_from':'2024-01-01','comp_to':'2024-02-01'})
    html=response.content.decode()
    assert response.context['baseline']==g
    assert summary(html,'data-baseline-display')=='2025/11/19–2025/11/29'
    assert 'data-compare-action' in html


def test_calendar_receives_actual_dates_not_fixed_biweeks(client,user):
    store();g=group('2026-11-18','2026-11-27','Custom');offer(g)
    client.force_login(user)
    response=client.get(reverse('offers:review'),{'period':g.pk})
    data=response.context['period_picker_data']
    assert data['start']=='2026-11-18' and data['end']=='2026-11-27'
    assert any(p['id']==g.pk and p['end']=='2026-11-27' for p in data['periods'])


def test_dropdown_does_not_include_forbidden_periods(client,user,current):
    g=group('2025-11-19','2025-11-29','Private SZ','history');history(g,village='SZ1')
    give_villages(user,['SH1']);client.force_login(user)
    html=client.get(reverse('reports:overview'),{'period':current.submission.period_id}).content.decode()
    assert 'Private SZ' not in html


def test_pop_range_chooser_remains_compact_and_explicit(client,user,current):
    g=group('2026-11-23','2026-11-29');offer(g,source='next')
    client.force_login(user)
    response=client.get(reverse('pop:index'),{'from':'2026-11-16','to':'2026-11-29'})
    html=response.content.decode()
    assert response.context['selection'].custom and 'header-tools' in html
    assert 'data-period-picker' in html and 'data-pop-single="true"' in html
    assert 'Choose one collection period for this POP batch' not in html


@pytest.mark.parametrize("route,count",[("offers:review",1),("reports:overview",2),("pop:index",1)])
def test_all_modules_use_date_fields_then_options_and_no_native_calendar(client,user,current,route,count):
    client.force_login(user)
    html=client.get(reverse(route),{"period":current.submission.period_id}).content.decode()
    assert html.count('data-unified-picker-panel')==count
    assert html.count('data-date-field="start"')==count
    assert html.count('data-date-field="end"')==count
    assert 'type="date"' not in html
    assert html.index('data-picker-date-fields')<html.index('data-picker-options')
    assert html.count('data-bound-calendar hidden')==count
    assert 'data-collection-select' not in html


def test_lookup_range_does_not_rewrite_selected_offer_validity(client,user,current):
    client.force_login(user)
    response=client.get(reverse('offers:review'),{'period':current.submission.period_id,
        'period_from':'2026-11-04','period_to':'2026-11-16'})
    assert response.context['selection'].period.pk==current.submission.period_id
    assert summary(response.content.decode(),'data-period-display')=='2026/11/16–2026/11/22'
    lookup=response.context['period_lookup']
    assert lookup['start']=='2026-11-04' and lookup['end']=='2026-11-16'


def test_pop_has_the_same_two_date_fields_but_no_cross_period_range_action(client,user,current):
    client.force_login(user)
    html=client.get(reverse('pop:index'),{'from':'2026-11-01','to':'2026-11-29'}).content.decode()
    assert 'data-date-field="start"' in html and 'data-date-field="end"' in html
    assert 'data-view-range' not in html
    assert 'data-pop-single="true"' in html


def test_analysis_keeps_explicit_cross_period_range_action(client,user,current):
    client.force_login(user)
    html=client.get(reverse('offers:review'),{'period':current.submission.period_id}).content.decode()
    assert 'data-view-range' in html
