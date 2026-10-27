const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const http = require("node:http");
const { chromium } = require("playwright");

const root = path.resolve(__dirname, "../../shopbot/miniapp/static");
const chatId = "11111111-1111-4111-8111-111111111111";
let browser, server, origin;
const sockets = new Set();
test.before(async () => {
  server = http.createServer((req, res) => {
    const url = new URL(req.url, "http://localhost");
    const name = url.pathname === "/" ? "index.html" : url.pathname.slice(8);
    if (url.pathname !== "/" && (!url.pathname.startsWith("/assets/") || !/^[a-z0-9.-]+$/.test(name))) {
      res.writeHead(404); res.end(); return;
    }
    const file = path.join(root, name);
    if (!fs.existsSync(file)) { res.writeHead(404); res.end(); return; }
    res.writeHead(200, {"Content-Type":name.endsWith(".js") ? "application/javascript" : name.endsWith(".css") ? "text/css" : name.endsWith(".svg") ? "image/svg+xml" : name.endsWith(".png") ? "image/png" : "text/html; charset=utf-8"});
    res.end(name === "index.html" ? fs.readFileSync(file, "utf8").replaceAll("__ASSET_VERSION__", "automation-test") : fs.readFileSync(file));
  });
  server.on("connection", socket => { sockets.add(socket); socket.on("close", () => sockets.delete(socket)); });
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  origin = "http://127.0.0.1:" + server.address().port;
  browser = await chromium.launch({headless:true});
});
test.after(async () => {
  await browser?.close(); sockets.forEach(socket => socket.destroy());
  await new Promise(resolve => server.close(resolve));
});

// Regressions in other Mini App screens must not reintroduce warm accents.
test("Mini App static assets stay inside the cool Vendora color palette", () => {
  const assets=fs.readdirSync(root).filter(name=>/\.(css|js|html|svg)$/.test(name));
  for(const file of assets) {
    const source=fs.readFileSync(path.join(root,file),"utf8");
    for(const match of source.matchAll(/#(?:[0-9a-f]{8}|[0-9a-f]{6}|[0-9a-f]{4}|[0-9a-f]{3})(?![0-9a-f])/gi)) {
      const hex=match[0].slice(1);
      const rgb=hex.length>=6
        ? [hex.slice(0,2),hex.slice(2,4),hex.slice(4,6)].map(v=>parseInt(v,16)/255)
        : [...hex.slice(0,3)].map(v=>parseInt(v+v,16)/255);
      const max=Math.max(...rgb),min=Math.min(...rgb),difference=max-min;
      if(difference===0||max<0.1)continue;
      let hue=max===rgb[0] ? (rgb[1]-rgb[2])/difference
        : max===rgb[1] ? (rgb[2]-rgb[0])/difference+2
          : (rgb[0]-rgb[1])/difference+4;
      hue=(hue*60+360)%360;
      assert.ok(!(hue>=18&&hue<=65&&difference/max>=0.18),
        file+" contains warm-colored "+match[0]+" (hue "+Math.round(hue)+")");
    }
  }
  const styles=fs.readFileSync(path.join(root,"style.css"),"utf8");
  assert.ok(styles.includes("--notice:")&&styles.includes("--notice-soft:"),
    "Warnings must use the blue informational palette");
  assert.doesNotMatch(styles,/--amber\b|\b(?:yellow|orange|goldenrod)\b/i);
});

async function setup(width) {
  const page = await browser.newPage({viewport:{width, height:820}, isMobile:width < 600, hasTouch:width < 600, deviceScaleFactor:1});
  const failures = [], calls = [], apiFailures = [];
  page.on("pageerror", error => failures.push(error.stack || error.message));
  await page.route("https://telegram.org/js/telegram-web-app.js", route => route.fulfill({status:200, contentType:"application/javascript", body:
    'window.Telegram={WebApp:{initData:"test",ready(){},expand(){},BackButton:{hide(){},show(){},onClick(){}},disableClosingConfirmation(){},enableClosingConfirmation(){}}};'}));
  const product = {id:10,name:"Аккаунт Rockstar",kind:"account",enabled:true,available:5};
  const state = {
    can_edit:true, settings:{enabled:false, manual_pause_minutes:30, chat_interval:60, timezone:"Europe/Moscow", days:[0,1,2,3,4], start:"09:00", end:"18:00"},
    templates:[{id:1,name:"Инструкция по входу",text:"Здравствуйте, {buyer_name}! Уточните ошибку входа.",category:"Инструкции",keywords:["войти"],product_ids:[],revision:1,rules:[],uses:3,favorite:1}],
    products:[product], categories:[], rules:[], variables:{buyer_name:"Имя покупателя",shop_name:"Название магазина",product_name:"Название товара",order_id:"Номер заказа"},
    events:{first_message:"Первое сообщение покупателя",message:"Новое сообщение",keywords:"Сообщение с ключевыми словами",paid:"Оплата заказа",delivered:"Успешная автовыдача",completed:"Завершение сделки",problem:"Проблема по сделке",refund:"Возврат средств",outside_hours:"Сообщение в нерабочее время"},
    template_categories:["Приветствия","Инструкции","Прочее"], scenarios:[{name:"Приветствие",event:"first_message",text:"Здравствуйте, {buyer_name}!"}],
    statuses:{sent:"Отправлено",skipped:"Пропущено",review:"Требуется проверка"}, stats:{sent:2},
    automation:{active:false, paused:false,needs_attention:false}, chatDeals:[], rejectSettings:false,
  };
  const message = {id:"incoming",text:"Как ВОЙТИ в аккаунт?",outgoing:false,system:false,created_at:"2026-10-19T10:00:00Z",item:{name:product.name}};
  await page.route("**/api/**", route => {
    const req = route.request(), endpoint = new URL(req.url()).pathname.replace("/api/shops/1", ""), method = req.method();
    let body; try { body = req.postDataJSON(); } catch {}
    calls.push({endpoint,method,body});
    const respond = (value, status = 200) => {
      if (status >= 400) apiFailures.push({endpoint, status, error:value.error});
      return route.fulfill({status,contentType:"application/json",body:JSON.stringify(value)});
    };
    if (endpoint === "/api/session") return respond({selected_shop:1,user:{id:123,name:"Продавец"},shops:[{id:1,name:"Магазин",enabled:true,role:"owner"}],can_register:false});
    if (endpoint === "/overview") return respond({products:1,available:5,waiting:0,paused:false,last_poll:"Проверено",last_error:""});
    if (endpoint === "/products") return respond({products:state.products});
    if (endpoint === "/automation") return respond(state);
    if (endpoint === "/chats") return respond({chats:[{id:chatId,buyer:"Алексей",unread:1,last_message:message,automation:state.automation}],next_cursor:null});
    if (endpoint === "/chats/" + chatId) return respond({chat:{id:chatId,buyer:"Алексей",can_reply:true,automation:state.automation,deals:state.chatDeals,last_message:message},messages:[message],next_cursor:null});
    if (endpoint.endsWith("/read")) return respond({read:true});
    if (endpoint === "/automation/settings") {
      if (state.rejectSettings) return respond({error:"Не удалось сохранить"},503);
      state.settings = body; return respond(body);
    }
    if (/^\/automation\/categories\/\d+$/.test(endpoint) && method === "DELETE") {
      const id = Number(endpoint.split("/").at(-1));
      const index = state.categories.findIndex(category => category.id === id);
      if (index < 0) return respond({error:"Категория недоступна"},400);
      state.categories.splice(index,1);
      return respond({deleted:true});
    }
    if (endpoint === "/automation/test") return respond({test_only:true,decisions:state.previewDecisions || [{rule_id:0,rule_name:body.rule.name,matched:true,reason:"Условия выполнены",text:"Здравствуйте, Алексей!",variables:{buyer_name:"Алексей"}}]});
    if (endpoint === "/automation/rules" && method === "POST") {
      const rule = {...body,id:20,revision:1,sent:0}; state.rules.push(rule); return respond(rule,201);
    }
    if (/^\/automation\/rules\/\d+$/.test(endpoint) && method === "PATCH") {
      if (state.rejectRules) return respond({error:"Не удалось сохранить правило"},503);
      const index = state.rules.findIndex(rule => rule.id === Number(endpoint.split("/").at(-1)));
      if (index < 0) return respond({error:"Правило не найдено"},404);
      state.rules[index] = {...state.rules[index],...body,revision:state.rules[index].revision + 1};
      return respond(state.rules[index]);
    }
    if (endpoint === "/automation/templates/1/render") return respond({text:"Здравствуйте, Алексей! Уточните ошибку входа.",variables:{buyer_name:"Алексей"}});
    if (endpoint === "/automation/templates/2/render") {
      const selected=state.chatDeals.find(deal=>deal.id===body?.deal_id);
      return respond({text:"Заказ "+(selected?.id||"НЕ ВЫБРАН")+": "+(selected?.name||"не указан"),variables:{}});
    }
    if (endpoint === "/automation/templates/1/usage") return respond({saved:true});
    if (endpoint === "/automation/chats/" + chatId) { Object.assign(state.automation, body); return respond(state.automation); }
    if (endpoint === "/automation/history") return respond({history:[]});
    return respond({error:"Unexpected test request: " + endpoint},404);
  });
  await page.goto(origin);
  try {
    await page.locator(".sidebar:visible, .bottom-nav:visible")
      .getByRole("button", {name:"Сообщения",exact:true}).click({timeout:5000});
  } catch(error) {
    const diag=await page.evaluate(()=>({
      body:document.body?.innerText.slice(0,600),
      boot:document.documentElement.className,
      scripts:[...document.scripts].map(s=>s.src),
    }));
    throw new Error("Mini App startup failed: "+JSON.stringify(diag)+" errors:"+failures.join(";")+" "+error.message);
  }
  return {page,state,calls,failures,apiFailures};
}

function sampleRule(extra = {}) {
  return {id:20,name:"Помощь со входом",event:"keywords",scope:"products",product_ids:[10],category_ids:[],
    keywords:["войти"],text:"Здравствуйте, {buyer_name}! Поможем разобраться со входом.",template_id:null,
    enabled:true,delay:0,priority:0,cooldown:3600,max_replies:1,once:"chat",schedule:"always",
    deal_states:[],pause_on_manual:true,attention:false,revision:1,sent:2,...extra};
}

async function cleanScreenshot(page, name, apiFailures) {
  assert.deepEqual(apiFailures,[], "Normal screenshots must come from successful API requests");
  assert.equal(await page.locator(".reply-save-error:visible, .form-error:visible:not(:empty), #toast.error.visible").count(),0);
  await page.waitForFunction(() => [...document.images].every(img => img.complete && img.naturalWidth > 0));
  fs.mkdirSync(path.resolve(__dirname,"../../data/autoreplies-qa"),{recursive:true});
  await page.screenshot({path:path.resolve(__dirname,`../../data/autoreplies-qa/${name}.png`)});
}

for (const width of [320, 360, 390, 768, 1280]) {
  test(`spacing and clean normal-state screenshots at ${width}px`, async () => {
    const {page,state,failures,apiFailures} = await setup(width);
    state.settings.enabled = true;
    state.rules = [sampleRule(), sampleRule({id:21,name:"Инструкция после покупки товара с дополнительными настройками",enabled:false})];
    state.templates.push({id:2,name:"Инструкция для покупателя с подробным описанием",text:"Спасибо за покупку!\nЕсли понадобится помощь, напишите нам в этот чат.",category:"Инструкции",keywords:[],product_ids:[],revision:1,rules:[],uses:0,favorite:0});
    try {
      await page.getByRole("navigation",{name:"Разделы сообщений"}).getByRole("button",{name:"Автоответы"}).click();
      await page.getByRole("heading",{name:"Помощь со входом",exact:true}).waitFor();
      await auditSpacing(page);
      await cleanScreenshot(page, `rules-${width}`, apiFailures);
      await page.getByRole("button",{name:"Расписание и частота",exact:true}).click();
      await auditSpacing(page);
      await cleanScreenshot(page, `schedule-${width}`, apiFailures);
      await page.getByRole("button",{name:"Закрыть окно",exact:true}).click();
      await page.getByRole("navigation",{name:"Разделы сообщений"}).getByRole("button",{name:"Шаблоны"}).click();
      await page.getByRole("heading",{name:"Инструкция по входу",exact:true}).waitFor();
      await auditSpacing(page);
      await cleanScreenshot(page, `templates-${width}`, apiFailures);
      await page.getByRole("navigation",{name:"Разделы сообщений"}).getByRole("button",{name:"Чаты",exact:true}).click();
      await page.locator(".chat-row").click();
      await page.getByRole("button",{name:"Быстрые ответы",exact:true}).click();
      await page.getByRole("heading",{name:"Быстрые ответы",exact:true}).waitFor();
      await auditSpacing(page);
      await cleanScreenshot(page, `quick-${width}`, apiFailures);
      await page.setViewportSize({width,height:600});
      await auditSpacing(page);
      assert.deepEqual(failures,[]);
    } finally { await page.close(); }
  });
}

for (const width of [320,360,390,768,1280]) {
  test(`message layout tolerates different system fonts at ${width}px`, async () => {
    const {page,state,failures,apiFailures} = await setup(width);
    state.rules = [sampleRule()];
    try {
      const font = await page.addStyleTag({content:"body { font-family:Arial, sans-serif; }"});
      for (const family of ["Arial, sans-serif", "Verdana, sans-serif"]) {
        await font.evaluate((node, family) => { node.textContent = `body { font-family:${family}; }`; }, family);
        await page.getByRole("navigation",{name:"Разделы сообщений"}).getByRole("button",{name:"Автоответы",exact:true}).click();
        await page.getByRole("heading",{name:"Помощь со входом",exact:true}).waitFor();
        await auditSpacing(page);
        await page.getByRole("navigation",{name:"Разделы сообщений"}).getByRole("button",{name:"Шаблоны",exact:true}).click();
        await page.getByRole("heading",{name:"Инструкция по входу",exact:true}).waitFor();
        await auditSpacing(page);
      }
      assert.deepEqual(apiFailures,[]);
      assert.deepEqual(failures,[]);
    } finally { await page.close(); }
  });
}

for (const width of [390,1280]) {
  test(`failed save is visible, rolls back the switch and clears only after a successful retry at ${width}px`, async () => {
    const {page,state,apiFailures,failures} = await setup(width);
    state.rules = [sampleRule()];
    try {
      await page.getByRole("navigation",{name:"Разделы сообщений"}).getByRole("button",{name:"Автоответы"}).click();
      const globalToggle = page.getByRole("checkbox",{name:"Автоответы магазина",exact:true});
      state.rejectSettings = true;
      await globalToggle.click();
      await page.getByText("Не удалось сохранить",{exact:true}).waitFor();
      assert.equal(await globalToggle.isChecked(),false);
      assert.equal(await page.locator(".reply-overview .reply-save-error:visible").count(),1);
      state.rejectSettings = false;
      await globalToggle.click();
      await page.waitForFunction(() => document.querySelector('.reply-overview input[type="checkbox"]')?.checked);
      assert.equal(await page.locator(".reply-save-error:visible").count(),0);
      const ruleToggle = page.getByRole("checkbox",{name:"Автоответ «Помощь со входом»",exact:true});
      state.rejectRules = true;
      await ruleToggle.click();
      await page.getByText("Не удалось сохранить правило",{exact:true}).waitFor();
      assert.equal(await ruleToggle.isChecked(),true);
      state.rejectRules = false;
      await ruleToggle.click();
      await page.waitForFunction(() => !document.querySelector('.reply-rule-card input[type="checkbox"]')?.checked);
      assert.equal(await page.locator(".reply-save-error:visible, #toast.error.visible").count(),0);
      assert.deepEqual(apiFailures.map(row => row.status),[503,503]);
      assert.deepEqual(failures,[]);
    } finally { await page.close(); }
  });
}

async function auditSpacing(page) {
  const issues = await page.evaluate(() => {
    const issues = [], near = (a,b) => Math.abs(a-b) <= 1;
    if (document.documentElement.scrollWidth > innerWidth) {
      const overflowing = [...document.querySelectorAll("body *")].filter(node => {
        const box = node.getBoundingClientRect();
        return box.width && (box.left < -1 || box.right > innerWidth + 1);
      }).slice(0,8).map(node => ({element:node.tagName.toLowerCase(),class:node.className.baseVal ?? node.className,right:node.getBoundingClientRect().right}));
      issues.push(`Horizontal page overflow: ${JSON.stringify(overflowing)}`);
    }
    document.querySelectorAll(".reply-card").forEach((card,index) => {
      const css = getComputedStyle(card), padding = [css.paddingTop,css.paddingRight,css.paddingBottom,css.paddingLeft].map(parseFloat);
      if (!padding.every(value => near(value,padding[0]))) issues.push(`Card ${index}: unequal padding ${padding}`);
      const outer = card.getBoundingClientRect();
      for (const child of card.children) {
        const box = child.getBoundingClientRect();
        if (box.width && (box.left < outer.left || box.right > outer.right + 1)) issues.push(`Card ${index}: overflowing ${child.className}`);
      }
    });
    for (const selector of [".reply-filters", ".reply-quick-filters", ".reply-overview-actions"]) {
      document.querySelectorAll(selector).forEach(row => {
        const boxes = [...row.children].filter(node => node.getClientRects().length).map(node => node.getBoundingClientRect());
        if (boxes.length > 1 && !boxes.every(box => near(box.top,boxes[0].top) && near(box.bottom,boxes[0].bottom))) {
          issues.push(`${selector}: controls misaligned ${JSON.stringify(boxes.map(box => ({y:box.y,height:box.height})))}`);
        }
      });
    }
    document.querySelectorAll("dialog[open]").forEach(modal => {
      const box = modal.getBoundingClientRect();
      if (box.left < -1 || box.right > innerWidth + 1 || box.top < -1 || box.bottom > innerHeight + 1) issues.push("Dialog outside viewport");
      if (modal.scrollWidth > modal.clientWidth) issues.push("Dialog horizontal overflow");
      const heading = modal.querySelector(".modal-head h2");
      const first = modal.querySelector(".modal-body > div");
      if (heading && first && !near(heading.getBoundingClientRect().left,first.getBoundingClientRect().left)) issues.push("Dialog heading and body left edges differ");
      modal.querySelectorAll(".field > input:not([type=checkbox]), .field > select, .reply-form-section > textarea").forEach(input => {
        const rect = input.getBoundingClientRect(), body = modal.querySelector(".modal-body").getBoundingClientRect();
        if (rect.width && (rect.left < body.left || rect.right > body.right + 1)) issues.push("Field outside dialog body");
      });
    });
    return issues;
  });
  assert.deepEqual(issues,[]);
}

for (const width of [390, 1280]) {
  test(`message tabs, rule simulation and saved switches at ${width}px`, async () => {
    const {page,state,calls,failures,apiFailures} = await setup(width);
    try {
      await page.getByRole("navigation",{name:"Разделы сообщений"}).getByRole("button",{name:"Автоответы"}).click();
      await page.getByRole("heading",{name:"Создайте первый автоответ"}).waitFor();
      assert.equal(await page.getByRole("button",{name:"Создать автоответ",exact:true}).count(),1);
      await page.getByRole("button",{name:"Создать автоответ",exact:true}).first().click();
      await page.getByRole("button",{name:"Приветствие",exact:true}).click();
      await page.getByLabel("Название",{exact:true}).fill("Помощь со входом");
      await page.getByLabel("Когда отвечать").selectOption("keywords");
      await page.getByLabel("Слова и фразы через запятую").fill("войти, пароль");
      await page.getByLabel("Для каких товаров").selectOption("products");
      await page.getByRole("checkbox",{name:"Аккаунт Rockstar",exact:true}).check();
      await page.getByText("Предпросмотр и проверка",{exact:true}).click();
      await page.getByRole("button",{name:"Проверить правило",exact:true}).click();
      await page.getByText("Проверка завершена. Сообщения покупателям не отправлялись.").waitFor();
      assert.equal(calls.filter(call => call.endpoint.endsWith("/messages")).length,0);
      await page.getByRole("button",{name:"Сохранить автоответ"}).click();
      await page.getByRole("heading",{name:"Помощь со входом",exact:true}).waitFor();
      assert.equal(state.rules[0].enabled,false);
      assert.deepEqual(state.rules[0].product_ids,[10]);
      await page.getByRole("button",{name:"Включённые",exact:true}).click();
      await page.getByRole("heading",{name:"Таких автоответов нет"}).waitFor();
      await page.getByRole("button",{name:"Сбросить фильтры",exact:true}).click();
      await page.getByRole("heading",{name:"Помощь со входом",exact:true}).waitFor();
      await page.getByRole("checkbox",{name:"Автоответы магазина"}).click();
      await page.waitForFunction(() => document.querySelector('.reply-overview input[type="checkbox"]')?.checked);
      assert.equal(state.settings.enabled,true);
      assert.doesNotMatch(await page.locator("#main").innerText(), /\b(?:null|undefined)\b/);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth),false);
      assert.deepEqual(apiFailures,[]);
      assert.deepEqual(failures,[]);
    } finally { await page.close(); }
  });

  test(`quick replies preserve the draft and never send automatically at ${width}px`, async () => {
    const {page,calls,failures,apiFailures} = await setup(width);
    try {
      await page.locator(".chat-row").click();
      const input = page.getByLabel("Сообщение покупателю",{exact:true});
      await input.fill("Мой черновик");
      await page.getByRole("button",{name:"Быстрые ответы",exact:true}).click();
      await page.getByText("Подходит к вопросу",{exact:true}).waitFor();
      const favorite=page.locator(".reply-quick-favorite");
      await favorite.click();
      assert.equal(await favorite.locator("input").isChecked(),true);
      assert.equal(await favorite.evaluate(node=>getComputedStyle(node).borderTopColor),
        "rgb(38, 122, 120)");
      await favorite.click();
      assert.equal(await favorite.locator("input").isChecked(),false);
      if (width < 600) assert.equal(await page.getByLabel("Поиск быстрых ответов").evaluate(node => node === document.activeElement),false);
      assert.doesNotMatch(await page.locator(".reply-quick-list").innerText(), /\b(?:null|undefined)\b/);
      await cleanScreenshot(page, `quick-${width}`, apiFailures);
      await page.getByLabel("Поиск быстрых ответов").fill("вход");
      await page.locator(".reply-quick-item").click();
      await page.getByRole("heading",{name:"Заменить черновик?"}).waitFor();
      await page.getByRole("button",{name:"Отмена",exact:true}).click();
      assert.equal(await input.inputValue(),"Мой черновик");
      await page.locator(".reply-quick-item").click();
      await page.getByRole("button",{name:"Заменить",exact:true}).click();
      await page.waitForFunction(() => document.querySelector('.message-compose textarea').value.includes('Здравствуйте, Алексей!'));
      assert.equal(calls.filter(call => call.endpoint.endsWith("/messages")).length,0);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth),false);
      const box = await input.boundingBox(); assert.ok(box.width > 150 && box.y + box.height <= 820);
      await cleanScreenshot(page, `chat-${width}`, apiFailures);
      assert.deepEqual(failures,[]);
    } finally { await page.close(); }
  });

  test(`quick replies require explicit order for placeholders in multi-deal chat at ${width}px`, async () => {
    const {page,state,calls,failures} = await setup(width);
    const firstId="22222222-2222-4222-8222-222222222222";
    const secondId="33333333-3333-4333-8333-333333333333";
    state.chatDeals=[
      {id:firstId,name:"Аккаунт Rockstar"},
      {id:secondId,name:"Аккаунт Fortnite"},
    ];
    state.templates.push({id:2,name:"Статус заказа",text:"Заказ {order_id}: {product_name}",
      category:"Инструкции",keywords:[],product_ids:[10],revision:1,rules:[],uses:0,favorite:false});
    try {
      await page.locator(".chat-row").click();
      const input=page.getByLabel("Сообщение покупателю",{exact:true});
      await page.getByRole("button",{name:"Быстрые ответы",exact:true}).click();
      const popup=page.getByRole("dialog");
      const selector=popup.getByLabel("Заказ для подстановки данных");
      assert.equal(await selector.inputValue(),"");
      assert.match(await popup.locator(".reply-quick-count").innerText(),/Найдено ответов: 2 из 2/);
      const contextual=popup.locator(".reply-quick-item").filter({hasText:"Статус заказа"});
      await contextual.click();
      await popup.getByText(/Выберите нужный заказ, чтобы не подставить данные другой покупки/).waitFor();
      assert.equal(await selector.evaluate(node=>document.activeElement===node),true);
      assert.equal(await input.inputValue(),"");
      assert.equal(calls.filter(c=>c.endpoint==="/automation/templates/2/render").length,0);
      assert.equal(calls.filter(c=>c.endpoint.endsWith("/messages")&&c.method==="POST").length,0);
      await selector.selectOption(secondId);
      assert.equal(await popup.locator(".form-error").innerText(),"");
      assert.match(await popup.locator(".reply-quick-scope").innerText(),/Аккаунт Rockstar/);
      await contextual.click();
      await page.waitForFunction(id=>document.querySelector(".message-compose textarea")?.value.includes(id),secondId);
      assert.equal(await input.inputValue(),"Заказ "+secondId+": Аккаунт Fortnite");
      const renderCalls=calls.filter(c=>c.endpoint==="/automation/templates/2/render");
      assert.deepEqual(renderCalls.map(c=>c.body?.deal_id),[secondId]);
      assert.equal(calls.filter(c=>c.endpoint.endsWith("/messages")&&c.method==="POST").length,0);
      await page.getByRole("button",{name:"Быстрые ответы",exact:true}).click();
      const secondPopup=page.getByRole("dialog");
      await secondPopup.getByLabel("Поиск быстрых ответов").fill("НЕСУЩЕСТВУЮЩИЙ");
      await secondPopup.getByRole("heading",{name:"Ничего не найдено"}).waitFor();
      await secondPopup.getByRole("button",{name:"Сбросить фильтры"}).click();
      assert.match(await secondPopup.locator(".reply-quick-count").innerText(),/Найдено ответов: 2 из 2/);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
      assert.deepEqual(failures,[]);
    } finally { await page.close(); }
  });

  test(`category deletion requires confirmation and keeps the other categories at ${width}px`, async () => {
    const {page,state,calls,failures,apiFailures} = await setup(width);
    state.categories.push(
      {id:7,name:"Игры",product_ids:[10]},
      {id:8,name:"Программы",product_ids:[]},
    );
    try {
      await page.getByRole("navigation",{name:"Разделы сообщений"}).getByRole("button",{name:"Автоответы"}).click();
      const section = page.locator(".reply-categories");
      assert.equal(await section.evaluate(node => node.open),false);
      assert.equal(await section.getByText("Настроить",{exact:true}).isVisible(),true);
      assert.match(await section.locator("summary").innerText(),/Создано: 2/);
      await section.locator("summary").click();
      assert.equal(await section.evaluate(node => node.open),true);
      const remove = page.getByRole("button",{name:"Удалить категорию «Игры»",exact:true});
      await remove.click();
      await page.getByRole("heading",{name:"Удалить категорию «Игры»?"}).waitFor();
      await page.getByRole("button",{name:"Отмена",exact:true}).click();
      assert.equal(state.categories.length,2);
      assert.equal(calls.filter(call => call.endpoint === "/automation/categories/7" && call.method === "DELETE").length,0);

      await remove.click();
      await page.getByRole("button",{name:"Удалить категорию",exact:true}).last().click();
      await page.waitForFunction(() => document.querySelector(".reply-categories summary")?.textContent.includes("Создано: 1"));
      await page.getByRole("button",{name:"Программы · 0"}).waitFor();
      assert.equal(await page.locator(".reply-categories").evaluate(node => node.open),true);
      assert.deepEqual(state.categories.map(category => category.id),[8]);
      assert.equal(calls.filter(call => call.endpoint === "/automation/categories/7" && call.method === "DELETE").length,1);

      await page.getByRole("button",{name:"Программы · 0"}).click();
      await page.getByRole("heading",{name:"Изменить категорию товаров"}).waitFor();
      await page.locator("dialog[open]").getByRole("button",{name:"Удалить категорию"}).click();
      await page.getByRole("heading",{name:"Удалить категорию «Программы»?"}).waitFor();
      await page.getByRole("button",{name:"Удалить категорию",exact:true}).last().click();
      await page.waitForFunction(() => document.querySelector(".reply-categories summary")?.textContent.includes("Создавайте группы товаров"));
      assert.equal(await page.locator(".reply-category-row").count(),0);
      assert.deepEqual(state.categories,[]);
      assert.equal(await page.locator(".reply-categories").evaluate(node => node.open),true);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth),false);
      assert.deepEqual(apiFailures,[]);
      assert.deepEqual(failures,[]);
    } finally { await page.close(); }
  });

  test(`rule form keeps advanced options optional and previews the buyer message at ${width}px`, async () => {
    const {page,calls,failures,apiFailures} = await setup(width);
    try {
      await page.getByRole("navigation",{name:"Разделы сообщений"}).getByRole("button",{name:"Автоответы"}).click();
      await page.getByRole("button",{name:"Создать автоответ",exact:true}).click();
      await page.getByRole("heading",{name:"С чего начнём?"}).waitFor();
      await cleanScreenshot(page, `scenarios-${width}`, apiFailures);
      await page.getByRole("button",{name:"Приветствие",exact:true}).click();
      assert.equal(await page.getByText("Дополнительные настройки",{exact:true}).evaluate(node => node.parentElement.open),false);
      assert.equal(await page.getByRole("button",{name:"Изменить только для этого правила"}).isVisible(),false);
      await page.getByLabel("Текст ответа",{exact:true}).fill("Здравствуйте, {buyer_name}! Добро пожаловать в {shop_name}.");
      await page.getByText("Как увидит покупатель",{exact:true}).click();
      assert.equal(await page.locator(".reply-buyer-bubble").innerText(),"Здравствуйте, Алексей! Добро пожаловать в Магазин.");
      await page.getByLabel("Содержание ответа",{exact:true}).selectOption("1");
      assert.equal(await page.getByLabel("Текст ответа",{exact:true}).isDisabled(),true);
      await page.getByRole("button",{name:"Изменить только для этого правила"}).click();
      assert.equal(await page.getByLabel("Текст ответа",{exact:true}).isEditable(),true);
      assert.match(await page.getByLabel("Текст ответа",{exact:true}).inputValue(),/Уточните ошибку входа/);
      await page.getByLabel("Текст ответа",{exact:true}).blur();
      await page.locator("dialog[open] .modal-body").evaluate(node => { node.scrollTop = 0; });
      await auditSpacing(page);
      await cleanScreenshot(page, `editor-${width}`, apiFailures);
      assert.equal(await page.locator("dialog[open]").evaluate(node => node.scrollWidth > node.clientWidth),false);
      assert.equal(calls.filter(call => call.method !== "GET").length,0);
      assert.deepEqual(failures,[]);
    } finally { await page.close(); }
  });

  test(`template library searches, filters and keeps extra actions in a keyboard accessible menu at ${width}px`, async () => {
    const {page,state,failures,apiFailures} = await setup(width);
    state.templates.push({id:2,name:"Как оплатить заказ",text:"Оплатите заказ на странице товара.",category:"Оплата",keywords:[],product_ids:[],revision:1,rules:[],uses:0,favorite:0});
    try {
      await page.getByRole("navigation",{name:"Разделы сообщений"}).getByRole("button",{name:"Шаблоны"}).click();
      await page.getByRole("heading",{name:"Как оплатить заказ"}).waitFor();
      assert.equal(await page.locator(".reply-template-card").count(),2);
      await page.getByRole("button",{name:"Избранные",exact:true}).click();
      assert.equal(await page.locator(".reply-template-card").count(),1);
      await page.getByLabel("Поиск шаблонов").fill("Неизвестный ответ");
      await page.getByRole("heading",{name:"Ничего не найдено"}).waitFor();
      await page.getByRole("button",{name:"Сбросить фильтры",exact:true}).click();
      assert.equal(await page.locator(".reply-template-card").count(),2);
      const menu = page.getByLabel("Другие действия с шаблоном «Инструкция по входу»",{exact:true});
      await menu.click();
      await page.getByRole("button",{name:"Дублировать",exact:true}).waitFor();
      const box = await page.locator(".reply-actions-menu[open] .reply-menu-content").boundingBox();
      assert.ok(box.x >= 0 && box.x + box.width <= width);
      await menu.press("Escape");
      assert.equal(await page.getByRole("button",{name:"Дублировать",exact:true}).isVisible(),false);
      await auditSpacing(page);
      await cleanScreenshot(page, `templates-${width}`, apiFailures);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth),false);
      assert.deepEqual(failures,[]);
    } finally { await page.close(); }
  });
}



for (const width of [320,390,1280]) {
  test("editor checks new active rules and offers compact step navigation at "+width+"px", async () => {
    const {page,state,calls,failures,apiFailures}=await setup(width);
    try {
      await page.getByRole("navigation",{name:"Разделы сообщений"})
        .getByRole("button",{name:"Автоответы",exact:true}).click();
      await page.getByRole("button",{name:"Создать автоответ",exact:true}).click();
      await page.getByRole("button",{name:"Приветствие",exact:true}).click();
      const popup=page.getByRole("dialog");
      const steps=popup.getByRole("navigation",{name:"Шаги настройки автоответа"});
      assert.equal(await steps.getByRole("button").count(),3);
      await steps.getByRole("button",{name:"2 · Сообщение"}).click();
      await popup.getByLabel("Текст ответа", {exact:true}).waitFor();
      await steps.getByRole("button",{name:"1 · Условия"}).click();
      await popup.getByRole("checkbox",{name:"Включить после сохранения"}).check();
      await popup.getByRole("button",{name:"Сохранить автоответ"}).click();
      await popup.getByText(/Перед включением проверьте правило на примере/).last().waitFor();
      assert.equal(calls.filter(row=>row.endpoint==="/automation/rules"&&row.method==="POST").length,0);
      assert.equal(await popup.locator(".reply-editor-check").evaluate(node=>node.open),true);
      const quickTest=popup.getByRole("button",{name:"Проверить условия автоответа"});
      const save=popup.getByRole("button",{name:"Сохранить автоответ"});
      const saveBox=await save.boundingBox(),testBox=await quickTest.boundingBox();
      assert.ok(testBox && saveBox && saveBox.x>testBox.x && testBox.height>=40 && saveBox.height>=40);
      await quickTest.click();
      await popup.getByText("Проверка завершена. Сообщения покупателям не отправлялись.").waitFor();
      assert.match(await popup.locator(".reply-editor-test-state").innerText(),/Проверено:/);
      await popup.getByLabel("Название",{exact:true}).fill("Новый автоответ");
      await popup.getByText("Условия изменены. Проверьте правило ещё раз.").waitFor();
      assert.match(await popup.locator(".reply-editor-test-state").innerText(),/Условия изменены/);
      await save.click();
      await popup.getByText(/Перед включением проверьте правило на примере/).last().waitFor();
      assert.equal(calls.filter(row=>row.endpoint==="/automation/rules"&&row.method==="POST").length,0);
      await quickTest.click();
      await popup.getByText("Проверка завершена. Сообщения покупателям не отправлялись.").waitFor();
      if(process.env.VENDORA_UI_SCREENSHOTS) {
        const directory=path.resolve(__dirname,"../../data/ui-review");
        fs.mkdirSync(directory,{recursive:true});
        await page.screenshot({path:path.join(directory,"autoreply-editor-check-"+width+".png"),animations:"disabled"});
      }
      await save.click();
      await page.getByRole("heading",{name:"Новый автоответ",exact:true}).waitFor();
      const post=calls.filter(row=>row.endpoint==="/automation/rules"&&row.method==="POST");
      assert.equal(post.length,1);
      assert.equal(post[0].body.enabled,true);
      assert.equal(state.rules.length,1);
      assert.equal(calls.filter(row=>row.endpoint.endsWith("/messages")&&row.method==="POST").length,0);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
      assert.deepEqual(apiFailures,[]);
      assert.deepEqual(failures,[]);
    } finally {await page.close();}
  });

  test("editor allows saving a disabled rule without simulation at "+width+"px", async () => {
    const {page,state,calls,failures,apiFailures}=await setup(width);
    try {
      await page.getByRole("navigation",{name:"Разделы сообщений"})
        .getByRole("button",{name:"Автоответы",exact:true}).click();
      await page.getByRole("button",{name:"Создать автоответ",exact:true}).click();
      await page.getByRole("button",{name:"Приветствие",exact:true}).click();
      const popup=page.getByRole("dialog");
      assert.equal(await popup.getByRole("checkbox",{name:"Включить после сохранения"}).isChecked(),false);
      await popup.getByRole("button",{name:"Сохранить автоответ"}).click();
      await page.getByRole("heading",{name:"Приветствие",exact:true}).waitFor();
      assert.equal(state.rules.length,1);
      assert.equal(state.rules[0].enabled,false);
      assert.equal(calls.filter(row=>row.endpoint==="/automation/test").length,0);
      assert.deepEqual(apiFailures,[]);
      assert.deepEqual(failures,[]);
    } finally {await page.close();}
  });
}


for (const width of [320,390,1280]) {
  test("rule simulation explains conflicts and uses chosen shop-local time at "+width+"px", async () => {
    const {page,state,calls,failures,apiFailures}=await setup(width);
    state.rules=[
      sampleRule({name:"Общий ответ",event:"message",scope:"shop",product_ids:[],keywords:[],priority:1000}),
      sampleRule({id:21,name:"Ответ для товара",event:"message",scope:"products",
        product_ids:[10],keywords:[],priority:-1000}),
    ];
    state.previewDecisions=[
      {rule_id:21,rule_name:"Ответ для товара",is_draft:false,matched:true,
        scope:"products",priority:-1000,position:1,reason:"Условия выполнены",
        text:"Ответ для товара",variables:{}},
      {rule_id:20,rule_name:"Общий ответ",is_draft:true,matched:false,
        scope:"shop",priority:1000,position:2,
        reason:"Первым выбрано правило «Ответ для товара». Порядок: товар → категория → магазин, затем числовой приоритет и порядок создания.",
        text:"Общий ответ",variables:{}},
    ];
    try {
      await page.getByRole("navigation",{name:"Разделы сообщений"})
        .getByRole("button",{name:"Автоответы",exact:true}).click();
      const card=page.locator(".reply-rule-card").filter({hasText:"Общий ответ"});
      await card.getByText("Приоритет: 1000").waitFor();
      await card.getByRole("button",{name:"Изменить"}).click();
      const popup=page.getByRole("dialog");
      await popup.getByText("Предпросмотр и проверка",{exact:true}).click();
      await popup.getByText("Изменить условия примера",{exact:true}).click();
      const time=popup.getByLabel("Время события в часовом поясе магазина");
      await time.fill("2026-10-26T20:00");
      await popup.getByRole("button",{name:"Проверить правило",exact:true}).click();
      await popup.getByText("Для этого примера первым сработает: «Ответ для товара».").waitFor();
      assert.match(await popup.locator(".reply-editor-test-state").innerText(),/не сработало/);
      assert.match(await popup.locator(".reply-test-item").nth(0).innerText(),/В очереди: 1 · Для товара · Приоритет -1000/);
      assert.match(await popup.locator(".reply-test-item").nth(1).innerText(),/В очереди: 2 · Для магазина · Приоритет 1000/);
      assert.match(await popup.locator(".reply-test-item").nth(1).innerText(),/Первым выбрано правило «Ответ для товара»/);
      const sims=calls.filter(c=>c.endpoint==="/automation/test");
      assert.equal(sims.length,1);
      assert.equal(sims[0].body.at,"2026-10-26T20:00");
      assert.equal(calls.filter(c=>c.endpoint.endsWith("/messages")&&c.method==="POST").length,0);
      if(process.env.VENDORA_UI_SCREENSHOTS) {
        const directory=path.resolve(__dirname,"../../data/ui-review");
        fs.mkdirSync(directory,{recursive:true});
        await page.screenshot({path:path.join(directory,"autoreply-conflict-"+width+".png"),animations:"disabled"});
      }
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
      assert.deepEqual(apiFailures,[]);
      assert.deepEqual(failures,[]);
    } finally {await page.close();}
  });
}


for (const width of [320,390,1280]) {
  test("editor always shows simulation verdict next to save controls at "+width+"px", async () => {
    const {page,state,calls,failures,apiFailures}=await setup(width);
    try {
      await page.getByRole("navigation",{name:"Разделы сообщений"})
        .getByRole("button",{name:"Автоответы",exact:true}).click();
      await page.getByRole("button",{name:"Создать автоответ",exact:true}).click();
      await page.getByRole("button",{name:"Приветствие",exact:true}).click();
      const popup=page.getByRole("dialog");
      const verdict=popup.locator(".modal-actions .reply-editor-footer-summary");
      const quickTest=popup.getByRole("button",{name:"Проверить условия автоответа"});
      // The status is a lightweight native footer row, not a warning card.
      const styling=await verdict.evaluate(node=>({
        background:getComputedStyle(node).backgroundColor,
        border:getComputedStyle(node).borderTopWidth,
        indicator:node.querySelector(".reply-editor-footer-indicator")?.getBoundingClientRect().width,
        detailsBorder:getComputedStyle(node.querySelector(".reply-editor-footer-details")).borderTopWidth,
      }));
      assert.equal(styling.background,"rgba(0, 0, 0, 0)");
      assert.equal(styling.border,"0px");
      assert.ok(styling.indicator>=6&&styling.indicator<=9);
      assert.equal(styling.detailsBorder,"0px");
      assert.equal(await verdict.getAttribute("data-state"),"idle");
      await verdict.getByText("Не проверено").waitFor();
      await verdict.getByRole("button",{name:"Подробности проверки автоответа"}).click();
      assert.equal(await popup.locator(".reply-editor-check").evaluate(node=>node.open),true);
      await quickTest.click();
      await popup.getByText("Проверка завершена. Сообщения покупателям не отправлялись.").waitFor();
      await verdict.getByText("Правило подходит").waitFor();
      assert.equal(await verdict.getAttribute("data-state"),"success");

      // The body is long, but the result and both actions stay on screen.
      await popup.locator(".modal-body").evaluate(node=>{node.scrollTop=node.scrollHeight;});
      const geometry=await popup.evaluate(dialog=>{
        const verdict=dialog.querySelector(".reply-editor-footer-summary").getBoundingClientRect();
        const actions=dialog.querySelector(".modal-actions").getBoundingClientRect();
        const buttons=[...dialog.querySelectorAll(".modal-actions > .button")]
          .map(node=>node.getBoundingClientRect());
        return {top:verdict.top,bottom:verdict.bottom,
          buttonsTop:Math.min(...buttons.map(b=>b.top)),
          actionBottom:actions.bottom,viewportHeight:innerHeight,
          dialogBottom:dialog.getBoundingClientRect().bottom,overflow:dialog.scrollWidth>dialog.clientWidth};
      });
      assert.ok(geometry.top>=0&&geometry.bottom<geometry.buttonsTop &&
        geometry.actionBottom<=geometry.viewportHeight+1&&!geometry.overflow,
        JSON.stringify({width,geometry}));
      if(width===320) {
        const wraps=await popup.evaluate(dialog=>
          [...dialog.querySelectorAll(".reply-editor-steps .button, .modal-actions > .button:not(.primary)")]
            .map(node=>({text:node.innerText,scroll:node.scrollWidth,
              available:node.clientWidth,whiteSpace:getComputedStyle(node).whiteSpace})));
        assert.ok(wraps.every(node=>node.whiteSpace==="nowrap"&&node.scroll<=node.available+1),
          JSON.stringify(wraps));
      }

      await popup.getByLabel("Название",{exact:true}).fill("Изменённое приветствие");
      await verdict.getByText("Проверка устарела").waitFor();
      assert.equal(await verdict.getAttribute("data-state"),"stale");

      state.previewDecisions=[
        {rule_id:21,rule_name:"Приоритетный ответ",matched:true,
          reason:"Условия выполнены",text:"Другой ответ",variables:{}},
        {rule_id:0,rule_name:"Изменённое приветствие",is_draft:true,matched:false,
          reason:"Первым выбрано другое правило",text:"Ответ",variables:{}},
      ];
      await quickTest.click();
      await verdict.getByText("Выбрано другое правило").waitFor();
      await verdict.getByText(/Приоритетный ответ/).waitFor();
      assert.equal(await verdict.getAttribute("data-state"),"warning");

      state.previewDecisions=[
        {rule_id:0,rule_name:"Изменённое приветствие",is_draft:true,matched:false,
          reason:"Не выполнено условие",text:"",variables:{}},
      ];
      await quickTest.click();
      await verdict.getByText("Нет совпадений").waitFor();
      assert.equal(await verdict.getAttribute("data-state"),"warning");

      if(process.env.VENDORA_UI_SCREENSHOTS) {
        const directory=path.resolve(__dirname,"../../data/ui-review");
        fs.mkdirSync(directory,{recursive:true});
        await page.screenshot({path:path.join(directory,"autoreply-footer-verdict-"+width+".png"),
          animations:"disabled"});
      }
      assert.equal(calls.filter(call=>call.endpoint.endsWith("/messages")&&call.method==="POST").length,0);
      assert.equal(calls.filter(call=>call.endpoint==="/automation/test").length,3);
      assert.deepEqual(apiFailures,[]);
      assert.deepEqual(failures,[]);
    } finally {await page.close();}
  });
}

for (const width of [320,390]) {
  test("rule simulation becomes stale after edits at "+width+"px", async () => {
    const {page,state,failures,apiFailures} = await setup(width);
    state.rules = [sampleRule()];
    try {
      await page.getByRole("navigation",{name:"Разделы сообщений"})
        .getByRole("button",{name:"Автоответы",exact:true}).click();
      await page.getByRole("heading",{name:"Помощь со входом",exact:true}).waitFor();
      await page.locator(".reply-rule-card").getByRole("button",{name:"Изменить"}).click();
      const popup = page.getByRole("dialog");
      await popup.getByText("Предпросмотр и проверка",{exact:true}).click();
      await popup.getByRole("button",{name:"Проверить правило",exact:true}).click();
      await popup.getByText("Проверка завершена. Сообщения покупателям не отправлялись.").waitFor();
      await popup.getByLabel("Название",{exact:true}).fill("Помощь с доступом");
      await popup.getByText("Условия изменены. Проверьте правило ещё раз.").waitFor();
      if(process.env.VENDORA_UI_SCREENSHOTS){
        const directory=path.resolve(__dirname,"../../data/ui-review");
        fs.mkdirSync(directory,{recursive:true});
        await page.screenshot({path:path.join(directory,"autoreply-stale-phone-"+width+".png"),animations:"disabled"});
        if(width===390){
          await page.setViewportSize({width:1280,height:900});
          await page.screenshot({path:path.join(directory,"autoreply-stale-desktop.png"),animations:"disabled"});
          await page.setViewportSize({width,height:820});
        }
      }
      assert.equal(await popup.getByText("Проверка завершена. Сообщения покупателям не отправлялись.").count(),0);
      await popup.getByRole("button",{name:"Проверить правило",exact:true}).click();
      await popup.getByText("Проверка завершена. Сообщения покупателям не отправлялись.").waitFor();
      assert.deepEqual(apiFailures,[]);
      assert.deepEqual(failures,[]);
    } finally { await page.close(); }
  });
}
