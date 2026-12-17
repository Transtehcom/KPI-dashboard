// Run the actual browser parser with Node and no network or spreadsheet libraries.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const load = name => fs.readFileSync(path.join(__dirname, '../web/personnel', name), 'utf8');
const read = vm.runInNewContext([
  load('reader.js'), 'const dimensions=fields.slice(3);', load('importer.js'),
  '({fields, identify, csv, parseRows, getText})'
].join('\n'), {TextDecoder});
const {fields, identify, csv, parseRows} = read;
const mapping = labels => Object.fromEntries(fields.map(([k])=>[k, labels.map(identify).indexOf(k)]));
const manual = fields.map(f=>f[1]);
for (const [key,label] of fields) assert.equal(identify(label), key);
const line = manual.map((v,i)=>['Менеджер','AB-1','Пермь'][i]??'0');
const rec = parseRows([manual,line],0,mapping(manual)).records[0];
assert.equal(rec.id,'AB-1');
assert.equal(rec.city,'Пермь');
assert.equal(rec.discard,0);
assert.equal(rec.suitable,0);
const rows = csv('Вакансия;Город;Отклики;Просмотры;ФИО;Резюме;ID вакансии\n"ПТО, отдел";Пермь;0;—;TestName;TestCV;https://hh.ru/vacancy/125\nИтого;;0;;;;');
const auto = mapping(rows[0]);
const result = parseRows(rows,0,auto);
assert.equal(result.records.length,1);
assert.equal(result.records[0].responses,0);
assert.equal(result.records[0].views,null);
assert.equal(result.records[0].id,'125');
assert.equal(result.records[0].name,'ПТО, отдел');
assert.doesNotMatch(JSON.stringify(result.records),/TestName|TestCV|https:/);
assert.throws(()=>parseRows(rows,0,{...auto,name:4}),/соискател|кандидат/i);
assert.throws(()=>parseRows(rows,0,{...auto,name:5}),/соискател|кандидат/i);
assert.throws(()=>parseRows(rows,0,{...auto,name:2}),/нескольких/);
assert.throws(()=>parseRows([...rows,rows[1]],0,auto),/несколько раз/);
assert.equal(identify('Просмотры резюме'),'');
assert.equal(identify('Город вакансии'),'city');
assert.equal(identify('Отказы компании'),'rejected');
assert.equal(identify('Отказы кандидатов'),'refused');
assert.equal(read.getText(Uint8Array.from([0xd2,0xe5,0xf1,0xf2])),'Тест');
assert.throws(()=>csv('"Отклик'),/кавычки/);
assert.equal(csv('"Вакансия"\t"Город"\r\n"ПТО; Снабжение"\t"Пермь"')[1][0],'ПТО; Снабжение');
