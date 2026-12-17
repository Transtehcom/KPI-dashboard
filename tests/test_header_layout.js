const assert = require('node:assert/strict');
const fs = require('node:fs');
const html = fs.readFileSync('web/index.html', 'utf8');
const rule = selector => {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const match = html.match(new RegExp(escaped + '\\s*\\{([^}]+)\\}'));
  assert.ok(match, `missing header rule ${selector}`);
  return match[1];
};
assert.match(rule('.top > .ctrl'), /flex-basis:\s*100%/, 'header controls always occupy their own row');
assert.match(rule('.top > .tabs'), /flex-wrap:\s*wrap/, 'navigation can wrap on narrow screens');
assert.match(rule('.top > .tabs'), /min-width:\s*0/, 'navigation can shrink within the header');
console.log('Header controls have a consistent row across all sections');

const mainRule=rule('.main');
assert.match(mainRule,/width:\s*100%/, 'all pages use the available content width');
assert.match(mainRule,/max-width:\s*none/, 'wide screens are not capped at 1400px');
assert.match(mainRule,/margin-inline:\s*auto/, 'content keeps symmetric horizontal alignment');
assert.match(mainRule,/min-width:\s*0/, 'wide tables scroll inside their panels instead of expanding the page');
console.log('All dashboard pages share a centered full-width content area');

const vm = require('node:vm');
const handlers = {}, popup = {offsetWidth: 216, style: {}};
let focused = false;
const summary = {focus() { focused = true; }};
const menu = {
  open: true, getBoundingClientRect: () => ({left: 254}),
  querySelector: s => s === 'summary' ? summary : popup,
  addEventListener: (name, fn) => { handlers[name] = fn; }
};
const handlersWindow = {};
const context = {
  document: {documentElement: {clientWidth: 375}, querySelectorAll: () => [menu]},
  window: {addEventListener: (name, fn) => { handlersWindow[name] = fn; }}
};
vm.runInNewContext(html.slice(html.indexOf('  function bindTabMenu('), html.indexOf('  function renderSide(')), context);
context.bindTabMenu(menu);
handlers.toggle();
assert.ok(254 + parseFloat(popup.style.left) + popup.offsetWidth <= 375, 'the rightmost dropdown must stay on the screen');
context.document.documentElement.clientWidth = 1024;
handlersWindow.resize();
assert.equal(parseFloat(popup.style.left), 0, 'resizing must return the open menu to its trigger if there is room');
handlers.keydown({key: 'Tab'});
assert.ok(menu.open);
handlers.keydown({key: 'Escape'});
assert.equal(menu.open, false);
assert.ok(focused, 'Escape restores keyboard focus to the menu trigger');
