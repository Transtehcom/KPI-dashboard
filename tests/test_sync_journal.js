const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const context = {};
vm.runInNewContext(fs.readFileSync('web/assets/sync-journal.js', 'utf8'), context);
const journal = context.DashboardSyncJournal;
const failure = [
  'ЗУП · отчёт HR обновлён',
  'Б24 · часть проектов HR не обновлена, сохранены предыдущие данные',
  'Ошибка Битрикс24 (воронки): crm.deal.fields: нет связи с порталом (<urlopen error [WinError 10061] отказ>)',
  'Ошибка Битрикс24 (воронки, факт): crm.deal.fields: нет связи с порталом (<urlopen error [WinError 10061] отказ>)',
  'Ошибка Битрикс24 (данные для KPI): crm.activity.list: нет связи с порталом (<urlopen error [WinError 10061] отказ>)',
  'Ошибка Битрикс24 (задачи для загрузки): user.get: HTTP 400 <html>',
  '<head><title>400 The plain HTTP request was sent to HTTPS port</title></head>',
  '<body><script>window.leak = true</script></body>',
  '</html>',
  'Б24: история эффективности задач 100/1093',
  'Не завершена загрузка источников Б24 для панели',
  'Журнал писем → kp_letters: 689',
  '1С → logistics_deliveries: 909',
].join('\n');

test('отказы, частичные данные и многострочный ответ выделяются отдельно от успешных шагов', () => {
  const entries = journal.parse(failure);
  assert.equal(entries.length, 10);
  const errors = entries.filter(row => row.problem);
  assert.equal(errors.length, 6);
  assert.equal(errors.filter(r => r.source === 'Битрикс24').length, 6);
  assert.equal(errors.filter(r => r.hint.includes('отклон')).length, 3);
  assert.equal(errors.filter(r => r.text.includes('crm.deal.fields')).length, 2);
  assert.match(errors.find(r => r.text.includes('user.get')).hint, /HTTP.*HTTPS/);
  assert.ok(errors.find(r => r.text.includes('user.get')).text.includes('</html>'));
  assert.equal(entries.at(-1).source,'1С');
  assert.equal(entries.at(-2).source,'Журнал писем');
  assert.equal(entries[0].source,'ЗУП');
});
test('предупреждения, отсутствие источника, обрыв HTTP и таймаут', () => {
  for (const msg of [
    'Ошибка журнала исходящих писем: The handshake operation timed out',
    'Реестр продаж из 1С не загружен: таймаут', 'Деньги из 1С не загружены: сбой',
    'ЗУП · не удалось загрузить отсутствия', 'Не загружены источники панели: kp',
    'Битрикс24 не настроен (bitrix24.webhook)', '1С: справочник файлов недоступен (HTTP 403)',
    'Не завершена загрузка источников Б24 для панели', 'Ошибка записи в базу, данные не изменены'
  ]) assert.equal(journal.parse(msg)[0].problem,true,msg);
  assert.equal(journal.parse('1С → история панели: документов 10307')[0].problem,false);
  assert.equal(journal.parse('').length,0);
  assert.equal(journal.parse('Б24: сделки\nБ24: история\nБ24 → deals: 0').filter(r=>r.problem).length,0);
});
test('время запуска и завершения без пересчёта часового пояса браузера',()=>{
  assert.equal(journal.duration('2026-12-28T08:37:07','2026-12-28T08:45:04'),'7 мин 57 с');
  assert.equal(journal.duration('2026-12-27T23:59:56','2026-12-28T00:00:02'),'6 с');
  assert.equal(journal.duration('not a date',''), '');
});
