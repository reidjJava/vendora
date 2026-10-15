const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const html = fs.readFileSync(path.join(__dirname, "../../shopbot/miniapp/static/index.html"), "utf8");
const bootstrap = html.match(/<script>([\s\S]*?)<\/script>/)?.[1];
assert.ok(bootstrap, "inline recovery bootstrap is present");

function harness(url = "https://app.getvendora.tech/") {
  const events = new Map();
  const timers = [];
  let backup;
  let navigation = "";
  let rootContent = null;
  let removed = false;
  const original = {
    id: "vendora-styles",
    href: "https://app.getvendora.tech/assets/style.css?v=abc",
    sheet: null,
    remove: () => { removed = true; },
  };
  const root = { replaceChildren: (...children) => { rootContent = children; } };
  function element(tag) {
    const handlers = {};
    return {
      tag,
      children: [],
      sheet: null,
      addEventListener: (kind, callback) => { handlers[kind] = callback; },
      emit: kind => handlers[kind]?.(),
      append(...children) { this.children.push(...children); },
    };
  }
  const document = {
    body: {},
    documentElement: { classList: { add() {} } },
    head: { append(node) { backup = node; } },
    createElement: element,
    getElementById(id) {
      return id === "vendora-styles" ? original : id === "app" ? root : null;
    },
    querySelector(selector) { return selector === "#app > .launch" ? {} : null; },
    addEventListener() {},
  };
  const window = { addEventListener(type, handler) { events.set(type, handler); } };
  const location = { href: url, replace(next) { navigation = next; } };
  vm.runInNewContext(bootstrap, { document, window, location, URL, Date, setTimeout: (cb, ms) => timers.push({ cb, ms }) });
  return {
    original,
    get backup() { return backup; },
    get rootContent() { return rootContent; },
    get navigation() { return navigation; },
    get removed() { return removed; },
    fire(type, target) { events.get(type)?.({ target }); },
    runTimer(ms) { const timer = timers.find(t => t.ms === ms); assert.ok(timer, "timer exists"); timer.cb(); },
  };
}

test("a truncated stylesheet is retried once, then shows a recovery UI", () => {
  const app = harness();
  app.fire("error", app.original);
  assert.match(app.backup.href, /&retry=/);
  app.backup.emit("error");
  assert.equal(app.rootContent[0].className, "boot-error");
  const button = app.rootContent[0].children[2];
  assert.equal(button.textContent, "Повторить загрузку");
  button.emit("click");
  assert.match(app.navigation, /reload=/);
});

test("CSS recovery succeeds when the retried file contains valid rules", () => {
  const app = harness();
  app.fire("load", app.original);
  app.backup.sheet = { cssRules: [{}] };
  app.backup.emit("load");
  assert.equal(app.removed, true);
  assert.equal(app.rootContent, null);
});

test("stuck CSS shows recovery instead of a permanently broken layout", () => {
  const app = harness();
  app.runTimer(15000);
  assert.ok(app.backup);
  app.runTimer(10000);
  assert.equal(app.rootContent[0].className, "boot-error");
});

test("failed application JavaScript gets one automatic page retry", () => {
  const app = harness();
  app.fire("error", { id: "vendora-app" });
  assert.match(app.navigation, /bootretry=1/);
  const again = harness(app.navigation);
  again.fire("error", { id: "vendora-app" });
  assert.equal(again.rootContent[0].className, "boot-error");
});
