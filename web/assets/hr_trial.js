// Aggregate HR trial. The browser never requests an employee list or writes a score.
const esc = v => String(v ?? "").replace(/[&<>"']/g, c =>
  ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"}[c]));
const number = n => Number(n).toLocaleString("ru-RU", {maximumFractionDigits:1});
const rate = n => n == null ? "—" : number(n) + "%";
const month = key => {
  const [year, value] = key.split("-");
  const text = new Date(Number(year), Number(value)-1, 1).toLocaleString("ru-RU", {month:"long"});
  return text[0].toLocaleUpperCase("ru") + text.slice(1) + " " + year;
};
const stamp = date => date ? date.slice(0,10).split("-").reverse().join(".") + (date.length>10 ? " " + date.slice(11,16) : "") : "—";

const styles = `<style>
.hrt {display:grid;gap:18px;width:100%;max-width:1536px;margin:0 auto}
.hrt .panel {overflow:hidden}
.hrt .head {align-items:center}
.hrt .head h1 {margin:4px 0}
.hrt .head a {text-decoration:none}
.hrt .hr-tag {display:inline-flex;align-items:center;gap:8px;flex-wrap:wrap}
.hrt .hr-tag b {background:var(--accent-soft);color:var(--accent);border-radius:5px;padding:5px 10px;font-size:13px;font-weight:600}
.hrt .hr-fresh {display:flex;flex-wrap:wrap;gap:6px 22px;margin-top:8px;color:var(--fg-2);font-size:13px}
.hrt .hr-warn {background:var(--warn-soft);color:var(--warn);padding:12px 16px;border-radius:var(--r);line-height:1.55}
.hrt .hr-grid {display:grid;gap:16px;grid-template-columns:repeat(3,minmax(0,1fr))}
.hrt .hr-months {display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,360px),1fr));gap:16px}
.hrt .hr-month {position:relative;padding:16px 18px;border-top:3px solid var(--teal)}
.hrt .hr-month h2 {margin:0 0 12px}
.hrt .hr-figures {display:grid;grid-template-columns:1fr 1fr 1.4fr;gap:10px}
.hrt .hr-figures div+div {border-inline-start:1px solid var(--line);padding-left:12px}
.hrt .hr-figures strong {font:600 32px/1.1 var(--head);display:block;color:var(--accent);margin-bottom:5px}
.hrt .hr-figures span {color:var(--fg-2);font-size:13px;line-height:1.4}
.hrt .hr-help {margin:10px 0 0;font-size:13px;color:var(--fg-2);line-height:1.55}
.hrt .hr-context {padding:12px 16px;background:var(--surface);border:1px solid var(--line);border-left:4px solid var(--teal);border-radius:var(--r);font-size:14px;line-height:1.55}
.hrt .hr-card {padding:16px;display:flex;flex-direction:column;gap:10px}
.hrt .hr-card h3 {margin:0;font-size:18px;line-height:1.3}
.hrt .hr-norm {font-size:13px;color:var(--fg-2)}
.hrt .hr-compare {display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-top:auto}
.hrt .hr-cell {border-radius:8px;background:var(--surface-2);padding:10px 12px;min-width:0}
.hrt .hr-cell span {font-size:12px;color:var(--fg-2)}
.hrt .hr-cell strong {display:block;margin:6px 0;color:var(--accent);font:600 25px/1.2 var(--head);overflow-wrap:anywhere}
.hrt .hr-cell small {display:block;font-size:12px;color:var(--fg-2);line-height:1.45}
.hrt .hr-cell progress {appearance:none;height:5px;width:100%;border:0;display:block;margin:7px 0;background:var(--line);border-radius:4px;overflow:hidden}
.hrt .hr-cell progress::-webkit-progress-bar {background:var(--line)}
.hrt .hr-cell progress::-webkit-progress-value {background:var(--teal)}
.hrt .hr-cell progress::-moz-progress-bar {background:var(--teal)}
.hrt details {font-size:13px;line-height:1.5}
.hrt .hr-card details {border-top:1px solid var(--line);padding-top:10px}
.hrt summary {cursor:pointer;color:var(--accent);font-weight:600}
.hrt .hr-form {padding:14px 18px}
.hrt .hr-inputs {display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,190px),1fr));gap:12px;align-items:start}
.hrt .hr-inputs fieldset {border:1px solid var(--line);border-radius:8px;padding:12px;min-width:0;margin:12px 0 0}
.hrt .hr-inputs legend {font-weight:600;color:var(--teal-ink);padding:0 4px}
.hrt .hr-inputs label,.hrt .hr-inputs output {display:block;margin-top:6px}
.hrt .hr-inputs input {width:100%;margin-top:4px}
.hrt .hr-inputs output {font-weight:600;font-size:16px;color:var(--accent)}
@media(max-width:1130px){.hrt .hr-grid {grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:720px){.hrt .hr-grid{grid-template-columns:minmax(0,1fr)}.hrt .hr-month{padding:14px}.hrt .hr-cell{padding:10px}.hrt .hr-figures div+div{padding-left:8px}}
@media print{.hrt .hr-form,.hrt .hr-tag a,.hrt .hr-tag button{display:none}.hrt .hr-card,.hrt .hr-month{break-inside:avoid}}
</style>`;

const guide = {
  hr_vacancy_time: ["До 14 дней", "Нужны дата финального собеседования с собственником и подтверждённая дата выхода. Дата приказа может отличаться от первого рабочего дня."],
  hr_probation: ["Норма 90–100%", "Доля прошедших испытание среди принятых за месяц. ЗУП указывает длительность, но окончание срока само по себе не подтверждает результат. Для зачёта нужен итог испытания."],
  hr_productivity: ["Ориентир 30 рабочих дней", "Считается среднее число рабочих дней от фактического выхода до самостоятельного выполнения нормы. Дату достижения нормы подтверждает руководитель."],
  hr_turnover: ["Менее 10% за первые три месяца", "Знаменатель — все принятые за месяц. Учитываются увольнения по инициативе сотрудника или компании до истечения трёх календарных месяцев. Дату берём из проведённого приказа. До конца наблюдения доля может измениться."],
  hr_automation: ["1–2 внедрённых процесса в месяц", "Нужны согласованный план, приёмка и результат полного цикла работы. Закрытая задача сама по себе не подтверждает внедрение."],
  hr_discipline: ["Справочно · только задачи Б24", "Показываем эффективность поручений руководителей в работе за месяц. Из 100% вычитается доля нарушенных сроков относительно числа задач. Самостоятельно поставленные задачи исключены. Для итогового KPI нужны ещё баллы за CRM, отчётность и документы."],
};

function movement(r) {
  const group = Object.entries(r.origins || {}).map(([m,n])=>month(m)+" — "+number(n)).join(", ");
  const lines = [
    group ? "Ранние увольнения по месяцу приёма — " + group + "." : "",
    r.unknown_early ? "Уточнить основание увольнения — " + number(r.unknown_early) + "." : "",
    r.excluded_early ? "Увольнения по другим основаниям — " + number(r.excluded_early) + "." : "",
  ].filter(Boolean);
  return `<article class="panel hr-month">
    <h2>${month(r.month)}</h2>
    <div class="hr-figures">
      <div><strong>${number(r.hired)}</strong><span>Принято</span></div>
      <div><strong>${number(r.left)}</strong><span>Уволено</span></div>
      <div><strong>${number(r.early)}</strong><span>Из них в первые три месяца работы</span></div>
    </div>${lines.length ? `<p class="hr-help">${esc(lines.join(" "))}</p>` : ""}
  </article>`;
}

function cohort(r) {
  const text = r.unknown_reason ? "Требуется проверка оснований увольнения" :
    "В первые три месяца ушли "+number(r.lost)+" из "+number(r.hired)+" ("+rate(r.turnover)+")";
  const until=r.observing ? " Наблюдение продолжается до "+r.observing_until.slice(5)+"."+r.observing_until.slice(0,4)+"." : "";
  return `<div class="hr-context"><b>${month(r.month)} · месяц приёма.</b> ${esc(text+"."+until)}</div>`;
}

function measure(code, r) {
  if (code === "hr_discipline") {
    const t = r.tasks;
    if (!t) return ["—","Нет данных Б24"];
    if (!t.total) return ["—","Нет поручений"];
    return [rate(t.efficiency),`В работе ${t.total} · закрыто ${t.completed} · нарушений срока ${t.violations}`, t.efficiency];
  }
  if (code === "hr_automation") return ["—","Нужны план и приёмка"];
  if (!r.hired) return ["—","Приёмов нет"];
  if (code === "hr_probation") {
    const info = [[r.ongoing, "На испытании"], [r.elapsed,"Плановый срок истёк"],
      [r.on_trial_exit,"Увольнение до конца срока"],[r.no_trial,"Без испытания"],
      [r.unknown_trial,"Срок требует уточнения"]].filter(x=>x[0]).map(([v,s])=>s+" — "+number(v));
    return ["—",info.join(" · ") || "Нет подтверждённых итогов"];
  }
  if (code === "hr_turnover") {
    if (r.unknown_reason) return ["—","Уточнить основания — "+r.unknown_reason];
    const pending = r.observing ? " · наблюдение продолжается" : " · период завершён";
    return [rate(r.turnover),`Ушли ${r.lost} из ${r.hired}${pending}`];
  }
  return ["—",code==="hr_vacancy_time" ? "Нет дат собеседований" : "Нет дат выхода на норму"];
}

function card(item, rows) {
  const [goal, tip] = guide[item.code];
  const cells = rows.map(r => {
    const [main, description, progress] = measure(item.code,r);
    return `<div class="hr-cell"><span>${month(r.month)}</span><strong>${esc(main)}</strong>
      ${progress == null ? "" : `<progress max="100" value="${number(progress)}" aria-label="Эффективность задач, ${month(r.month)}"></progress>`}
      <small>${esc(description)}</small></div>`;
  }).join("");
  return `<article class="panel hr-card">
    <div class="eyebrow">KPI ${Number(item.n)} · вес ${Math.round(item.weight*100)}%</div>
    <h3>${esc(item.title)}</h3><div class="hr-norm">${esc(goal)}</div>
    <div class="hr-compare">${cells}</div>
    <details><summary>Как считается</summary><p class="hr-help">${esc(tip)}</p></details>
  </article>`;
}

// Trial inputs stay in the current DOM. There is deliberately no submit, storage or API action.
const fields = [
  ["KPI 1 · Срок закрытия","Сумма дней ожидания","Фактические выходы","дн."],
  ["KPI 2 · Испытание","Подтверждённые результаты «прошёл»","Принято за месяц","%"],
  ["KPI 3 · Продуктивность","Сумма рабочих дней","Вышли на норму","раб. дн."],
  ["KPI 5 · Внедрение","Принято процессов","Процессов по плану","%"],
  ["KPI 6 · Дисциплина","Баллов набрано","Максимум баллов","%"]
];

export function trialValue(index, a, b) {
  if (String(a).trim()==="" || String(b).trim()==="") return "—";
  const x = Number(a), y = Number(b);
  if (!Number.isFinite(x) || !Number.isFinite(y) || x<0 || y<=0 ||
      (index!==4 && (!Number.isInteger(x) || !Number.isInteger(y))) ||
      ((index===1 || index===4) && x>y)) return "Проверьте значения";
  const unit = fields[index][3];
  return unit==="%" ? rate(x*100/y) : number(x/y) + " " + unit;
}

function calculator() {
  return `<details class="panel hr-form"><summary>Проверить формулы по своим данным</summary>
    <p class="hr-help">Укажите итоговые числа за один месяц. Результаты видны только на этом экране, сбрасываются при обновлении и не влияют на отчёт или премию.</p>
    <div class="hr-inputs">${fields.map(([title,a,b], i) => `<fieldset data-calc="${i}"><legend>${title}</legend>
      <label>${a}<input type="number" step="${i===4 ? "any" : "1"}" min="0" autocomplete="off"></label>
      <label>${b}<input type="number" step="${i===4 ? "any" : "1"}" min="0" autocomplete="off"></label>
      <output aria-live="polite">—</output></fieldset>`).join("")}</div></details>`;
}

export function renderHR(container, report, profile) {
  const fresh = report.updated ? `<div class="hr-fresh"><span>ЗУП · ${esc(stamp(report.updated))}</span><span>Задачи Б24 · ${esc(stamp(report.tasks_asof))}</span></div>` : "";
  const warning = report.error ? `<div class="hr-warn" role="status">${esc(report.error)} ${report.available ? "Показаны данные последней успешной загрузки." : ""}</div>` : "";
  const header = `<div class="head"><div><div class="eyebrow">Отдел управления персоналом</div>
    <h1>KPI HR</h1>${fresh}</div><div class="hr-tag"><b>Пробный расчёт · без начислений</b>
    <a class="btn" href="#team">К команде</a></div></div>${warning}`;
  if (!report.available) {
    container.innerHTML=styles+`<div class="hrt">${header}<div class="panel panel-h">Пока нет полной выгрузки ЗУП. Пустая выборка не считается нулевым результатом.</div></div>`;
    return;
  }
  container.innerHTML=styles+`<div class="hrt">${header}
    <section class="hr-months" aria-label="Движение сотрудников за месяц">${report.months.map(movement).join("")}</section>
    ${(report.context || []).map(cohort).join("")}
    <section class="hr-grid" aria-label="Шесть показателей HR">${profile.items.map(item=>card(item,report.months)).join("")}</section>
    <div class="small muted">События учтены по ${esc(stamp(report.asof))}. Прочерк означает, что показатель не определён. Суммы команды и премии не меняются.</div>
    ${calculator()}</div>`;
  container.querySelectorAll("[data-calc]").forEach(box=>{
    const [a,b]=box.querySelectorAll("input");
    const result=box.querySelector("output");
    box.addEventListener("input",()=>{result.textContent=trialValue(Number(box.dataset.calc),a.value,b.value);});
  });
}
