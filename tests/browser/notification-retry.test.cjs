const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const http = require("node:http");
const { chromium } = require("playwright");

const root = path.resolve(__dirname, "../../shopbot/miniapp/static");
const html = fs.readFileSync(path.join(root, "index.html"), "utf8")
  .replaceAll("__ASSET_VERSION__", "browser-test");
const sdk = 'window.Telegram = {WebApp:{initData:"signed-test-data",ready(){},expand(){},BackButton:{hide(){},show(){},onClick(callback){this.callback=callback;}},disableClosingConfirmation(){}}};';
let server, browser, base;
const clients = new Set();

test.before(async () => {
  server = http.createServer((req, res) => {
    const pathname = new URL(req.url, "http://localhost").pathname;
    if (pathname === "/") {
      res.writeHead(200, { "Content-Type": "text/html; charset=utf-8" });
      res.end(html);
      return;
    }
    if (pathname.startsWith("/assets/")) {
      const name = pathname.slice(8);
      if (!/^[a-z0-9.-]+$/.test(name)) { res.writeHead(404); res.end(); return; }
      const file = path.join(root, name);
      if (!fs.existsSync(file)) { res.writeHead(404); res.end(); return; }
      const type = name.endsWith(".css") ? "text/css" : name.endsWith(".js")
        ? "text/javascript" : name.endsWith(".svg") ? "image/svg+xml" : "application/octet-stream";
      res.writeHead(200, { "Content-Type": type });
      fs.createReadStream(file).pipe(res);
      return;
    }
    res.writeHead(404); res.end();
  });
  server.on("connection", socket => {
    clients.add(socket);
    socket.on("close", () => clients.delete(socket));
  });
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  base = "http://127.0.0.1:" + server.address().port;
  browser = await chromium.launch({ headless: true });
});
test.after(async () => {
  await browser?.close();
  for (const socket of clients) socket.destroy();
  await new Promise(resolve => server?.close(resolve));
});

for (const width of [320, 390, 1280]) {
  test("Telegram notification loading can recover inline at " + width + "px", async () => {
    const page = await browser.newPage({ viewport: { width, height: 844 } });
    await page.route("https://telegram.org/js/telegram-web-app.js", route =>
      route.fulfill({ status: 200, contentType: "application/javascript", body: sdk }));
    const shop = { id: 1, name: "Магазин", enabled: true, role: "owner", last_poll: "Проверено" };
    const categories = { purchases: true, orders: true, errors: true, messages: true,
      stock: true, promotions: true, other: true };
    const labels = { purchases: "Покупки", orders: "Заказы", errors: "Ошибки",
      messages: "Сообщения", stock: "Склад", promotions: "Продвижение", other: "Прочее" };
    let reads = 0;
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.route("**/api/**", route => {
      const request = route.request(), pathname = new URL(request.url()).pathname;
      const json = (data, status = 200) => route.fulfill({
        status, contentType: "application/json", body: JSON.stringify(data)
      });
      if (pathname === "/api/shops/1/notification-settings") {
        assert.equal(request.method(), "GET");
        reads++;
        return reads === 1
          ? json({ error: "Временная ошибка сервера" }, 503)
          : json({ enabled: true, categories, labels });
      }
      const data = {
        "/api/session": { selected_shop: 1, user: { id: 7, name: "Владелец" },
          shops: [shop], can_register: false },
        "/api/shops/1": shop,
        "/api/shops/1/overview": { products: 0, available: 0, waiting: 0,
          paused: false, last_poll: "Проверено", last_error: "" },
        "/api/shops/1/products": { products: [] },
        "/api/shops/1/overview/revenue": { today_revenue_cents: 0 }
      }[pathname];
      return json(data || { error: "Unexpected request: " + pathname }, data ? 200 : 404);
    });
    try {
      await page.goto(base);
      await page.locator(".overview-shortcuts").waitFor();
      const nav = page.locator(width < 700 ? ".bottom-nav" : ".sidebar");
      await nav.getByRole("button", {
        name: width < 700 ? "Настройки" : "Настройки магазина", exact: true
      }).click();
      const panel = page.locator(".notification-settings");
      const failure = panel.getByRole("alert");
      await failure.getByText(/Не удалось загрузить уведомления/).waitFor();
      assert.equal(await panel.locator(".notification-state").innerText(), "Не загружены");
      assert.equal(await panel.getByRole("switch").count(), 0);
      assert.equal(reads, 1);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
      if (process.env.VENDORA_UI_SCREENSHOTS) {
        const directory = path.resolve(__dirname, "../../data/ui-review");
        fs.mkdirSync(directory, { recursive: true });
        await page.screenshot({
          path: path.join(directory, "notification-load-error-" + width + ".png"),
          animations: "disabled"
        });
      }
      const retry = panel.getByRole("button", { name: "Повторить", exact: true });
      assert.equal(await retry.isVisible(), true);
      await retry.click();
      await panel.getByRole("switch", { name: "Получать уведомления Telegram" }).waitFor();
      assert.equal(await panel.getByRole("switch").count(), 8);
      assert.equal(reads, 2);
      assert.equal(await panel.getByRole("button", { name: "Повторить" }).count(), 0);
      assert.equal(await panel.locator(".notification-selected-count").innerText(), "Выбрано 7 из 7");
      assert.equal(await panel.locator(".notification-state").innerText(), "Включены");
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
      assert.deepEqual(errors, []);
      if (process.env.VENDORA_UI_SCREENSHOTS) {
        const directory = path.resolve(__dirname, "../../data/ui-review");
        fs.mkdirSync(directory, { recursive: true });
        await page.screenshot({
          path: path.join(directory, "notification-load-recovered-" + width + ".png"),
          animations: "disabled"
        });
      }
    } finally {
      await page.close();
    }
  });
}
