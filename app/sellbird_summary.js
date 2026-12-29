// Sellbird calls todayAnswer whenever it refreshes the overview.
todayAnswer = async function (data, needs) {
  const report = _report || await loadAgentReport();
  const day = report?.day;
  const waiting = Number(data.stats?.outbox_pending || 0);
  const attention = waiting ? "Писем на согласовании: " + waiting + "."
    : needs ? "Требуют внимания: " + needs + "." : "Всё разобрано.";
  let activity = "Сводка за сутки пока недоступна.";
  if (day) {
    if (day.found || day.written || day.sent) {
      const manual = day.manual_drafts ? " (из них вручную: " + day.manual_drafts + ")" : "";
      activity = "За сутки добавлено контактов: " + day.found + ", создано черновиков: " +
        day.written + manual + ", отправлено писем: " + day.sent + ".";
    } else {
      activity = "За последние сутки новых контактов и писем нет.";
    }
  }
  const date = new Date().toLocaleDateString("ru-RU", {weekday:"long", month:"long", day:"numeric"});
  if (kpiDraftsOnly) return setAnswer("today", "", escHtml(activity), date);
  setAnswer("today", toneBadge(needs ? "warn" : "good", needs ? "Требуют внимания: " + needs : "Всё разобрано"),
    escHtml(activity + " " + attention), date);
};

// Mailbox credentials and delivery permissions belong to the KPI employee.
loadSettings = () => showPersonalSender(document.getElementById("personal-settings"));
openAddInbox = () => goTab("settings");
inboundStepsHtml = () => '<section class="sec" id="inbound-setup"><h2>Рабочий ящик</h2>' +
  '<p class="cal-hint">Ящик назначается в KPI. <a href="#settings">Проверить настройки почты</a></p></section>';
const kpiDraftsOnly = !!document.getElementById("kpi-drafts-only");
if (kpiDraftsOnly) {
  approvable = () => 0;
  sendingModeBanner = () => "";
  loadSetupStatus = () => {};
  setupRailHtml = () => document.getElementById("personal-draft")?.dataset?.delivery
    ? '<p class="cal-hint">Отправка после подтверждения. <a href="#outbox">Открыть исходящие</a></p>'
    : '<p class="cal-hint">Доступны только черновики. <a href="#outbox">Открыть исходящие</a></p>';
}
const originalSetupSteps = setupSteps;
const companyHelp = "What you sell and who you sell to. Fill in Your company, or ask your agent to train Sellbird on your website.";
setupSteps = data => originalSetupSteps(data)?.filter(step =>
  !["Add your keys", "Connect your email", "Add a key for checking addresses", "Warm up your mailbox"].includes(step.label))
  .map(step => step.help === companyHelp ? {...step,
    help: "В профиле компании опишите, что вы продаёте и кто ваши клиенты."} : step);

function kpiContactsAnswer(count, companies, talking) {
  const info = "Контактов: " + count + (companies ? ". Компаний: " + companies : "");
  const activity = talking ? "В работе: " + talking + "." : "Активных диалогов пока нет.";
  setAnswer("prospects", toneBadge("info", count), info + ". " + activity, "Контакты");
}

function kpiCalendarAnswer(view, meetings, scheduled, waiting) {
  const period = view === "week" ? "За неделю" : "За месяц";
  const pending = kpiDraftsOnly ? "Черновиков" : "На согласовании";
  setAnswer("calendar", toneBadge("info", "Встреч: " + meetings),
    period + " встреч: " + meetings + ". Запланировано писем: " + scheduled +
    ". " + pending + ": " + waiting + ".", "Календарь");
}

outboxAnswer = function (pending) {
  if (kpiDraftsOnly) navCount("nav-outbound", pending);
  setAnswer("outbox", kpiDraftsOnly ? toneBadge("info", "Черновиков: " + pending) :
    pending ? toneBadge("warn", "На согласовании: " + pending) : toneBadge("good", "Всё разобрано"),
    kpiDraftsOnly ? "Только черновики. Отправка отключена." :
    pending ? "Проверьте адресата и текст каждого письма перед согласованием." : "Писем на согласовании нет.",
    "Исходящие");
};

const originalNeedsItems = needsItems;
needsItems = data => kpiDraftsOnly ? [] : originalNeedsItems(data).map(item => {
  const pending = /^(\d+) emails? waiting for approval$/.exec(item.title);
  return pending ? {...item, title: "Писем на согласовании: " + pending[1],
    detail: "Проверьте черновики в разделе «Исходящие»."} : item;
});

function kpiWriterLabel() {
  const state = document.getElementById("kpi-codex-box")?.dataset?.connection;
  return {connected:"Codex для писем", login:"Codex · нужен вход", offline:"Codex недоступен"}[state] ||
    "Проверяем Codex…";
}

if (kpiDraftsOnly) {
  loadAgent = function () {
    const body = document.getElementById("agent-body");
    if (!body) return;
    body.innerHTML = '<div class="card" translate="no"><h2 id="kpi-agent-state"></h2>' +
      '<p>Опишите задачу в разделе «Исходящие» и нажмите «Подготовить письмо с Codex».</p>' +
      '<p>В модель уходит только задание. Адрес получателя, личные письма и черновики остаются в вашем кабинете.</p>' +
      '<p>Вы сами решаете, подставить ли предложенные тему и текст. Отправка отключена.</p>' +
      '<a class="btn btn-primary" href="#outbox">Открыть исходящие</a></div>';
    document.getElementById("kpi-agent-state").textContent = kpiWriterLabel();
  };
}

const originalAgentChip = renderAgentChip;
renderAgentChip = function () {
  if (kpiDraftsOnly) {
    const label = kpiWriterLabel();
    const status = document.getElementById("kpi-agent-state");
    if (status) status.textContent = label;
    const chip = document.getElementById("agent-chip");
    if (!chip) return;
    const ready = document.getElementById("kpi-codex-box")?.dataset?.connection === "connected";
    chip.className = "agentchip " + (ready ? "connected" : "not-connected");
    chip.querySelector(".lbl").textContent = label;
    chip.setAttribute("aria-label", label + ". Как подготовить письмо");
    return;
  }
  originalAgentChip();
  const chip = document.getElementById("agent-chip");
  if (!chip || !_report) return;
  const state = {working:"работает", connected:"подключён", off:"отключён", not_connected:"не подключён"};
  const label = agentName() + " " + (state[_report.chip] || "не подключён");
  chip.querySelector(".lbl").textContent = label;
  chip.setAttribute("aria-label", label + ". Открыть настройки агента");
};

// Only change the captions in this card. Preserve the subject, body, names and controls.
const originalDraft = renderDraft;
renderDraft = function (item) {
  const view = document.createElement("template");
  view.innerHTML = originalDraft(item);
  if (kpiDraftsOnly) {
    view.content.querySelectorAll('.draft-acts [onclick^="outboxAct("], .draft-acts [onclick^="askAboutDraft("]')
      .forEach(button => button.remove());
  }
  const to = view.content.querySelector(".draft-to");
  if (to) to.textContent = "Кому: " + item.to_email + (kpiDraftsOnly ? "" : item.kind === "manual" ?
    " · ожидает согласования" : " · запланировано на " + formatDate(item.send_at));
  const note = view.content.querySelector(".agentnote > div");
  if (note && item.kind === "manual") {
    note.textContent = "Черновик создан вручную.";
    const tag = view.content.querySelector(".draft-head .tag:not(.t-bad)");
    if (tag) tag.textContent = "Вручную";
  }
  return view.innerHTML;
};

function kpiUpdateDeskItems(pending) {
  if (_desk.editing && !pending.some(item => item.id === _desk.editing)) return false;
  _desk.items = pending;
  return true;
}

const kpiSavingEdits = new Set();
deskSave = async function (id) {
  if (kpiSavingEdits.has(id) || _desk.editing !== id) return;
  // deskKeep creates a fresh object on every input, including after reopening the same letter.
  deskKeep();
  const submitted = _desk.unsaved;
  const subject = submitted.subject.trim(), body = submitted.body.trim();
  if (!subject || !body) return showToast("Заполните тему и текст письма.", "error");
  const button = document.querySelector('#outbox-desk button[onclick^="deskSave("]');
  if (button) button.disabled = true;
  kpiSavingEdits.add(id);
  try {
    const r = await authFetch("/api/outbox/" + encodeURIComponent(id) + "/edit", {
      method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({subject, body})
    });
    const result = await r.json();
    if (!r.ok || result?.success !== true) {
      if (_desk.editing === id) showToast(kpiDraftError(result), "error");
      return;
    }
    // Editing changes no counts. A list reload can displace an unrelated editor.
    const saved = _desk.items.find(item => item.id === id);
    if (saved) Object.assign(saved, {subject, body});
    if (!_desk.editing) return paintDesk();
    if (_desk.editing !== id || !_desk.unsaved) return;
    if (_desk.unsaved !== submitted) {
      return showToast("Предыдущая версия сохранена. Новые правки остались в форме.", "success");
    }
    _desk.editing = _desk.unsaved = null;
    paintDesk();
    showToast(kpiDraftsOnly ? "Черновик сохранён." : "Письмо сохранено и ожидает согласования.", "success");
  } catch {
    if (_desk.editing === id) showToast("Не удалось получить ответ. Проверьте исходящие перед повтором.", "error");
  } finally {
    kpiSavingEdits.delete(id);
    if (button) button.disabled = false;
  }
};
