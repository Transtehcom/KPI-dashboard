// The same-origin KPI endpoint authorizes the user's cookie and calls Sellbird.
let kpiLeaving = false;
function leaveWorkspace(target = "/") {
  if (kpiLeaving) return;
  kpiLeaving = true;
  document.documentElement.style.visibility = "hidden";
  location.replace(target);
}

window.addEventListener("storage", event => {
  if (event.key === "kpi-session-changed") leaveWorkspace();
});

// Check the original workspace on return, even if storage events are disabled.
async function checkWorkspace() {
  document.documentElement.style.visibility = "hidden";
  if (document.hidden || kpiLeaving) return;
  try {
    const r = await authFetch("/api/personal/account");
    if (!r.ok) return leaveWorkspace();
    if (!document.hidden && !kpiLeaving) document.documentElement.style.visibility = "";
  } catch { leaveWorkspace(); }
}
document.addEventListener("visibilitychange", checkWorkspace);
window.addEventListener("pageshow", event => { if (event.persisted) checkWorkspace(); });

async function authFetch(path, options = {}) {
  const base = location.pathname;
  const url = new URL(base + path.slice(1), location.origin);
  if (!path.startsWith("/api/") || url.origin !== location.origin || !url.pathname.startsWith(base + "api/")) {
    throw new Error("Недопустимый адрес запроса Sellbird.");
  }
  const response = await fetch(url, {...options, mode: "same-origin", credentials: "same-origin",
    cache: "no-store", redirect: "error", referrerPolicy: "same-origin"});
  if (response.status === 401) {
    leaveWorkspace("/#sellbird");
    throw new Error("Войдите в KPI ещё раз.");
  }
  if (response.status === 403 && (await response.clone().json().catch(() => null))?.code === "kpi_session_changed") {
    leaveWorkspace();
    throw new Error("Доступ к кабинету изменился.");
  }
  // The standalone UI treats 503 as an invitation to enter an owner key.
  if (response.status === 503) return new Response(response.body, {status: 502, headers: response.headers});
  return response;
}

async function showPersonalSender(el) {
  if (!el) return;
  try {
    const r = await authFetch("/api/personal/account");
    if (!r.ok) throw new Error();
    const a = await r.json();
    const ownerLabel=document.getElementById("pilot-owner")||document.getElementById("sellbird-owner");
    if (ownerLabel) ownerLabel.textContent=a.name;
    if (document.getElementById("kpi-drafts-only")) {
      el.textContent = el.id === "personal-settings" ? a.name + " · Только черновики. Отправка отключена." : a.name;
      return;
    }
    el.textContent = a.address ?
      "Отправитель: " + a.name + " · " + a.address +
        (a.preview ? " · тестовая доставка. Письма остаются на стенде." : "") :
      "Отправка недоступна. Попросите администратора проверить подключение ящика и разрешение в KPI.";
  } catch { el.textContent = "Не удалось загрузить отправителя."; }
}

function kpiDraftError(result) {
  const reason = result?.message || result?.detail || result?.error;
  if (/^The sender would hold this: the email has an exclamation mark\.?$/.test(reason)) {
    return "Уберите восклицательный знак из письма и сохраните его снова.";
  }
  return reason || "Сохранение не подтверждено. Проверьте исходящие.";
}

async function kpiRefreshOutbox() {
  try { return await loadOutbox() !== false; }
  catch { return false; }
}

// The personal panel reports the writing account independently of the test panel's MCP session.
function kpiCodexState(state) {
  const box = document.getElementById("kpi-codex-box");
  if (!box || kpiLeaving) return;
  box.dataset.connection = state;
  if (typeof renderAgentChip === "function") renderAgentChip();
}

function bindSellbirdWriter(form) {
  const part = id => document.getElementById("kpi-" + id);
  const box = part("codex-box");
  if (!box) return;
  const brief = part("brief"), generate = part("write"), feedback = part("codex-status");
  const proposal = part("proposal"), subject = part("proposed-title"), text = part("proposed-text");
  const clear = () => {
    proposal.hidden = true;
    subject.textContent = "";
    text.textContent = "";
  };
  let turn = 0;
  form.addEventListener("reset", () => {turn++; clear(); feedback.textContent = ""; generate.disabled = false;});
  part("cancel").addEventListener("click", () => {clear(); feedback.textContent = "";});
  part("apply").addEventListener("click", () => {
    if (proposal.hidden || kpiLeaving) return;
    if ((form.elements.subject.value || form.elements.body.value) &&
        !confirm("Заменить введённые тему и текст предложением Codex?")) return;
    form.elements.subject.value = subject.textContent;
    form.elements.body.value = text.textContent;
    form.elements.body.dispatchEvent(new Event("input", {bubbles:true}));
    clear();
    feedback.textContent = "Проверьте письмо и сохраните черновик.";
  });
  const ready = async () => {
    try {
      const r = await authFetch("/api/personal/codex");
      if (!r.ok) throw new Error();
      const data = await r.json();
      if (turn || kpiLeaving) return;
      box.hidden = false;
      kpiCodexState(data.configured ? "connected" : "login");
      feedback.textContent = data.configured ? "Вход в Codex выполнен." :
        "Ожидается вход администратора в Codex для Sellbird.";
    } catch {
      if (!turn) kpiCodexState("offline");
    }
  };
  generate.addEventListener("click", async () => {
    const task = brief.value.trim();
    if (!task) { feedback.textContent = "Опишите, о чём написать."; brief.focus(); return; }
    if (generate.disabled || kpiLeaving) return;
    const run = ++turn;
    clear();
    generate.disabled = true;
    feedback.textContent = "Codex готовит вариант письма…";
    try {
      const response = await authFetch("/api/personal/suggest", {method:"POST",
        headers:{"Content-Type":"application/json"}, body:JSON.stringify({brief:task})});
      const data = await response.json();
      if (kpiLeaving || run !== turn) return;
      if (!response.ok || typeof data.subject !== "string" || typeof data.body !== "string") {
        if (typeof data.detail === "string" && /вход/i.test(data.detail)) kpiCodexState("login");
        feedback.textContent = data.error || data.detail || "Не удалось получить вариант от Codex.";
        return;
      }
      kpiCodexState("connected");
      subject.textContent = data.subject;
      text.textContent = data.body;
      proposal.hidden = false;
      feedback.textContent = brief.value.trim() === task ?
        "Вариант готов. Письмо не отправлено." : "Вариант по предыдущему заданию. Новые правки сохранены в форме.";
    } catch {
      if (run===turn && !kpiLeaving) feedback.textContent = "Не удалось получить ответ Codex.";
    } finally { if (run===turn) generate.disabled = false; }
  });
  ready();
}

document.addEventListener("DOMContentLoaded", () => {
  const form = document.getElementById("personal-draft");
  if (!form) return;
  bindSellbirdWriter(form);
  const status = document.getElementById("personal-status");
  let revision = 0;
  form.addEventListener("input", () => { revision++; status.textContent = ""; });
  showPersonalSender(document.getElementById("personal-sender"));
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const button = form.querySelector('button[type="submit"]');
    if (button.disabled) return;
    const submitted = revision;
    button.disabled = true;
    status.textContent = "Сохраняем черновик…";
    try {
      const r = await authFetch("/api/personal/draft", {method:"POST",
        headers:{"Content-Type":"application/json"}, body:JSON.stringify(Object.fromEntries(new FormData(form)))});
      const result = await r.json();
      if (!r.ok || result.success !== true || !result.id) {
        status.textContent = kpiDraftError(result);
        return;
      }
      if (revision === submitted) form.reset();
      const receipt = () => revision === submitted ? "Черновик сохранён." :
        "Предыдущая версия сохранена. Новые правки остались в форме.";
      status.textContent = receipt();
      if (typeof loadOutbox === "function" && !await kpiRefreshOutbox()) {
        status.textContent = receipt() + " Не удалось обновить список исходящих.";
      }
    } catch { status.textContent = "Не удалось получить ответ. Проверьте исходящие перед повтором."; }
    finally { button.disabled = false; }
  });
  const dispatch = document.getElementById("personal-dispatch");
  dispatch?.addEventListener("click", async () => {
    dispatch.disabled = true;
    try {
      const r = await authFetch("/api/personal/dispatch", {method:"POST"});
      const result = await r.json();
      if (!r.ok || result.success !== true) {
        status.textContent = result.detail || result.message || result.error || "Не удалось обработать очередь.";
        return;
      }
      await loadOutbox();
      status.textContent = "Очередь проверена. Статус доставки указан у письма.";
    } catch { status.textContent = "Проверьте статус писем в исходящих перед повтором."; }
    finally { dispatch.disabled = false; }
  });
  const inbox = document.getElementById("personal-inbox");
  if (!inbox) return;
  inbox.addEventListener("toggle", async () => {
    if (!inbox.open) return;
    const items = inbox.querySelector("div");
    items.textContent = "Загружаем письма…";
    try {
      const r = await authFetch("/api/personal/inbox");
      if (!r.ok) throw new Error();
      const {messages} = await r.json();
      items.replaceChildren();
      if (!messages.length) items.textContent = "Загруженных входящих писем пока нет.";
      for (const m of messages) {
        const d = document.createElement("details"), title = document.createElement("summary"), body = document.createElement("p");
        title.textContent = m.stamp + " · " + m.subject;
        body.textContent = m.body;
        d.append(title, body);
        items.append(d);
      }
    } catch { items.textContent = "Не удалось загрузить письма."; }
  });
});
