const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const script = fs.readFileSync(path.join(__dirname, '../release-notes.js'), 'utf8');

function element(props = {}) {
  const events = {};
  return {
    addEventListener(key, fn) { events[key] = fn; },
    emit(key, event) { events[key](event); },
    setAttribute(key, value) { this[key] = value; },
    getAttribute(key) { return this[key]; },
    ...props,
  };
}

function fixture(storage, user = '42', version = '2026.12.11') {
  const dot = element({ hidden: true });
  const trigger = element({ hidden: true, title: 'Updates', dataset: { user, version, unread: 'Unread' }, querySelector: () => dot });
  const articles = ['latest', 'older'].map(id => element({ id, querySelector: () => ({ focus() {} }) }));
  const entries = articles.map(article => element({ 'aria-controls': article.id }));
  const body = { querySelectorAll: selector => selector === 'article' ? articles : entries };
  const drawer = element({
    querySelector: () => body,
    showModal() { this.open = true; },
    close() { this.open = false; this.emit('close'); },
  });
  const nodes = { 'release-trigger': trigger, 'release-drawer': drawer, latest: articles[0], older: articles[1] };
  const window = element({ localStorage: storage });
  vm.runInNewContext(script, { window, document: { getElementById: id => nodes[id] } });
  return { window, trigger, dot, drawer, entries, articles, body };
}

test('only opening the drawer marks this account and version read, including in another tab', () => {
  const db = new Map();
  const storage = { getItem: key => db.get(key), setItem: (key, value) => db.set(key, value) };
  const first = fixture(storage), other = fixture(storage);
  assert.equal(first.trigger.hidden, false);
  assert.equal(first.dot.hidden, false);
  assert.equal(db.size, 0);
  first.trigger.emit('click');
  assert.equal(first.dot.hidden, true);
  assert.equal(first.trigger['aria-expanded'], 'true');
  other.window.emit('storage', { key: [...db.keys()][0] });
  assert.equal(other.dot.hidden, true);
  assert.equal(fixture(storage).dot.hidden, true);
  assert.equal(fixture(storage, '43').dot.hidden, false);
  assert.equal(fixture(storage, '42', '2026.12.20').dot.hidden, false);
});

test('history works without storage, resets on open and closes only on the backdrop', () => {
  const { trigger, drawer, entries, articles, body, dot } = fixture({
    getItem() { throw Error('unavailable'); }, setItem() { throw Error('unavailable'); },
  });
  trigger.emit('click');
  assert.equal(dot.hidden, true);
  body.scrollTop = 420;
  entries[1].emit('click');
  assert.deepEqual(articles.map(a => a.hidden), [true, false]);
  assert.deepEqual(entries.map(e => e.hidden), [false, true]);
  assert.equal(body.scrollTop, 0);
  drawer.emit('click', { target: body });
  assert.equal(drawer.open, true);
  drawer.emit('click', { target: drawer });
  assert.equal(trigger['aria-expanded'], 'false');
  trigger.emit('click');
  assert.deepEqual(articles.map(a => a.hidden), [false, true]);
});
