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

document.addEventListener("DOMContentLoaded", () => {
  const form = document.getElementById("personal-draft");
  if (!form) return;
  const status = document.getElementById("personal-status");
  let revision = 0;
  form.addEventListener("input", () => { revision++; status.textContent = ""; });
  showPersonalSender(document.getElementById("personal-sender"));
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const button = form.querySelector("button");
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
