const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const html = fs.readFileSync('web/index.html', 'utf8');
const source = html.slice(html.indexOf('  function mailSetupFields('), html.indexOf('  function awayNow('));
const main = {innerHTML:'', querySelectorAll:()=>[]};
const state = {boot:{me:{role:'employee'}}};
const esc = value => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('"', '&quot;');
const link = html.slice(html.indexOf('  function crmLink('), html.indexOf('  function approvalControl('));
const context = {state, esc, PREVIEW:false, document:{getElementById:id=>id==='main'?main:null},
  awayNow:()=>'', bindStaffForm:()=>{}, window:{}};
vm.createContext(context);
vm.runInContext(link + source, context);
const publicData = {employees:[{name:'Сотрудник <тест>', department:'Отдел', title:'Специалист',
  url:'https://crm.example.test/company/personal/user/56/'}]};
context.renderStaff(publicData, '');
assert.equal((main.innerHTML.match(/<th>/g)||[]).length, 3);
assert.ok(main.innerHTML.includes('Сотрудник &lt;тест>'));
assert.ok(main.innerHTML.includes('href="https://crm.example.test/company/personal/user/56/"'));
assert.ok(main.innerHTML.includes('rel="noopener noreferrer"'));
for (const forbidden of ['data-edit=', 'addEmp', '<form', '<th>KPI', '<th>Б24 ID', '<th>Видимость', '<th>Администратор', '<th>Логин', '<th>Пароль']) {
  assert.ok(!main.innerHTML.includes(forbidden), forbidden);
}
assert.ok(!main.innerHTML.includes('id="helpRecipient"'));
context.window.isSecureContext=true;
const staffData = {positions:[], departments:[], employees:[{...publicData.employees[0],login:'test',b24_user_id:56}]};
const debuggerData = {...staffData,mail_setup:[{login:'test',name:'Сотрудник',mailbox:'work@example.org'}]};
context.renderStaff(debuggerData);
assert.ok(main.innerHTML.includes('data-edit="test"'));
assert.ok(!main.innerHTML.includes('id="workmailSetup"'));
context.renderStaff(debuggerData, 'test');
assert.ok(main.innerHTML.includes('id="workmailSetup"'));
assert.ok(main.innerHTML.includes('value="work@example.org"'));
assert.ok(!main.innerHTML.includes('id="empForm"'));
assert.ok(!main.innerHTML.includes('name="employee"'));
state.boot.me.role='manager';
context.renderStaff(staffData, 'test');
assert.ok(!main.innerHTML.includes('id="workmailSetup"'));
context.renderStaff(debuggerData, 'test');
assert.match(main.innerHTML, /id="f_pwd"[\s\S]+?form="workmailSetup" type="email"[\s\S]+?form="workmailSetup" type="password"[\s\S]+?class="absences"/);
assert.equal((main.innerHTML.match(/<th>/g)||[]).length, 9);
assert.ok(main.innerHTML.includes('id="addEmp"'));
assert.ok(main.innerHTML.includes('id="helpRecipient"'));
assert.ok(main.innerHTML.includes('data-edit="test"'));
assert.ok(main.innerHTML.includes('>56</a>'));
assert.ok(html.includes('${crmLink(b.me.name, b.me.url)}'));
assert.ok(html.includes('${!PREVIEW ? `<a href="#staff"'));
console.log('Staff directory permissions, profile links and admin columns verified');

async function checkMailRemoval() {
  const owner={login:'test',mailbox:'current@example.org',name:'Сотрудник',revision:'v1'};
  const elements=[{value:'unsaved@example.org'},{value:'unsent'},{hidden:false}];
  [elements.mailbox,elements.appPassword,elements.disconnect]=elements;
  const notice={};
  context.document.getElementById=()=>notice;
  let requests=0;
  context.api=async (url,body)=>{
    requests++;
    assert.equal(url,'/api/staff/workmail');
    assert.deepEqual({...body},{action:'disconnect',login:'test',revision:'v1'});
    return {ok:true};
  };
  context.refreshBoot=()=>{};
  context.bindMailSetup({elements},owner);
  context.window.confirm=()=>false;
  await elements.disconnect.onclick();
  assert.equal(requests,0);
  context.window.confirm=message=>message.includes('current@example.org');
  await elements.disconnect.onclick();
  assert.equal(requests,1);
  assert.equal(owner.mailbox,null);
  assert.equal(elements.mailbox.value,'');
  assert.equal(elements.appPassword.value,'');
  assert.ok(elements.disconnect.hidden);
}
checkMailRemoval().catch(err=>{console.error(err);process.exitCode=1;});
