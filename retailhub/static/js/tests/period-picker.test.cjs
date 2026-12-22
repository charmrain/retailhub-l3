const test=require('node:test');const assert=require('node:assert/strict');
const {periodURL,rangeURL,baselineURL,filterGroups,matchingPeriods,monthRows,weekLabel,legacyStart}=require('../period-picker.js');
const groups=[{id:1,start:'2026-11-16',end:'2026-11-22',label:'Weekly'},{id:2,start:'2026-11-23',end:'2026-11-29',label:'EOY'},{id:3,start:'2026-12-01',end:'2026-12-21',label:'Three weeks'}];
test('period navigation clears stale scope/job/picks but keeps comparable and multi-village filters',()=>{let u=new URL(periodURL('http://host/reports/?from=2026-11-01&to=2026-11-30&week=x&period=9&job=3&comp_run=5&pick_1=a&comparable=7&village=SHV&village=SZV',2),'http://host');assert.equal(u.searchParams.get('period'),'2');assert.equal(u.searchParams.get('comparable'),'7');assert.deepEqual(u.searchParams.getAll('village'),['SHV','SZV']);for(const k of ['from','to','week','job','comp_run','pick_1'])assert.equal(u.searchParams.has(k),false);});
test('exact actual dates select one real period',()=>assert.equal(rangeURL('/offers/','2026-11-23','2026-11-29',groups),'/offers/?period=2'));
test('reverse click order normalizes a cross-period range',()=>assert.equal(rangeURL('/offers/','2026-11-29','2026-11-18',groups),'/offers/?from=2026-11-18&to=2026-11-29'));
test('same-date distinct groups are never arbitrarily chosen',()=>assert.equal(rangeURL('/offers/','2026-11-16','2026-11-22',[groups[0],{...groups[0],id:99}]),'/offers/?from=2026-11-16&to=2026-11-22'));
test('invalid dates cannot become navigation queries',()=>assert.throws(()=>rangeURL('/','2026-02-30','2026-03-01',groups)));
test('baseline changes retain current dates and clear stale row choices',()=>{let u=new URL(baselineURL('/reports/?from=2026-11-16&to=2026-11-29&pick_9=offer:2&comp_run=9&preview=3',7,{start:'2025-11-01',end:'2025-11-30',search:'EOY'}),'http://host');assert.equal(u.searchParams.get('from'),'2026-11-16');assert.equal(u.searchParams.get('comparable'),'7');assert.equal(u.searchParams.get('comp_from'),'2025-11-01');assert.equal(u.searchParams.has('pick_9'),false);assert.equal(u.searchParams.has('preview'),false);});
test('one-sided local search does not send a server-invalid comparable range',()=>{let u=new URL(baselineURL('/reports/',7,{start:'2025-11-01',end:'',search:''}),'http://host');assert.equal(u.searchParams.has('comp_from'),false);});
test('dropdown filters actual interval overlap and keyword without picking a baseline',()=>{assert.deepEqual(filterGroups(groups,{start:'2026-11-22',end:'2026-11-23',search:''}).map(x=>x.id),[1,2]);assert.deepEqual(filterGroups(groups,{start:'',end:'',search:'eoy'}).map(x=>x.id),[2]);});
test('three-week periods and inclusive end dates are not snapped to biweeks',()=>{assert.deepEqual(matchingPeriods(groups,'2026-12-21').map(x=>x.id),[3]);assert.equal(matchingPeriods(groups,'2026-12-22').length,0);});
const businessWeeks = {'2026-12-28': '27 W01', '2027-01-04': '27 W02'};
test('month grid uses the same DWH week in both months and preserves its date cells',()=>{
  const dec = monthRows(2026, 11).at(-1), jan = monthRows(2027, 0);
  assert.deepEqual(dec.days, jan[0].days);
  assert.equal(jan[0].days[0], '2026-12-28');
  assert.equal(jan[0].days.at(-1), '2027-01-03');
  assert.equal(weekLabel(dec.days, businessWeeks), '27 W01');
  assert.equal(weekLabel(jan[0].days, businessWeeks), '27 W01');
  assert.equal(weekLabel(jan[1].days, businessWeeks), '27 W02');
});
test('missing locally synced labels never fall back to ISO or remove days',()=>{
  const {days}=monthRows(2027, 0)[0];
  assert.equal(days.length, 7);
  assert.equal(weekLabel(days, {}), '—');
  const missing = {...businessWeeks}; delete missing['2026-12-28'];
  assert.equal(weekLabel(days, missing), '—');
  assert.equal(weekLabel(days), '—');
});
test('only empty legacy POP calendars use the configured cadence',()=>assert.equal(legacyStart('2026-11-20','2026-11-02',3),'2026-11-02'));

const {parseDate,chooseFilterDate}=require('../period-picker.js');
test('manual date text supports slash/hyphen without a native date input',()=>{assert.equal(parseDate('2026/11/4'),'2026-11-04');assert.equal(parseDate('2026-11-16'),'2026-11-16');assert.equal(parseDate('2026/02/30'),null);});
test('choosing start/end edits lookup criteria only and preserves selected group',()=>{let before={start:'2026-11-16',end:'2026-11-22',search:'Weekly',selected:1};let after=chooseFilterDate(before,'start','2026-11-04');after=chooseFilterDate(after,'end','2026-11-16');assert.equal(after.selected,1);assert.equal(before.start,'2026-11-16');assert.deepEqual(filterGroups(groups,after).map(g=>g.id),[1]);});
test('a selected period keeps its own dates even when the lookup ends at its first day',()=>{let url=new URL(periodURL('/offers/?period=9&from=2026-01-01&to=2026-12-31',1,{start:'2026-11-04',end:'2026-11-16',search:'Weekly'}),'http://host');assert.equal(url.searchParams.get('period'),'1');assert.equal(url.searchParams.get('period_to'),'2026-11-16');assert.equal(url.searchParams.has('to'),false);});
test('invalid or reversed lookup cannot silently move the other bound',()=>{let before={start:'2026-11-16',end:'2026-11-22',search:''};assert.throws(()=>chooseFilterDate(before,'start','2026-02-30'));let after=chooseFilterDate(before,'start','2026-11-29');assert.equal(after.end,'2026-11-22');assert.deepEqual(filterGroups(groups,after),[]);});
test('explicit cross-period viewing preserves its lookup but does not pick a period',()=>{let url=new URL(rangeURL('/offers/?period=1','2026-11-04','2026-11-16',groups,{start:'2026-11-04',end:'2026-11-16',search:''}),'http://host');assert.equal(url.searchParams.get('from'),'2026-11-04');assert.equal(url.searchParams.get('period_to'),'2026-11-16');assert.equal(url.searchParams.has('period'),false);});
