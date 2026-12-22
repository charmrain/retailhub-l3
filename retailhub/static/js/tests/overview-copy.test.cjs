const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const script = fs.readFileSync(path.join(__dirname, '../retailhub.js'), 'utf8');
function renderCopy(cn, en) {
  const field = (props = {}) => ({
    ...props, events: {}, children: [],
    addEventListener(name, fn) { this.events[name] = fn; },
    append(...children) { this.children.push(...children); },
    classList: { toggle() {} },
    removeAttribute() {}, focus() {},
  });
  const fields = new Map();
  const dialog = field({
    querySelector(selector) {
      if (!fields.has(selector)) fields.set(selector, field());
      return fields.get(selector);
    },
    showModal() {},
  });
  const edit = field({ dataset: {editCopy: '1', brand: 'Aigle'} });
  const form = {elements: {text_cn: {value: cn}, text_en: {value: en}, promote: {checked: true}}};
  const document = {
    querySelectorAll(selector) { return selector === '[data-edit-copy]' ? [edit] : []; },
    querySelector() { return null; },
    getElementById(id) { return {'copy-dialog': dialog, 'review-1': form}[id]; },
    addEventListener() {}, createElement() { return field(); },
  };
  vm.runInNewContext(script, { document, window: {} });
  edit.events.click();
  return {
    rows: fields.get('[data-dialog-preview]').children.map(row => row.children.map(col => col.textContent)),
    warns: !fields.get('[data-dialog-warn]').hidden,
  };
}

test('Overview preview pairs manual commas with or without spaces in either language', () => {
  assert.deepEqual(renderCopy('精选商品,2件折上9折,3件折上8.8折', 'SELECTED ITEMS，BUY 2 GET EXTRA 10% OFF,BUY 3 GET EXTRA 12% OFF'), {
    rows: [['精选商品','SELECTED ITEMS'], ['2件折上9折','BUY 2 GET EXTRA 10% OFF'], ['3件折上8.8折','BUY 3 GET EXTRA 12% OFF']],
    warns: false,
  });
});

test('Overview preview keeps amount and note punctuation, and still warns when counts differ', () => {
  const scope = '精选商品（仅衬衫,外套）';
  const offer = '满10，500元减1,000元';
  const enScope = 'SELECTED ITEMS (SHIRTS,JACKETS ONLY)';
  const enOffer = 'SPEND 10,500 RMB AND SAVE 1,000 RMB';
  assert.deepEqual(renderCopy(scope + '；' + offer, enScope + ',' + enOffer), {rows: [[scope, enScope], [offer, enOffer]], warns: false});
  assert.deepEqual(renderCopy(scope + ';' + offer, enOffer), {rows: [[scope + ';' + offer, enOffer]], warns: true});
});
