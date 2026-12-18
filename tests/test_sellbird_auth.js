const assert = require("node:assert/strict");
const {test} = require("node:test");
const fs = require("node:fs");
const vm = require("node:vm");
const script = fs.readFileSync("app/sellbird_auth.js", "utf8");

function panel(fetch) {
  const events = {}, fields = {}, button = {};
  const form = fields["personal-draft"] = {
    addEventListener: (type, fn) => events[type] = fn,
    querySelector: () => button, reset() { this.cleared = true; }
  };
  fields["personal-status"] = {};
  fields["personal-sender"] = {};
  fields["personal-dispatch"] = {addEventListener: form.addEventListener};
  const document = {getElementById: id => fields[id], addEventListener: form.addEventListener,
    documentElement: {style: {}}, hidden: false};
  const location = {pathname: "/sellbird/first/", origin: "http://localhost:18155",
    replace(url) { this.target = url; }};
  const ctx = {URL, Response, FormData: class extends FormData {constructor() { super(); }}, fetch,
    location, document, window: {addEventListener: form.addEventListener}};
  vm.runInNewContext(script, ctx);
  return {ctx, events, fields, form, location, document};
}

test("KPI signals a successful account change without storing account data", async () => {
  const html = fs.readFileSync("web/index.html", "utf8");
  const changes = [];
  const ctx = {AbortController, setTimeout, clearTimeout, PREVIEW: null,
    fetch: async () => Response.json({ok:true}),
    localStorage: {setItem: (key, value) => changes.push([key, value])}};
  vm.runInNewContext(html.slice(html.indexOf("  async function api("), html.indexOf("  function previewApi(")), ctx);
  await ctx.api("/api/login", {login: "first"});
  await ctx.api("/api/bootstrap");
  await ctx.api("/api/logout", {});
  assert.deepEqual(changes.map(c => c[0]), ["kpi-session-changed", "kpi-session-changed"]);
  for (const [,value] of changes) assert.match(value, /^\d+$/);
  ctx.fetch = async () => Response.json({error: "ошибка"}, {status: 401});
  await assert.rejects(ctx.api("/api/login", {}));
  assert.equal(changes.length, 2);
});

test("logout or login in another tab hides the old workspace immediately", () => {
  const {events, document, location} = panel();
  events.storage?.({key: "sellbird-theme"});
  assert.equal(location.target, undefined);
  events.storage?.({key: "kpi-session-changed"});
  assert.equal(document.documentElement.style.visibility, "hidden");
  assert.equal(location.target, "/");
});

test("a resumed tab checks its original workspace before showing personal data", async () => {
  const {events, document, location} = panel(async () => Response.json({code:"kpi_session_changed"}, {status:403}));
  document.hidden = true;
  await events.visibilitychange?.();
  assert.equal(document.documentElement.style.visibility, "hidden");
  document.hidden = false;
  await events.visibilitychange();
  assert.equal(document.documentElement.style.visibility, "hidden");
  assert.equal(location.target, "/");
});

test("only KPI session refusals close the workspace, mailbox restrictions do not", async () => {
  const {ctx, location} = panel(async () => Response.json({error:"Нет доступа к почте"}, {status:403}));
  assert.equal((await ctx.authFetch("/api/personal/inbox")).status, 403);
  assert.equal(location.target, undefined);
  ctx.fetch = async () => Response.json({code:"kpi_session_changed"}, {status:403});
  await assert.rejects(ctx.authFetch("/api/outbox"));
  assert.equal(location.target, "/");
});

test("the draft form clears only upon confirmed creation and preserves new input", async () => {
  const {ctx, events, fields, form} = panel(async () => Response.json({address:"first@example.test"}));
  events.DOMContentLoaded();
  const submit = () => events.submit({preventDefault() {}});
  ctx.fetch = async () => Response.json({success:true, id:null});
  await submit();
  assert.ok(!form.cleared);
  ctx.fetch = async () => { throw new TypeError("Failed to fetch"); };
  await submit();
  assert.match(fields["personal-status"].textContent, /проверьте/i);
  ctx.fetch = async () => Response.json({success:true, id:"item-a"});
  await submit();
  assert.ok(form.cleared);
  assert.match(fields["personal-status"].textContent, /сохранён/);
  events.input();
  assert.equal(fields["personal-status"].textContent, "");
  const saving = submit();
  events.input();
  form.cleared = false;
  await saving;
  assert.ok(!form.cleared);
});

test("a failed refresh preserves both the save receipt and any newer changes", async () => {
  const {ctx, events, fields, form} = panel(async () => Response.json({address:"first@example.test"}));
  events.DOMContentLoaded();
  ctx.fetch = async () => Response.json({success:true, id:"draft-b"});
  ctx.loadOutbox = async () => { throw new Error("offline"); };
  await events.submit({preventDefault() {}});
  assert.ok(form.cleared);
  assert.match(fields["personal-status"].textContent, /сохранён.*обновить/i);
  assert.doesNotMatch(fields["personal-status"].textContent, /повтор/i);
  form.cleared = false;
  const pending = events.submit({preventDefault() {}});
  events.input();
  await pending;
  assert.ok(!form.cleared);
  assert.match(fields["personal-status"].textContent, /сохранена.*правки.*обновить/i);
  ctx.loadOutbox = async () => { events.input(); throw new Error("offline"); };
  await events.submit({preventDefault() {}});
  assert.match(fields["personal-status"].textContent, /сохранена.*правки.*обновить/i);
  ctx.loadOutbox = async () => false;
  await events.submit({preventDefault() {}});
  assert.match(fields["personal-status"].textContent, /сохранён.*обновить/i);
});

function editor() {
  const {ctx, fields} = panel(async () => Response.json({success:true}));
  ctx.document.querySelector = () => null;
  fields["desk-subject"] = {value:"Тема"};
  fields["desk-body"] = {value:"Текст"};
  Object.assign(ctx, {
    _desk: {editing:"a", unsaved:null, items:[{id:"a"}]},
    setupSteps() {}, renderDraft() {}, renderAgentChip() {}, needsItems() {}, paintDesk() {},
    deskKeep() { ctx._desk.unsaved = {subject:fields["desk-subject"].value, body:fields["desk-body"].value}; },
    showToast(message) { ctx.message = message; },
    async loadOutbox() { ctx.refreshed = true; }
  });
  vm.runInNewContext(fs.readFileSync("app/sellbird_summary.js", "utf8"), ctx);
  return {ctx, fields};
}

test("editing during an outbox save keeps the new revision and sends the old one only once", async () => {
  const {ctx, fields} = editor();
  const writes = [];
  ctx.fetch = async (url, opts) => {
    writes.push([url.pathname, JSON.parse(opts.body)]);
    return Response.json({success:true});
  };
  const saving = ctx.deskSave("a");
  fields["desk-body"].value = "Правки";
  ctx.deskKeep();
  await ctx.deskSave("a");
  await saving;
  assert.deepEqual(writes, [["/sellbird/first/api/outbox/a/edit", {subject:"Тема", body:"Текст"}]]);
  assert.equal(ctx._desk.unsaved.body, "Правки");
  assert.equal(ctx._desk.items[0].body, "Текст");
  assert.equal(ctx._desk.editing, "a");
  assert.ok(!ctx.refreshed);
  assert.match(ctx.message, /правки/i);
});

test("the edit button becomes usable again after a lost response", async () => {
  const {ctx} = editor();
  const button = {};
  ctx.document.querySelector = () => button;
  ctx.fetch = async () => { throw new Error("offline"); };
  const saving = ctx.deskSave("a");
  assert.ok(button.disabled);
  await saving;
  assert.equal(button.disabled, false);
  assert.equal(ctx._desk.unsaved.body, "Текст");
  assert.match(ctx.message, /проверьте/i);
});

test("a late save cannot close a different editor or a reopened draft", async () => {
  for (const id of ["b", "a"]) {
    const {ctx} = editor();
    const saving = ctx.deskSave("a");
    ctx._desk.editing = id;
    ctx._desk.unsaved = null;
    await saving;
    assert.equal(ctx._desk.editing, id);
    assert.equal(ctx._desk.items[0].body, "Текст");
    assert.ok(!ctx.refreshed);
  }
});

test("a second draft can save before the first answer arrives", async () => {
  const {ctx, fields} = editor();
  ctx._desk.items.push({id:"b"});
  let resolveFirst;
  const first = new Promise(resolve => resolveFirst = resolve);
  ctx.fetch = url => url.pathname.endsWith("/a/edit") ? first : Response.json({success:true});
  const pending = ctx.deskSave("a");
  ctx._desk.editing = "b";
  fields["desk-body"].value = "Второе письмо";
  await ctx.deskSave("b");
  assert.equal(ctx._desk.items[1].body, "Второе письмо");
  assert.equal(ctx._desk.editing, null);
  resolveFirst(Response.json({success:true}));
  await pending;
  assert.equal(ctx._desk.items[0].body, "Текст");
  assert.ok(!ctx.refreshed);
});

test("a partial outbox response cannot evict the open editor", () => {
  const {ctx} = editor();
  ctx.deskKeep();
  assert.equal(ctx.kpiUpdateDeskItems([{id:"b"}]), false);
  assert.deepEqual(ctx._desk.items, [{id:"a"}]);
  assert.equal(ctx._desk.unsaved.body, "Текст");
  assert.equal(ctx.kpiUpdateDeskItems([{id:"a", subject:"Обновлено"}]), true);
  assert.equal(ctx._desk.items[0].subject, "Обновлено");
  ctx._desk.editing = null;
  assert.equal(ctx.kpiUpdateDeskItems([]), true);
  assert.equal(ctx._desk.items.length, 0);
});

test("failed edits keep their text and retry updates the card without reloading the outbox", async () => {
  const {ctx} = editor();
  ctx.fetch = async () => Response.json({success:false, message:"Проверьте тему"}, {status:400});
  await ctx.deskSave("a");
  assert.equal(ctx._desk.editing, "a");
  assert.equal(ctx._desk.unsaved.body, "Текст");
  assert.match(ctx.message, /тему/);
  ctx.fetch = async () => Response.json({success:true});
  await ctx.deskSave("a");
  assert.equal(ctx._desk.editing, null);
  assert.equal(ctx._desk.items[0].body, "Текст");
  assert.ok(!ctx.refreshed);
  assert.match(ctx.message, /сохранено/i);
});

test("the refused draft names the punctuation problem while keeping the entered text", async () => {
  const {ctx, events, fields, form} = panel(async () => Response.json({address:"first@example.test"}));
  events.DOMContentLoaded();
  ctx.fetch = async () => Response.json({success:false,
    message:"The sender would hold this: the email has an exclamation mark"}, {status:400});
  await events.submit({preventDefault() {}});
  assert.ok(!form.cleared);
  assert.match(fields["personal-status"].textContent, /восклицательный знак/);
});

test("managed leads and draft-only views do not suggest a sample mailbox or approval", () => {
  const answers = [];
  const counts = {};
  const ctx = {setAnswer: (...args) => answers.push(args), toneBadge: (_, title) => title,
    navCount: (id, value) => counts[id] = value,
    document: {getElementById: id => id === "kpi-drafts-only" ? {} : null},
    setupSteps: data => data.checks, renderDraft: () => "", renderAgentChip() {}, needsItems: data => data.items,
    inboundStepsHtml: data => data.inbox_address, approvable: () => 1};
  vm.runInNewContext(fs.readFileSync("app/sellbird_summary.js", "utf8"), ctx);
  assert.doesNotMatch(ctx.inboundStepsHtml({inbox_address: "sample@example.test"}), /sample@example.test/);
  ctx.outboxAnswer(1);
  assert.match(answers[0][2], /Отправка отключена/);
  assert.equal(ctx.approvable(), 0);
  assert.equal(counts["nav-outbound"], 1);
  assert.equal(ctx.needsItems({items:[{title:"3 emails waiting for approval"}]}).length, 0);
});

test("the queue describes a pending decision without attributing manual letters to Codex", () => {
  const answers = [];
  const ctx = {setAnswer: (...args) => answers.push(args), toneBadge: (_, title) => title,
    document: {getElementById: () => null},
    setupSteps: data => data.checks, renderDraft: () => "", renderAgentChip() {}, needsItems: data => data.items};
  vm.runInNewContext(fs.readFileSync("app/sellbird_summary.js", "utf8"), ctx);
  for (const n of [1, 5, 21]) {
    ctx.outboxAnswer?.(n);
    assert.match(answers.at(-1)?.[1] || "", new RegExp("согласовани.+?" + n, "i"));
    assert.doesNotMatch(answers.at(-1)[2], /Codex|написал|подготовил/);
  }
  const checks = [{label:"Add your keys"}, {label:"Connect your email"}, {id:"signals", label:"Choose signals"}];
  const steps = ctx.setupSteps({checks});
  assert.ok(steps.some(s => s.id === "signals"));
  assert.ok(steps.every(s => !checks.slice(0, 2).some(c => c.label === s.label)));
  const items = ctx.needsItems({items: [{title: "1 email waiting for approval"}, {title: "7 emails waiting for approval"}]});
  assert.match(items[0].title, /согласовании.+1/);
  assert.match(items[1].title, /согласовании.+7/);
  const [profile] = ctx.setupSteps({checks:[{label:"Your company",
    help:"What you sell and who you sell to. Fill in Your company, or ask your agent to train Sellbird on your website."}]});
  assert.match(profile.help, /компании/);
  ctx.kpiContactsAnswer(21, 7, 0);
  assert.match(answers.at(-1)[2], /21.*7.*нет/);
  ctx.kpiCalendarAnswer("week", 0, 3, 12);
  assert.match(answers.at(-1)[2], /недел.*0.*3.*12/);
});

test("a queue refusal cannot be reported as a successful check", async () => {
  const {ctx, events, fields} = panel(async () => Response.json({address:"first@example.test"}));
  events.DOMContentLoaded();
  ctx.loadOutbox = async () => {};
  ctx.fetch = async () => Response.json({success:false, message:"Очередь недоступна"});
  await events.click();
  assert.equal(fields["personal-status"].textContent, "Очередь недоступна");
});

async function writer(reply) {
  const calls = [];
  const env = panel(async (url, opts) => {
    if (url.pathname.endsWith("/personal/codex")) return Response.json({configured:true});
    calls.push({path:url.pathname, opts});
    return reply();
  });
  const {fields, form, ctx} = env;
  for (const id of ["codex-box","brief","write","codex-status","proposal","proposed-title","proposed-text","apply","cancel"]) {
    fields["kpi-" + id] = {dataset:{}, hidden:true, value:"", addEventListener(type, fn) { this[type] = fn; }};
  }
  ctx.Event = Event;
  ctx.confirm = () => true;
  form.elements = {
    to:{value:"someone@example.test"}, subject:{value:"Моя тема"},
    body:{value:"Мой текст", dispatchEvent(event) {this.changed = event.type;}}
  };
  ctx.bindSellbirdWriter(form);
  await new Promise(resolve => setImmediate(resolve));
  return {...env, calls};
}

test("Codex only receives a brief and requires an explicit action to replace a draft", async () => {
  const {ctx, fields, form, calls} = await writer(() => Response.json({subject:"Новая тема",body:"<i>Текст</i>"}));
  assert.equal(fields["kpi-codex-box"].dataset.connection, "connected");
  fields["kpi-brief"].value = "Уточнить сроки";
  await fields["kpi-write"].click();
  assert.equal(calls.length, 1);
  assert.equal(calls[0].path, "/sellbird/first/api/personal/suggest");
  assert.deepEqual(JSON.parse(calls[0].opts.body), {brief:"Уточнить сроки"});
  assert.equal(fields["kpi-proposal"].hidden, false);
  assert.equal(fields["kpi-proposed-text"].textContent, "<i>Текст</i>");
  assert.equal(form.elements.subject.value, "Моя тема");
  ctx.confirm = () => false;
  fields["kpi-apply"].click();
  assert.equal(form.elements.body.value, "Мой текст");
  ctx.confirm = () => true;
  fields["kpi-apply"].click();
  assert.equal(form.elements.body.value, "<i>Текст</i>");
  assert.equal(form.elements.body.changed, "input");
  assert.equal(form.elements.subject.value, "Новая тема");
  assert.equal(form.elements.to.value, "someone@example.test");
  assert.equal(fields["kpi-proposal"].hidden, true);
  assert.equal(calls.length, 1);
});

test("a stale Codex response never reappears after a reset or workspace change", async () => {
  for (const reason of ["reset","account"]) {
    let finish;
    const pending = new Promise(resolve => {finish = resolve;});
    const {events, fields, form} = await writer(() => pending);
    fields["kpi-brief"].value = "Уточнить сроки";
    const click = fields["kpi-write"].click();
    if (reason === "reset") events.reset();
    else events.storage({key:"kpi-session-changed"});
    finish(Response.json({subject:"Old",body:"Previous session"}));
    await click;
    assert.equal(fields["kpi-proposal"].hidden, true);
    assert.equal(form.elements.subject.value, "Моя тема");
  }
});

test("personal account status describes generation even when personal MCP is disconnected", async () => {
  const {ctx, fields} = panel(async () => Response.json({}));
  const lbl = {};
  fields["agent-chip"] = {querySelector:() => lbl, setAttribute() {}};
  fields["kpi-drafts-only"] = {};
  fields["kpi-codex-box"] = {dataset:{connection:"connected"}};
  Object.assign(ctx, {_report:{chip:"not_connected"}, setupSteps(){}, renderDraft(){}, renderAgentChip(){}, needsItems(){}});
  vm.runInNewContext(fs.readFileSync("app/sellbird_summary.js", "utf8"), ctx);
  ctx.renderAgentChip();
  assert.equal(lbl.textContent,"Codex для писем");
  assert.equal(ctx._report.chip,"not_connected");
  ctx.kpiCodexState("login");
  assert.equal(lbl.textContent,"Codex · нужен вход");
});
