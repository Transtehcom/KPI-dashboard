const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const html = fs.readFileSync('web/index.html', 'utf8');
const source = html.slice(html.indexOf('function bindSales('), html.indexOf('function renderLogistics('));
const input = (f, value) => ({dataset: {f}, value, addEventListener(event, handler) { this[event] = handler; }});
const client = input('client', 'Клиент');
const row = {dataset: {id: 'A'}, closest: () => ({dataset: {path: '/api/sales-object'}}),
  querySelectorAll: () => [client, input('proof', 'Автоматически'), input('url', 'https://crm.example.test/')]};
const main = {querySelectorAll: selector => selector === '.sp-edit tbody tr' ? [row] : []};
const requests = [], notices = [];
vm.runInNewContext(source + '\nbindSales({});', {
  state: {sp: {}, boot: {me: {role: 'manager'}}}, document: {getElementById: id => id === 'main' ? main : null},
  api: (path, body) => requests.push([path, {...body}]), loadMetrics() {}, toast: text => notices.push(text)
});
client.change();
assert.deepEqual(requests, [['/api/sales-object', {id: 'A', action: 'patch', client: 'Клиент'}]]);
assert.deepEqual(notices, []);
setImmediate(() => assert.deepEqual(notices, ['Изменения сохранены']));
