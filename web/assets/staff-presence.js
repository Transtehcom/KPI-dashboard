/* Only an authenticated, visible dashboard reports presence. Never repaint the staff form. */
(() => {
  "use strict";
  const fmt = new Intl.DateTimeFormat("ru-RU", {timeZone:"Asia/Yekaterinburg",day:"2-digit",
    month:"2-digit",year:"numeric",hour:"2-digit",minute:"2-digit",hourCycle:"h23"});
  const stamp = seconds => Number.isFinite(seconds) ? fmt.format(new Date(seconds*1000)).replace(",", "") : "—";

  function label(p) {
    if (!p) return "—";
    const tag = p.online ? "В сети" : "Не в сети";
    const seen = p.last_seen ? "Активность " + stamp(p.last_seen) : "Нет данных о посещении";
    return `<span class="staff-state${p.online ? " online" : ""}">${tag}</span>
      <span class="staff-time">${seen}</span>
      ${p.last_login ? `<span class="staff-time">Вход ${stamp(p.last_login)}</span>` : ""}`;
  }

  let request=null, timer=null, generation=0, view=null;
  function watch(table, people, count) {
    view = table ? {table, people, count} : null;
    if (view) totals(view);
  }
  function totals(target) {
    if (!target.count) return;
    const visible = target.people.filter(row=>row.presence);
    target.count.textContent = visible.length ? `В сети ${visible.filter(row=>row.presence.online).length} из ${visible.length}` : "";
  }
  function paint(target, data) {
    if (view !== target || !target?.table.isConnected) return;
    for (const cell of target.table.querySelectorAll("[data-presence]")) {
      const current = data[cell.dataset.presence];
      const html = label(current);
      if (cell.innerHTML !== html) cell.innerHTML = html;
    }
    for (const person of target.people) {
      if (!person.presence) continue;
      const latest = data[person.presence.id];
      if (latest) person.presence = latest;
      else delete person.presence;
    }
    totals(target);
  }
  async function pulse() {
    clearTimeout(timer);
    const seq = ++generation;
    if (!request || document.hidden) return;
    if (view && !view.table.isConnected) view=null;
    const target=view;
    try {
      const result = await request("/api/presence", {staff:!!target});
      if (seq===generation && target) paint(target, result.presence || {});
    } catch (error) {
      if (target && target===view && seq===generation && error.message!=="auth") {
        for (const cell of target.table.querySelectorAll("[data-presence]")) cell.textContent="Нет связи";
        if (target.count) target.count.textContent="Статусы временно недоступны";
      }
    } finally {
      if (seq===generation && request && !document.hidden) timer = setTimeout(pulse,30000);
    }
  }
  function stop() {
    ++generation;
    clearTimeout(timer);
    request=null;
    view=null;
  }
  document.addEventListener("visibilitychange",pulse);
  window.addEventListener("pageshow",event=>{ if (event.persisted) pulse(); });
  globalThis.StaffPresence = {label,watch,start(api){ request=api;return pulse(); },stop};
})();
