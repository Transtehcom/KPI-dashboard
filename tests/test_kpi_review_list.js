const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const html = fs.readFileSync('web/index.html', 'utf8');
const render = html.slice(html.indexOf('  function kpiReviewList('), html.indexOf('  function kpiDecisionControl('));
const ctx = { nf: String };
vm.runInNewContext(render, ctx);
const calls = [{ kind: 'calls', ref: '1', excluded: true }];
const list = (position, code, rows) => ctx.kpiReviewList(position, {code, review_rows: rows});

assert.equal(list('pm', 'operational_activity', calls), '');
assert.equal(list('tender', 'base_development', calls), '');
assert.match(list('tender_lead', 'base_development', [{kind: 'clients'}]), /data-review-list/);
assert.match(list('pm', 'gross_profit', [{kind: 'order'}]), /data-review-list/);
assert.equal(list('tender_lead', 'base_development', []), '');
assert.ok(html.includes('${kpiReviewList(d.position, i)}'));
