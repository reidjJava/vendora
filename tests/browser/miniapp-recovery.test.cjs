const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const http = require("node:http");
const { chromium } = require("playwright");

const root = path.resolve(__dirname, "../../shopbot/miniapp/static");
const html = fs.readFileSync(path.join(root, "index.html"), "utf8").replaceAll("__ASSET_VERSION__", "browser-test");
const css = fs.readFileSync(path.join(root, "style.css"), "utf8");
const sdk = 'window.Telegram = {WebApp:{initData:"",ready(){},expand(){},BackButton:{hide(){},show(){},onClick(){}},disableClosingConfirmation(){}}};';
let server, browser, base;
const clients = new Set();

test.before(async () => {
  server = http.createServer((req, res) => {
    const url = new URL(req.url, "http://localhost");
    if (url.pathname === "/") {
      res.writeHead(200, { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store" });
      res.end(html);
      return;
    }
    if (url.pathname.startsWith("/assets/")) {
      const name = url.pathname.slice(8);
      if (!/^[a-z0-9.-]+$/.test(name)) { res.writeHead(404); res.end(); return; }
      const file = path.join(root, name);
      if (!fs.existsSync(file)) { res.writeHead(404); res.end(); return; }
      const type = name.endsWith(".css") ? "text/css" : name.endsWith(".js") ? "text/javascript" :
        name.endsWith(".svg") ? "image/svg+xml" : "application/octet-stream";
      res.writeHead(200, { "Content-Type": type });
      fs.createReadStream(file).pipe(res);
      return;
    }
    res.writeHead(404); res.end();
  });
  server.on("connection", socket => { clients.add(socket); socket.on("close", () => clients.delete(socket)); });
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  base = "http://127.0.0.1:" + server.address().port;
  browser = await chromium.launch({ headless: true });
});
test.after(async () => {
  await browser?.close();
  for (const socket of clients) socket.destroy();
  await new Promise(resolve => server?.close(resolve));
});

async function pageWithSDK(contextOptions = {}) {
  const page = await browser.newPage(contextOptions);
  await page.route("https://telegram.org/js/telegram-web-app.js", route =>
    route.fulfill({ status: 200, contentType: "application/javascript", body: sdk }));
  return page;
}

test("successful CSS and modules render the actual SPA", async () => {
  const page = await pageWithSDK();
  try {
    await page.goto(base);
    await page.locator(".auth-screen").waitFor();
    await page.waitForFunction(() => document.documentElement.classList.contains("assets-ready"));
    assert.equal(await page.locator("#boot-status").isVisible(), false);
    assert.equal(await page.locator("#app").evaluate(el => getComputedStyle(el).visibility), "visible");
  } finally { await page.close(); }
});

test("two failed CSS requests leave a persistent styled recovery UI while SPA runs", async () => {
  const page = await pageWithSDK();
  await page.route("**/assets/style.css*", route => route.abort());
  try {
    await page.goto(base);
    await page.locator(".auth-screen").waitFor({ state: "attached" });
    await page.locator("#boot-status .boot-error-panel").waitFor();
    assert.equal(await page.locator("#boot-status button").innerText(), "Повторить загрузку");
    assert.equal(await page.locator("#app").evaluate(el => getComputedStyle(el).visibility), "hidden");
    assert.equal(await page.locator("#boot-status").isVisible(), true);
  } finally { await page.close(); }
});

test("fallback stylesheet restores layout after original CSS fails", async () => {
  const page = await pageWithSDK();
  let count = 0;
  await page.route("**/assets/style.css*", route => {
    count += 1;
    if (count === 1) return route.abort();
    return route.fulfill({ status: 200, contentType: "text/css", body: css });
  });
  try {
    await page.goto(base);
    await page.locator(".auth-screen").waitFor();
    await page.waitForFunction(() => document.documentElement.classList.contains("assets-ready"));
    assert.ok(count >= 2);
    assert.equal(await page.locator("#boot-status").isVisible(), false);
  } finally { await page.close(); }
});


test("a failed retry does not hide a late successful original stylesheet", async () => {
  const page = await pageWithSDK();
  await page.clock.install();
  let releaseOriginal;
  let seenOriginal;
  const originalSeen = new Promise(resolve => { seenOriginal = resolve; });
  let attempts = 0;
  let seenRetry;
  const retrySeen = new Promise(resolve => { seenRetry = resolve; });
  await page.route("**/assets/style.css*", async route => {
    attempts += 1;
    if (attempts === 1) {
      seenOriginal();
      await new Promise(resolve => { releaseOriginal = resolve; });
      await route.fulfill({ status: 200, contentType: "text/css", body: css });
    } else {
      seenRetry();
      await route.abort();
    }
  });
  try {
    await page.goto(base, { waitUntil: "commit" });
    await page.locator("#vendora-styles").waitFor({ state: "attached" });
    await originalSeen;
    await page.clock.fastForward(6000);
    await page.waitForFunction(() => document.querySelector('link[href*="&retry="]') !== null);
    await retrySeen;
    assert.ok(attempts >= 2);
    assert.equal(await page.locator("#boot-status .boot-error-panel").count(), 0);
    releaseOriginal();
    await page.waitForFunction(() => document.documentElement.classList.contains("assets-ready"));
    assert.equal(await page.locator("#boot-status").isVisible(), false);
  } finally {
    releaseOriginal?.();
    await page.close();
  }
});

test("failed entry module retries once with a different URL", async () => {
  const page = await pageWithSDK();
  let count = 0;
  await page.route("**/assets/app.js*", route => {
    count += 1;
    if (count === 1) return route.abort();
    return route.continue();
  });
  try {
    await page.goto(base);
    await page.locator(".auth-screen").waitFor();
    assert.ok(count >= 2);
    assert.equal(await page.locator("#boot-status").isVisible(), false);
  } finally { await page.close(); }
});

test("a slow API call does not trigger the boot-resource timeout", async () => {
  const page = await pageWithSDK();
  await page.clock.install();
  await page.route("https://telegram.org/js/telegram-web-app.js", route =>
    route.fulfill({ status: 200, contentType: "application/javascript",
      body: sdk.replace('initData:""', 'initData:"signed-test-data"') }));
  let release;
  const hold = new Promise(resolve => { release = resolve; });
  await page.route("**/api/session", async route => {
    await hold;
    await route.fulfill({ status: 200, contentType: "application/json",
      body: JSON.stringify({ shops: [], selected_shop: null, user: { id: 123, name: "Test" }, can_register: false }) });
  });
  try {
    await page.goto(base);
    await page.waitForFunction(() => document.documentElement.classList.contains("assets-ready"));
    await page.clock.fastForward(21000);
    assert.equal(await page.locator("#boot-status").isVisible(), false);
    assert.equal(await page.locator(".boot-error-panel").count(), 0);
  } finally {
    release?.();
    await page.close();
  }
});

test("invitation from Telegram opens shops and waits for explicit acceptance", async () => {
  const page = await pageWithSDK({ viewport: { width: 390, height: 844 } });
  const token = "a".repeat(43);
  let accepted = 0;
  const authenticatedSDK = sdk.replace('initData:""', 'initData:"signed-test-initdata"');
  await page.route("https://telegram.org/js/telegram-web-app.js", route =>
    route.fulfill({ status: 200, contentType: "application/javascript", body: authenticatedSDK }));
  await page.route("**/api/session", route => route.fulfill({
    status: 200, contentType: "application/json",
    body: JSON.stringify({user:{id:123,name:"Test"},shops:[],selected_shop:null,can_register:false}),
  }));
  await page.route("**/api/invitations/accept", route => {
    accepted += 1;
    assert.equal(route.request().postDataJSON().token, token);
    return route.fulfill({status:200,contentType:"application/json",body:'{"shop_id":1}'});
  });
  try {
    await page.goto(base + "/#invite=" + token + "&launch=preserved");
    await page.getByRole("heading", {name:"Магазины",exact:true}).waitFor();
    assert.equal(await page.getByRole("textbox", {name:"Приглашение",exact:true}).inputValue(), token);
    assert.equal(new URL(page.url()).hash, "#launch=preserved");
    assert.equal(accepted, 0);
    await page.getByRole("button", {name:"Принять приглашение",exact:true}).click();
    await page.getByText("Доступ открыт",{exact:true}).waitFor();
    assert.equal(accepted, 1);
    assert.equal(await page.getByRole("textbox", {name:"Приглашение",exact:true}).inputValue(), "");
  } finally { await page.close(); }
});
