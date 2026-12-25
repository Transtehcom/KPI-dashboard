const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const events = {}, timers = [], frames = [];
let bar;
const parts = new Map();
let main;
const document = {activeElement:null,addEventListener(name,handler) { events[name]=handler; },
  body:{append(el){bar=el;}},
  createElement:()=>({dataset:{},setAttribute(){},remove(){bar=null;},
    querySelector(selector){if(!parts.has(selector))parts.set(selector,{dataset:{}});return parts.get(selector);}}),
  querySelector:()=>null,getElementById:id=>[main,...main.querySelectorAll('*')].find(node=>node.id===id)};
class Node {
  constructor(tag, properties={}) {
    Object.assign(this,{tagName:tag.toUpperCase(),children:[],dataset:{},style:{},id:'',type:'text',value:'',defaultValue:'',
      checked:false,defaultChecked:false,scrollLeft:0,scrollTop:0,isConnected:true,validity:{valid:true},selectionStart:null,
      classList:{contains:()=>false},rectTop:150},properties);
  }
  append(node) { this.children.push(node);node.parentElement=this;return node; }
  get firstElementChild() { return this.children[0]; }
  contains(node) { return this===node || this.children.some(child=>child.contains(node)); }
  hasAttribute(name) { return name.startsWith('data-') && this.dataset[name.slice(5)]!==undefined; }
  getAttribute(name) { return this.dataset[name.slice(5)]; }
  matches(selector) {
    if (selector.includes('input:not(')) return this.tagName==='TEXTAREA' || this.tagName==='INPUT' && !['checkbox','radio','button','submit','hidden'].includes(this.type);
    return selector.split(',').some(part=>{
      if (part==='*') return true;
      if (part.startsWith('input[type=')) return this.tagName==='INPUT' && part===`input[type=${this.type}]`;
      if (part==='[data-entry][data-ref]') return this.dataset.entry!==undefined && this.dataset.ref!==undefined;
      if (part==='[data-kpi-code]') return this.dataset.kpiCode!==undefined;
      const tagAttribute=part.match(/^(\w+)\[data-([^\]]+)\]$/);
      if (tagAttribute) return this.tagName===tagAttribute[1].toUpperCase() && this.hasAttribute('data-'+tagAttribute[2]);
      if (part.startsWith('[data-')) return this.hasAttribute(part.slice(1,-1));
      return part.toUpperCase()===this.tagName;
    });
  }
  closest(selector) { return this.matches(selector)?this:this.parentElement?.closest(selector); }
  querySelectorAll(selector) { return this.children.flatMap(child=>[...(child.matches(selector)?[child]:[]),...child.querySelectorAll(selector)]); }
  getBoundingClientRect() { return {top:this.rectTop,bottom:this.rectTop+30}; }
  focus() { document.activeElement=this; }
  blur() { if (document.activeElement===this) document.activeElement=null; }
  setAttribute(name,value) { this[name]=value; }
  removeAttribute(name) { delete this[name]; }
  setSelectionRange(start,end) { this.selectionStart=start;this.selectionEnd=end; }
  dispatchEvent(event) { event.target=this;events.change(event);if (!event.stopped) this.saved=(this.saved||0)+1; }
}
const context={document,Event:class {constructor(name,options) {Object.assign(this,{name,...options});}stopImmediatePropagation() {this.stopped=true;}},
  queueMicrotask,Promise,setTimeout:fn=>timers.push(fn),requestAnimationFrame:fn=>frames.push(fn),
  window:{scrollX:0,scrollY:400,scrollTo(position) {this.position=position;}}};
vm.createContext(context);
vm.runInContext(fs.readFileSync('web/assets/view-state.js','utf8'),context);
const ui=context.DashboardUI;
const change = input => {const event=new context.Event('change',{});event.target=input;events.change(event);return event;};
(async()=>{
  const date=new Node('input',{type:'date',value:'2026-11-12',defaultValue:'2026-11-10',dataset:{entry:'',field:'due_date'}});
  document.activeElement=date;
  assert.equal(change(date).stopped,true,'native changes while typing must not reach save handlers');
  date.validity.valid=false;date.value='';
  events.focusout({target:date});document.activeElement=null;await Promise.resolve();
  assert.equal(date.saved,undefined,'an incomplete date must never clear the saved value');
  date.validity.valid=true;date.value='2026-11-25';document.activeElement=date;change(date);
  events.focusout({target:date});document.activeElement=null;await Promise.resolve();
  assert.equal(date.saved,undefined,'leaving a date field must never submit it');
  assert.ok(bar,'a fixed confirmation bar is visible');
  assert.equal(ui.busy(),true,'a background repaint must wait for the pending date');
  ui.cancelDates();
  assert.equal(date.value,'2026-11-10');
  assert.equal(date.saved,undefined);
  assert.equal(ui.busy(),false);
  date.value='2026-11-25';events.input({target:date});change(date);
  assert.ok(ui.applyDates(date));
  assert.equal(date.saved,1,'the button submits exactly once');
  ui.saved(date,date.value);
  events.focusout({target:date});await Promise.resolve();
  assert.equal(date.saved,1);
  date.value='';document.activeElement=date;change(date);events.focusout({target:date});document.activeElement=null;await Promise.resolve();
  assert.equal(date.saved,1,'clearing is also a draft');
  ui.applyDates(date);assert.equal(date.saved,2,'clearing is confirmed explicitly');
  ui.saved(date,date.value);
  date.value='0002-01-01';events.input({target:date});ui.applyDates(date);
  assert.equal(date.saved,2,'an incomplete year cannot be saved');
  ui.cancelDates();
  const from = new Node('input',{type:'date',value:'2026-11-01',defaultValue:'2026-11-01'});
  const to = new Node('input',{type:'date',value:'2026-11-25',defaultValue:'2026-11-25'});
  const periods=[];
  ui.bindDates([from,to],()=>periods.push([from.value,to.value]));
  from.value='2026-11-10';events.input({target:from});change(from);
  to.value='2026-11-22';events.input({target:to});change(to);
  assert.equal(periods.length,0);
  ui.applyDates(to);
  assert.deepEqual(periods,[['2026-11-10','2026-11-22']]);
  assert.equal(ui.applyDates(to),false);
  from.value='2026-11-03';events.input({target:from});
  events.keydown({target:from,key:'Escape',preventDefault(){},stopPropagation(){}});
  assert.equal(from.value,'2026-11-10','cancel restores the last applied period');
  from.value='2026-11-08';events.input({target:from});document.activeElement=from;
  events.keydown({target:from,key:'Enter',preventDefault(){},stopPropagation(){}});
  assert.equal(periods.length,2);
  assert.equal(document.activeElement,null,'a successful keyboard commit must not block repaint');
  // Wire the real header handler to the same controller used by day and range fields.
  const html=fs.readFileSync('web/index.html','utf8');
  const picker=new Node('select',{type:'select-one',id:'month',value:'2026-12',options:[
    {value:'2026-12',textContent:'Декабрь 2026',defaultSelected:true},
    {value:'2026-11',textContent:'Ноябрь 2026',defaultSelected:false},
    {value:'2026-10',textContent:'Октябрь 2026',defaultSelected:false}]});
  delete picker.defaultValue;
  Object.defineProperty(picker,'selectedOptions',{get:()=>picker.options.filter(o=>o.value===picker.value)});
  const loads=[];
  main=new Node('header');main.append(picker);
  context.state={month:'2026-12',view:'team'};
  context.PREVIEW=null;
  context.load=()=>loads.push(context.state.month);
  const a=html.indexOf('  function selectKpiMonth(');
  vm.runInContext(html.slice(a,html.indexOf('  function annualTrend(',a)),context);
  context.bindKpiMonth(picker);
  const choose=m=>{picker.value=m;events.input({target:picker});assert.equal(change(picker).stopped,true);};
  choose('2026-11');
  assert.equal(parts.get('[data-date-value]').textContent,'Ноябрь 2026');
  assert.equal(parts.get('[data-when]').textContent,'Период');
  assert.equal(parts.get('[data-apply-date]').textContent,'Применить');
  events.focusout({target:picker});await Promise.resolve();
  assert.equal(context.state.month,'2026-12');
  assert.equal(loads.length,0);
  parts.get('[data-cancel-date]').onclick();
  assert.equal(picker.value,'2026-12');
  assert.equal(ui.pendingDate(picker),false);
  choose('2026-11');choose('2026-12');
  assert.equal(bar,null,'choosing the initial month dismisses the bar');
  choose('2026-10');choose('2026-11');
  parts.get('[data-apply-date]').onclick();
  assert.deepEqual(loads,['2026-11']);
  assert.equal(context.state.month,'2026-11');
  choose('2026-12');ui.cancelDates(picker);
  assert.equal(picker.value,'2026-11','cancel uses the most recently confirmed month');
  choose('2026-12');context.selectKpiMonth('2026-10');
  assert.equal(bar,null,'a chart navigation supersedes a pending header choice');
  choose('2026-12');ui.cancelDates(picker);
  assert.equal(picker.value,'2026-10');
  assert.deepEqual(loads,['2026-11','2026-10']);
  choose('2026-12');context.selectKpiMonth('2026-10');
  assert.equal(picker.value,'2026-10');
  assert.equal(bar,null);
  assert.equal(loads.length,2);
  const manual = new Node('input',{type:'date',value:'2026-12-01',form:{}});
  assert.ok(!change(manual).stopped,'explicitly submitted forms keep their existing button');
  const amount=new Node('input',{type:'number',value:'32'});
  document.activeElement=amount;change(amount);document.activeElement=null;events.focusout({target:amount});await Promise.resolve();
  assert.equal(amount.saved,1,'non-date field behaviour is unchanged');
  const detached=new Node('input',{type:'date',value:'2026-12-02',dataset:{f:'plan'}});
  events.input({target:detached});detached.isConnected=false;
  assert.equal(ui.busy(),false);assert.equal(ui.applyDates(detached),false);
  assert.equal(detached.saved,undefined);
  const actions=[], finishes=[];
  const first=ui.save(()=>new Promise(resolve=>{actions.push('first');finishes.push(resolve);}), 'same-field');
  const second=ui.save(()=>{actions.push('second');}, 'same-field');
  await Promise.resolve();await Promise.resolve();
  assert.deepEqual(actions,['first'],'rapid writes to one field are serialized');
  let painted=false;const refresh=ui.whenIdle(()=>painted=true);
  assert.equal(painted,false,'report painting waits for pending writes');
  finishes[0]();await first;await second;
  assert.deepEqual(actions,['first','second']);
  timers.shift()();await refresh;assert.equal(painted,true);
  const build = () => {
    const root=new Node('main',{id:'main',dataset:{uiView:'employee'}});
    const card=root.append(new Node('article',{id:'kpi-delivery',dataset:{kpiCode:'delivery'}}));
    const details=card.append(new Node('details',{open:false}));
    const table=details.append(new Node('div'));
    const input=table.append(new Node('input',{dataset:{entry:'',table:'orders',ref:'order-1',field:'date'},type:'text',value:'server',defaultValue:'server'}));
    return {root,card,details,table,input};
  };
  const old=build();main=old.root;document.activeElement=old.input;
  old.input.value='unfinished draft';old.input.selectionStart=3;old.input.selectionEnd=7;
  old.details.open=true;old.table.scrollLeft=130;old.table.scrollTop=80;
  const restore=ui.keepView(main,'employee');
  const next=build();main.children=next.root.children;next.card.parentElement=main;next.input.rectTop=170;
  restore();
  assert.equal(next.input.value,'unfinished draft');
  assert.equal(document.activeElement,next.input,'focus follows the same field identity');
  assert.equal(next.input.selectionStart,3);assert.equal(next.input.selectionEnd,7);
  assert.equal(next.details.open,true);assert.equal(next.table.scrollLeft,130);assert.equal(next.table.scrollTop,80);
  assert.equal(context.window.position.top,420,'scroll follows the edited field when preceding content changes height');
  assert.equal(main.dataset.uiRefresh,'','report updates suppress entry animations');
  next.input.value='';ui.saved(next.input,'',false);
  const restoreSource=ui.keepView(main,'employee');
  const source=build();main.children=source.root.children;source.card.parentElement=main;
  restoreSource();
  assert.equal(source.input.value,'server','clearing a saved override restores the latest source value');
  const sales=(id,path='/api/sales-object')=>{
    const root=new Node('main',{id:'main',dataset:{uiView:'sales'}});
    const row=root.append(new Node('table',{dataset:{path}})).append(new Node('tr',{dataset:{id}}));
    const input=row.append(new Node('input',{dataset:{f:'client'},value:'server',defaultValue:'server'}));
    return {root,input};
  };
  const rowA=sales('A');main=rowA.root;rowA.input.value='A draft';document.activeElement=rowA.input;
  const restorePage=ui.keepView(main,'sales');
  const rowB=sales('B');main.children=rowB.root.children;main.firstElementChild.parentElement=main;
  restorePage();assert.equal(rowB.input.value,'server','a paged-out sales draft cannot overwrite another record');
  const sameId=sales('A','/api/sales-action');main=rowA.root;main.children=sameId.root.children;main.firstElementChild.parentElement=main;
  restorePage();assert.equal(sameId.input.value,'server','object and action IDs have separate namespaces');
  console.log('Completed date commits, write ordering, drafts, focus, disclosures and scroll preservation: OK');
})().catch(error=>{console.error(error);process.exitCode=1;});
