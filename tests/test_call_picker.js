const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const test = require('node:test');
const html = fs.readFileSync('web/index.html', 'utf8');
const source = html.slice(html.indexOf('  // ---------- оценки разбора звонков'), html.indexOf('  function analysisHtml('))
  + html.slice(html.indexOf('  function renderCalls('), html.indexOf('  async function loadMetrics('));
const call = {id: 'one', audio: 'ready', dt: '2026-12-14T09:30', direction: 'in', deals: []};
const models = {'gpt-5.6-terra': 'GPT-5.6 Terra', 'gpt-6.3-astra': 'GPT-6.3 Astra'};
const efforts = {high: 'Высокий', ultra: 'Ультра'};

function view(role, calls = [], processing_disabled) {
  const values = new Map(), requests = [], buttons = {};
  const main = {querySelectorAll(selector) {
    if (!['[data-model],[data-effort]', '[data-fast]'].includes(selector)) return [];
    return [...this.innerHTML.matchAll(/<button type="button" data-(model|effort|fast)(?:="([^"]+)")?/g)]
      .filter(([, key]) => selector.includes('[data-' + key + ']'))
      .map(([, key, value]) => ({dataset: {[key]: value}, addEventListener(_, fn) { buttons[value || key] = fn; }}));
  }};
  const document = {getElementById: id => id === 'main' ? main : main.innerHTML.includes('id="' + id + '"') ? {addEventListener() {}} : null};
  const context = {document, state: {view: 'calls', boot: {me: {role}}}, esc: String, nf: String, crmLink: String,
    pgInfo: () => ({from: 0, to: calls.length}), pgBind() {}, pgHtml: () => '', periodLabel: () => '',
    callsFiltered: () => false, periodHtml: () => '', bindPeriod() {}, loadCalls() {}, isoDay: date => date.toISOString().slice(0, 10),
    localStorage: {getItem: key => values.get(key), setItem: (key, value) => values.set(key, value)},
    clearTimeout() {}, setTimeout() {}, mountCallAuto: () => { requests.push('auto'); },
    api: async path => { requests.push(path); return {jobs: []}; }};
  vm.runInNewContext(source, context);
  context.renderCalls({calls, employees: [], processing_disabled, model_options: {models, efforts,
    model_efforts: {'gpt-5.6-terra': efforts, 'gpt-6.3-astra': efforts}}});
  return {main, buttons, requests};
}

test('empty period keeps manager picker and queue without manual processing', () => {
  const {main, requests} = view('manager');
  assert.match(main.innerHTML, /id="cModel"/);
  assert.doesNotMatch(main.innerHTML, /id="cProc"|id="cRunAt"/);
  assert.deepEqual(requests, ['auto', '/api/calls-job']);
});

test('demo keeps model, effort and Fast between renders without processing', () => {
  for (const calls of [[], [call]]) {
    const {main, buttons, requests} = view('manager', calls, true);
    assert.match(main.innerHTML, /На тестовом стенде обработка звонков отключена/);
    buttons['gpt-6.3-astra']();
    buttons.ultra();
    buttons.fast();
    assert.match(main.innerHTML, /GPT-6\.3 Astra<\/summary>/);
    assert.match(main.innerHTML, /data-effort="ultra"><span class="ck">✓/);
    assert.match(main.innerHTML, /data-fast>✓ Fast/);
    assert.doesNotMatch(main.innerHTML, /id="cProc"|id="cRunAt"|id="cAutoPanel"|id="cJobsHint"|data-proc=|data-pick=/);
    assert.deepEqual(requests, []);
  }
});

test('normal processing controls are available only to managers with calls', () => {
  const {main} = view('manager', [call], false);
  for (const id of ['cModel', 'cRunAt', 'cProc', 'cAutoPanel', 'cJobsHint']) assert.ok(main.innerHTML.includes('id="' + id + '"'), id);
  assert.match(main.innerHTML, /data-proc="one"/);
  for (const calls of [[], [call]]) {
    const staff = view('employee', calls);
    assert.doesNotMatch(staff.main.innerHTML, /id="cModel"|id="cProc"|data-proc=|id="cAutoPanel"/);
    assert.deepEqual(staff.requests, []);
  }
});
