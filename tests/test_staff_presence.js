const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs'), vm = require('node:vm');

function fixture() {
  const events={},timers=new Map();
  let idx=0;
  const document={hidden:false, addEventListener:(type,fn)=>{events[type]=fn;},querySelector:()=>null};
  const env = vm.createContext({document,window:{addEventListener:(type,fn)=>{events[type]=fn;}},
    setTimeout:fn=>{timers.set(++idx,fn);return idx},clearTimeout:i=>timers.delete(i)});
  vm.runInContext(fs.readFileSync('web/assets/staff-presence.js','utf8'),env);
  return {events,document,timers,ui:env.StaffPresence};
}
test('status shows last visit, sign-in and local office time, with no guesses',()=>{
  const {ui}=fixture();
  const stamp=Date.parse('2026-12-25T06:42Z')/1000;
  const text=ui.label({online:true,last_seen:stamp,last_login:stamp-3600});
  assert.match(text,/В сети/);
  assert.match(text,/11:42/);
  assert.match(text,/10:42/);
  assert.match(ui.label({online:false,last_login:null,last_seen:stamp}),/Не в сети/);
  assert.match(ui.label({online:false,last_login:null,last_seen:null}),/Нет данных/);
  assert.equal(ui.label(null),'—');
});
test('only visible, logged-in screens send heartbeats; a hidden document pauses polling',async()=>{
  const {ui,document,timers,events}=fixture();
  const calls=[];
  await ui.start(async(path,body)=>{calls.push([path,body.staff]);return {ok:true}});
  assert.deepEqual(calls,[['/api/presence',false]]);
  assert.equal(timers.size,1);
  document.hidden=true;
  events.visibilitychange();
  assert.equal(timers.size,0);
  document.hidden=false;
  await events.visibilitychange();
  assert.equal(calls.length,2);
  ui.stop();
  assert.equal(timers.size,0);
  await events.visibilitychange();
  assert.equal(calls.length,2);
});
test('refresh only patches status cells, does not overwrite editors, and removes revoked data',async()=>{
  const {ui,document,events}=fixture();
  const cell={innerHTML:'',dataset:{presence:'abc'}};
  const count={textContent:''};
  const who={presence:{id:'abc',online:false,last_login:null,last_seen:null}};
  const table={isConnected:true,querySelectorAll:()=>[cell],querySelector:()=>count};
  let active=true;
  ui.watch(table,[who],count);
  await ui.start(async(path,body)=>{
    assert.equal(body.staff,true);
    return active?{presence:{abc:{id:'abc',online:true,last_seen:123456,last_login:123455}}}:{ok:true};
  });
  assert.match(cell.innerHTML,/В сети/);
  assert.match(count.textContent,/1/);
  active=false;
  await events.visibilitychange();
  assert.doesNotMatch(cell.innerHTML,/В сети|1970/);
  assert.equal(who.presence,undefined);
  ui.stop();
});
