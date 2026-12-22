/* Run with: node --test static/js/tests/pop.test.cjs (no npm dependencies). */
const assert = require('node:assert/strict');
const { test } = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const script = fs.readFileSync(path.join(__dirname, '..', 'pop.js'), 'utf8');
const template = fs.readFileSync(path.join(__dirname, '../../../templates/pop/index.html'), 'utf8');

class Element {
  constructor(tag = 'div') {
    this.tagName = tag;
    this.dataset = {};
    this.style = {};
    this.attributes = {};
    this.children = [];
    this.listeners = {};
    this.selectors = {};
    this._text = '';
    this.hidden = false;
    const classes = new Set();
    this.classList = {
      add: name => classes.add(name), remove: name => classes.delete(name),
      contains: name => classes.has(name),
      toggle: (name, enabled) => enabled ? classes.add(name) : classes.delete(name),
    };
  }
  querySelector(selector) { return this.selectors[selector] || null; }
  querySelectorAll(selector) { return this.selectors[selector] || []; }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  addEventListener(name, fn) { (this.listeners[name] ||= []).push(fn); }
  fire(name) { (this.listeners[name] || []).forEach(fn => fn({ preventDefault() {} })); }
  appendChild(child) { this.children.push(child); }
  set textContent(value) { this._text = value; this.children = []; }
  get textContent() { return this._text + this.children.map(el => el.textContent).join(''); }
  set src(value) {
    this._src = value;
    if (this.onSrc) this.onSrc();
  }
  get src() { return this._src; }
}

const flush = () => new Promise(resolve => setImmediate(resolve));
function page({ cachedImage = false, initialImage = null } = {}) {
  const document = new Element('document');
  document.getElementById = () => null;
  const run = new Element(), form = new Element('form'), box = new Element(), bar = new Element();
  const retry = new Element('form'), sheet = new Element('button'), card = new Element('article');
  const caption = new Element(), remaining = new Element(), search = new Element('input');
  search.value = '';
  const button = new Element('button');
  const images = [], timers = [], requests = [], responses = [];
  card.dataset = { lease: 'LEASE1', kind: 'included', search: 'brand b1', flags: '' };
  const brand = new Element('b'); brand.textContent = 'Brand';
  const badges = new Element();
  card.selectors = { '.sheet': sheet, '.meta b': brand, '[data-badges]': badges };
  sheet.dataset.zoom = '/old/1.jpg'; sheet.textContent = 'old preview';
  if (initialImage) sheet.selectors.img = initialImage;
  run.dataset.job = '1';
  run.selectors = { '[data-generate]': form, '[data-progress]': box };
  const csrf = new Element('input'); csrf.value = 'test-csrf';
  form.action = '/generate';
  form.selectors = { 'button[type=submit]': button, 'input[name=csrfmiddlewaretoken]': csrf };
  retry.selectors = form.selectors;
  const fill = new Element('span'); bar.selectors = { span: fill };
  const review = new Element(), reviewMessage = new Element(), reviewPages = new Element('ul');
  review.selectors = { '[data-review-message]': reviewMessage, '[data-review-pages]': reviewPages };
  box.selectors = {
    '.progress': bar, '[data-progress-retry]': retry, '[data-review-warning]': review,
    '[data-progress-text]': new Element(), '[data-progress-left]': remaining,
    '[data-progress-download]': new Element('a'),
  };
  document.selectors = {
    '[data-run]': run, '.card[data-lease]': [card], '[data-preview-job]': caption,
    '[data-card-search]': search,
  };
  document.createElement = tag => {
    const el = new Element(tag);
    if (tag === 'img') {
      images.push(el);
      if (cachedImage) el.onSrc = () => el.fire('load');
    }
    return el;
  };
  const alerts = [];
  const window = {
    location: { href: 'http://localhost/pop/?template=chosen&village=SHV' },
    history: { replaceState(_a, _b, url) { window.location.href = url; } },
    alert: message => alerts.push(message),
  };
  vm.runInNewContext(script, {
    document, window, URL, URLSearchParams, FormData: class {},
    setTimeout: fn => { timers.push(fn); }, clearTimeout() {},
    fetch: async (url, options) => {
      requests.push({ url, options });
      assert.ok(responses.length, 'unexpected request');
      return { ok: true, json: async () => responses.shift() };
    },
  });
  return {
    run, form, box, bar, fill, sheet, card, caption, remaining, images, timers, requests, responses, alerts, window, review, reviewMessage, reviewPages,
    async submit(data, ...polls) { responses.push(data, ...polls); form.fire('submit'); await flush(); },
    async tick() { assert.ok(timers.length, 'expected a scheduled retry/poll'); timers.shift()(); await flush(); },
  };
}
function status(overrides = {}) {
  return {
    id: 2, status: 'running', percent: 0, text: 'Laying out', seconds_left: null,
    file_ready: false, status_url: '/status/2', retry_url: '/retry/2',
    preview_caption: '', template_slug: 'chosen', items: {}, ...overrides,
  };
}
function ready(overrides = {}) {
  return status({ status: 'done', percent: 100, file_ready: true, text: '1 pages made',
    preview_caption: 'POP generated 11/13 23:15 (template chosen). ', download_url: '/download/2',
    items: { LEASE1: { picture: '/jobs/2/1.jpg', flags: [] } }, ...overrides });
}

test('completed progress track fills its panel, not a fixed 250px strip', () => {
  assert.match(template, /\.run-progress \.progress\s*\{[^}]*width:\s*100%/);
});

test('template tile edit link is icon-only with an accessible label', () => {
  const link = template.match(/<a class="edit-btn"[\s\S]*?<\/a>/)[0];
  assert.match(link, /aria-label=/);
  assert.doesNotMatch(link, /translate "(?:Adjust|Trial)"/);
});

test('submit -> polling -> done updates 100%, timestamp, URL and preview without reload', async () => {
  const p = page();
  await p.submit(status(), status({ percent: 50 }), ready());
  assert.ok(p.sheet.textContent.includes('Brand'), 'pending preview must not become a blank sheet');
  await p.tick();
  assert.equal(p.fill.style.width, '100%');
  assert.equal(p.bar.attributes['aria-valuenow'], '100');
  assert.equal(p.remaining.textContent, '100%');
  assert.match(p.caption.textContent, /23:15/);
  assert.equal(p.images.length, 1);
  p.images[0].fire('load');
  assert.equal(p.sheet.children[0], p.images[0]);
  assert.equal(p.sheet.dataset.zoom, '/jobs/2/1.jpg');
  assert.match(p.window.location.href, /job=2/);
  assert.equal(p.requests[1].options.cache, 'no-store');
  assert.deepEqual(p.alerts, []);
});

test('already cached image cannot finish before its load handler is installed', async () => {
  const p = page({ cachedImage: true });
  await p.submit(ready());
  assert.equal(p.sheet.children[0], p.images[0]);
  assert.equal(p.sheet.dataset.zoom, '/jobs/2/1.jpg');
});

test('transient preview failure retries even after polling has reached done', async () => {
  const p = page();
  await p.submit(ready());
  p.images[0].fire('error');
  await p.tick();
  assert.equal(p.images.length, 2);
  p.images[1].fire('load');
  assert.equal(p.sheet.children[0], p.images[1]);
});

test('preview retries are bounded and keep a nonblank placeholder on persistent failure', async () => {
  const p = page();
  await p.submit(ready());
  for (let i = 0; i < 4; i++) {
    p.images[i].fire('error');
    if (i < 3) await p.tick();
  }
  assert.equal(p.images.length, 4);
  assert.equal(p.timers.length, 0);
  assert.ok(p.sheet.textContent.includes('Brand'));
});

test('polling does not start a second image request while the first is pending', async () => {
  const p = page();
  await p.submit(status(), ready({ status: 'running', percent: 90 }), ready());
  await p.tick();
  assert.equal(p.images.length, 1);
});

test('late image from an earlier job cannot overwrite the new preview', async () => {
  const p = page();
  await p.submit(ready());
  const oldImage = p.images[0];
  await p.submit(ready({ id: 3, items: { LEASE1: { picture: '/jobs/3/1.jpg', flags: [] } } }));
  p.images[1].fire('load');
  oldImage.fire('load');
  assert.equal(p.sheet.dataset.zoom, '/jobs/3/1.jpg');
});

test('an old job image retry is cancelled when a new job starts', async () => {
  const p = page();
  await p.submit(ready());
  p.images[0].fire('error');
  await p.submit(ready({ id: 3, items: { LEASE1: { picture: '/jobs/3/1.jpg', flags: [] } } }));
  await p.tick();
  assert.equal(p.images.length, 2);
  p.images[1].fire('load');
  assert.equal(p.sheet.dataset.zoom, '/jobs/3/1.jpg');
});


test('finished editable draft keeps warning, affected pages and download visible', async () => {
  const ui = page();
  await ui.submit(ready({ needs_review: true, review_warning: 'Adjust before printing',
    download_label: 'Download editable draft PPT',
    review_pages: [{ page: 5, brand: '<Brand>', label: 'Page 5 · <Brand>' }],
    items: { LEASE1: { picture: '/jobs/2/1.jpg', flags: [['review', 'Needs adjustment']] } },
  }));
  assert.equal(ui.box.hidden, false);
  assert.equal(ui.review.hidden, false);
  assert.equal(ui.box.classList.contains('needs-review'), true);
  assert.equal(ui.reviewPages.children[0].textContent, 'Page 5 · <Brand>');
  assert.equal(ui.reviewMessage.textContent, 'Adjust before printing');
  const download = ui.box.querySelector('[data-progress-download]');
  assert.equal(download.hidden, false);
  assert.equal(download.textContent, 'Download editable draft PPT');
});

test('starting a later normal job clears old draft warnings and page list', async () => {
  const ui = page();
  await ui.submit(ready({ needs_review: true, review_warning: 'Adjust',
    review_pages: [{ page: 1, label: 'Page 1 · Brand' }] }));
  await ui.submit(status({ id: 3 }), ready({ id: 3, needs_review: false, download_label: 'Download PPT' }));
  assert.equal(ui.review.hidden, true);
  assert.equal(ui.reviewPages.children.length, 0);
  assert.equal(ui.box.classList.contains('needs-review'), false);
  assert.equal(ui.box.querySelector('[data-progress-download]').textContent, 'Download PPT');
});


test('the trial page refreshes when rendered images are ready even while AI feedback is pending', async () => {
  const document = new Element('document');
  document.getElementById = () => null;
  const check = new Element();
  check.dataset.checkStatus = '/pop/templates/8/check/status';
  check.hasAttribute = name => name === 'data-preview-waiting';
  document.selectors = { '[data-check-status]': check };
  const timers = [], statuses = [
    { previews: 'pending', busy: true },
    { previews: 'ready', review: 'pending', busy: true },
  ];
  let reloads = 0;
  const window = { location: { reload() { reloads++; } } };
  vm.runInNewContext(script, {
    document, window,
    setTimeout: fn => timers.push(fn),
    fetch: async () => ({ ok: true, json: async () => statuses.shift() }),
  });
  await flush();
  assert.equal(reloads, 0);
  assert.equal(timers.length, 1);
  timers.shift()();
  await flush();
  assert.equal(reloads, 1);
  assert.equal(timers.length, 0);
});

function pageLogoEditor({ hasLogo = true, percent = 100 } = {}) {
  const document = new Element(), dialog = new Element(), button = new Element();
  document.getElementById = () => null;
  document.selectors = { '#pop-edit': dialog, '[data-edit-pop]': [button] };
  dialog.dataset = { period: '7', week: '2026-11-02', template: '23', sketchUrl: '/sketch', saveUrl: '/save' };
  dialog.showModal = () => { dialog.open = true; };
  dialog.close = () => { dialog.open = false; };
  button.dataset = { editPop: 'A1', brand: 'Example', cn: 'CN', en: 'EN', hasLogo: hasLogo ? '1' : '0', logoPercent: String(percent) };
  const fields = {};
  dialog.querySelector = key => fields[key] ??= new Element();
  const field = key => dialog.querySelector(`[data-${key}]`);
  field('logo-controls').querySelector = dialog.querySelector;
  const size = dialog.querySelector('#pop-logo-size');
  size.min = '50'; size.max = '200';
  size.stepUp = () => { size.value = String(+size.value + 5); };
  size.stepDown = () => { size.value = String(+size.value - 5); };
  size.focus = field('edit-cn').focus = () => {};
  const requests = [];
  let draw, reloads = 0;
  const window = { location: { reload() { reloads++; } }, confirm: () => false };
  vm.runInNewContext(script, {
    document, window, URLSearchParams, FormData: class extends Map { append(key, value) { this.set(key, value); } },
    clearTimeout() { draw = null; }, setTimeout(fn) { draw = fn; },
    fetch: async (_, request) => {
      requests.push(request.body);
      return { ok: true, json: async () => ({ ok: true }) };
    },
  });
  button.fire('click');
  return { dialog, field, size, requests, redraw: () => draw(), reloads: () => reloads };
}

test('a page-only resize previews and saves one percentage without posting copy or coordinates', async () => {
  const { dialog, field, size, requests, redraw, reloads } = pageLogoEditor({ percent: 115 });
  assert.equal(size.value, '115');
  field('size-plus').fire('click');
  assert.equal(field('size-value').textContent, '120%');
  assert.equal(field('edit-unsaved').hidden, false);
  redraw();
  assert.match(field('edit-picture').src, /logo_percent=120/);
  field('edit-cancel').fire('click');
  assert.equal(dialog.open, true);
  field('edit-save').fire('click');
  field('edit-save').fire('click');
  await flush();
  assert.equal(requests.length, 1);
  assert.equal(requests[0].get('action'), 'logo');
  assert.deepEqual(['period', 'template', 'lease', 'logo_percent'].map(k => requests[0].get(k)), ['7','23','A1','120']);
  for (const key of ['brand', 'cn', 'en', 'x', 'y', 'width', 'height']) assert.equal(requests[0].has(key), false);
  assert.equal(dialog.open, false);
  assert.equal(reloads(), 1);
});

test('resetting a page size and editing text use one save, while missing logos keep the copy-only path', async () => {
  const first = pageLogoEditor({ percent: 130 });
  first.field('size-reset').fire('click');
  assert.equal(first.size.value, '100');
  first.field('edit-cn').value = 'new copy';
  first.field('edit-save').fire('click');
  await flush();
  assert.equal(first.requests[0].get('action'), 'save');
  assert.equal(first.requests[0].get('logo_percent'), '100');
  assert.equal(first.requests[0].get('cn'), 'new copy');
  const missing = pageLogoEditor({ hasLogo: false });
  assert.equal(missing.field('logo-controls').hidden, true);
  assert.doesNotMatch(missing.field('edit-picture').src, /logo_percent/);
  missing.field('edit-en').value = 'new copy';
  missing.field('edit-save').fire('click');
  await flush();
  assert.equal(missing.requests[0].has('logo_percent'), false);
});

test('returning to a deck retries an already broken thumbnail without polling', () => {
  const initialImage = new Element('img');
  initialImage.complete = true;
  initialImage.naturalWidth = 0;
  const p = page({ initialImage });
  assert.equal(p.images[0].src, '/old/1.jpg?retry=1');
  assert.equal(p.sheet.textContent, 'Brand');
  p.images[0].fire('load');
  assert.equal(p.sheet.dataset.zoom, '/old/1.jpg');
  assert.equal(p.requests.length, 0);
});

test('new generation clears the sketch label and ignores an old lazy image error', async () => {
  const initialImage = new Element('img');
  const p = page({ initialImage });
  const label = new Element();
  p.card.selectors['[data-card-sketch]'] = label;
  await p.submit(ready());
  assert.equal(label.hidden, true);
  initialImage.fire('error');
  assert.equal(p.images.length, 1);
  p.images[0].fire('load');
  assert.equal(p.sheet.dataset.zoom, '/jobs/2/1.jpg');
});
