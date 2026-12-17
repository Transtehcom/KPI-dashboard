const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const html = fs.readFileSync('web/index.html','utf8');
const kpiSource = html.slice(html.indexOf('  async function load() {'),html.indexOf('  // ---------- графики'));
const viewRequestSource = html.slice(html.indexOf('  function viewRequest()'),html.indexOf('  async function load() {'));
const moneySource = html.slice(html.indexOf('  async function loadMoney()'),html.indexOf('  function renderMoney('));
const callsSource = html.slice(html.indexOf('  async function loadCalls() {'),html.indexOf('  function renderCalls('));
async function accountChange() {
  const events={},pending=[],revoked=[],root={},control={addEventListener(){}};
  const dialog={open:true,close(){this.open=false;},remove(){this.removed=true;}};
  const drawer={remove(){this.removed=true;}};
  const context={window:{addEventListener:(key,fn)=>events[key]=fn},AbortController,
    document:{addEventListener(){},getElementById:id=>id==='root'?root:control,
      querySelectorAll:selector=>selector.includes('dialog')?[dialog]:selector.includes('.drawer')?[drawer]:[]},
    location:{hash:'#home'},URL:{revokeObjectURL:url=>revoked.push(url)},setTimeout:()=>0,clearTimeout(){},
    fetch:(path,opts)=>new Promise(resolve=>pending.push({path,resolve,signal:opts.signal}))};
  const script=html.slice(html.indexOf('  const PREVIEW ='),html.lastIndexOf('  start();'));
  vm.runInNewContext(script+'\nthis.getState=()=>state;',context);
  const privateData={boot:{me:{login:'first'}},view:'funnel',fCal:{key:'old'},fData:{},fLogins:['first'],
    cLogin:'first',cDeal:'7',sup:{},gptDrafts:{1:'secret'},gptPreviewUrls:{1:'blob:private'}};
  Object.assign(context.getState(),privateData);
  let resolveBody;
  const slow=context.api('/api/calendar'), old401=context.api('/api/employee');
  let queued;
  context.DashboardUI={save:operation=>new Promise((resolve,reject)=>{queued=()=>operation().then(resolve,reject);})};
  const saving=context.api('/api/money',{id:1},'money|1');
  assert.equal(pending.length,2,'a queued write waits for its turn');
  pending[0].resolve({ok:true,status:200,json:()=>new Promise(resolve=>resolveBody=resolve)});
  await new Promise(resolve=>setImmediate(resolve));
  events.storage?.({key:'theme'});
  assert.equal(context.getState().view,'funnel');
  events.storage?.({key:'kpi-session-changed'});
  assert.equal(context.getState().boot,null,'account switch must clear the old account immediately');
  for (const key of ['fCal','fData','fLogins','cLogin','cDeal','sup','gptDrafts']) assert.equal(context.getState()[key],undefined,key);
  assert.equal(dialog.open,false);
  assert.ok(drawer.removed);
  assert.deepEqual(revoked,['blob:private']);
  assert.ok(pending[1].signal.aborted);
  const second={me:{login:'second'}};
  context.getState().boot=second;
  const notice={hidden:true};
  context.document.querySelector=()=>notice;
  queued();
  await assert.rejects(saving,/auth/);
  await saving.catch(error=>context.toast(error.message));
  assert.ok(notice.hidden,'the stale authentication error must not appear over the new account');
  context.toast('Не удалось сохранить данные');
  assert.equal(notice.textContent,'Не удалось сохранить данные');
  assert.equal(pending.length,2,'queued edits must never run as another employee');
  resolveBody({secret:'old calendar'});
  pending[1].resolve({status:401});
  await Promise.all([assert.rejects(slow,/auth/),assert.rejects(old401,/auth/)]);
  assert.equal(context.getState().boot,second,'stale 401 cannot sign out a new user');
  const expired=context.api('/api/staff');
  pending.at(-1).resolve({status:401});
  await assert.rejects(expired,/auth/);
  assert.equal(context.getState().boot,null);
  assert.match(root.innerHTML,/id="loginForm"/);
  Object.assign(context.getState(),{boot:second,cDeal:'9'});
  const signOut=context.logout();
  pending.at(-1).resolve({ok:true,status:200,json:async()=>({ok:true})});
  await signOut;
  assert.equal(context.getState().cDeal,undefined);
  const stale=context.api('/api/bootstrap');
  const pendingBootstrap=pending.at(-1);
  const login=context.api('/api/login',{login:'second'});
  pending.at(-1).resolve({ok:true,status:200,json:async()=>({ok:true})});
  await login;
  context.getState().boot=second;
  pendingBootstrap.resolve({status:401});
  await assert.rejects(stale,/auth/);
  assert.equal(context.getState().boot,second,'a successful login invalidates requests from the sign-in screen');
}
async function closedHelp() {
  const fields={textarea:{value:'Первый сотрудник'},input:{files:[{type:'image/png',size:3}]},'.help-previews':{append(){}}};
  const form={elements:[],querySelector:key=>fields[key]||{}};
  const dialog={setAttribute(){},querySelector:()=>form,showModal(){this.open=true;},close(){if(this.open){this.open=false;this.onclose();}},remove(){}};
  let open,reader;
  const sent=[],revoked=[];
  const ctx={document:{addEventListener:(_,fn)=>open=fn,body:{appendChild(){}},
      createElement:tag=>tag==='dialog'?dialog:{append(){}}},
    URL:{createObjectURL:()=>'blob:shot',revokeObjectURL:url=>revoked.push(url)},crypto:{getRandomValues:a=>a},
    FileReader:class {readAsDataURL(){reader=this;}},api:async(path)=>sent.push(path),toast(){}};
  vm.runInNewContext(html.slice(html.indexOf('  // ---------- методика'),html.indexOf('  function kpiRulesButton(')),ctx);
  open({target:{closest:()=>true}});
  fields.input.onchange();
  const submit=form.onsubmit({preventDefault(){}});
  dialog.close();
  reader.result='data:image/png;base64,AAAA';
  reader.onload();
  await submit;
  assert.deepEqual(revoked,['blob:shot']);
  assert.deepEqual(sent,[],'a screenshot still being read at logout must not be sent in a new session');
}
function fixture(source,view) {
  const pending=[], painted=[], sides=[];
  const main={innerHTML:''};
  const state={view,login:'tender',month:'2026-11',boot:{me:{role:'employee'},current_month:'2026-11',employees:[{login:'tender',position:'tender'}]}};
  const context={state,PREVIEW:null,METRICS:{},sideCache:{},loadGeneration:0,callsGeneration:0,homeTimer:null,
    document:{getElementById:()=>main},api:url=>new Promise((resolve,reject)=>pending.push({url,resolve,reject})),
    esc:x=>{throw new Error('unexpected loader error: '+x);},
    renderEmp:d=>painted.push(d),renderFunnel:d=>painted.push(d),renderCalls:d=>painted.push(d),
    renderSide:d=>sides.push(d),
    clearTimeout:()=>{},moneyTimer:null,setTimeout:()=>0,renderMoney:d=>painted.push(d),loadError:e=>e.message,viewRequestSource,gptReleasePreviews:()=>{},
    periodRange:()=>['2026-11-01','2026-11-30'],funnelPeriod:()=>['',''],
    encodeURIComponent,loadCalls:()=>{},loadWorkload:()=>{},loadMoney:()=>{},loadSuppliers:()=>{},loadMetrics:()=>{}};
  vm.runInNewContext(viewRequestSource+source+'\nthis.run='+(source===callsSource?'loadCalls':source===moneySource?'loadMoney':'load')+';',context);
  return {state,pending,painted,sides,run:context.run};
}
(async()=>{
  await Promise.all([accountChange(),closedHelp()]);
  for (const mode of ['date','fact']) {
    for (const selection of [[],['tagged'],['kpi','bpla','epc']]) {
      const f=fixture(kpiSource,'funnel');
      f.state.fMode=mode;
      f.state.fDirections=selection;
      const request=f.run();
      assert.equal(f.pending.length,2);
      for (const pending of f.pending) {
        const query=new URL(pending.url,'http://localhost').searchParams;
        assert.equal(query.get('directions'),selection.join(',')||'all');
        assert.equal(query.get('mode'),mode);
        pending.resolve({});
      }
      await request;
    }
  }
  for (const [source,view] of [[kpiSource,'emp'],[kpiSource,'funnel'],[callsSource,'calls'],[moneySource,'money']]) {
    const f=fixture(source,view), request=f.run();
    f.state.view=view==='calls'?'emp':'calls';
    f.pending.forEach(p=>p.resolve({old:true}));await request;
    assert.equal(f.painted.length,0,'late '+view+' response must not replace the active tab');
  }
  const f=fixture(callsSource,'calls'),old=f.run();
  f.state.cDeal='7';const latest=f.run();
  f.pending[1].resolve({latest:true});await latest;
  f.pending[0].resolve({old:true});await old;
  assert.equal(f.painted.length,1,'older call filters cannot overwrite newer results');
  assert.equal(f.painted[0].latest,true);
  const quiet=fixture(kpiSource,'emp');
  quiet.state.quietLoad=true;
  const quietRequest=quiet.run();
  assert.equal(quiet.pending.length,1);
  assert.equal(quiet.painted.length,0);
  quiet.pending[0].resolve({updated:true});await quietRequest;
  assert.equal(quiet.painted[0].updated,true);
  const saved=fixture(moneySource,'money');
  saved.state.view='calls';
  await saved.run();
  assert.equal(saved.pending.length,0,'a completed Money save cannot reload Money over another tab');
  const manager=fixture(kpiSource,'emp');
  manager.state.boot.me.role='manager';
  const card=manager.run();
  const employee=manager.pending.find(p=>p.url.startsWith('/api/employee?'));
  assert.ok(employee,'employee request must start without waiting for the team overview');
  employee.resolve({employee:true});
  await card;
  assert.equal(manager.painted[0].employee,true,'employee card renders while overview is pending');
  manager.state.view='calls';
  const overview=manager.pending.find(p=>p.url.startsWith('/api/overview?'));
  assert.ok(overview,'sidebar overview still loads in the background');
  const sideCount=manager.sides.length;
  overview.resolve({groups:[]});
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(manager.sides.length,sideCount,'late sidebar response cannot repaint a different tab');
  console.log('Async navigation rendering: OK');
})().catch(error=>{console.error(error);process.exitCode=1;});
