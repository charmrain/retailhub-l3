const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const script = fs.readFileSync(path.join(__dirname, '../retailhub.js'), 'utf-8');

function element(extra = {}) {
  const events = {};
  return {
    value: '', checked: false, hidden: true, classList: { toggle() {} }, append() {},
    removeAttribute(name) { delete this[name]; }, focus() {},
    addEventListener(name, handler) { events[name] = handler; },
    emit(name, event) { return events[name]?.(event); },
    ...extra,
  };
}

function fixture(fetch) {
  const fields = {};
  const dialog = element({
    querySelector(selector) { return fields[selector] ??= element(); },
    showModal() { this.open = true; }, close() { this.open = false; },
  });
  const edit = element({ dataset: { brand: 'Example', editCopy: '7' } });
  const form = { action: '/offers/review/7/confirm', elements: {
    source_version: { value: '2' }, text_cn: { value: '原中文' }, text_en: { value: 'ORIGINAL' }, promote: { checked: true },
  } };
  const document = {
    querySelectorAll(selector) { return selector === '[data-edit-copy]' ? [edit] : []; },
    querySelector() { return null; },
    addEventListener() {}, createElement() { return element(); },
    getElementById(id) { return id === 'copy-dialog' ? dialog : id === 'review-7' ? form : null; },
  };
  class FormData extends Map {
    constructor(form) { super([['source_version', form.elements.source_version.value]]); }
  }
  const navigations = [];
  const location = {
    href: 'http://testserver/offers/review/?period=4#offer-7',
    assign(value) { assert.equal(dialog.open, false); navigations.push(value); },
    reload() { assert.equal(dialog.open, false); navigations.push(['reload', this.href]); },
  };
  const history = { replaceState(_state, _title, url) { location.href = new URL(url, location.href).href; } };
  const window = { fetch, FormData, confirm: () => false, location, history };
  vm.runInNewContext(script, { window, document, FormData, URL });
  edit.emit('click');
  const ui = name => dialog.querySelector(`[data-dialog-${name}]`);
  ui('cn').value = '修改但未保存';
  ui('en').value = 'UNSAVED COPY';
  ui('promote').checked = false;
  ui('cn').emit('input');
  return { ui, dialog, navigations, save: () => ui('save').emit('click') };
}

test('stale edit keeps both inputs open and links to latest version, without retrying old form', async () => {
  let calls = 0;
  const latest = '/offers/review/?period=4#offer-7';
  const { ui, dialog, navigations, save } = fixture(async (url, request) => {
    calls++;
    assert.equal(url, '/offers/review/7/confirm');
    assert.equal(request.headers.Accept, 'application/json');
    assert.equal(request.body.get('source_version'), '2');
    assert.equal(request.body.get('text_cn'), '修改但未保存');
    assert.equal(request.body.get('text_en'), 'UNSAVED COPY');
    assert.equal(request.body.has('promote'), false);
    return { ok: false, status: 409, json: async () => ({ code: 'upstream_conflict', message: 'Review latest', latest_url: latest }) };
  });
  await save();
  assert.equal(dialog.open, true);
  assert.deepEqual(navigations, []);
  assert.equal(ui('cn').value, '修改但未保存');
  assert.equal(ui('en').value, 'UNSAVED COPY');
  assert.equal(ui('promote').checked, false);
  assert.equal(ui('save-error').hidden, false);
  assert.equal(ui('save-message').textContent, 'Review latest');
  assert.equal(ui('latest').href, latest);
  assert.equal(ui('conflict-hint').hidden, false);
  assert.equal(ui('save').disabled, true);
  assert.equal(ui('cn').readOnly, false);
  await save();
  assert.equal(calls, 1);
  ui('cancel').emit('click');
  assert.equal(dialog.open, true); // cancel still prompts before discarding unsaved copy
});

test('network and validation failures leave the inputs available for correction or retry', async () => {
  let calls = 0;
  const { ui, dialog, navigations, save } = fixture(async () => {
    if (!calls++) throw new Error('connection lost');
    return { ok: false, status: 422, json: async () => ({ message: 'Fill both fields' }) };
  });
  await save();
  assert.equal(ui('request-failed').hidden, false);
  assert.equal(ui('save').disabled, false);
  await save();
  assert.equal(ui('save-message').textContent, 'Fill both fields');
  assert.equal(ui('request-failed').hidden, true);
  assert.equal(ui('latest').hidden, true);
  assert.equal(ui('save').disabled, false);
  assert.equal(ui('cn').value, '修改但未保存');
  assert.equal(dialog.open, true);
  assert.deepEqual(navigations, []);
});

test('successful save closes before following the existing server redirect once', async () => {
  let calls = 0;
  let finish;
  const { ui, dialog, navigations, save } = fixture(() => {
    calls++;
    return new Promise(resolve => { finish = resolve; });
  });
  const waiting = save();
  assert.equal(dialog.open, true);
  assert.equal(ui('save').disabled, true);
  await save();
  assert.equal(calls, 1);
  finish({ ok: true, status: 200, json: async () => ({ redirect: '/offers/review/#offer-8' }) });
  await waiting;
  assert.equal(dialog.open, false);
  assert.deepEqual(navigations, ['/offers/review/#offer-8']);
});

test('successful save reloads the overview for both current and next row anchors', async () => {
  for (const anchor of ['offer-7', 'offer-8']) {
    const redirect = `/offers/review/?period=4#${anchor}`;
    const { dialog, navigations, save } = fixture(async () => ({ ok: true, json: async () => ({ redirect }) }));
    await save();
    assert.equal(dialog.open, false);
    assert.deepEqual(navigations, [['reload', `http://testserver${redirect}`]]);
  }
});

test('a response without a save confirmation keeps the editor open', async () => {
  const { ui, dialog, navigations, save } = fixture(async () => ({ ok: true, json: async () => ({}) }));
  await save();
  assert.equal(dialog.open, true);
  assert.equal(ui('en').value, 'UNSAVED COPY');
  assert.equal(ui('request-failed').hidden, false);
  assert.deepEqual(navigations, []);
});

test('optional feedback is included in the same submission and survives a failed save', async () => {
  let submitted;
  const { ui, save } = fixture(async (_, request) => {
    submitted = request.body;
    return { ok:false, status:422, json:async () => ({ message:'Check the copy' }) };
  });
  ui('category').value = 'term';
  ui('note').value = 'Use the approved translation';
  await save();
  assert.equal(submitted.get('edit_category'), 'term');
  assert.equal(submitted.get('edit_note'), 'Use the approved translation');
  assert.equal(ui('note').value, 'Use the approved translation');
  assert.equal(ui('category').disabled, false);
});
