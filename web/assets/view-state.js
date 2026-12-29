/* Keep editing and scrolling stable while a report refreshes. */
(() => {
  "use strict";
  // Period inputs share a draft. Inline record edits are explicitly confirmed one at a time.
  const dates = "input[type=date],input[type=month],input[type=datetime-local]";
  const editing = 'input:not([type=checkbox]):not([type=radio]):not([type=button]):not([type=submit]):not([type=hidden]),textarea,[contenteditable=true]';
  const pendingNumbers = new WeakSet(), writes = new Map();
  const bound = new WeakMap(), pending = new Set();
  let saving = 0, bar, observer;

  function bindDates(inputs, apply) {
    const fields = inputs.filter(Boolean);
    const group = {fields, apply, period:true};
    for (const field of fields) bound.set(field, group);
  }

  function groupOf(input) {
    if (bound.has(input)) return bound.get(input);
    // Dates in forms (HR, staff, new payments etc.) already have a submit action.
    if (!input.matches?.(dates) || input.form || !input.matches("[data-entry],[data-f],[data-expect]")) return null;
    const group = {fields:[input], period:false, apply:()=>commitChange(input)};
    bound.set(input,group);
    return group;
  }

  function commitChange(input) {
    const change = new Event("change",{bubbles:true});
    change.uiCommitted = true;
    input.dispatchEvent(change);
  }

  function resetDate(input) {
    const group = bound.get(input);
    if (group && pending.has(group)) forget(group);
    input.value = "";
    commitChange(input);
  }

  function usable(field) {
    if (!field.validity.valid) return false;
    if (!field.value) return !field.required;
    return field.type === "number" || (/^\d{4}-/.test(field.value) && Number(field.value.slice(0,4)) >= 1900);
  }

  function errorFor(group) {
    if (group.fields.some(field=>!usable(field))) return "Проверьте дату";
    const [first,last] = group.fields;
    if (last && first.value && last.value && first.value > last.value) return "Начало позже окончания";
    return "";
  }

  function appliedValue(field) {
    if (field.tagName === "SELECT") {
      const options = [...field.options];
      return (options.find(option=>option.defaultSelected) || options[0])?.value ?? "";
    }
    return field.type === "datetime-local" ? field.defaultValue.replace(/(T\d\d:\d\d):00$/, "$1") : field.defaultValue;
  }

  function dateText(input) {
    if (input.tagName === "SELECT") return input.selectedOptions[0]?.textContent || input.value;
    if (!input.value) return "Без даты";
    const [day, time] = input.value.split("T");
    return day.split("-").reverse().join(".") + (time ? " " + time.slice(0,5) : "");
  }

  function currentGroup() {
    let last = null;
    for (const group of pending) {
      if (group.fields.some(f=>!f.isConnected)) pending.delete(group);
      else last=group;
    }
    return last;
  }

  function draw() {
    const group = currentGroup();
    if (!group) {
      observer?.disconnect();
      bar?.remove();
      bar=null;
      return;
    }
    if (!bar) {
      bar = document.createElement("section");
      bar.className = "date-confirm";
      bar.setAttribute("aria-label","Подтверждение даты");
      bar.innerHTML = '<div class="date-confirm-info" role="status"><span data-when></span><strong data-date-value></strong></div>' +
        '<button type="button" class="btn" data-cancel-date>Отмена</button>' +
        '<button type="button" class="btn primary" data-apply-date>Применить</button>';
      bar.querySelector("[data-cancel-date]").onclick = () => cancelDates();
      bar.querySelector("[data-apply-date]").onclick = () => applyDates();
      document.body.append(bar);
      if (globalThis.MutationObserver) {
        observer ||= new MutationObserver(()=>{
          if ([...pending].some(g=>g.fields.some(f=>!f.isConnected))) draw();
        });
        observer.observe(document.body,{childList:true,subtree:true});
      }
    }
    const error = errorFor(group);
    const first = group.fields[0];
    const cell = first.closest("td");
    const column = cell?.closest("table")?.tHead?.rows[0]?.cells[cell.cellIndex]?.textContent;
    const label = group.period && (group.fields.length>1 || first.tagName==="SELECT") ? "Период" :
      first.getAttribute("aria-label") || column || "Дата";
    const message = bar.querySelector("[data-when]");
    message.textContent = (pending.size>1 ? `Ожидают подтверждения ${pending.size} · ` : "") + label;
    message.title = message.textContent;
    bar.querySelector("[data-date-value]").textContent = error || group.fields.map(dateText).join(" — ");
    bar.dataset.invalid = error ? "1" : "0";
    const apply=bar.querySelector("[data-apply-date]");
    apply.disabled=!!error;
    apply.textContent = group.period ? "Применить" : "Сохранить";
  }

  function forget(group) {
    pending.delete(group);
    group.fields.forEach(input=>input.removeAttribute("data-date-draft"));
    draw();
  }

  function stage(input) {
    const group = groupOf(input);
    if (!group || input.disabled || input.readOnly) return;
    pending.delete(group);
    let changed = false;
    for (const field of group.fields) {
      const draft = field.value !== appliedValue(field) || !!field.validity.badInput;
      if (draft) field.setAttribute("data-date-draft","");
      else field.removeAttribute("data-date-draft");
      changed ||= draft;
    }
    if (changed) pending.add(group);
    draw();
  }

  function applyDates(input,refresh=false) {
    const group = input ? bound.get(input) : currentGroup();
    if (!group || !pending.has(group)) return false;
    if (!group.fields.every(f=>f.isConnected)) { forget(group); return false; }
    if (errorFor(group) || group.fields.some(f=>f.disabled || f.readOnly)) { draw(); return true; }
    // A native change can fire synchronously during blur. It must not issue a second write.
    if (group.fields.includes(document.activeElement)) document.activeElement.blur();
    if (!pending.has(group)) return false;
    forget(group);
    if (group.period) group.fields.forEach(f=>saved(f,f.value));
    group.apply(refresh);
    return true;
  }

  function cancelDates(input) {
    const group=input ? bound.get(input) : currentGroup();
    if (!group || !pending.has(group)) return;
    for (const field of group.fields) {
      field.value=appliedValue(field);
      if (field.hasAttribute("data-payment-date") && !field.value) {
        const mode=field.closest("td")?.querySelector("[data-payment-mode]");
        if (mode) { mode.value="unpaid"; field.hidden=true; }
      }
    }
    forget(group);
  }

  function pendingDate(input) { return pending.has(bound.get(input)); }
  function confirmedValue(input) { return pendingDate(input) ? appliedValue(input) : input.value; }
  document.addEventListener("input", e=>stage(e.target),true);
  document.addEventListener("change", event=>{
    const input=event.target;
    if (!event.uiCommitted && groupOf(input)) {
      event.stopImmediatePropagation();
      stage(input);
      return;
    }
    if (!input.matches?.("input[type=number]")) return;
    if (!event.uiCommitted && document.activeElement===input) {
      pendingNumbers.add(input);
      event.stopImmediatePropagation();
      return;
    }
    pendingNumbers.delete(input);
    if (!input.validity.valid) event.stopImmediatePropagation();
  },true);
  document.addEventListener("focusout", event=>{
    const input=event.target;
    if (!pendingNumbers.has(input)) return;
    queueMicrotask(()=>{
      if (!pendingNumbers.has(input) || !input.isConnected || !input.validity.valid) return;
      pendingNumbers.delete(input);
      commitChange(input);
    });
  },true);
  document.addEventListener("focusin", event=>{
    const group=bound.get(event.target);
    if (pending.has(group)) { pending.delete(group); pending.add(group); draw(); }
  },true);
  document.addEventListener("keydown",event=>{
    if (event.isComposing || event.repeat || !bar || !["Escape","Enter"].includes(event.key)) return;
    const input=pendingDate(event.target) ? event.target : null;
    if (!input && !(event.key==="Escape" && (event.target===document.body || bar.contains(event.target)))) return;
    event.preventDefault();
    event.stopPropagation();
    if (event.key==="Escape") cancelDates(input);
    else applyDates(input);
  },true);

  async function save(operation, key) {
    saving++;
    const task = (writes.get(key) || Promise.resolve()).catch(() => {}).then(operation);
    writes.set(key, task);
    try { return await task; }
    finally {
      saving--;
      if (writes.get(key) === task) writes.delete(key);
    }
  }

  function whenIdle(render, current = () => true) {
    return new Promise((resolve, reject) => {
      const check = () => {
        if (!current()) { resolve(); return; }
        if (busy()) {
          setTimeout(check, 120);
          return;
        }
        try { resolve(render()); } catch (error) { reject(error); }
      };
      check();
    });
  }

  function busy() {
    return !!(saving || currentGroup() || document.querySelector('dialog[open],.msel[open]') || document.activeElement?.matches(editing));
  }

  function address(root, element) {
    const path = [];
    while (element && element !== root) {
      if (element.id) return {id:element.id, path};
      if (element.hasAttribute("data-f")) {
        const row = element.closest("tr[data-id],tr[data-iid],tr[data-pid],tr[data-rid]");
        const attribute = ["data-id","data-iid","data-pid","data-rid"].find((name) => row?.hasAttribute(name));
        if (attribute) return {field:{attribute,id:row.getAttribute(attribute),scope:row.closest("table")?.dataset.path || "",name:element.dataset.f},path};
      }
      if (element.matches('[data-entry][data-ref]')) {
        return {entry:[element.dataset.table,element.dataset.ref,element.dataset.field],path};
      }
      const referenceType = ["data-client-approval","data-lead-approval","data-payment-mode"].find((name) => element.hasAttribute(name));
      if (referenceType) return {reference:[referenceType,element.dataset.ref],path};
      for (const name of ["data-pick","data-id","data-iid","data-pid","data-rid"]) {
        if (element.hasAttribute(name)) return {record:[name,element.getAttribute(name)],scope:element.closest("table")?.dataset.path || "",path};
      }
      const parent = element.parentElement;
      if (!parent) return null;
      path.unshift([...parent.children].indexOf(element));
      element = parent;
    }
    return element === root ? {path} : null;
  }
  function locate(root, key) {
    if (!key) return null;
    let element = root;
    if (key.id) element = document.getElementById(key.id);
    if (key.entry) element = [...root.querySelectorAll('[data-entry][data-ref]')].find((input) =>
      [input.dataset.table,input.dataset.ref,input.dataset.field].every((value,index) => value === key.entry[index]));
    if (key.reference) element = [...root.querySelectorAll(`[${key.reference[0]}]`)].find((input) => input.dataset.ref === key.reference[1]);
    if (key.record) element = [...root.querySelectorAll(`[${key.record[0]}]`)].find((node) => node.getAttribute(key.record[0]) === key.record[1] && (node.closest("table")?.dataset.path || "") === key.scope);
    if (key.field) {
      const row = [...root.querySelectorAll(`[${key.field.attribute}]`)].find((node) => node.getAttribute(key.field.attribute) === key.field.id && (node.closest("table")?.dataset.path || "") === key.field.scope);
      element = [...(row?.querySelectorAll("[data-f]") || [])].find((input) => input.dataset.f === key.field.name);
    }
    if (!element || !root.contains(element)) return null;
    for (const index of key.path) element = element?.children[index];
    return element || null;
  }
  function dirty(input) {
    if (input.type === "file" || input.type === "password") return false;
    if (input.closest(".msel") || input.hasAttribute("data-pick") || input.id === "cPickAll") return false;
    if (input.type === "checkbox" || input.type === "radio") return input.checked !== input.defaultChecked;
    if (input.tagName === "SELECT") {
      const options = [...input.options], hasDefault = options.some((option) => option.defaultSelected);
      return options.some((option,index) => option.selected !== (hasDefault ? option.defaultSelected : !input.multiple && index === 0));
    }
    return input.value !== input.defaultValue;
  }
  function saved(input, value, checked) {
    if (input.tagName === "SELECT") {
      for (const option of input.options) option.defaultSelected = option.value === value;
    } else if (input.type === "checkbox" || input.type === "radio") input.defaultChecked = checked;
    else input.defaultValue = value;
  }
  function keepView(root, view) {
    if (root && root.dataset.uiView !== view) { root.dataset.uiView = view; return () => {}; }
    if (!root?.firstElementChild || root.firstElementChild.classList.contains("empty")) return () => {};
    const focused = root.contains(document.activeElement) ? document.activeElement : null;
    const focus = address(root, focused), selection = focused?.selectionStart == null ? null : [focused.selectionStart,focused.selectionEnd];
    const drafts = [...root.querySelectorAll("input,textarea,select")].filter(dirty).map((input) => ({
      key:address(root,input),value:input.value,checked:input.checked,
      selected:input.tagName === "SELECT" ? [...input.selectedOptions].map((option) => option.value) : null
    }));
    const disclosures = [...root.querySelectorAll("details")].map((element) => [address(root,element),element.open,element]);
    const scrolls = [...root.querySelectorAll("*")].filter((element) => element.scrollLeft || element.scrollTop)
      .map((element) => [address(root,element),element.scrollLeft,element.scrollTop]);
    const top = window.scrollY, left = window.scrollX;
    const anchor = focused || [...root.querySelectorAll("[data-kpi-code],.panel,.head")].find((element) => element.getBoundingClientRect().bottom > 100);
    const anchorKey = address(root,anchor), anchorTop = anchor?.getBoundingClientRect().top;
    const overflowAnchor = root.style.overflowAnchor;
    root.style.overflowAnchor = "none";
    root.dataset.uiRefresh = "";
    return () => {
      for (const [key,open,original] of disclosures) {
        const element = root.contains(original) ? original : locate(root,key);
        if (element?.tagName === "DETAILS") element.open = open;
      }
      for (const draft of drafts) {
        const input = locate(root,draft.key);
        if (!input?.matches("input,textarea,select") || input.type === "file") continue;
        if (draft.selected) for (const option of input.options) option.selected = draft.selected.includes(option.value);
        else if (input.type === "checkbox" || input.type === "radio") input.checked = draft.checked;
        else input.value = draft.value;
      }
      for (const [key,x,y] of scrolls) { const element = locate(root,key); if (element) { element.scrollLeft = x; element.scrollTop = y; } }
      const nextFocus = focused && root.contains(focused) ? focused : locate(root,focus);
      if (nextFocus && !nextFocus.disabled) {
        nextFocus.focus({preventScroll:true});
        if (selection && nextFocus.setSelectionRange) nextFocus.setSelectionRange(...selection);
      }
      const nextAnchor = anchor && root.contains(anchor) ? anchor : locate(root,anchorKey);
      window.scrollTo({left,top:Math.max(0,top + (nextAnchor ? nextAnchor.getBoundingClientRect().top - anchorTop : 0)),behavior:"instant"});
      requestAnimationFrame(() => requestAnimationFrame(() => { delete root.dataset.uiRefresh; root.style.overflowAnchor = overflowAnchor; }));
    };
  }
  // A refresh of the current view must not replace the page or throw away live controls.
  // Stable keys belong to records, never to their positions in a filtered list.
  function nodeKey(node) {
    if (node.nodeType !== 1) return "";
    if (node.id) return "id:" + node.id;
    const d = node.dataset;
    if (!d) return "";
    if (d.auditId != null) return "audit:" + d.auditId;
    if (d.kpiCode) return "kpi:" + d.kpiCode;
    if (d.code && d.kind) return JSON.stringify([d.code,d.kind]);
    if (d.ref) return JSON.stringify([node.tagName,d.kind,d.table,d.field,d.ref]);
    if (d.auditFilter) return "filter:" + d.auditFilter;
    if (d.wlLogin) return "wl:"+d.wlLogin;
    if (node.tagName === "DETAILS" && node.classList.contains("hr-pick")) {
      return "hr:" + (node.querySelector("summary")?.textContent || "").split(" · ")[0];
    }
    if (node.tagName === "TR") {
      const field = node.querySelector("[data-ref],[data-lead-approval],[data-client-approval],[data-pick]");
      const id = d.id ?? d.iid ?? d.pid ?? d.rid ?? d.edit ?? field?.dataset.ref ??
        field?.dataset.leadApproval ?? field?.dataset.clientApproval ?? field?.dataset.pick;
      if (id != null) return JSON.stringify(["tr",id,field?.dataset.kind,field?.dataset.table]);
    }
    return "";
  }

  function syncNode(node, next, options) {
    if (node.nodeType !== 1) {
      if (node.nodeValue !== next.nodeValue) node.nodeValue = next.nodeValue;
      return;
    }
    if (options.keep?.(node,next)) return;
    const details = node.tagName === "DETAILS";
    const expandedPayment = node.classList.contains("mdetail") && !node.hidden;
    const field = node.matches("input,textarea,select");
    const editingField = field && (pendingDate(node) || pendingNumbers.has(node) ||
      node === document.activeElement && node.matches(editing) || dirty(node));
    // Preserve unsaved input, including a second edit made while the first write was in flight.
    if (editingField && node.type !== "password" && node.type !== "file") return;
    for (const attr of Array.from(node.attributes)) {
      if (details && attr.name === "open") continue;
      if (!next.hasAttribute(attr.name)) node.removeAttribute(attr.name);
    }
    for (const attr of next.attributes) {
      if (details && attr.name === "open") continue;
      if (node.getAttribute(attr.name) !== attr.value) node.setAttribute(attr.name,attr.value);
    }
    if (expandedPayment && node.classList.contains("mdetail")) node.hidden=false;
    if (!node.isEqualNode(next)) syncChildren(node, next, options);
    if (!field || node.type === "file") return;
    if (node.type === "radio" || node.type === "checkbox") node.checked = next.checked;
    else if (node.multiple && node.options) {
      Array.from(node.options).forEach((opt,i)=>opt.selected = next.options[i].selected);
    } else if (node.value !== next.value) node.value = next.value;
  }

  function syncChildren(parent, source, options) {
    const wanted = Array.from(source.childNodes);
    const keyed = new Map();
    for (const child of parent.children) {
      const key = nodeKey(child);
      if (key) keyed.set(key,child);
    }
    if (keyed.size) {
      const retain = new Set(wanted.map(nodeKey));
      for (const [k,v] of keyed) if (!retain.has(k)) v.remove();
    }
    let cursor = parent.firstChild;
    for (const incoming of wanted) {
      const key = nodeKey(incoming);
      let old = key ? keyed.get(key) : cursor;
      if (!old || old.nodeName !== incoming.nodeName || (!key && nodeKey(old)) ||
          old.nodeType === 1 && old.tagName === "INPUT" && old.type !== incoming.type) {
        parent.insertBefore(incoming.cloneNode(true),cursor);
        continue;
      }
      if (old !== cursor) parent.insertBefore(old,cursor);
      if (key) keyed.delete(key);
      if (!old.isEqualNode(incoming) || old.matches?.("input,select,textarea")) syncNode(old,incoming,options);
      cursor = old.nextSibling;
    }
    while (cursor) {
      const removed = cursor;
      cursor = cursor.nextSibling;
      removed.remove();
    }
  }

  function patch(target, markup, options = {}) {
    // Parse in the target context so table rows and SVG content are interpreted correctly.
    const source = target.cloneNode(false);
    source.innerHTML = markup;
    syncChildren(target, source, options);
  }

  const bindings = new WeakMap();
  function drawView(root, markup, scope) {
    const previous = bindings.get(root);
    previous?.controller.abort();
    const controller = new AbortController();
    bindings.set(root,{controller,scope});
    if (previous?.scope === scope && root.children.length) patch(root, markup, {
      keep: node => node.classList.contains("audit-panel") && !!node._auditData
    });
    else root.innerHTML = markup;
  }
  function events() {
    const binding = bindings.get(document.getElementById("main"));
    return binding && {signal:binding.controller.signal};
  }

  function holdPlace(row, container, update) {
    const visible = node => {
      if (!node?.isConnected) return false;
      const rect = node.getBoundingClientRect();
      return rect.bottom > 0 && rect.top < window.innerHeight;
    };
    const anchor = visible(row) ? row : Array.from(container.children).find(visible);
    const sibling = anchor?.nextElementSibling, prior = anchor?.previousElementSibling;
    const top = anchor?.getBoundingClientRect().top;
    const focus = anchor?.contains(document.activeElement);
    const root = document.documentElement;
    const original = root.style.overflowAnchor;
    root.style.overflowAnchor = "none";
    try {
      update();
      if (!anchor) return;
      const retained = [anchor,sibling,prior].find(node => node?.isConnected);
      const next = retained || container;
      if (focus && !anchor.isConnected) {
        const input = next.querySelector("select:not(:disabled),button:not(:disabled)");
        input?.focus({preventScroll:true});
      }
      const delta = next.getBoundingClientRect().top - top;
      if (Math.abs(delta) > .5) window.scrollBy({top:delta,behavior:"instant"});
    } finally { root.style.overflowAnchor = original; }
  }
  globalThis.DashboardUI = {patch,draw:drawView,events,holdPlace,keepView,whenIdle,save,busy,saved,bindDates,applyDates,cancelDates,resetDate,pendingDate,confirmedValue,retryDate:stage};
})();
