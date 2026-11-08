const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const http = require("node:http");
const { chromium } = require("playwright");

const root = path.resolve(__dirname, "../../shopbot/miniapp/static");
const html = fs.readFileSync(path.join(root, "index.html"), "utf8").replaceAll("__ASSET_VERSION__", "browser-test");
const css = fs.readFileSync(path.join(root, "style.css"), "utf8");
const sdk = 'window.Telegram = {WebApp:{initData:"",ready(){},expand(){},BackButton:{isVisible:false,hide(){this.isVisible=false;},show(){this.isVisible=true;},onClick(callback){this.callback=callback;}},disableClosingConfirmation(){}}};';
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


async function visualScreenshot(page, name) {
  if (!process.env.VENDORA_UI_SCREENSHOTS) return;
  const directory = path.resolve(__dirname, "../../data/ui-review");
  fs.mkdirSync(directory, {recursive:true});
  await page.screenshot({path:path.join(directory,name+".png"),animations:"disabled"});
}

async function pageWithSDK(contextOptions = {}) {
  const page = await browser.newPage(contextOptions);
  await page.route("https://telegram.org/js/telegram-web-app.js", route =>
    route.fulfill({ status: 200, contentType: "application/javascript", body: sdk }));
  return page;
}

test("product republication can be saved as Premium or free on a phone", async () => {
  const page=await pageWithSDK({viewport:{width:390,height:844}});
  await page.route("https://telegram.org/js/telegram-web-app.js", route=>
    route.fulfill({status:200,contentType:"application/javascript",
      body:sdk.replace('initData:""', 'initData:"signed-test-data"')}));
  let product={id:10,name:"Keys",kind:"account",enabled:true,available:3,low_stock:1,
    template:"Спасибо! {payload}",schema:{},revision:"first",listings:[],
    republication_mode:"free",republication_max_cost:0};
  const writes=[];
  await page.route("**/api/**", route=>{
    const req=route.request(),path=new URL(req.url()).pathname;
    if(path==="/api/shops/1/products/10"&&req.method()==="PATCH"){
      const body=req.postDataJSON();writes.push(body);
      product={...product,...body,revision:"saved-"+writes.length};
      return route.fulfill({status:200,contentType:"application/json",body:JSON.stringify(product)});
    }
    const data={
      "/api/session":{selected_shop:1,user:{id:123,name:"Продавец"},shops:[{id:1,name:"Shop",enabled:true,role:"owner"}],can_register:false},
      "/api/shops/1/overview":{products:1,available:3,waiting:0,paused:false,last_poll:"Проверено",last_error:""},
      "/api/shops/1/products":{products:[product]},
      "/api/shops/1/products/10":product,
    }[path];
    return route.fulfill({status:data?200:404,contentType:"application/json",body:JSON.stringify(data||{error:"Not mocked"})});
  });
  try{
    await page.goto(base);
    await page.locator(".bottom-nav").getByRole("button",{name:"Товары",exact:true}).click();
    await page.locator(".product-row").click();
    await page.locator(".product-action").filter({hasText:"Продвижение"}).click();
    const mode=page.getByLabel("Как перевыставлять товар после продажи");
    const cost=page.getByLabel("Максимальная цена Premium за перевыставление в рублях");
    assert.equal(await mode.inputValue(),"free");
    assert.equal(await cost.count(),0);
    await mode.selectOption("premium");
    assert.equal(await cost.count(),0);
    assert.ok(await page.getByText(/Перевыставление не ограничено дневным бюджетом поднятий/).isVisible());
    await page.getByRole("button",{name:"Сохранить изменения",exact:true}).click();
    await page.getByText("Изменения сохранены",{exact:true}).waitFor();
    assert.equal(writes.length,1);
    assert.equal(writes[0].republication_mode,"premium");
    assert.equal(Object.hasOwn(writes[0],"republication_max_cost"),false);
    await page.getByRole("button",{name:"К товару",exact:true}).click();
    await page.locator(".product-action").filter({hasText:"Продвижение"}).click();
    assert.equal(await mode.inputValue(),"premium");
    assert.equal(await cost.count(),0);
    assert.ok(await page.getByText(/Автоподнятие ниже работает отдельно/).isVisible());
    await mode.selectOption("free");
    await page.getByRole("button",{name:"Сохранить изменения",exact:true}).click();
    await page.waitForFunction(()=>document.querySelector(".save-bar").hidden);
    assert.equal(writes.length,2);
    assert.equal(writes[1].republication_mode,"free");
    assert.equal(await cost.count(),0);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>window.innerWidth),false);
  }finally{await page.close();}
});


test("guided promotion setup is safe, clear and usable on a phone", async () => {
  const page=await pageWithSDK();
  await page.route("https://telegram.org/js/telegram-web-app.js", route=>
    route.fulfill({status:200,contentType:"application/javascript",
      body:sdk.replace('initData:""', 'initData:"signed-test-data"')}));
  const called=[];
  const product={id:10,name:"Rockstar",kind:"account",enabled:true,available:3,low_stock:1,
    template:"Спасибо за покупку! {payload}",schema:{},revision:"product-revision",
    listings:[{id:42,product_id:10,item_id:"playerok-lot",name:"Playerok Rockstar",enabled:true,bump_enabled:false}]};
  const listing={id:42,product_id:10,item_id:"playerok-lot",name:"Playerok Rockstar",
    enabled:true,bump_enabled:false,bump_mode:"interval",bump_minutes:240,
    bump_position_threshold:5,bump_renewal_tariff_id:"",bump_max_cost:0,
    last_bump_result:"Нет поднятий",uncertain:[],revision:"listing-revision"};
  await page.route("**/api/**", route=>{
    const req=route.request(),path=new URL(req.url()).pathname;
    called.push({method:req.method(),path});
    const data={
      "/api/session":{selected_shop:1,user:{id:123,name:"Продавец"},shops:[{id:1,name:"Магазин",enabled:true,role:"owner"}],can_register:false},
      "/api/shops/1/overview":{products:1,available:3,waiting:0,paused:false,last_poll:"Проверено",last_error:""},
      "/api/shops/1/products":{products:[product]},
      "/api/shops/1/products/10":product,
      "/api/shops/1/listings/42":listing,
      "/api/shops/1/listings":{listings:[listing],budget:{cents:0,spent:0,reserved:0,revision:"budget-revision",operations:[]}},
      "/api/shops/1/listings/42/promotion-diagnostics":{
        item_id:"playerok-lot",checked_at:"2026-10-18T12:00:00Z",priority:"PREMIUM",status:"APPROVED",
        priority_position:7,sequence:11,status_expiration_date:null,position_fields_available:true,
        tariffs:[{id:"renew",name:"Обновить Premium",type:"PREMIUM",booster_type:"POSITION",period:null,cost:125}]
      }
    }[path];
    if(req.method()!=="GET"||!data)return route.fulfill({status:404,contentType:"application/json",body:JSON.stringify({error:"Not mocked"})});
    return route.fulfill({status:200,contentType:"application/json",body:JSON.stringify(data)});
  });
  try{
    await page.goto(base);
    await page.locator(".sidebar").getByRole("button",{name:"Товары и склад"}).click();
    await page.locator(".product-row").click();
    await page.locator(".product-action").filter({hasText:"Продвижение"}).click();
    await page.getByRole("heading",{name:"Автоподнятие на Playerok"}).waitFor();
    assert.equal(await page.locator(".lot-mode-card").count(),3);
    assert.equal(await page.locator(".lot-mode-body:not([hidden])").count(),0);
    await page.getByRole("radio",{name:/Когда опустится ниже/}).check();
    await page.getByText("Premium активен").waitFor();
    await page.getByText("Место по данным Playerok: 7").waitFor();
    await page.getByLabel("Услуга обновления Premium").selectOption("renew");
    await page.getByLabel("Подтверждаю обновление Premium").check();
    await page.getByRole("button",{name:"Установить эту цену как лимит"}).click();
    assert.equal(await page.getByLabel("Максимальная цена за поднятие в рублях").inputValue(),"1.25");
    await page.getByRole("button",{name:"Топ-5"}).click();
    assert.match(await page.locator(".lot-forecast").innerText(),/ниже 5-го места/);
    assert.match(await page.locator(".lot-budget-status").innerText(),/Лимит 0 ₽/);
    assert.equal(await page.getByRole("heading",{name:"Привязка лота"}).count(),0);
    assert.equal(await page.locator(".lot-extras:not([open])").count(),1);
    assert.ok(called.some(row=>row.path.endsWith("/promotion-diagnostics")));
    assert.ok(called.every(row=>row.method==="GET"),JSON.stringify(called));
    await page.setViewportSize({width:390,height:844});
    const bounds=await page.locator(".lot-config-panel").evaluate(el=>{
      const rect=el.getBoundingClientRect();
      return {left:rect.left,right:rect.right,width:window.innerWidth};
    });
    assert.ok(bounds.left>=-1&&bounds.right<=bounds.width+1,JSON.stringify(bounds));
    assert.equal(await page.locator(".lot-mode-card.selected").count(),1);
    assert.ok(await page.getByRole("button",{name:"Сохранить и включить"}).isVisible());
  }finally{await page.close();}
});

test("binding a Playerok listing retains promotion controls on mobile", async () => {
  const page=await pageWithSDK({viewport:{width:390,height:844}});
  await page.route("https://telegram.org/js/telegram-web-app.js", route=>
    route.fulfill({status:200,contentType:"application/javascript",
      body:sdk.replace('initData:""', 'initData:"signed-test-data"')}));
  const product={id:10,name:"Keys",kind:"account",enabled:true,available:2,low_stock:1,
    template:"Спасибо! {payload}",schema:{},revision:"before",listings:[],
    republication_mode:"free"};
  const listing={id:42,product_id:10,item_id:"new-listing",
    name:"Новый лот Playerok",enabled:true,bump_enabled:false,
    bump_mode:"interval",bump_minutes:240,bump_position_threshold:5,
    bump_renewal_tariff_id:"",bump_max_cost:0,last_bump_result:"",
    uncertain:[],revision:"listing-revision"};
  const binds=[];
  await page.route("**/api/**",route=>{
    const request=route.request(),path=new URL(request.url()).pathname;
    if(path==="/api/shops/1/products/10/bind"&&request.method()==="POST"){
      binds.push(request.postDataJSON());
      product.listings=[listing];
      return route.fulfill({status:200,contentType:"application/json",body:'{"ok":true}'});
    }
    const data={
      "/api/session":{selected_shop:1,user:{id:123,name:"Продавец"},
        shops:[{id:1,name:"Магазин",enabled:true,role:"owner"}],can_register:false},
      "/api/shops/1/overview":{products:1,available:2,waiting:0,paused:false,last_poll:"Проверено",last_error:""},
      "/api/shops/1/products":{products:[product]},
      "/api/shops/1/products/10":product,
      "/api/shops/1/listings/42":listing,
      "/api/shops/1/listings":{listings:[listing],
        budget:{cents:0,spent:0,reserved:0,revision:"budget-revision",operations:[]}}
    }[path];
    return route.fulfill({status:data?200:404,contentType:"application/json",
      body:JSON.stringify(data||{error:"Not mocked"})});
  });
  try{
    await page.goto(base);
    await page.locator(".bottom-nav").getByRole("button",{name:"Товары",exact:true}).click();
    await page.locator(".product-row").click();
    await page.locator(".product-action").filter({hasText:"Продвижение"}).click();
    await page.getByRole("heading",{name:"Перевыставление после продажи"}).waitFor();
    await page.getByRole("button",{name:"Привязать лот Playerok"}).click();
    const popup=page.getByRole("dialog");
    await popup.getByLabel("Ссылка лота Playerok").fill("new-listing");
    await popup.getByRole("button",{name:"Привязать",exact:true}).click();
    await page.getByText("Новый лот Playerok").waitFor();
    assert.equal(binds.length,1);
    assert.equal(binds[0].reference,"new-listing");
    assert.equal(await page.getByRole("heading",{name:"Перевыставление после продажи"}).count(),1);
    assert.equal(await page.getByRole("heading",{name:"Удаление товара"}).count(),0);
    assert.equal(await page.getByRole("button",{name:"Привязать лот Playerok"}).count(),1);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
  }finally{await page.close();}
});

test("five-tab navigation opens shop-wide promotion budget from overview", async () => {
  const page=await pageWithSDK({viewport:{width:390,height:844}});
  await page.route("https://telegram.org/js/telegram-web-app.js",route=>
    route.fulfill({status:200,contentType:"application/javascript",
      body:sdk.replace('initData:""','initData:"signed-test-data"')}));
  let cents=1300;
  const actions=[];
  await page.route("**/api/**",route=>{
    const request=route.request(),url=new URL(request.url()),key=url.pathname;
    const method=request.method();
    if(key==="/api/shops/1/confirmations"&&method==="POST")
      return route.fulfill({status:200,contentType:"application/json",
        body:JSON.stringify({summary:"Установить дневной лимит?",confirmation:"test-confirmation"})});
    if(key==="/api/shops/1/actions"&&method==="POST"){
      const payload=request.postDataJSON();
      actions.push(payload);
      if(payload.action==="budget")cents=payload.parameters.cents;
      return route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({message:"Сохранено"})});
    }
    const data={
      "/api/session":{selected_shop:1,user:{id:123,name:"Продавец"},
        shops:[{id:1,name:"Магазин",enabled:true,role:"owner"}],can_register:false},
      "/api/shops/1/overview":{products:1,available:3,waiting:0,paused:false,last_poll:"Проверено",last_error:""},
      "/api/shops/1/products":{products:[]},
      "/api/shops/1":{id:1,name:"Магазин",enabled:true,role:"owner",last_poll:"Проверено",last_error:""},
      "/api/shops/1/listings":{listings:[],budget:{
        cents,spent:1300,reserved:0,revision:"budget-revision",
        operations:[{id:5,name:"Объявление Rockstar",created_at:"2026-10-18T12:00:00Z",cost:1300,state:"succeeded"}]}}
    }[key];
    if(method!=="GET"||!data)
      return route.fulfill({status:404,contentType:"application/json",body:JSON.stringify({error:"Not mocked"})});
    return route.fulfill({status:200,contentType:"application/json",body:JSON.stringify(data)});
  });
  try{
    await page.goto(base);
    const navigation=page.locator(".bottom-nav");
    // SPA boot can complete after navigation; wait for the actual app shell.
    await navigation.locator(".nav-item").first().waitFor();
    assert.equal(await navigation.locator(".nav-item").count(),5);
    assert.equal(await navigation.getByText("Бюджет",{exact:true}).count(),0);
    assert.equal(await page.locator(".sidebar").getByText("Бюджет продвижения").count(),0);
    await page.locator(".overview-shortcuts .shop-action").filter({hasText:"Продвижение"}).click();
    await page.getByRole("heading",{name:"Продвижение и расходы"}).first().waitFor();
    assert.equal(await navigation.locator(".active").innerText(),"Обзор");
    await page.getByRole("heading",{name:"История продвижения"}).waitFor();
    await page.getByText("Объявление Rockstar",{exact:true}).waitFor();
    const field=page.getByLabel("Дневной бюджет продвижения в рублях");
    assert.equal(await field.inputValue(),"13");
    await field.fill("15");
    await navigation.getByRole("button",{name:"Товары"}).click();
    await page.getByRole("button",{name:"Отмена"}).click();
    assert.equal(await field.inputValue(),"15");
    await page.getByRole("button",{name:"Сохранить дневной лимит"}).click();
    const saved=page.waitForResponse(response=>response.url().endsWith("/api/shops/1/actions")
      && response.request().method()==="POST");
    await page.getByRole("button",{name:"Подтвердить",exact:true}).click();
    await saved;
    await page.getByRole("heading",{name:"История продвижения"}).waitFor();
    assert.equal(await page.getByLabel("Дневной бюджет продвижения в рублях").inputValue(),"15");
    assert.equal(actions.length,1);
    assert.equal(actions[0].action,"budget");
    assert.equal(actions[0].parameters.cents,1500);
  }finally{await page.close();}
});


for(const width of [320,390,1280]){
  test("promotion budget and history remain readable at "+width+"px",async()=>{
    const page=await pageWithSDK({viewport:{width,height:844}});
    await page.route("https://telegram.org/js/telegram-web-app.js",route=>
      route.fulfill({status:200,contentType:"application/javascript",
        body:sdk.replace('initData:""','initData:"signed-test-data"')}));
    let budget={cents:0,spent:0,reserved:0,revision:"r1",operations:[]};
    const errors=[];page.on("pageerror",error=>errors.push(error.message));
    await page.route("**/api/**",route=>{
      const key=new URL(route.request().url()).pathname;
      const response={
        "/api/session":{selected_shop:1,user:{id:123,name:"Продавец"},
          shops:[{id:1,name:"Test store",enabled:true,role:"owner"}],can_register:false},
        "/api/shops/1/overview":{products:2,available:1,waiting:0,paused:false,last_poll:"Проверено",last_error:""},
        "/api/shops/1/products":{products:[]},
        "/api/shops/1":{id:1,name:"Test store",enabled:true,role:"owner",last_poll:"Проверено"},
        "/api/shops/1/listings":{listings:[],budget},
      }[key];
      return route.fulfill({status:response?200:404,contentType:"application/json",
        body:JSON.stringify(response||{error:"Unknown route"})});
    });
    try{
      await page.goto(base);
      await page.locator(".overview-shortcuts .shop-action").filter({hasText:"Продвижение"}).click();
      await page.locator(".promotion-budget-panel").waitFor();
      const offBudget=page.locator(".promotion-budget-panel");
      assert.equal(await page.getByText("Платные поднятия выключены",{exact:true}).count(),1);
      assert.equal(await offBudget.locator(".promotion-panel-heading .badge.warn").count(),0);
      assert.equal(await offBudget.locator(".promotion-panel-heading .badge.good").count(),0);
      assert.equal(await page.locator(".promotion-budget-note").evaluate(node=>
        getComputedStyle(node).borderTopColor),"rgb(43, 100, 112)");
      assert.match(await page.locator(".promotion-budget-note").innerText(),/Перевыставление после продажи продолжает работать/);
      assert.equal(await page.locator(".promotion-budget-note").count(),1);
      assert.equal(await page.locator(".promotion-progress-track").count(),0);
      assert.equal(await page.locator(".promotion-history-empty").count(),1);
      await page.getByRole("button",{name:"Настроить продвижение товара"}).click();
      await page.getByRole("heading",{name:"Товары и склад"}).waitFor();
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
      assert.deepEqual(errors,[]);
    }finally{await page.close();}
  });
}

test("promotion budget shows remaining allowance and operation statuses",async()=>{
  const page=await pageWithSDK({viewport:{width:390,height:844}});
  await page.route("https://telegram.org/js/telegram-web-app.js",route=>
    route.fulfill({status:200,contentType:"application/javascript",
      body:sdk.replace('initData:""','initData:"signed-test-data"')}));
  const budget={cents:10000,spent:2300,reserved:1200,revision:"budget-r1",
    operations:[{id:1,name:"Первый Premium",cost:2300,state:"succeeded",
      created_at:"2026-10-21T12:00:00Z"},
    {id:2,name:"Поднятие — статус неизвестен",cost:1200,state:"uncertain",
      created_at:"2026-10-22T12:00:00Z"}]};
  await page.route("**/api/**",route=>{
    const data={
      "/api/session":{selected_shop:1,user:{id:123,name:"Продавец"},
        shops:[{id:1,name:"Test store",enabled:true,role:"owner"}],can_register:false},
      "/api/shops/1/overview":{products:1,available:1,waiting:0,paused:false,last_poll:"Проверено",last_error:""},
      "/api/shops/1/products":{products:[]},
      "/api/shops/1":{id:1,name:"Test store",enabled:true,role:"owner"},
      "/api/shops/1/listings":{listings:[],budget},
    }[new URL(route.request().url()).pathname];
    return route.fulfill({status:data?200:404,contentType:"application/json",
      body:JSON.stringify(data||{})});
  });
  try{
    await page.goto(base);
    await page.locator(".overview-shortcuts .shop-action").filter({hasText:"Продвижение"}).click();
    await page.locator(".promotion-budget-stats").waitFor();
    const available=page.locator(".promotion-budget-stat-remaining");
    assert.match(await available.innerText(),/65,00/);
    const progress=page.getByRole("progressbar",{name:"Доля использованного и зарезервированного бюджета"});
    assert.equal(await progress.getAttribute("aria-valuenow"),"35");
    assert.equal(await page.locator(".promotion-operation").count(),2);
    assert.equal(await page.locator(".promotion-operation").filter({hasText:"Первый Premium"})
      .getByText("Выполнено").count(),1);
    assert.equal(await page.locator(".promotion-operation").filter({hasText:"статус неизвестен"})
      .getByText("Требует проверки").count(),1);
  }finally{await page.close();}
});

for(const width of [320,390,1280]){
for(const role of ["owner","manager"]){
test(`shop destinations and structured settings work for ${role} at ${width}px`, async () => {
  const page=await pageWithSDK({viewport:{width,height:900}});
  await page.route("https://telegram.org/js/telegram-web-app.js",route=>
    route.fulfill({status:200,contentType:"application/javascript",
      body:sdk.replace('initData:""','initData:"signed-test-data"')}));
  const errors=[],writes=[];
  page.on("pageerror",error=>errors.push(error.message));
  const shop={id:1,name:"ElysiumStore",enabled:true,role,last_poll:"Проверено",last_error:""};
  let notifications={enabled:true,
    categories:{purchases:true,orders:true,errors:true,messages:true,stock:true,promotions:true,other:true},
    labels:{purchases:"Покупки",orders:"Заказы",errors:"Ошибки",messages:"Сообщения",stock:"Склад",promotions:"Продвижение",other:"Прочее"}};
  await page.route("**/api/**",route=>{
    const request=route.request(),path=new URL(request.url()).pathname;
    if(path.endsWith("/notification-settings")&&request.method()==="PUT"){
      const payload=request.postDataJSON();writes.push(payload);
      notifications={...notifications,...payload};
    }
    const data={
      "/api/session":{selected_shop:1,user:{id:3,name:"Продавец"},shops:[shop],can_register:false},
      "/api/shops/1":shop,
      "/api/shops/1/overview":{products:0,available:0,waiting:0,paused:false,last_poll:"Проверено",last_error:""},
      "/api/shops/1/products":{products:[]},
      "/api/shops/1/notification-settings":notifications,
      "/api/shops/1/members":{members:[]},
      "/api/shops/1/listings":{listings:[],budget:{cents:1500,spent:0,reserved:0,revision:"budget-v1",operations:[]}},
    }[path];
    return route.fulfill({status:data?200:404,contentType:"application/json",
      body:JSON.stringify(data||{error:"Unexpected request"})});
  });
  const main=page.locator("main"),nav=page.locator(width<700?".bottom-nav":".sidebar");
  const fits=async()=>assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
  try{
    await page.goto(base);
    await page.locator(".overview-shortcuts").waitFor();
    assert.equal(await page.locator(".overview-shortcuts .shop-action").count(),role==="owner"?3:1);
    assert.equal(await page.locator(".sidebar").getByRole("button",{name:"Баланс и отзывы",exact:true,includeHidden:true}).count(),role==="owner"?1:0);
    await fits();
    if(width<700)await page.locator(".overview-shortcuts .shop-action").filter({hasText:"Продвижение"}).click();
    else await nav.getByRole("button",{name:"Продвижение",exact:true}).click();
    await page.getByRole("heading",{name:"История продвижения"}).waitFor();
    assert.equal(await nav.locator(".active").innerText(),width<700?"Обзор":"Продвижение");
    await fits();
    await page.evaluate(()=>window.Telegram.WebApp.BackButton.callback());
    await page.locator(".overview-shortcuts").waitFor();
    await nav.getByRole("button",{name:width<700?"Настройки":"Настройки магазина",exact:true}).click();
    await page.getByRole("switch",{name:"Получать уведомления Telegram",exact:true}).waitFor();
    assert.equal(await main.locator(".notification-categories .notification-option").count(),7);
    assert.equal(await main.locator(".notification-selected-count").innerText(),"Выбрано 7 из 7");
    assert.equal(await main.getByRole("button",{name:"Выбрать все",exact:true}).count(),1);
    assert.equal(await main.getByRole("button",{name:"Снять все",exact:true}).count(),1);
    assert.equal(await main.locator(".shop-access").count(),role==="owner"?1:0);
    assert.equal(await main.getByText("Баланс и отзывы",{exact:true}).count(),0);
    assert.equal(await main.getByText("Финансовый учёт",{exact:true}).count(),0);
    assert.equal(await main.getByText("Продвижение и расходы",{exact:true}).count(),0);
    assert.equal(await main.getByText("Изменения сохраняются автоматически",{exact:true}).count(),0);
    assert.equal(await page.locator(".shop-danger:not([open])").count(),1);
    await fits();
    const saved=page.waitForResponse(response=>response.url().endsWith("/notification-settings")&&response.request().method()==="PUT");
    await page.getByRole("switch",{name:"Покупки",exact:true}).uncheck();
    await saved;
    assert.equal(writes[0].categories.purchases,false);
    await page.waitForFunction(()=>document.querySelector(".notification-selected-count")?.textContent==="Выбрано 6 из 7");
    const clearSaved=page.waitForResponse(response=>response.url().endsWith("/notification-settings")
      && response.request().method()==="PUT");
    await main.getByRole("button",{name:"Снять все",exact:true}).click();
    await clearSaved;
    await page.waitForFunction(()=>document.querySelector(".notification-selected-count")?.textContent==="Выбрано 0 из 7");
    assert.equal(writes.at(-1).categories.purchases,false);
    assert.equal(Object.values(writes.at(-1).categories).some(Boolean),false);
    const chooseSaved=page.waitForResponse(response=>response.url().endsWith("/notification-settings")
      && response.request().method()==="PUT");
    await main.getByRole("button",{name:"Выбрать все",exact:true}).click();
    await chooseSaved;
    await page.waitForFunction(()=>document.querySelector(".notification-selected-count")?.textContent==="Выбрано 7 из 7");
    assert.equal(Object.values(writes.at(-1).categories).every(Boolean),true);
    if(process.env.VENDORA_SETTINGS_SCREENSHOT&&role==="owner"){
      await page.screenshot({path:`${process.env.VENDORA_SETTINGS_SCREENSHOT}-settings-${width}.png`,fullPage:true});
    }
    if(role==="owner"){
      await main.getByRole("button",{name:/Участники/}).click();
      await page.getByRole("heading",{name:"Участники",exact:true}).waitFor();
      await page.evaluate(()=>window.Telegram.WebApp.BackButton.callback());
      await page.getByRole("heading",{name:"Настройки магазина",exact:true}).waitFor();
    }
    await nav.getByRole("button",{name:width<700?"Обзор":"Обзор магазина",exact:true}).click();
    await page.locator(".overview-shortcuts").waitFor();
    if(process.env.VENDORA_SETTINGS_SCREENSHOT&&role==="owner"){
      await page.screenshot({path:`${process.env.VENDORA_SETTINGS_SCREENSHOT}-overview-${width}.png`,fullPage:true});
    }
    assert.deepEqual(errors,[]);
  }finally{await page.close();}
});
}
}

test("owner opens balance and reviews from overview, separately from settings", async () => {
  const page=await pageWithSDK({viewport:{width:390,height:844}});
  await page.route("https://telegram.org/js/telegram-web-app.js",route=>
    route.fulfill({status:200,contentType:"application/javascript",
      body:sdk.replace('initData:""','initData:"signed-test-data"')}));
  const requests=[];
  await page.route("**/api/**",route=>{
    const p=new URL(route.request().url()).pathname;
    requests.push(p);
    const data={
      "/api/session":{selected_shop:1,user:{id:3,name:"Владелец"},
        shops:[{id:1,name:"ElysiumStore",enabled:true,role:"owner"}],can_register:false},
      "/api/shops/1":{id:1,name:"ElysiumStore",role:"owner",enabled:true,last_poll:"Проверено",last_error:""},
      "/api/shops/1/overview":{products:0,available:0,waiting:0,paused:false,last_poll:"Проверено",last_error:""},
      "/api/shops/1/products":{products:[]},
      "/api/shops/1/profile":{username:"ElysiumStore",rating:4.8,reviews_count:11,
        balance:{total:35400,available:14100,frozen:0,pending_income:21300,
          withdrawable:14100,on_hold:21300},
        checked_at:"2026-10-19T00:00:00Z"},
      "/api/shops/1/reviews":{total:11,next_cursor:null,
        reviews:[{id:"test",rating:5,text:"Отличный продавец!",buyer:"Клиент",
          created_at:"2026-10-18T12:00:00Z"}]}
    }[p];
    return route.fulfill({status:data?200:404,contentType:"application/json",
      body:JSON.stringify(data||{error:"Unexpected request"})});
  });
  try{
    await page.clock.install();
    await page.goto(base);
    const nav=page.locator(".bottom-nav");
    assert.equal(await nav.locator(".nav-item").count(),5);
    await nav.getByRole("button",{name:"Настройки"}).click();
    await page.locator(".shop-danger").waitFor();
    assert.equal(await page.locator(".shop-danger:not([open])").count(),1);
    assert.equal(await page.locator("main").getByText("Баланс и отзывы",{exact:true}).count(),0);
    await nav.getByRole("button",{name:"Обзор",exact:true}).click();
    await page.locator(".overview-shortcuts .shop-action").filter({hasText:"Баланс и отзывы"}).click();
    await page.getByText("141,00").first().waitFor();
    await page.getByText("Отличный продавец!").waitFor();
    // Native Element.append(null) used to render a stray "null" after reviews.
    const reviewsText=await page.locator(".shop-reputation").innerText();
    assert.ok(!/(^|\\n)\\s*null\\s*($|\\n)/i.test(reviewsText),reviewsText);
    assert.equal(await page.locator(".shop-reputation").evaluate(node=>
      [...node.childNodes].filter(child=>child.nodeType===Node.TEXT_NODE&&child.textContent.trim()==="null").length),0);
    assert.equal(await page.locator(".shop-review").count(),1);
    const walletText=await page.locator(".shop-wallet").innerText();
    assert.match(walletText,/141,00/);
    assert.match(walletText,/213,00/);
    assert.match(walletText,/Общий баланс/);
    assert.match(walletText,/354,00/);
    assert.match(walletText,/автоматически каждые 3 минуты/);
    assert.equal(await page.locator(".shop-wallet-total").count(),1);
    assert.equal(await page.locator(".shop-wallet").getByRole("button").count(),0);
    assert.ok(!walletText.includes("0,00"),walletText);
    assert.equal(await page.locator(".shop-wallet-stat").count(),2);
    assert.equal(await page.locator(".shop-wallet-stat small").allTextContents().then(x=>x.join("|")),"Баланс|В заморозке");
    assert.ok(!/Ожидается|Доступно к выводу/.test(walletText));
    assert.match(await page.locator(".shop-rating").innerText(),/4,8/);
    assert.equal(requests.filter(p=>p.endsWith("/profile")).length,2);
    assert.equal(requests.filter(p=>p.endsWith("/reviews")).length,1);
    const bounds=await page.locator(".shop-wallet").evaluate(el=>{
      const r=el.getBoundingClientRect();
      return {left:r.left,right:r.right,width:window.innerWidth};
    });
    assert.ok(bounds.left>=-1&&bounds.right<=bounds.width+1,JSON.stringify(bounds));
    const refresh=page.waitForResponse(response=>response.url().includes("/profile?section=balance"));
    await page.clock.runFor(3*60*1000);
    await refresh;
    assert.equal(requests.filter(p=>p.endsWith("/profile")).length,4);
    await nav.getByRole("button",{name:"Обзор",exact:true}).click();
    await page.locator(".overview-health").waitFor();
    await page.clock.runFor(3*60*1000);
    assert.equal(requests.filter(p=>p.endsWith("/profile")).length,4);
  }finally{await page.close();}
});


for(const width of [320,390,1280]) {
test("compact balance and reviews retain full text and retry rating at "+width+"px",async()=>{
  const page=await pageWithSDK({viewport:{width,height:844}});
  await page.route("https://telegram.org/js/telegram-web-app.js",route=>
    route.fulfill({status:200,contentType:"application/javascript",
      body:sdk.replace('initData:""','initData:"signed-test-data"')}));
  const longComment="Спасибо за заказ! Всё отлично, дополнительные подробности заказа "+
    "и почта buyer@example.test. Очень быстрая выдача аккаунта, всем рекомендую.";
  let ratingAvailable=false,secondPageRequests=0;
  const errors=[];
  page.on("pageerror",error=>errors.push(error.message));
  await page.route("**/api/**",route=>{
    const url=new URL(route.request().url()),p=url.pathname;
    if(p==="/api/shops/1/profile"&&url.searchParams.get("section")==="rating"){
      return route.fulfill({status:ratingAvailable?200:503,contentType:"application/json",
        body:JSON.stringify(ratingAvailable?{
          rating:4.9,reviews_count:2,checked_at:"2026-10-22T12:00:00Z"
        }:{error:"Playerok недоступен"})});
    }
    if(p==="/api/shops/1/reviews"&&url.searchParams.has("cursor")) {
      secondPageRequests++;
      return route.fulfill({status:200,contentType:"application/json",
        body:JSON.stringify({total:2,next_cursor:null,reviews:[
          {id:"second",buyer:"Второй покупатель",rating:4,text:"Хорошо!",
            created_at:"2026-10-20T13:30:00Z"}
        ]})});
    }
    const data={
      "/api/session":{selected_shop:1,user:{id:3,name:"Владелец"},
        shops:[{id:1,name:"Store",enabled:true,role:"owner"}],can_register:false},
      "/api/shops/1":{id:1,name:"Store",role:"owner",enabled:true},
      "/api/shops/1/overview":{products:0,available:0,waiting:0,paused:false},
      "/api/shops/1/products":{products:[]},
      "/api/shops/1/profile":{balance:{available:17100,on_hold:21600},
        checked_at:"2026-10-22T12:01:00Z"},
      "/api/shops/1/reviews":{total:2,next_cursor:"next-page",reviews:[
        {id:"first",buyer:"Первый покупатель",rating:5,text:longComment,
          created_at:"2026-10-21T13:30:00Z"}
      ]}
    }[p];
    return route.fulfill({status:data?200:404,contentType:"application/json",
      body:JSON.stringify(data||{error:"Unexpected route"})});
  });
  try{
    await page.goto(base);
    await page.locator(".overview-shortcuts .shop-action").filter({hasText:"Баланс и отзывы"}).click();
    await page.locator(".shop-wallet-total").getByText("387,00",{exact:false}).waitFor();
    assert.match(await page.locator(".shop-wallet").innerText(),/171,00/);
    assert.match(await page.locator(".shop-wallet").innerText(),/216,00/);
    assert.match(await page.locator(".shop-wallet-footer").innerText(),/Проверено:/);
    await page.getByText(longComment,{exact:true}).waitFor();
    const text=await page.locator(".shop-review").first().locator("p").textContent();
    assert.equal(text,longComment);
    assert.equal(await page.locator(".shop-review-date").first().count(),1);
    await page.locator(".shop-rating-status").getByText("Не удалось загрузить рейтинг Playerok.").waitFor();
    assert.equal(await page.locator(".shop-rating-status").evaluate(node=>
      getComputedStyle(node).borderTopColor),"rgb(120, 68, 84)");
    assert.equal(await page.locator(".shop-review").count(),1);
    ratingAvailable=true;
    await page.locator(".shop-rating-status").getByRole("button",{name:"Повторить"}).click();
    await page.locator(".shop-rating").getByText("4,9",{exact:true}).waitFor();
    assert.equal(await page.locator(".shop-rating-status").count(),0);
    await page.locator(".shop-review-footer").getByRole("button",{name:"Показать ещё"}).click();
    await page.getByText("Хорошо!",{exact:true}).waitFor();
    assert.equal(await page.locator(".shop-review").count(),2);
    assert.equal(secondPageRequests,1);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>window.innerWidth),false);
    assert.deepEqual(errors,[]);
  } finally {await page.close();}
});
}

for(const slow of ["reviews","profile","balance","rating"]){
test(`balance and reviews render independently when ${slow} is slow`, {timeout:15000}, async () => {
  const page=await pageWithSDK({viewport:{width:390,height:844}});
  await page.route("https://telegram.org/js/telegram-web-app.js",route=>
    route.fulfill({status:200,contentType:"application/javascript",
      body:sdk.replace('initData:""','initData:"signed-test-data"')}));
  let releaseReviews;
  const reviewGate=new Promise(resolve=>{releaseReviews=resolve;});
  let reviewsRequested=false;
  await page.route("**/api/**",async route=>{
    const url=new URL(route.request().url()),p=url.pathname;
    if(p==="/api/shops/1/"+slow || (p==="/api/shops/1/profile"&&url.searchParams.get("section")===slow)){
      reviewsRequested=true;
      await reviewGate;
    }
    const data={
      "/api/session":{selected_shop:1,user:{id:3,name:"Владелец"},
        shops:[{id:1,name:"Shop",enabled:true,role:"owner"}],can_register:false},
      "/api/shops/1":{id:1,name:"Shop",role:"owner",enabled:true},
      "/api/shops/1/overview":{products:0,available:0,waiting:0,paused:false},
      "/api/shops/1/products":{products:[]},
      "/api/shops/1/profile":{username:"Shop",rating:5,reviews_count:1,
        balance:{total:35400,available:14100,on_hold:21300},balance_verified:true},
      "/api/shops/1/reviews":{total:1,next_cursor:null,
        reviews:[{id:"review",rating:5,text:"Спасибо!",buyer:"Покупатель"}]}
    }[p];
    return route.fulfill({status:data?200:404,contentType:"application/json",
      body:JSON.stringify(data||{error:"Unexpected request"})});
  });
  try{
    await page.goto(base);
    await page.locator(".overview-shortcuts .shop-action").filter({hasText:"Баланс и отзывы"}).click();
    if(slow==="reviews"||slow==="rating"){
      await page.locator(".shop-wallet-stat").getByText("141,00", {exact:false}).waitFor();
      assert.match(await page.locator(".shop-wallet").innerText(),/213,00/);
      if(slow==="reviews")assert.equal(await page.locator(".shop-review-list").count(),0);
      else{
        await page.getByText("Спасибо!",{exact:true}).waitFor();
        assert.match(await page.locator(".shop-reputation").innerText(),/Загружаем рейтинг/);
      }
    }else{
      await page.getByText("Спасибо!",{exact:true}).waitFor();
      assert.equal(await page.locator(".shop-wallet-stat").count(),0);
      if(slow==="balance")await page.locator(".shop-rating").waitFor();
    }
    assert.equal(reviewsRequested,true);
    // Leaving must work even while an account request is still pending.
    await page.locator(".bottom-nav").getByRole("button",{name:"Обзор",exact:true}).click();
    await page.locator(".overview-health").waitFor({timeout:1500});
    releaseReviews();
    assert.equal(await page.locator(".shop-wallet").count(),0);
  }finally{
    releaseReviews();
    await page.close();
  }
});

}

test("missing wallet values show a readable warning without literal null text", async () => {
  const page=await pageWithSDK({viewport:{width:390,height:844}});
  await page.route("https://telegram.org/js/telegram-web-app.js",route=>
    route.fulfill({status:200,contentType:"application/javascript",
      body:sdk.replace('initData:""','initData:"signed-test-data"')}));
  await page.route("**/api/**",route=>{
    const p=new URL(route.request().url()).pathname;
    const data={
      "/api/session":{selected_shop:1,user:{id:3,name:"Владелец"},
        shops:[{id:1,name:"Shop",enabled:true,role:"owner"}],can_register:false},
      "/api/shops/1":{id:1,name:"Shop",role:"owner",enabled:true,last_poll:"Проверено",last_error:""},
      "/api/shops/1/overview":{products:0,available:0,waiting:0,paused:false},
      "/api/shops/1/products":{products:[]},
      "/api/shops/1/profile":{username:"Shop",rating:4.5,reviews_count:1,
        balance:{total:null,available:null,frozen:null,pending_income:null,withdrawable:null,
          on_hold:null},
        balance_verified:false},
      "/api/shops/1/reviews":{total:0,next_cursor:null,reviews:[]}
    }[p];
    return route.fulfill({status:data?200:404,contentType:"application/json",
      body:JSON.stringify(data||{error:"Unexpected request"})});
  });
  try{
    await page.goto(base);
    await page.locator(".overview-shortcuts .shop-action").filter({hasText:"Баланс и отзывы"}).click();
    await page.locator(".shop-wallet").getByText("Недоступно").first().waitFor();
    await page.getByText("Опубликованных отзывов пока нет.").waitFor();
    const emptyReviewsText=await page.locator(".shop-reputation").innerText();
    assert.ok(!/(^|\\n)\\s*null\\s*($|\\n)/i.test(emptyReviewsText),emptyReviewsText);
    assert.equal(await page.locator(".shop-review").count(),0);
    const text=await page.locator(".shop-wallet").innerText();
    assert.equal(await page.locator(".shop-wallet-stat").count(),2);
    assert.ok(text.includes("Некоторые суммы пока не получены от Playerok."));
    assert.ok(!/(^|\\n)null($|\\n)/i.test(text),text);
  }finally{await page.close();}
});

test("product bonuses use an independent product warehouse", async () => {
  const page=await pageWithSDK({viewport:{width:390,height:844}});
  await page.route("https://telegram.org/js/telegram-web-app.js",route=>
    route.fulfill({status:200,contentType:"application/javascript",
      body:sdk.replace('initData:""','initData:"signed-test-data"')}));
  const submissions=[];
  const product={id:10,name:"Rockstar",kind:"account",enabled:true,available:0,bonus_available:0,low_stock:1,
    template:"Спасибо за покупку! {payload}",schema:{},revision:"product-revision",listings:[]};
  let rule={enabled:false,trigger:"purchase",kind:"unique",template:"🎁 Ваш подарок: {bonus}",
    payload:"",available:0,revision:"",history:[]};
  await page.route("**/api/**",route=>{
    const request=route.request(),url=new URL(request.url()),p=url.pathname,method=request.method();
    if(p==="/api/shops/1/products/10/bonus"&&method==="PATCH"){
      const payload=request.postDataJSON();
      submissions.push(payload);
      rule={...rule,...payload,revision:"new-revision"};
      return route.fulfill({status:200,contentType:"application/json",body:JSON.stringify(rule)});
    }
    if(p==="/api/shops/1/products/10/bonus/stock"&&method==="POST"){
      const data=request.postDataJSON();
      assert.ok(data.text.includes("gift@example.com"));
      rule={...rule,available:2};
      product.bonus_available=2;
      return route.fulfill({status:200,contentType:"application/json",
        body:JSON.stringify({added:2,duplicates:0,available:2})});
    }
    const replies={
      "/api/session":{selected_shop:1,user:{id:123,name:"Продавец"},
        shops:[{id:1,name:"Магазин",enabled:true,role:"owner"}],can_register:false},
      "/api/shops/1/overview":{products:1,available:4,waiting:0,paused:false,last_poll:"Проверено",last_error:""},
      "/api/shops/1/products":{products:[product]},
      "/api/shops/1/products/10":product,
      "/api/shops/1/products/10/bonus":rule,
      "/api/shops/1/products/10/stock":{total:0,offset:0,next_offset:null,clearable:0,revision:"stock-revision",units:[]},
      "/api/shops/1/products/10/bonus/stock":{total:rule.available,offset:0,next_offset:null,
        units:rule.available?[{id:1,payload:"gift@example.com:pass1"},{id:2,payload:"gift2@example.com:pass2"}]:[]},
      "/api/shops/1/listings":{listings:[],budget:{cents:0,spent:0,reserved:0,revision:"",operations:[]}}
    };
    if(method==="GET"&&p in replies)return route.fulfill({status:200,contentType:"application/json",body:JSON.stringify(replies[p])});
    return route.fulfill({status:404,contentType:"application/json",body:'{"error":"Not mocked"}'});
  });
  try{
    await page.goto(base);
    await page.locator(".bottom-nav").getByRole("button",{name:"Товары"}).click();
    await page.locator(".product-row").click();
    await page.locator(".product-action").filter({hasText:"Подарки покупателям"}).click();
    await page.getByRole("heading",{name:"Подарок покупателю"}).waitFor();
    await page.locator("details.product-accordion").filter({hasText:"Бонусный склад"}).locator("summary").click();
    await page.getByRole("button",{name:"Пополнить бонусный склад"}).click();
    await page.getByLabel("Список уникальных бонусов").fill(["gift@example.com:pass1","gift2@example.com:pass2"].join(String.fromCharCode(10)));
    await page.getByRole("button",{name:"Добавить на склад"}).click();
    await page.getByText("2 свободно",{exact:true}).waitFor();
    assert.equal(await page.locator(".stock-unit pre").filter({hasText:"gift@example.com:pass1"}).count(),1);
    await page.locator(".product-section-nav").getByRole("button",{name:"К товару"}).click();
    await page.locator(".product-action").filter({hasText:"Автовыдача"}).click();
    await page.locator(".product-action").filter({hasText:"Основной склад"}).click();
    await page.getByText("В бонусном складе сохранено: 2.",{exact:false}).waitFor();
    await page.getByRole("button",{name:"Открыть бонусный склад",exact:true}).click();
    await page.getByRole("heading",{name:"Подарок покупателю"}).waitFor();
    await page.locator("details.product-accordion").filter({hasText:"Бонусный склад"}).locator("summary").click();
    await page.getByText("2 свободно",{exact:true}).waitFor();
    assert.equal(await page.locator(".stock-unit").count(),2);
    await page.getByLabel("Бонус включён").check();
    await page.getByLabel("Когда выдавать подарок").selectOption("review");
    await page.getByLabel("Тип бонуса").selectOption("text");
    await page.getByLabel("Содержимое бонуса").fill("Скидка на следующую покупку");
    await page.getByRole("button",{name:"Сохранить бонус"}).click();
    await page.waitForFunction(()=>document.querySelector(".save-bar")?.hidden===true);
    assert.equal(submissions.length,1);
    assert.equal(submissions[0].trigger,"review");
    assert.equal(submissions[0].kind,"text");
    assert.equal(submissions[0].payload,"Скидка на следующую покупку");
    assert.ok(submissions[0].template.includes("{bonus}"));
    const rect=await page.locator(".editor-content").evaluate(el=>{
      const box=el.getBoundingClientRect();return {left:box.left,right:box.right,width:innerWidth};
    });
    assert.ok(rect.left>=-1&&rect.right<=rect.width+1,JSON.stringify(rect));
    await page.locator(".bottom-nav").getByRole("button",{name:"Товары"}).click();
    await page.locator(".product-row").getByText("Бонусный склад: 2",{exact:true}).waitFor();
    assert.equal(await page.locator(".product-row .product-stock strong").textContent(),"0 шт.");
  }finally{await page.close();}
});

test("bonus warehouse import is independent of primary stock and can remove free units", async () => {
  const page=await pageWithSDK({viewport:{width:390,height:844}});
  await page.route("https://telegram.org/js/telegram-web-app.js",route=>
    route.fulfill({status:200,contentType:"application/javascript",
      body:sdk.replace('initData:""','initData:"signed-test-data"')}));
  const writes=[];
  const product={id:10,name:"Rockstar",kind:"account",enabled:true,available:2,
    low_stock:1,template:"Спасибо! {payload}",schema:{},revision:"product-revision",listings:[]};
  const bonus={enabled:false,trigger:"purchase",kind:"unique",template:"Подарок: {bonus}",
    payload:"",available:0,revision:"",history:[]};
  let units=[];
  await page.route("**/api/**",route=>{
    const request=route.request(),method=request.method(),p=new URL(request.url()).pathname;
    if(p==="/api/shops/1/products/10/bonus/stock"&&method==="POST"){
      const payload=request.postDataJSON();
      writes.push(payload);
      const rows=payload.text.split(/\r?\n/).filter(x=>x.trim());
      const previous=units.length;
      for(const row of rows)if(!units.some(x=>x.payload===row))
        units.push({id:units.length+1,payload:row});
      return route.fulfill({status:200,contentType:"application/json",
        body:JSON.stringify({added:units.length-previous,duplicates:rows.length-(units.length-previous),
          available:units.length,already_bonus:rows.length-(units.length-previous),repeated_lines:0})});
    }
    if(p.startsWith("/api/shops/1/products/10/bonus/stock/")&&method==="DELETE"){
      units=units.filter(x=>x.id!==Number(p.split("/").at(-1)));
      return route.fulfill({status:200,contentType:"application/json",body:'{"removed":true}'});
    }
    const responses={
      "/api/session":{selected_shop:1,user:{id:123,name:"Продавец"},
        shops:[{id:1,name:"Магазин",enabled:true,role:"owner"}],can_register:false},
      "/api/shops/1/overview":{products:1,available:2,waiting:0,paused:false},
      "/api/shops/1/products":{products:[product]},
      "/api/shops/1/products/10":product,
      "/api/shops/1/products/10/bonus":bonus,
      "/api/shops/1/products/10/bonus/stock":{total:units.length,offset:0,
        next_offset:null,units},
      "/api/shops/1/listings":{listings:[],budget:{cents:0,spent:0,reserved:0,revision:"",operations:[]}}
    };
    const value=responses[p];
    if(method==="GET"&&value)return route.fulfill({status:200,
      contentType:"application/json",body:JSON.stringify(value)});
    return route.fulfill({status:404,contentType:"application/json",body:'{"error":"Unexpected request"}'});
  });
  try{
    await page.goto(base);
    await page.locator(".bottom-nav").getByRole("button",{name:"Товары"}).click();
    await page.locator(".product-row").click();
    await page.locator(".product-action").filter({hasText:"Подарки покупателям"}).click();
    await page.locator("details.product-accordion").filter({hasText:"Бонусный склад"}).locator("summary").click();
    await page.getByRole("button",{name:"Пополнить бонусный склад"}).waitFor();
    await page.getByRole("button",{name:"Пополнить бонусный склад"}).click();
    await page.getByLabel("Список уникальных бонусов").fill(
      ["first@example.com:pass","second@example.com:pass"].join(String.fromCharCode(10)));
    await page.getByRole("button",{name:"Добавить на склад"}).click();
    await page.getByText("2 свободно",{exact:true}).waitFor();
    assert.equal(writes.length,1);
    assert.deepEqual(Object.keys(writes[0]),["text"]);
    assert.equal(product.available,2);
    assert.equal(await page.locator(".stock-unit").count(),2);
    await page.getByRole("button",{name:"Пополнить бонусный склад"}).click();
    await page.getByLabel("Список уникальных бонусов").fill("first@example.com:pass");
    await page.getByRole("button",{name:"Добавить на склад"}).click();
    await page.getByText("Уже в бонусном складе: 1").first().waitFor();
    assert.equal(writes.length,2);
    await page.getByRole("button",{name:"Закрыть"}).last().click();
    await page.getByRole("button",{name:"Удалить бонус 1"}).click();
    await page.getByRole("button",{name:"Удалить",exact:true}).click();
    await page.getByText("1 свободно",{exact:true}).waitFor();
    assert.equal(await page.locator(".stock-unit").count(),1);
    assert.equal(product.available,2);

    // Simulate slow TXT reading: the previously entered text must not be submitted.
    await page.getByRole("button",{name:"Пополнить бонусный склад"}).click();
    await page.getByLabel("Список уникальных бонусов").fill("stale@example.com:old");
    await page.evaluate(()=>{
      const original=File.prototype.arrayBuffer;
      File.prototype.arrayBuffer=function(){
        return new Promise((resolve,reject)=>
          setTimeout(()=>original.call(this).then(resolve,reject),250));
      };
    });
    await page.getByLabel("Выбрать файл с бонусами").setInputFiles({
      name:"bonus-file.txt",mimeType:"text/plain",
      buffer:Buffer.from("new@example.com:from-file")});
    const add=page.getByRole("button",{name:"Добавить на склад"});
    assert.equal(await add.isDisabled(),true);
    await page.waitForFunction(()=>{
      const field=document.querySelector('textarea[aria-label="Список уникальных бонусов"]');
      return field?.value==="new@example.com:from-file";
    });
    assert.equal(await add.isDisabled(),false);
    await add.click();
    await page.getByText("2 свободно",{exact:true}).waitFor();
    assert.equal(writes.length,3);
    assert.equal(writes[2].text,"new@example.com:from-file");
  }finally{await page.close();}
});

test("promotion setup keeps manual charge and disconnect behind extra actions", async () => {
  const source=fs.readFileSync(path.join(root,"promotions.js"),"utf8");
  assert.match(source,/Дополнительные действия/);
  assert.match(source,/Поднять вручную/);
  assert.match(source,/Снять с продажи на Playerok/);
  assert.match(source,/Проверить объявление бесплатно/);
  assert.match(source,/budget/);
});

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
    assert.equal(await page.evaluate(() => Telegram.WebApp.BackButton.isVisible), false);
    assert.equal(await page.getByRole("textbox", {name:"Приглашение",exact:true}).inputValue(), token);
    assert.equal(new URL(page.url()).hash, "#launch=preserved");
    assert.equal(accepted, 0);
    await page.getByRole("button", {name:"Принять приглашение",exact:true}).click();
    await page.getByText("Доступ открыт",{exact:true}).waitFor();
    assert.equal(accepted, 1);
    assert.equal(await page.getByRole("textbox", {name:"Приглашение",exact:true}).inputValue(), "");
  } finally { await page.close(); }
});

async function shopPickerPage(viewport = {width:1280,height:900}, failSelect = false, contextOptions = {}) {
  const page = await pageWithSDK({viewport,...contextOptions});
  const shops = [
    {id:1,name:"macronos",enabled:true,role:"owner"},
    {id:2,name:"Второй магазин",enabled:true,role:"manager"},
    {id:3,name:"Отключённый магазин",enabled:false,role:"owner"},
  ];
  const product = {id:11,name:"Тестовый товар",enabled:true,kind:"account",available:5,
    low_stock:2,template:"{data}",schema:{fields:["key"],format:"delimited",delimiter:":"},listings:[],revision:"r1"};
  const selected = [], reads = [];
  await page.route("https://telegram.org/js/telegram-web-app.js", route =>
    route.fulfill({status:200,contentType:"application/javascript",
      body:sdk.replace('initData:""','initData:"signed-test-data"')}));
  await page.route("**/api/**", route => {
    const pathname = new URL(route.request().url()).pathname;
    reads.push(pathname);
    let value;
    if (pathname === "/api/session") value = {user:{id:123,name:"Test"},shops,selected_shop:1,can_register:true};
    else if (/\/select$/.test(pathname)) {
      assert.equal(route.request().method(), "POST");
      if (failSelect) return route.fulfill({status:403,contentType:"application/json",body:'{"error":"Магазин недоступен."}'});
      selected.push(Number(pathname.split("/")[3]));
      value = {ok:true};
    } else if (/\/overview$/.test(pathname)) value = {products:1,available:5,waiting:0,paused:false,last_poll:"Проверено",last_error:""};
    else if (/\/listings$/.test(pathname)) value = {listings:[],budget:{cents:0,spent:0,reserved:0,revision:"budget-revision",operations:[]}};
    else if (/\/products$/.test(pathname)) value = {products:pathname.includes("/1/")?[product]:[]};
    else if (/\/products\/11$/.test(pathname)) value = product;
    else if (pathname === "/api/shops/3") value = {...shops[2],last_poll:"Ещё не было",last_error:""};
    else if (/\/notification-settings$/.test(pathname)) value = {enabled:true};
    else if(pathname.match(/\/finance\/orders\/[^/]+\/deliveries$/))value={base:[],entries:[],extra_cost_cents:0,total_cost_cents:null};
    else throw new Error("Unexpected test API request: " + pathname);
    return route.fulfill({status:200,contentType:"application/json",body:JSON.stringify(value)});
  });
  await page.goto(base);
  await page.locator(".overview-health").waitFor();
  return {page,selected,reads};
}

for(const width of [320,390,1280]) {
  test("compact shops keep roles, connection status and actions at "+width+"px",async()=>{
    const {page,selected}=await shopPickerPage({width,height:844});
    try{
      if(width>=700) {
        await page.locator(".sidebar").getByRole("button",{name:"Магазины",exact:true}).click();
      } else {
        await page.getByRole("button",{name:"Выбрать магазин",exact:true}).click();
        await page.getByRole("dialog",{name:"Выберите магазин"})
          .getByRole("button",{name:"Все магазины",exact:true}).click();
      }
      await page.locator(".shops-list-card").first().waitFor();
      assert.equal(await page.locator(".shops-list-card").count(),3);
      assert.equal(await page.locator(".shops-total").innerText(),"3");
      assert.equal(await page.locator(".shops-list-card").filter({hasText:"macronos"})
        .getByText("Владелец",{exact:true}).isVisible(),true);
      assert.equal(await page.locator(".shops-list-card").filter({hasText:"Второй магазин"})
        .getByText("Управляющий",{exact:true}).isVisible(),true);
      assert.equal(await page.locator(".shops-list-card").filter({hasText:"Отключённый магазин"})
        .getByRole("button",{name:"Открыть",exact:true}).count(),0);
      assert.equal(await page.locator(".shops-list-card").filter({hasText:"Отключённый магазин"})
        .getByRole("button",{name:"Управление",exact:true}).count(),1);
      assert.equal(await page.getByRole("textbox",{name:"Приглашение",exact:true}).isVisible(),true);
      assert.equal(await page.getByRole("button",{name:"Принять приглашение",exact:true}).isVisible(),true);
      assert.equal(await page.getByRole("button",{name:"Подключить",exact:true}).isVisible(),true);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
      await page.locator(".shops-list-card").filter({hasText:"Второй магазин"})
        .getByRole("button",{name:"Открыть",exact:true}).click();
      await page.locator(".overview-health").waitFor();
      assert.deepEqual(selected,[2]);
    } finally { await page.close(); }
  });
}

const chatId = "11111111-1111-4111-8111-111111111111";
for (const destination of ["chat","messages"]) {
for (const allowed of [true,false]) {
  test(`notification link to ${destination} ${allowed ? "opens the correct shop" : "rejects a shop without access"}`, async () => {
    const page = await pageWithSDK({viewport:{width:390,height:740}}), requests = [];
    await page.route("https://telegram.org/js/telegram-web-app.js", route => route.fulfill({
      status:200,contentType:"application/javascript",body:sdk.replace('initData:""','initData:"signed-test-data"'),
    }));
    await page.route("**/api/**", route => {
      const request = route.request(), pathname = new URL(request.url()).pathname;
      requests.push({pathname,method:request.method()});
      let value;
      if (pathname === "/api/session") value = {user:{id:123,name:"Test"},selected_shop:1,can_register:false,
        shops:[{id:1,name:"Первый магазин",enabled:true,role:"owner"},
          ...(allowed?[{id:2,name:"Магазин из уведомления",enabled:true,role:"manager"}]:[])]};
      else if (allowed && pathname === "/api/shops/2/select") value = {ok:true};
      else if (allowed && pathname === "/api/shops/2/chats") value = {chats:[],next_cursor:null};
      else if (allowed && pathname === "/api/shops/2/chats/"+chatId) value = {
        chat:{id:chatId,buyer:"Покупатель из уведомления",can_reply:true,last_message:null},
        messages:[{id:"linked-message",text:"Нужная переписка",created_at:"2026-10-18T15:00:00Z"}],next_cursor:null,
      };
      else throw new Error("Unexpected deep-link API request: "+pathname);
      return route.fulfill({status:200,contentType:"application/json",body:JSON.stringify(value)});
    });
    try {
      await page.goto(base+"#shop=2&"+(destination === "chat" ? "chat="+chatId : "view=messages"));
      if (allowed) {
        if (destination === "chat") {
          await page.getByRole("heading",{name:"Покупатель из уведомления",exact:true}).waitFor();
          await page.getByText("Нужная переписка",{exact:true}).waitFor();
        } else {
          await page.getByRole("heading",{name:"Сообщения",exact:true}).waitFor();
          await page.getByText("Переписок пока нет",{exact:true}).waitFor();
        }
        assert.equal(requests.some(row=>row.pathname==="/api/shops/2/select"&&row.method==="POST"),true);
        assert.equal(requests.some(row=>row.pathname.startsWith("/api/shops/1/")),false);
      } else {
        await page.getByRole("heading",{name:"Магазины",exact:true}).waitFor();
        await page.locator("#toast").getByText("Магазин из уведомления недоступен или доступ отозван.",{exact:true}).waitFor();
        assert.equal(requests.some(row=>row.pathname.startsWith("/api/shops/2/")),false);
      }
      assert.equal(new URL(page.url()).hash,"");
    } finally { await page.close(); }
  });
}
}
async function chatPage(viewport, failSend = false, contextOptions = {}, {hasOlder = true} = {}) {
  const fixture = await shopPickerPage(viewport, false, contextOptions);
  const { page } = fixture;
  const messages = [{id:"m1",text:"Здравствуйте <img src=x onerror=alert(1)>",outgoing:false,system:false,created_at:"2026-10-16T10:00:00Z"}];
  const requests = [], sends = [], imageChunks = [], deals = [];
  await page.route("**/api/shops/*/chats**", route => {
    const request = route.request(), url = new URL(request.url());
    requests.push({path:url.pathname,method:request.method()});
    const chat = {id:chatId,buyer:url.pathname.includes("/2/")?"Покупатель второго":"Покупатель первого",unread:2,can_reply:true,last_message:messages.at(-1),deals};
    let value;
    if (url.pathname.endsWith("/images")) {
      const part = request.postDataJSON(); imageChunks.push(part);
      value = {upload_id:part.upload_id || "test-upload-"+imageChunks.length,
        received:part.offset+part.data.length,complete:part.offset+part.data.length===part.total};
    } else if (url.pathname.endsWith("/messages")) {
      sends.push(request.postDataJSON());
      if (failSend) return route.fulfill({status:503,contentType:"application/json",body:JSON.stringify({error:"Результат неизвестен"})});
      value = {id:"reply",text:request.postDataJSON().text,outgoing:true,system:false,created_at:"2026-10-16T10:01:00Z"};
      messages.push(value);
    } else if (url.pathname.endsWith("/read")) value = {read:true};
    else if (url.pathname.endsWith("/chats")) value = {chats:[chat],next_cursor:null};
    else if (url.searchParams.has("cursor")) value = {chat,messages:[{id:"older",text:"Начало переписки",created_at:"2026-10-16T09:00:00Z"}],next_cursor:null};
    else value = {chat,messages,next_cursor:hasOlder ? "older" : null};
    return route.fulfill({status:200,contentType:"application/json",body:JSON.stringify(value)});
  });
  const nav = page.locator(viewport?.width < 700 ? ".bottom-nav" : ".sidebar");
  await nav.getByRole("button",{name:"Сообщения",exact:true}).click();
  await page.locator(".chat-row").waitFor();
  return {...fixture,messages,requests,sends,imageChunks,deals};
}

test("a missing inbox preview still opens existing history without sending", async () => {
  const {page,messages,sends}=await chatPage({width:390,height:844},false,{}, {hasOlder:false});
  await page.route("**/api/shops/1/chats",route=>route.fulfill({
    status:200,contentType:"application/json",body:JSON.stringify({
      chats:[{id:chatId,buyer:"History without preview",unread:0,
        last_message:{created_at:messages[0].created_at}}],next_cursor:null,
    }),
  }));
  try {
    await page.locator(".bottom-nav").getByRole("button",{name:"Обзор",exact:true}).click();
    await page.locator(".bottom-nav").getByRole("button",{name:"Сообщения",exact:true}).click();
    const row=page.locator(".chat-row").filter({hasText:"History without preview"});
    await row.waitFor();
    assert.equal(await row.locator(".chat-row-bottom small").textContent(),"Откройте переписку");
    await row.click();
    await page.locator('.message-bubble[data-message-id="m1"]').waitFor();
    assert.equal(await page.locator(".message-bubble").count(),1);
    assert.deepEqual(sends,[]);
  } finally { await page.close(); }
});

test("returning to chats restores the list while read and list refresh requests are pending", {timeout:15000}, async () => {
  const {page} = await chatPage();
  let releaseRead, releaseList, readStarted, listStarted;
  const readGate = new Promise(resolve => { releaseRead = resolve; });
  const listGate = new Promise(resolve => { releaseList = resolve; });
  const reading = new Promise(resolve => { readStarted = resolve; });
  const refreshing = new Promise(resolve => { listStarted = resolve; });
  await page.route("**/chats/" + chatId + "/read", async route => {
    readStarted(); await readGate;
    await route.fulfill({status:200,contentType:"application/json",body:'{"read":true}'});
  });
  await page.route("**/api/shops/1/chats", async route => {
    listStarted(); await listGate;
    await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({
      chats:[{id:chatId,buyer:"Обновлённое имя",unread:0}],next_cursor:null,
    })});
  });
  try {
    await page.locator(".chat-row").click();
    await page.getByRole("heading",{name:"Покупатель первого",exact:true}).waitFor();
    await reading;
    await page.getByRole("button",{name:"Сообщения",exact:true}).filter({visible:true}).first().click();
    await page.locator(".chat-row").getByText("Покупатель первого",{exact:true}).waitFor({timeout:1500});
    await refreshing;
    // A pending background refresh must also allow reopening a conversation.
    await page.locator(".chat-row").click();
    await page.getByRole("heading",{name:"Покупатель первого",exact:true}).waitFor({timeout:1500});
    releaseRead(); releaseList();
    await page.getByRole("button",{name:"Сообщения",exact:true}).filter({visible:true}).first().click();
    await page.locator(".chat-row").getByText("Обновлённое имя",{exact:true}).waitFor();
  } finally { releaseRead(); releaseList(); await page.close(); }
});

test("revoked access removes the restored chat list", {timeout:15000}, async () => {
  const {page} = await chatPage();
  try {
    await page.locator(".chat-row").click();
    await page.getByRole("heading",{name:"Покупатель первого",exact:true}).waitFor();
    await page.route("**/api/shops/1/chats", route => route.fulfill({
      status:403,contentType:"application/json",body:JSON.stringify({error:"Доступ отозван"}),
    }));
    await page.getByRole("button",{name:"Сообщения",exact:true}).filter({visible:true}).first().click();
    await page.getByRole("status").getByText("Доступ отозван",{exact:true}).waitFor();
    assert.equal(await page.locator(".chat-row").count(),0);
  } finally { await page.close(); }
});

test("returning to chats preserves loaded pages and the attention filter", {timeout:15000}, async () => {
  const {page} = await chatPage();
  const first = {id:chatId,buyer:"Покупатель первого",automation:{needs_attention:true}};
  const older = {id:"22222222-2222-4222-8222-222222222222",buyer:"Старый чат",automation:{needs_attention:true}};
  await page.route("**/api/shops/1/chats**", route => {
    const url = new URL(route.request().url());
    if (!url.pathname.endsWith("/chats")) return route.fallback();
    return route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({
      chats:url.searchParams.has("cursor") ? [older] : [first],
      next_cursor:url.searchParams.has("cursor") ? "next-older" : "older-list",
    })});
  });
  try {
    await page.getByRole("button",{name:"Обновить",exact:true}).click();
    await page.getByRole("button",{name:"Загрузить ещё",exact:true}).click();
    await page.locator(".chat-row").getByText("Старый чат",{exact:true}).waitFor();
    await page.getByRole("checkbox",{name:"Требуется помощь",exact:true}).check();
    await page.locator(".chat-row").getByText("Покупатель первого",{exact:true}).click();
    await page.getByRole("heading",{name:"Покупатель первого",exact:true}).waitFor();
    await page.getByRole("button",{name:"Сообщения",exact:true}).filter({visible:true}).first().click();
    await page.locator(".chat-row").getByText("Старый чат",{exact:true}).waitFor();
    assert.equal(await page.getByRole("checkbox",{name:"Требуется помощь",exact:true}).isChecked(),true);
    assert.equal(await page.locator(".chat-row").count(),2);
  } finally { await page.close(); }
});

for(const width of [320,390,1280]) {
  test("initial chat list failure offers direct retry at "+width+"px", {timeout:15000}, async () => {
    const {page} = await shopPickerPage({width,height:844});
    let fail = true;
    await page.route("**/api/shops/1/chats", route => route.fulfill({
      status:fail ? 503 : 200,contentType:"application/json",body:JSON.stringify(
        fail ? {error:"Временная ошибка"} : {chats:[{id:chatId,buyer:"После повтора"}],next_cursor:null}
      ),
    }));
    try {
      const nav=page.locator(width<700?".bottom-nav":".sidebar");
      await nav.getByRole("button",{name:"Сообщения",exact:true}).click();
      await page.getByText("Не удалось загрузить переписки",{exact:true}).waitFor();
      assert.equal(await page.locator(".chat-list .loading").count(),0);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
      await visualScreenshot(page,"chats-load-error-"+width);
      fail = false;
      await page.getByRole("button",{name:"Повторить загрузку",exact:true}).click();
      await page.locator(".chat-row").getByText("После повтора",{exact:true}).waitFor();
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    } finally { await page.close(); }
  });
}

test("cached chat preview reflects a successful reply and read before list refresh", {timeout:15000}, async () => {
  const {page} = await chatPage();
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  try {
    const read = page.waitForResponse(response => response.url().endsWith("/read"));
    await page.locator(".chat-row").click();
    await page.getByRole("heading",{name:"Покупатель первого",exact:true}).waitFor();
    await read;
    await page.getByLabel("Сообщение покупателю",{exact:true}).fill("Свежий ответ");
    await page.getByRole("button",{name:"Отправить",exact:true}).click();
    await page.locator(".message-bubble.outgoing").getByText("Свежий ответ",{exact:true}).waitFor();
    await page.route("**/api/shops/1/chats", async route => {
      await gate;
      await route.fulfill({status:503,contentType:"application/json",body:'{"error":"Нет связи"}'});
    });
    await page.getByRole("button",{name:"Сообщения",exact:true}).filter({visible:true}).first().click();
    await page.locator(".chat-row").getByText("Свежий ответ",{exact:true}).waitFor({timeout:1500});
    assert.equal(await page.locator(".chat-row .badge").count(),0);
    release();
    await page.getByRole("status").getByText("Нет связи",{exact:true}).waitFor();
    assert.equal(await page.locator(".chat-row").count(),1);
  } finally { release(); await page.close(); }
});

for(const width of [390,1280]){
test(`scrolling up loads all history without duplicates or cursor rewind at ${width}px`, {timeout:15000}, async () => {
  const {page,messages} = await chatPage({width,height:740},false,{isMobile:width<700,hasTouch:width<700});
  messages.splice(0,messages.length,...Array.from({length:30},(_,i)=>({
    id:"recent-"+i,text:"Последнее сообщение "+i+" · "+"Текст сообщения ".repeat(8),
    created_at:`2026-10-16T10:${String(i).padStart(2,"0")}:00Z`,
  })));
  let release,started;
  const gate=new Promise(resolve=>{release=resolve;});
  const requested=new Promise(resolve=>{started=resolve;});
  const cursors=[];
  await page.route("**/chats/"+chatId+"?cursor=*",async route=>{
    const cursor=new URL(route.request().url()).searchParams.get("cursor");
    cursors.push(cursor);
    if(cursor==="older"){started();await gate;}
    const hour=cursor==="older"?"09":"08";
    await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({
      chat:{id:chatId,buyer:"Покупатель первого",can_reply:true,last_message:messages.at(-1)},
      messages:Array.from({length:24},(_,i)=>({id:hour+"-"+i,text:"Раннее сообщение "+hour+" · "+"Содержимое ".repeat(10),
        created_at:`2026-10-16T${hour}:${String(i).padStart(2,"0")}:00Z`})),
      next_cursor:cursor==="older"?"oldest":null,
    })});
  });
  try{
    await page.locator(".chat-row").click();
    await page.locator(".message-bubble").last().waitFor();
    await page.getByLabel("Сообщение покупателю",{exact:true}).fill("Черновик");
    await page.locator(".message-history").evaluate(node=>{node.scrollTop=0;});
    await requested;
    const anchor=await page.locator(".message-history").evaluate(node=>{
      node.scrollTop=60;
      const top=node.getBoundingClientRect().top;
      const first=[...node.querySelectorAll("[data-message-id]")].find(item=>item.getBoundingClientRect().bottom>top);
      window.retainedBubble=first;
      window.detachedReadingBubble=false;
      new MutationObserver(records=>{
        if(records.some(record=>[...record.removedNodes].includes(window.retainedBubble))) window.detachedReadingBubble=true;
      }).observe(node,{childList:true});
      node.dispatchEvent(new Event("scroll"));
      return {id:first.dataset.messageId,top:first.getBoundingClientRect().top};
    });
    assert.deepEqual(cursors,["older"]);
    release();
    await page.locator('[data-message-id="09-0"]').waitFor({state:"attached"});
    const top=await page.locator(`[data-message-id="${anchor.id}"]`).evaluate(node=>node.getBoundingClientRect().top);
    assert.ok(Math.abs(top-anchor.top)<2,JSON.stringify({top,anchor}));
    assert.equal(await page.evaluate(()=>document.querySelector(`[data-message-id="${window.retainedBubble.dataset.messageId}"]`)===window.retainedBubble),true);
    assert.equal(await page.evaluate(()=>window.detachedReadingBubble),false);
    await page.locator(".message-history").evaluate(node=>{node.scrollTop=0;});
    await page.locator('[data-message-id="08-0"]').waitFor({state:"attached"});
    assert.deepEqual(cursors,["older","oldest"]);
    assert.equal(await page.locator(".message-bubble").count(),78);
    await page.getByRole("button",{name:"Обновить переписку",exact:true}).click();
    await page.waitForFunction(()=>!document.querySelector(".chat-refresh").disabled);
    await page.locator(".message-history").evaluate(async node=>{
      node.scrollTop=0;node.dispatchEvent(new Event("scroll"));
      await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
    });
    assert.deepEqual(cursors,["older","oldest"]);
    assert.equal(await page.getByLabel("Сообщение покупателю",{exact:true}).inputValue(),"Черновик");
  }finally{release();await page.close();}
});
}

test("mobile viewport resize keeps the reading position while the composer is focused", {timeout:15000}, async () => {
  const {page,messages}=await chatPage({width:390,height:740},false,{isMobile:true,hasTouch:true},{hasOlder:false});
  messages.splice(0,messages.length,...Array.from({length:30},(_,i)=>({
    id:"reading-"+i,text:"Сообщение "+i+" · "+"Текст для чтения ".repeat(8),
    created_at:`2026-10-16T10:${String(i).padStart(2,"0")}:00Z`,
  })));
  try{
    await page.locator(".chat-row").click();
    await page.locator('[data-message-id="reading-29"]').waitFor();
    await page.getByLabel("Сообщение покупателю",{exact:true}).focus();
    await page.locator(".message-history").evaluate(node=>{node.scrollTop=400;});
    await page.setViewportSize({width:390,height:520});
    const top=await page.locator(".message-history").evaluate(async node=>{
      await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
      return node.scrollTop;
    });
    assert.ok(Math.abs(top-400)<2,`Reading position changed to ${top}`);
  }finally{await page.close();}
});

test("mobile chat fills the screen and keeps its composer visible in a shorter viewport", async () => {
  const {page,messages} = await chatPage({width:390,height:740},false,{isMobile:true,hasTouch:true});
  messages.splice(0,messages.length,
    {id:"m1",text:"Здравствуйте! Покупку получил, спасибо.",created_at:"2026-10-18T15:00:00Z"},
    {id:"m2",text:"Здравствуйте! Если понадобится помощь со входом, напишите сюда.",outgoing:true,read:true,created_at:"2026-10-18T15:01:00Z"},
    {id:"m3",text:"Подскажите, инструкция подходит и для телефона?",created_at:"2026-10-18T15:02:00Z"},
    {id:"m4",text:"Да, подходит. Откройте ссылку из сообщения о покупке и следуйте шагам инструкции.",outgoing:true,created_at:"2026-10-18T15:03:00Z"});
  try {
    await page.locator(".chat-row").click();
    await page.getByRole("heading",{name:"Покупатель первого",exact:true}).waitFor();
    assert.equal(await page.locator(".topbar").isVisible(),false);
    assert.equal(await page.locator(".bottom-nav").isVisible(),false);
    const history = await page.locator(".message-history").boundingBox();
    assert.ok(history.height > 560, JSON.stringify(history));
    await page.getByText("Начало переписки",{exact:true}).waitFor();
    assert.equal(await page.locator(".message-date").count(),2);
    if (process.env.VENDORA_SCREENSHOT_DIR) await page.screenshot({path:path.join(process.env.VENDORA_SCREENSHOT_DIR,"messenger-mobile.png"),fullPage:true});
    await page.getByRole("button",{name:"Действия чата",exact:true}).click();
    await page.locator("dialog").getByRole("link",{name:"Открыть в Playerok",exact:true}).waitFor();
    await page.locator("dialog").getByRole("button",{name:"Закрыть окно",exact:true}).click();
    await page.getByLabel("Сообщение покупателю",{exact:true}).fill("Черновик ответа");
    await page.setViewportSize({width:390,height:440});
    await page.waitForFunction(()=>document.querySelector(".message-compose").getBoundingClientRect().bottom<=440);
    assert.equal(await page.getByLabel("Сообщение покупателю",{exact:true}).inputValue(),"Черновик ответа");
    if (process.env.VENDORA_SCREENSHOT_DIR) await page.screenshot({path:path.join(process.env.VENDORA_SCREENSHOT_DIR,"messenger-short-viewport.png"),fullPage:true});
    await page.getByLabel("Сообщение покупателю",{exact:true}).fill("");
    await page.evaluate(()=>Telegram.WebApp.BackButton.callback());
    await page.getByRole("heading",{name:"Сообщения",exact:true}).waitFor();
    assert.equal(await page.locator(".topbar").isVisible(),true);
    assert.equal(await page.locator(".bottom-nav").isVisible(),true);
    assert.equal(await page.locator("body").evaluate(node=>node.classList.contains("chat-open")),false);
  } finally { await page.close(); }
});

const pixelPNG = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=", "base64");
test("rich system messages show images, files, buttons and read receipts on mobile", async () => {
  const {page,messages} = await chatPage({width:390,height:844});
  await page.route("https://cdn.example/image.png", route => route.fulfill({status:200,contentType:"image/png",body:pixelPNG}));
  messages.push({id:"system",text:"Playerok автоматически передал данные товара покупателю.",system:true,
    created_at:"2026-10-16T10:02:00Z",attachments:[{kind:"image",url:"https://cdn.example/image.png",name:"Скриншот"},
      {kind:"file",url:"https://cdn.example/manual.pdf",name:"Инструкция.pdf"}],
    item:{name:"Тестовый товар",price:100,url:"https://playerok.com/products/test"},
    buttons:[{text:"Инструкция",url:"https://example.com/help"},{text:"Unsafe",url:"javascript:alert(1)"}]});
  messages.push({id:"own",text:"Ответ",outgoing:true,read:true,created_at:"2026-10-16T10:03:00Z"});
  messages.push({id:"review",text:"Покупатель оставил отзыв.",system:true,
    created_at:"2026-10-16T10:04:00Z",deal:{id:"review-deal",status:"CONFIRMED"},
    buttons:[{text:"Посмотреть отзыв",type:"REDIRECT",url:"https://playerok.com/wrong"},
      {text:"Открыть",type:"SHOW_TESTIMONIAL"},{text:"Открыть отзыв"}]});
  try {
    await page.locator(".chat-row").click();
    const event = page.locator('[data-message-id="system"]');
    await event.getByText("Тестовый товар",{exact:true}).waitFor();
    assert.equal(await event.getByRole("link",{name:"📎 Инструкция.pdf",exact:true}).getAttribute("href"),"https://cdn.example/manual.pdf");
    assert.equal(await event.getByRole("link",{name:"Инструкция",exact:true}).getAttribute("href"),"https://example.com/help");
    assert.equal(await event.locator('a[href^="javascript:"]').count(),0);
    const review = page.locator('[data-message-id="review"]');
    await review.getByText("Покупатель оставил отзыв.",{exact:true}).waitFor();
    assert.equal(await review.locator(".message-buttons").count(),0);
    assert.equal(await review.getByRole("link").count(),0);
    await page.locator('[data-message-id="own"]').getByText(/прочитано/).waitFor();
    await event.getByRole("button",{name:"Посмотреть изображение",exact:true}).click();
    assert.equal(await page.locator("dialog .chat-lightbox img").count(),1);
    await page.locator("dialog").getByRole("button",{name:"Закрыть окно",exact:true}).click();
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth),true);
    if (process.env.VENDORA_SCREENSHOT_DIR) await page.screenshot({path:path.join(process.env.VENDORA_SCREENSHOT_DIR,"rich-chat-mobile.png"),fullPage:true});
  } finally { await page.close(); }
});

test("image-only reply uploads the selected image and keeps the composer draft until success", {timeout:15000}, async () => {
  const {page,sends,imageChunks} = await chatPage({width:390,height:844});
  try {
    await page.locator(".chat-row").click();
    await page.getByRole("heading",{name:"Покупатель первого",exact:true}).waitFor();
    await page.getByLabel("Прикрепить изображения",{exact:true}).setInputFiles({name:"test.png",mimeType:"image/png",buffer:pixelPNG});
    await page.locator(".chat-image-draft").waitFor();
    await page.getByRole("button",{name:"Отправить",exact:true}).click();
    await page.waitForFunction(()=>document.querySelector(".chat-image-draft") === null);
    assert.equal(sends.length,1);
    assert.deepEqual(sends[0],{text:"",image_uploads:["test-upload-1"]});
    assert.equal(imageChunks.map(part=>part.data).join(""),pixelPNG.toString("base64"));
  } finally { await page.close(); }
});

test("large image crosses a size-limited gateway in small parts and sends one message", {timeout:15000}, async () => {
  const {page,sends,imageChunks} = await chatPage({width:390,height:740});
  const content = Buffer.concat([pixelPNG,Buffer.alloc(3*1024*1024)]);
  try {
    await page.locator(".chat-row").click();
    await page.getByRole("heading",{name:"Покупатель первого",exact:true}).waitFor();
    await page.getByLabel("Прикрепить изображения",{exact:true}).setInputFiles({name:"large.png",mimeType:"image/png",buffer:content});
    await page.locator(".chat-image-draft").waitFor();
    await page.getByRole("button",{name:"Отправить",exact:true}).click();
    await page.waitForFunction(()=>document.querySelector(".chat-image-draft") === null);
    assert.ok(imageChunks.length>1);
    assert.ok(imageChunks.every(part=>Buffer.byteLength(JSON.stringify(part))<600000));
    assert.equal(imageChunks.map(part=>part.data).join(""),content.toString("base64"));
    assert.deepEqual(sends,[{text:"",image_uploads:["test-upload-1"]}]);
  } finally { await page.close(); }
});

test("failed image part keeps the draft and reports an error without sending or blocking manual retry", {timeout:15000}, async () => {
  const {page,sends} = await chatPage({width:390,height:740});
  await page.route("**/chats/"+chatId+"/images",route=>route.fulfill({status:413,contentType:"text/html",body:"<h1>Request too large</h1>"}));
  try {
    await page.locator(".chat-row").click();
    await page.getByRole("heading",{name:"Покупатель первого",exact:true}).waitFor();
    await page.getByLabel("Прикрепить изображения",{exact:true}).setInputFiles({name:"test.png",mimeType:"image/png",buffer:pixelPNG});
    await page.locator(".chat-image-draft").waitFor();
    await page.getByRole("button",{name:"Отправить",exact:true}).click();
    await page.locator(".conversation > [role=status]").getByText(/Изображение не отправлено/).waitFor();
    assert.equal(await page.locator(".chat-image-draft").count(),1);
    assert.equal(await page.getByRole("button",{name:"Отправить",exact:true}).isEnabled(),true);
    assert.equal(await page.getByRole("button",{name:"Проверил историю — разрешить отправку",exact:true}).isVisible(),false);
    assert.deepEqual(sends,[]);
  } finally { await page.close(); }
});

test("history preserves distinct IDs with identical content and updates the same ID across pages and polling", async () => {
  const {page,messages,sends} = await chatPage({width:390,height:740});
  const sent = {id:"delivery-first",text:"Спасибо за покупку! Ссылка на товар: https://example.com/product",
    outgoing:true,created_at:"2026-10-18T18:30:01.123456Z"};
  messages.splice(0,messages.length,sent,{...sent,id:"delivery-copy",read:true},
    {...sent,id:"real-repeat",created_at:"2026-10-18T18:30:01.123457Z"},
    {...sent,id:"buyer-repeat",outgoing:false},
    {id:"image-first",text:"",outgoing:true,created_at:sent.created_at,attachment:true,
      attachments:[{kind:"image",url:"https://cdn.example/first.png",name:"first.png"}]},
    {id:"image-second",text:"",outgoing:true,created_at:sent.created_at,attachment:true,
      attachments:[{kind:"image",url:"https://cdn.example/second.png",name:"second.png"}]});
  await page.route("https://cdn.example/*.png",route=>route.fulfill({status:200,contentType:"image/png",body:pixelPNG}));
  await page.route("**/chats/"+chatId+"?cursor=older",route=>route.fulfill({status:200,contentType:"application/json",
    body:JSON.stringify({chat:{id:chatId,buyer:"Покупатель первого",can_reply:true},
      messages:[{...sent,read:true},
        {id:"older",text:"Начало переписки",created_at:"2026-10-16T09:00:00Z"}],next_cursor:null})}));
  try {
    await page.clock.install();
    await page.locator(".chat-row").click();
    await page.getByRole("heading",{name:"Покупатель первого",exact:true}).waitFor();
    assert.ok(await page.locator(".message-bubble").count()>=6);
    assert.equal(await page.locator(".message-bubble.outgoing").filter({hasText:sent.text}).count(),3);
    assert.match(await page.locator('[data-message-id="delivery-copy"] .message-time').innerText(),/прочитано/);
    assert.equal(await page.locator(".message-bubble img").count(),2);
    await page.locator(".message-history").evaluate(node=>{
      node.scrollTop=node.scrollHeight;node.dispatchEvent(new Event("scroll"));
      node.scrollTop=0;node.dispatchEvent(new Event("scroll"));
    });
    await page.getByText("Начало переписки",{exact:true}).waitFor();
    assert.equal(await page.locator(".message-bubble").count(),7);
    assert.match(await page.locator('[data-message-id="delivery-first"] .message-time').innerText(),/прочитано/);
    await page.getByLabel("Сообщение покупателю",{exact:true}).fill("Черновик");
    messages.push({...sent,read:true},
      {id:"polled-new",text:"Новое сообщение",created_at:"2026-10-18T18:31:00Z"});
    await page.clock.fastForward(10001);
    await page.getByText("Новое сообщение",{exact:true}).waitFor();
    assert.equal(await page.locator(".message-bubble").count(),8);
    assert.equal(await page.locator(".message-bubble.outgoing").filter({hasText:sent.text}).count(),3);
    assert.equal(await page.getByLabel("Сообщение покупателю",{exact:true}).inputValue(),"Черновик");
    assert.deepEqual(sends,[]);
  } finally { await page.close(); }
});

test("own messages have no action menu even with legacy edit and delete flags", {timeout:15000}, async () => {
  const {page,messages} = await chatPage({width:1280,height:900});
  const own = {id:"own",text:"Сообщение магазина",outgoing:true,read:true,can_edit:true,can_delete:true,created_at:"2026-10-16T10:02:00Z"};
  messages.push(own);
  try {
    await page.locator(".chat-row").click();
    const bubble = page.locator('[data-message-id="own"]');
    await bubble.getByText("Сообщение магазина",{exact:true}).waitFor();
    assert.match(await bubble.locator(".message-time").innerText(), /прочитано/);
    assert.equal(await page.locator(".message-bubble details, .message-bubble summary, .message-actions").count(),0);
    assert.equal(await bubble.getByRole("button").count(),0);
    assert.equal(await page.locator(".message-bubble").last().getAttribute("data-message-id"),"own");
  } finally { await page.close(); }
});

test("a restricted deal card shows verified details, a notice and a Playerok link without write actions", async () => {
  const {page,deals} = await chatPage({width:390,height:740});
  const dealId = "33333333-3333-4333-8333-333333333333";
  const notice = "Playerok ограничил доступ к подробностям сделки.";
  deals.push({id:dealId,name:"Товар",status:"CONFIRMED",amount:100});
  await page.route("**/chats/"+chatId+"/deals/"+dealId,route=>route.fulfill({status:200,contentType:"application/json",
    body:JSON.stringify({...deals[0],actions:[],notice})}));
  try {
    await page.locator(".chat-row").click();
    await page.getByRole("button",{name:"Товар · Завершена",exact:true}).click();
    const popup = page.locator("dialog");
    await popup.getByText(notice,{exact:true}).waitFor();
    await popup.getByRole("heading",{name:"Товар",exact:true}).waitFor();
    assert.equal(await popup.getByRole("link",{name:"Сделка в Playerok",exact:true}).getAttribute("href"),"https://playerok.com/deal/"+dealId);
    assert.equal(await popup.locator(".stock-actions button").count(),0);
    assert.equal(await popup.getByLabel("Описание проблемы",{exact:true}).count(),0);
  } finally { await page.close(); }
});

for (const [device,viewport] of [["desktop",{width:1280,height:900}],["mobile",{width:390,height:740}]]) {
test(`deal status has a separate aligned row and follows refunds and refreshes on ${device}`, {timeout:15000}, async () => {
  const {page,messages,deals} = await chatPage(viewport);
  const dealId = "33333333-3333-4333-8333-333333333333", actions = [];
  deals.push({id:dealId,status:"PAID",name:"Товар",amount:100});
  messages.push({id:"paid",system:true,text:"Покупатель оплатил товар.",created_at:"2026-10-16T10:02:00Z",
    deal:{id:dealId,status:"PAID",name:"Товар",amount:100}});
  await page.route("**/chats/"+chatId+"/deals/"+dealId,route=>route.fulfill({status:200,contentType:"application/json",
    body:JSON.stringify({id:dealId,name:"Товар",amount:100,status:"PAID",actions:["sent","refund","problem"],
      problem_types:[{id:"buyer-reason",title:"Продавец не отвечает"}]})}));
  await page.route("**/chats/"+chatId+"/deals/"+dealId+"/actions",route=>{
    actions.push(route.request().postDataJSON());
    deals[0].status = "ROLLED_BACK";
    return route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({id:dealId,status:"ROLLED_BACK",amount:100,name:"Товар"})});
  });
  try {
    await page.locator(".chat-row").click();
    const bubble = page.locator('[data-message-id="paid"]');
    const header = page.locator(".chat-page > .chat-deals");
    await header.getByRole("button",{name:"Товар · Оплачено",exact:true}).waitFor();
    assert.equal(await page.locator(".conversation .chat-deals").count(),0);
    assert.equal(await page.locator(".chat-header .chat-deals").count(),0);
    const headingBox = await page.locator(".chat-header").boundingBox();
    const statusBox = await header.boundingBox();
    const historyBox = await page.locator(".message-history").boundingBox();
    assert.ok(statusBox.y >= headingBox.y + headingBox.height - 1);
    assert.ok(historyBox.y >= statusBox.y + statusBox.height - 1);
    assert.equal(await bubble.getByText(/Сделка ·/).count(),0);
    await page.locator(".message-history").evaluate(node=>{
      node.scrollTop=node.scrollHeight;node.dispatchEvent(new Event("scroll"));
      node.scrollTop=0;node.dispatchEvent(new Event("scroll"));
    });
    await page.getByText("Начало переписки",{exact:true}).waitFor();
    await header.getByRole("button",{name:"Товар · Оплачено",exact:true}).click();
    const detailsBox = await page.locator("dialog .chat-deal-details").boundingBox();
    const refundBox = await page.locator("dialog").getByRole("button",{name:"Вернуть оплату",exact:true}).boundingBox();
    assert.ok(refundBox.y >= detailsBox.y + detailsBox.height + 19);
    assert.ok(refundBox.height >= 44);
    assert.equal(await page.locator("dialog").getByLabel("Причина проблемы",{exact:true}).count(),0);
    assert.equal(await page.locator("dialog").getByLabel("Описание проблемы",{exact:true}).count(),0);
    assert.equal(await page.locator("dialog").getByRole("button",{name:"Сообщить о проблеме",exact:true}).count(),0);
    await page.locator("dialog").getByRole("button",{name:"Вернуть оплату",exact:true}).click();
    await page.locator("dialog").last().getByText(/Playerok вернёт покупателю 100 ₽/).waitFor();
    await page.locator("dialog").last().getByRole("button",{name:"Отмена",exact:true}).click();
    assert.deepEqual(actions,[]);
    await page.locator("dialog").getByRole("button",{name:"Вернуть оплату",exact:true}).click();
    await page.locator("dialog").last().getByRole("button",{name:"Вернуть оплату",exact:true}).click();
    await header.getByRole("button",{name:"Товар · Возврат",exact:true}).waitFor();
    assert.deepEqual(actions,[{action:"refund"}]);
    deals[0].status = "CONFIRMED";
    await page.getByRole("button",{name:"Обновить переписку",exact:true}).click();
    await header.getByRole("button",{name:"Товар · Завершена",exact:true}).waitFor();
    assert.equal(await header.getByText(/Оплачено|Возврат/).count(),0);
    if (process.env.VENDORA_SCREENSHOT_DIR) await page.screenshot({path:path.join(process.env.VENDORA_SCREENSHOT_DIR,`chat-status-single-${device}.png`),fullPage:true});
    deals.push({id:"second-deal",name:"Другой товар с длинным названием",status:"SENT",has_problem:true});
    await page.getByRole("button",{name:"Обновить переписку",exact:true}).click();
    await header.getByRole("button",{name:"Другой товар с длинным названием · Товар передан · Открыта проблема",exact:true}).waitFor();
    assert.equal(await header.getByRole("button").count(),2);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth <= window.innerWidth),true);
    if (device === "mobile") {
      await page.setViewportSize({width:320,height:440});
      const second = header.getByRole("button").last();
      await second.scrollIntoViewIfNeeded();
      const cardBox = await second.boundingBox(), badgeBox = await second.locator(".chat-deal-badge").boundingBox();
      assert.ok(badgeBox.x >= cardBox.x && badgeBox.x + badgeBox.width <= cardBox.x + cardBox.width);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth <= window.innerWidth),true);
      await page.waitForFunction(()=>document.querySelector(".message-compose").getBoundingClientRect().bottom<=440);
    }
    if (process.env.VENDORA_SCREENSHOT_DIR) await page.screenshot({path:path.join(process.env.VENDORA_SCREENSHOT_DIR,`chat-status-${device}.png`),fullPage:true});
  } finally { await page.close(); }
});
}

test("refund from a SENT deal shows errors and submits only once while pending", {timeout:15000}, async () => {
  const {page,deals} = await chatPage({width:390,height:740});
  const dealId = "33333333-3333-4333-8333-333333333333", actions = [];
  const name = "🔥 195 ВИНИЛОВ | 50.000.000$ + 30.000 КОИНОВ + АККАУНТ 228 машин 💰";
  deals.push({id:dealId,status:"SENT",name,amount:90});
  let complete;
  const completion = new Promise(resolve => { complete = resolve; });
  await page.route("**/chats/"+chatId+"/deals/"+dealId,route=>route.fulfill({status:200,contentType:"application/json",
    body:JSON.stringify({...deals[0],actions:["refund"]})}));
  await page.route("**/chats/"+chatId+"/deals/"+dealId+"/actions",async route=>{
    actions.push(route.request().postDataJSON());
    if (actions.length === 1) return route.fulfill({status:400,contentType:"application/json",
      body:JSON.stringify({error:"Playerok отклонил возврат. Проверьте состояние сделки."})});
    await completion;
    deals[0].status = "ROLLED_BACK";
    return route.fulfill({status:200,contentType:"application/json",body:JSON.stringify(deals[0])});
  });
  try {
    await page.locator(".chat-row").click();
    await page.locator(".chat-deal-card").click();
    const refund = page.locator(".chat-deal-actions").getByRole("button",{name:"Вернуть оплату",exact:true});
    await refund.waitFor();
    if (process.env.VENDORA_SCREENSHOT_DIR) await page.screenshot({path:path.join(process.env.VENDORA_SCREENSHOT_DIR,"refund-mobile.png"),fullPage:true});
    await refund.evaluate(node=>{node.click();node.click();});
    await page.locator("dialog").last().getByText(/Playerok вернёт покупателю 90 ₽/).waitFor();
    assert.equal(await page.locator("dialog").count(),2);
    await page.locator("dialog").last().getByRole("button",{name:"Вернуть оплату",exact:true}).click();
    await page.locator(".chat-deal-content [role=status]").getByText("Playerok отклонил возврат. Проверьте состояние сделки.",{exact:true}).waitFor();
    assert.equal(await refund.isEnabled(),true);
    assert.equal(await page.locator(".chat-deal-badge").innerText(),"Товар передан");
    await refund.click();
    await page.locator("dialog").last().getByRole("button",{name:"Вернуть оплату",exact:true}).click();
    await page.locator(".chat-deal-content [role=status]").getByText("Возвращаем оплату…",{exact:true}).waitFor();
    assert.equal(await refund.isDisabled(),true);
    await refund.evaluate(node=>node.click());
    await page.evaluate(()=>Telegram.WebApp.BackButton.callback());
    assert.equal(await page.locator("dialog[open]").count(),1);
    assert.deepEqual(actions,[{action:"refund"},{action:"refund"}]);
    complete();
    await page.locator(".chat-deal-badge").getByText("Возврат",{exact:true}).waitFor();
    await page.locator("#toast").getByText("Оплата возвращена покупателю.",{exact:true}).waitFor();
    // dialog.close() queues the close event that removes the node from the DOM.
    await page.locator("dialog").waitFor({state:"detached"});
  } finally { complete(); await page.close(); }
});

for (const [device,viewport] of [["desktop",{width:1280,height:900}],["mobile",{width:390,height:844}]]) {
  test(`buyer conversations support history, reply and Telegram Back on ${device}`, async () => {
    const {page,sends,requests} = await chatPage(viewport);
    try {
      assert.equal(await page.locator(".chat-row .badge").innerText(),"2");
      await page.locator(".chat-row").click();
      await page.getByRole("heading",{name:"Покупатель первого",exact:true}).waitFor();
      assert.equal(await page.locator(".chat-page > .chat-deals").isVisible(),false);
      assert.equal(await page.evaluate(() => Telegram.WebApp.BackButton.isVisible),true);
      assert.equal(await page.locator(".message-bubble img").count(),0);
      assert.ok((await page.locator('[data-message-id="m1"]').innerText()).includes("<img src=x"));
      await page.locator(".message-history").evaluate(node=>{
      node.scrollTop=node.scrollHeight;node.dispatchEvent(new Event("scroll"));
      node.scrollTop=0;node.dispatchEvent(new Event("scroll"));
    });
      await page.getByText("Начало переписки",{exact:true}).waitFor();
      assert.equal(await page.getByRole("button",{name:"Предыдущие сообщения",exact:true}).count(),0);
      await page.getByLabel("Сообщение покупателю",{exact:true}).fill("Ответ из вебаппа");
      await page.getByRole("button",{name:"Отправить",exact:true}).click();
      await page.locator(".message-bubble.outgoing").getByText("Ответ из вебаппа",{exact:true}).waitFor();
      assert.equal(await page.getByLabel("Сообщение покупателю",{exact:true}).inputValue(),"");
      assert.deepEqual(sends,[{text:"Ответ из вебаппа"}]);
      assert.equal(await page.getByRole("button",{name:"Проверил историю — разрешить отправку",exact:true}).isVisible(),false);
      assert.ok(requests.some(r=>r.path.endsWith("/read")&&r.method==="POST"));
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth <= window.innerWidth),true);
      if (process.env.VENDORA_SCREENSHOT_DIR) await page.screenshot({path:path.join(process.env.VENDORA_SCREENSHOT_DIR,`chat-${device}.png`),fullPage:true});
      await page.evaluate(() => Telegram.WebApp.BackButton.callback());
      await page.getByRole("heading",{name:"Сообщения",exact:true}).waitFor();
    } finally { await page.close(); }
  });
}

test("live chat polling adds new messages without erasing the draft or older history", async () => {
  const {page,messages} = await chatPage();
  try {
    await page.clock.install();
    await page.locator(".chat-row").click();
    await page.getByRole("heading",{name:"Покупатель первого",exact:true}).waitFor();
    await page.locator(".message-history").evaluate(node=>{
      node.scrollTop=node.scrollHeight;node.dispatchEvent(new Event("scroll"));
      node.scrollTop=0;node.dispatchEvent(new Event("scroll"));
    });
    await page.getByText("Начало переписки",{exact:true}).waitFor();
    await page.getByLabel("Сообщение покупателю",{exact:true}).fill("Черновик");
    messages.push({id:"new",text:"Новый вопрос",outgoing:false,system:false,created_at:"2026-10-16T10:05:00Z"});
    await page.clock.fastForward(10001);
    await page.clock.resume();
    await page.getByText("Новый вопрос",{exact:true}).waitFor();
    assert.equal(await page.getByText("Начало переписки",{exact:true}).isVisible(),true);
    assert.equal(await page.getByLabel("Сообщение покупателю",{exact:true}).inputValue(),"Черновик");
    await page.evaluate(()=>Telegram.WebApp.BackButton.callback());
    await page.getByRole("heading",{name:"Выйти без сохранения?",exact:true}).waitFor();
    await page.getByRole("button",{name:"Отмена",exact:true}).click();
    assert.equal(await page.getByLabel("Сообщение покупателю",{exact:true}).inputValue(),"Черновик");
  } finally { await page.close(); }
});

test("unknown reply result keeps the draft and blocks repeated sends until review", async () => {
  const {page,sends} = await chatPage(undefined,true);
  try {
    await page.locator(".chat-row").click();
    await page.getByRole("heading",{name:"Покупатель первого",exact:true}).waitFor();
    await page.getByLabel("Сообщение покупателю",{exact:true}).fill("Ответ");
    await page.getByRole("button",{name:"Отправить",exact:true}).click();
    await page.locator(".conversation > [role=status]").getByText(/Ответ мог быть отправлен/).waitFor();
    assert.equal(await page.locator(".conversation > [role=status]").getAttribute("data-state"),"warning");
    assert.equal(await page.locator(".conversation > [role=status]").evaluate(node=>{
      const color=getComputedStyle(document.documentElement).getPropertyValue("--notice").trim();
      const probe=document.createElement("span");
      probe.style.color=color;
      document.body.append(probe);
      const expected=getComputedStyle(probe).color;
      probe.remove();
      return getComputedStyle(node).color===expected;
    }),true);
    assert.equal(await page.getByLabel("Сообщение покупателю",{exact:true}).inputValue(),"Ответ");
    assert.equal(await page.getByRole("button",{name:"Отправить",exact:true}).isDisabled(),true);
    await page.getByRole("button",{name:"Обновить переписку",exact:true}).click();
    assert.equal(sends.length,1);
    assert.equal(await page.getByRole("button",{name:"Отправить",exact:true}).isDisabled(),true);
  } finally { await page.close(); }
});

test("switching stores from a conversation opens the new store's chat list", async () => {
  const {page,requests} = await chatPage();
  try {
    await page.locator(".chat-row").click();
    await page.getByRole("heading",{name:"Покупатель первого",exact:true}).waitFor();
    await page.getByRole("button",{name:"Выбрать магазин",exact:true}).click();
    await page.locator("dialog[open]").getByRole("button",{name:/Второй магазин/}).click();
    await page.getByRole("heading",{name:"Сообщения",exact:true}).waitFor();
    await page.locator(".chat-row").getByText("Покупатель второго",{exact:true}).waitFor();
    assert.equal(await page.getByText("Покупатель первого",{exact:true}).count(),0);
    assert.ok(requests.some(r=>r.path==="/api/shops/2/chats"));
  } finally { await page.close(); }
});

test("a pending reply blocks duplicate submission and leaving the conversation", async () => {
  const {page} = await chatPage();
  let release;
  const pending = new Promise(resolve => { release=resolve; });
  let sends=0;
  await page.route("**/chats/*/messages", async route => {
    sends++;
    await pending;
    await route.fulfill({status:201,contentType:"application/json",body:JSON.stringify({id:"reply",text:"Ответ",outgoing:true,created_at:"2026-10-16T10:01:00Z"})});
  });
  try {
    await page.locator(".chat-row").click();
    await page.getByRole("heading",{name:"Покупатель первого",exact:true}).waitFor();
    await page.getByLabel("Сообщение покупателю",{exact:true}).fill("Ответ");
    await page.getByRole("button",{name:"Отправить",exact:true}).click();
    await page.locator(".message-compose").evaluate(form=>{form.requestSubmit();form.requestSubmit();});
    await page.evaluate(()=>Telegram.WebApp.BackButton.callback());
    await page.getByText("Дождитесь завершения операции.",{exact:true}).waitFor();
    assert.equal(sends,1);
    assert.equal(await page.getByLabel("Сообщение покупателю",{exact:true}).isDisabled(),true);
    release();
    await page.getByText("Сообщение отправлено.",{exact:true}).waitFor();
    assert.equal(await page.locator(".conversation > [role=status]").getAttribute("data-state"),"success");
    assert.equal(await page.locator(".conversation > [role=status]").evaluate(node=>
      getComputedStyle(node).color),"rgb(124, 242, 202)");
  } finally { release(); await page.close(); }
});

test("revoked access clears the conversation and disables sending", async () => {
  const {page} = await chatPage();
  try {
    await page.locator(".chat-row").click();
    await page.getByRole("heading",{name:"Покупатель первого",exact:true}).waitFor();
    await page.route("**/chats/"+chatId, route=>route.fulfill({status:403,contentType:"application/json",body:JSON.stringify({error:"Доступ отозван"})}));
    await page.getByRole("button",{name:"Обновить переписку",exact:true}).click();
    await page.getByText("Доступ отозван",{exact:true}).waitFor();
    assert.equal(await page.locator(".message-bubble").count(),0);
    assert.equal(await page.getByRole("button",{name:"Отправить",exact:true}).isDisabled(),true);
  } finally { await page.close(); }
});

test("the order detail opens its buyer conversation", async () => {
  const {page} = await chatPage();
  await page.route("**/api/shops/1/orders**",route=>{
    const order={id:"deal",buyer:"Buyer",chat_id:chatId,amount:100,state:"delivered",market_status:"SENT",item_id:"item",updated_at:"2026-10-16T10:00:00Z"};
    const value=new URL(route.request().url()).pathname.endsWith("/orders")?{orders:[order],next_offset:null}:order;
    return route.fulfill({status:200,contentType:"application/json",body:JSON.stringify(value)});
  });
  try {
    await page.locator(".sidebar").getByRole("button",{name:"Сделки",exact:true}).click();
    await page.getByRole("button",{name:/Buyer/}).click();
    await page.getByRole("button",{name:"Переписка с покупателем",exact:true}).click();
    await page.getByRole("heading",{name:"Покупатель первого",exact:true}).waitFor();
  } finally { await page.close(); }
});


for(const width of [320,390,1280]) {
  test("chat deal opens verified Vendora order and returns to chat at "+width+"px", async () => {
    const {page,deals}=await chatPage({width,height:844});
    const dealId="33333333-3333-4333-8333-333333333333";
    deals.push({id:dealId,name:"Аккаунт с проверкой",status:"PAID",amount:100,has_problem:true});
    await page.route("**/chats/"+chatId+"/deals/"+dealId,route=>route.fulfill({
      status:200,contentType:"application/json",body:JSON.stringify({...deals[0],actions:[]}),
    }));
    let localReads=0;
    await page.route("**/api/shops/1/orders/"+dealId,route=>{
      localReads++;
      return route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({
        id:dealId,buyer:"Покупатель первого",chat_id:chatId,amount:100,
        item_name:"Аккаунт с проверкой",state:"uncertain",market_status:"PAID",
        has_reserve:true,has_saved_delivery:true,confirmed_messages:0,total_messages:1,
        unresolved_send:true,can_retry:false,updated_at:"2026-10-27T10:00:00Z",
      })});
    });
    const mutations=[];
    await page.route("**/chats/"+chatId+"/deals/"+dealId+"/actions",route=>{
      mutations.push(route.request().method());
      return route.fulfill({status:500,body:"Unexpected mutation"});
    });
    try {
      await page.locator(".chat-row").click();
      await page.locator(".chat-deal-card").click();
      const popup=page.locator("dialog[open]").first();
      await popup.getByRole("button",{name:"Проверить автовыдачу в Vendora"}).click();
      await page.locator(".order-detail-heading").getByRole("heading",{name:"Сделка"}).waitFor();
      assert.equal(await page.getByRole("button",{name:"К переписке"}).isVisible(),true);
      assert.equal(await page.getByText("Закреплён за сделкой",{exact:true}).isVisible(),true);
      assert.equal(await page.getByText("Нужна проверка",{exact:true}).isVisible(),true);
      assert.equal(localReads,2,"read-only existence check plus order render");
      await visualScreenshot(page,"order-from-chat-"+width);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
      await page.getByRole("button",{name:"К переписке"}).click();
      await page.getByRole("heading",{name:"Покупатель первого",exact:true}).waitFor();
      assert.deepEqual(mutations,[]);
      // The Telegram native back action must also return to the same conversation.
      await page.locator(".chat-deal-card").click();
      await page.locator("dialog[open]").getByRole("button",{name:"Проверить автовыдачу в Vendora"}).click();
      await page.locator(".order-detail-heading").getByRole("heading",{name:"Сделка"}).waitFor();
      await page.evaluate(()=>Telegram.WebApp.BackButton.callback());
      await page.getByRole("heading",{name:"Покупатель первого",exact:true}).waitFor();
      assert.equal(await page.locator(".chat-deal-card").count(),1);
    } finally { await page.close(); }
  });
}

test("chat-to-order navigation preserves a draft until leave confirmation", async () => {
  const {page,deals}=await chatPage({width:390,height:844});
  const dealId="33333333-3333-4333-8333-333333333333";
  deals.push({id:dealId,name:"Аккаунт с проверкой",status:"PAID",amount:100});
  await page.route("**/chats/"+chatId+"/deals/"+dealId,route=>route.fulfill({
    status:200,contentType:"application/json",body:JSON.stringify({...deals[0],actions:[]}),
  }));
  await page.route("**/api/shops/1/orders/"+dealId,route=>route.fulfill({
    status:200,contentType:"application/json",body:JSON.stringify({
      id:dealId,buyer:"Покупатель первого",chat_id:chatId,amount:100,
      state:"uncertain",market_status:"PAID",item_name:"Аккаунт с проверкой",
      updated_at:"2026-10-27T10:00:00Z",can_retry:false,
    }),
  }));
  try {
    await page.locator(".chat-row").click();
    await page.getByLabel("Сообщение покупателю",{exact:true}).fill("Незаконченный ответ");
    await page.locator(".chat-deal-card").click();
    const popup=page.locator("dialog[open]").first();
    const open=popup.getByRole("button",{name:"Проверить автовыдачу в Vendora"});
    await open.click();
    const leave=page.locator("dialog[open]").last();
    await leave.getByText("Изменения ещё не сохранены.",{exact:true}).waitFor();
    await leave.getByRole("button",{name:"Отмена"}).click();
    await page.getByLabel("Сообщение покупателю",{exact:true}).waitFor();
    assert.equal(await page.getByLabel("Сообщение покупателю",{exact:true}).inputValue(),"Незаконченный ответ");
    assert.equal(await page.locator(".order-detail-heading").count(),0);
    await open.click();
    await page.locator("dialog[open]").last().getByRole("button",{name:"Выйти",exact:true}).click();
    await page.locator(".order-detail-heading").getByRole("heading",{name:"Сделка"}).waitFor();
  } finally { await page.close(); }
});

for(const width of [320,390,1280]) {
  test("Playerok-only chat deal stays in conversation when Vendora has no order at "+width+"px", async () => {
    const {page,deals}=await chatPage({width,height:844});
    const dealId="33333333-3333-4333-8333-333333333333";
    deals.push({id:dealId,name:"Историческая сделка",status:"CONFIRMED",amount:100});
    await page.route("**/chats/"+chatId+"/deals/"+dealId,route=>route.fulfill({
      status:200,contentType:"application/json",body:JSON.stringify({...deals[0],actions:[]}),
    }));
    let reads=0;
    await page.route("**/api/shops/1/orders/"+dealId,route=>{
      reads++;
      return route.fulfill({status:400,contentType:"application/json",
        body:JSON.stringify({error:"Сделка не найдена."})});
    });
    try {
      await page.locator(".chat-row").click();
      await page.locator(".chat-deal-card").click();
      const popup=page.locator("dialog[open]");
      await popup.getByRole("button",{name:"Проверить автовыдачу в Vendora"}).click();
      await popup.getByText(/отсутствует в заказах Vendora/).waitFor();
      assert.equal(reads,1);
      assert.equal(await page.locator(".order-detail-heading").count(),0);
      assert.equal(await popup.getByRole("link",{name:"Сделка в Playerok"}).getAttribute("href"),
        "https://playerok.com/deal/"+dealId);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
      await visualScreenshot(page,"chat-local-order-missing-"+width);
    } finally { await page.close(); }
  });
}


for(const width of [320,390,1280]) {
  test(`orders search uses all pages and attention status at ${width}px`, async () => {
    const {page}=await shopPickerPage({width,height:844});
    await page.evaluate(async () => {
      const newer=Array.from({length:25},(_,index)=>({
        id:"newer-"+String(index).padStart(2,"0"),buyer:"Обычный покупатель "+index,
        item_name:"Популярная игра",amount:250,state:"delivered",
        market_status:"CONFIRMED",created_at:"2026-10-25T12:00:00Z",
      }));
      const target={id:"old-order-id",buyer:"Покупатель из архива",item_name:"Архивная игра",
        amount:150,state:"uncertain",market_status:"PAID",created_at:"2026-10-24T09:00:00Z"};
      window.ordersUxCalls=[];
      window.ordersUxOpened=[];
      const ctx={
        current:()=>true,
        order:(id)=>window.ordersUxOpened.push(id),
        async api(url) {
          const query=new URL(url,"http://local");
          const offset=Number(query.searchParams.get("offset")||"0");
          const state=query.searchParams.get("state")||"";
          const search=(query.searchParams.get("q")||"").toLocaleLowerCase("ru");
          window.ordersUxCalls.push({offset,state,search});
          const attention=["waiting_stock","unmapped","paused","uncertain","held"];
          const matches=[...newer,target].filter(row=>{
            if(state==="attention"&&!attention.includes(row.state))return false;
            if(state && state!=="attention" && row.state!==state && row.market_status!==state)return false;
            return !search || [row.id,row.buyer,row.item_name].some(
              value=>value.toLocaleLowerCase("ru").includes(search));
          });
          return {orders:matches.slice(offset,offset+20),
            next_offset:offset+20<matches.length?offset+20:null};
        },
      };
      const {renderOrders}=await import("/assets/orders.js");
      await renderOrders(document.querySelector("main"),ctx);
    });
    try {
      const search=page.getByRole("searchbox",{name:"Поиск по всем сделкам магазина"});
      const filter=page.getByRole("combobox",{name:"Статус сделок"});
      assert.equal(await page.locator(".deal-row").count(),20);
      assert.equal(await page.getByRole("button",{name:"Далее"}).isEnabled(),true);
      await visualScreenshot(page,"orders-inbox-"+width);
      await search.fill("архивная");
      await page.locator(".deal-row").getByText("Архивная игра",{exact:true}).waitFor();
      assert.equal(await page.locator(".deal-row").count(),1);
      assert.match(await page.locator(".deal-list-count").innerText(),/поиск по всему магазину/);
      await filter.selectOption("attention");
      assert.equal(await search.inputValue(),"архивная");
      await page.locator(".deal-row.needs-review").waitFor();
      assert.equal(await page.locator(".deal-row").count(),1);
      await page.locator(".deal-row").click();
      assert.deepEqual(await page.evaluate(()=>window.ordersUxOpened),["old-order-id"]);
      await visualScreenshot(page,"orders-attention-"+width);
      await filter.selectOption("delivered");
      await page.getByText("Сделки не найдены",{exact:true}).waitFor();
      assert.equal(await page.locator(".deal-row").count(),0);
      await page.getByRole("button",{name:"Сбросить фильтры"}).click();
      await page.locator(".deal-row").first().waitFor();
      assert.equal(await search.inputValue(),"");
      assert.equal(await filter.inputValue(),"");
      await page.getByRole("button",{name:"Далее"}).click();
      await page.locator(".deal-row").getByText("Архивная игра",{exact:true}).waitFor();
      assert.equal(await page.locator(".deal-row").count(),6);
      assert.equal(await page.getByRole("button",{name:"Далее"}).isDisabled(),true);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
      const calls=await page.evaluate(()=>window.ordersUxCalls);
      assert.equal(calls.some(call=>call.search==="архивная"&&call.state==="attention"),true);
      assert.equal(calls.some(call=>call.offset===20&&call.search===""),true);
    } finally { await page.close(); }
  });
}


async function recoveryOrderPage(width, state="uncertain") {
  const {page}=await shopPickerPage({width,height:844});
  await page.evaluate(async state=>{
    window.recoveryCalls=[];
    window.recoveryOrder={id:"synthetic-deal",buyer:"Покупатель",chat_id:"synthetic-chat",amount:100,
      state,market_status:"PAID",item_name:"Цифровой товар",reason:"Ответ отправки не получен",
      delivery_attempted_at:"2026-10-24T10:00:00Z",updated_at:"2026-10-24T10:15:00Z",
      has_reserve:true,has_saved_delivery:true,confirmed_messages:1,total_messages:3,
      unresolved_send:true,can_retry:["uncertain","held"].includes(state)};
    window.recoveryContext={current:()=>true,shop:{role:"manager"},orders(){},chat(){},
      reload(){window.recoveryCalls.push({path:"reload"});},
      async api(path,options){
        window.recoveryCalls.push({path,...options});
        if(path==="/confirmations")return {summary:"После ручной сверки повторить те же данные?",confirmation:"synthetic-confirmation"};
        if(path==="/actions")return {ok:true};
        return window.recoveryOrder;
      }};
    const {renderOrder}=await import("/assets/orders.js");
    await renderOrder(document.querySelector("main"),window.recoveryContext,"synthetic-deal");
  },state);
  return page;
}

for(const width of [320,390,1280]) {
  test("unknown order recovery requires explicit chat review at "+width+"px",async()=>{
    const page=await recoveryOrderPage(width);
    try {
      assert.equal(await page.getByText("Нужна проверка",{exact:true}).isVisible(),true);
      assert.equal(await page.getByText("Закреплён за сделкой",{exact:true}).isVisible(),true);
      assert.equal(await page.getByText("1 из 3",{exact:true}).isVisible(),true);
      assert.equal(await page.getByText(/Отсутствие сообщения в истории не исключает задержку/).isVisible(),true);
      const retry=page.getByRole("button",{name:"Повторить после ручной сверки",exact:true});
      assert.equal(await retry.isDisabled(),true);
      assert.equal(await page.getByRole("button",{name:"Повторить ту же выдачу",exact:true}).count(),0);
      assert.equal((await page.evaluate(()=>window.recoveryCalls)).filter(call=>call.path==="/actions").length,0);
      await page.getByRole("checkbox").check();
      await retry.click();
      await page.getByRole("dialog").getByText("После ручной сверки повторить те же данные?",{exact:true}).waitFor();
      assert.equal((await page.evaluate(()=>window.recoveryCalls)).filter(call=>call.path==="/actions").length,0);
      await page.getByRole("dialog").getByRole("button",{name:"Подтвердить",exact:true}).click();
      await page.getByText("Запрос обработан",{exact:true}).waitFor();
      const actions=(await page.evaluate(()=>window.recoveryCalls)).filter(call=>call.path==="/actions");
      assert.equal(actions.length,1);
      assert.deepEqual(actions[0].body.parameters,{reviewed:true});
      await page.getByRole("checkbox").uncheck();
      assert.equal(await retry.isDisabled(),true);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
      if(process.env.VENDORA_SCREENSHOT_DIR)await page.screenshot({
        path:path.join(process.env.VENDORA_SCREENSHOT_DIR,"order-recovery-"+width+".png"),fullPage:true});
    } finally { await page.close(); }
  });
}

test("order recovery shows all local states separately from Playerok and no invented attempt time",async()=>{
  const page=await recoveryOrderPage(390,"queued");
  try {
    const states={queued:"В резерве",sending:"Отправка",uncertain:"Нужна проверка",held:"Остановлено",
      paused:"Пауза",sent:"Данные отправлены",delivered:"Выдано"};
    for(const [state,label] of Object.entries(states)){
      await page.evaluate(async state=>{
        window.recoveryOrder={...window.recoveryOrder,state,delivery_attempted_at:null,
          unresolved_send:["sending","uncertain"].includes(state),can_retry:false};
        const {renderOrder}=await import("/assets/orders.js");
        await renderOrder(document.querySelector("main"),window.recoveryContext,"synthetic-deal");
      },state);
      assert.equal(await page.locator(".order-detail-status").filter({hasText:"Состояние выдачи"}).getByText(label,{exact:true}).isVisible(),true);
      assert.equal(await page.getByText("Время не сохранено",{exact:true}).isVisible(),true);
      assert.equal(await page.getByRole("checkbox").count(),0);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    }
    await page.evaluate(async()=>{
      const {renderOrders}=await import("/assets/orders.js");
      const ctx={...window.recoveryContext,order(){},async api(){return {orders:[window.recoveryOrder],next_offset:null};}};
      await renderOrders(document.querySelector("main"),ctx);
    });
    assert.equal(await page.locator(".deal-list").getByText("Выдача: Выдано",{exact:true}).isVisible(),true);
  } finally { await page.close(); }
});

test("native Playerok delivery fields are readable and copyable on mobile", async () => {
  const {page,messages} = await chatPage({width:390,height:844});
  const secret = "key-".repeat(60) + "<script>alert(1)</script>\nsecond line";
  messages.push({id:"delivery-event",text:"Продавец отметил товар как переданный покупателю.",
    system:true,outgoing:false,created_at:"2026-10-16T10:01:00Z",delivery:{deal_id:"deal",fields:[
      {label:"Логин",value:"test-login"},{label:"Пароль",value:secret},
    ]}});
  try {
    await page.context().grantPermissions(["clipboard-read","clipboard-write"],{origin:base});
    await page.locator(".chat-row").click();
    const card = page.getByRole("region",{name:"Выданные данные товара",exact:true});
    await card.waitFor();
    assert.equal(await card.locator("pre").nth(1).innerText(),secret);
    assert.equal(await card.locator("script").count(),0);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth <= window.innerWidth),true);
    await card.locator(".message-delivery-field").first().getByRole("button",{name:"Копировать",exact:true}).click();
    assert.equal(await page.evaluate(()=>navigator.clipboard.readText()),"test-login");
  } finally { await page.close(); }
});

function purchaseEvents() {
  const instruction = "Благодарим вас за покупку, ваша инструкция по установке:\nhttps://docs.google.com/document/d/test-instruction/edit?usp=sharing";
  return [
    {id:"paid",text:"Покупатель оплатил товар.",system:true,event:"ITEM_PAID",deal_id:"deal",created_at:"2026-10-16T01:22:00Z"},
    {id:"sent",text:"Продавец отметил товар как переданный покупателю.",system:true,event:"ITEM_SENT",deal_id:"deal",created_at:"2026-10-16T01:24:00Z",
      delivery:{deal_id:"deal",fields:[{label:"Информация от продавца",value:instruction}]}},
    {id:"confirmed",text:"Покупатель подтвердил получение товара. Сделка завершена.",system:true,event:"DEAL_CONFIRMED",deal_id:"deal",created_at:"2026-10-16T01:25:00Z"},
  ];
}

test("the first payment shows native instruction before later purchase events on mobile", async () => {
  const {page,messages} = await chatPage({width:390,height:844},false,{}, {hasOlder:false});
  messages.splice(0,messages.length,...purchaseEvents());
  try {
    await page.locator(".chat-row").click();
    const first = page.locator(".message-bubble").first();
    await first.getByRole("region",{name:"Выданные данные товара",exact:true}).waitFor();
    assert.equal(await first.getAttribute("data-message-id"),"paid");
    assert.match(await first.locator(".message-delivery pre").innerText(),/инструкция по установке/);
    assert.equal(await page.locator(".message-delivery").count(),1);
    assert.equal(await page.locator(".message-bubble").count(),3);
    await page.locator(".message-history").evaluate(node=>{node.scrollTop=0;});
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth),true);
    if (process.env.VENDORA_SCREENSHOT_DIR) await page.screenshot({path:path.join(process.env.VENDORA_SCREENSHOT_DIR,"first-paid-instruction-mobile.png")});
  } finally { await page.close(); }
});

test("loading the older payment moves instruction there without duplicating it", async () => {
  const {page,messages} = await chatPage();
  const [paid,...later] = purchaseEvents();
  messages.splice(0,messages.length,...later);
  await page.route("**/chats/"+chatId+"?cursor=older",route=>route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({
    chat:{id:chatId,buyer:"Покупатель первого",can_reply:true,last_message:later.at(-1)},messages:[paid],next_cursor:null,
  })}));
  try {
    await page.locator(".chat-row").click();
    await page.locator(".message-delivery").waitFor();
    await page.locator(".message-history").evaluate(node=>{
      node.scrollTop=node.scrollHeight;node.dispatchEvent(new Event("scroll"));
      node.scrollTop=0;node.dispatchEvent(new Event("scroll"));
    });
    await page.locator('[data-message-id="paid"] .message-delivery').waitFor();
    assert.equal(await page.locator(".message-delivery").count(),1);
    assert.equal(await page.locator('[data-message-id="sent"] .message-delivery').count(),0);
  } finally { await page.close(); }
});

for (const [device,viewport] of [["desktop",{width:1280,height:900}],["mobile",{width:390,height:844}]]) {
  test(`header shop picker switches stores directly on ${device}`, async () => {
    const {page,selected,reads} = await shopPickerPage(viewport);
    try {
      await page.getByRole("button",{name:"Выбрать магазин",exact:true}).click();
      const picker = page.locator("dialog[open]");
      await picker.getByRole("heading",{name:"Выберите магазин",exact:true}).waitFor();
      assert.equal(await picker.locator(".shop-option").count(), 3);
      assert.equal(await picker.locator(".shop-option.active").getAttribute("aria-pressed"), "true");
      assert.equal(await page.locator(".shop-picker").getAttribute("aria-expanded"), "true");
      assert.equal(await picker.evaluate(el => el.scrollWidth <= el.clientWidth), true);
      if (process.env.VENDORA_SCREENSHOT_DIR) await page.screenshot({
        path:path.join(process.env.VENDORA_SCREENSHOT_DIR, `shop-picker-${device}.png`),
      });
      await picker.getByRole("button",{name:/Второй магазин/}).click();
      await page.waitForFunction(() => document.querySelector(".shop-picker strong")?.textContent === "Второй магазин");
      await page.locator(".overview-health").waitFor();
      assert.deepEqual(selected, [2]);
      assert.ok(reads.includes("/api/shops/2/overview"));
      assert.ok(reads.includes("/api/shops/2/products"));
      assert.equal(await page.locator("dialog[open]").count(), 0);
    } finally { await page.close(); }
  });
}

test("Telegram Back closes the shop picker without closing or changing the app", async () => {
  const {page,selected} = await shopPickerPage({width:390,height:844});
  try {
    assert.equal(await page.evaluate(() => Telegram.WebApp.BackButton.isVisible), false);
    await page.getByRole("button",{name:"Выбрать магазин",exact:true}).click();
    await page.getByRole("dialog",{name:"Выберите магазин",exact:true}).waitFor();
    assert.equal(await page.evaluate(() => Telegram.WebApp.BackButton.isVisible), true);
    await page.evaluate(() => Telegram.WebApp.BackButton.callback());
    await page.getByRole("dialog",{name:"Выберите магазин",exact:true}).waitFor({state:"detached"});
    assert.equal(await page.evaluate(() => Telegram.WebApp.BackButton.isVisible), false);
    assert.equal(await page.locator(".overview-health").isVisible(), true);
    assert.deepEqual(selected, []);
  } finally { await page.close(); }
});

test("Telegram Back from all shops returns to the section that opened it", async () => {
  const {page,selected} = await shopPickerPage();
  try {
    await page.locator(".overview-stock-actions").getByRole("button",{name:"Каталог",exact:true}).click();
    await page.getByRole("heading",{name:"Товары и склад",exact:true}).waitFor();
    await page.getByRole("button",{name:"Выбрать магазин",exact:true}).click();
    await page.getByRole("button",{name:"Все магазины",exact:true}).click();
    await page.getByRole("heading",{name:"Магазины",exact:true}).waitFor();
    assert.equal(await page.evaluate(() => Telegram.WebApp.BackButton.isVisible), true);
    await page.evaluate(() => Telegram.WebApp.BackButton.callback());
    await page.getByRole("heading",{name:"Товары и склад",exact:true}).waitFor();
    assert.equal(await page.evaluate(() => Telegram.WebApp.BackButton.isVisible), false);
    assert.deepEqual(selected, []);
  } finally { await page.close(); }
});

test("shop selection failure leaves the current store and shows an error", async () => {
  const {page,selected} = await shopPickerPage(undefined, true);
  try {
    await page.getByRole("button",{name:"Выбрать магазин",exact:true}).click();
    await page.locator("dialog[open]").getByRole("button",{name:/Второй магазин/}).click();
    await page.locator("#toast").getByText("Магазин недоступен.",{exact:true}).waitFor();
    assert.equal(await page.locator(".shop-picker strong").innerText(), "macronos");
    assert.deepEqual(selected, []);
    assert.equal(await page.locator(".shop-picker").isEnabled(), true);
  } finally { await page.close(); }
});

test("switching stores keeps the catalog section open", async () => {
  const {page,selected,reads} = await shopPickerPage();
  try {
    await page.locator(".overview-stock-actions").getByRole("button",{name:"Каталог",exact:true}).click();
    await page.getByRole("heading",{name:"Товары и склад",exact:true}).waitFor();
    await page.getByRole("button",{name:"Выбрать магазин",exact:true}).click();
    await page.locator("dialog[open]").getByRole("button",{name:/Второй магазин/}).click();
    await page.waitForFunction(() => document.querySelector(".shop-picker strong")?.textContent === "Второй магазин");
    await page.getByRole("heading",{name:"Товары и склад",exact:true}).waitFor();
    assert.deepEqual(selected, [2]);
    assert.ok(reads.includes("/api/shops/2/products"));
  } finally { await page.close(); }
});

test("switching from a dirty product requires confirmation and resets its shop-specific view", async () => {
  const {page,selected} = await shopPickerPage();
  try {
    await page.locator(".overview-stock-actions").getByRole("button",{name:"Каталог",exact:true}).click();
    await page.locator(".product-row").click();
    await page.locator(".product-action").filter({hasText:"Дополнительно"}).click();
    await page.getByLabel("Название товара").fill("Несохранённое название");
    await page.getByRole("button",{name:"Выбрать магазин",exact:true}).click();
    await page.locator("dialog[open]").getByRole("button",{name:/Второй магазин/}).click();
    await page.getByRole("heading",{name:"Выйти без сохранения?",exact:true}).waitFor();
    assert.deepEqual(selected, []);
    await page.getByRole("button",{name:"Отмена",exact:true}).click();
    assert.equal(await page.getByLabel("Название товара").inputValue(), "Несохранённое название");
    await page.getByRole("button",{name:"Выбрать магазин",exact:true}).click();
    await page.locator("dialog[open]").getByRole("button",{name:/Второй магазин/}).click();
    await page.getByRole("button",{name:"Выйти",exact:true}).click();
    await page.waitForFunction(() => document.querySelector(".shop-picker strong")?.textContent === "Второй магазин");
    await page.locator(".overview-health").waitFor();
    assert.deepEqual(selected, [2]);
    assert.equal(await page.getByLabel("Название товара").count(), 0);
  } finally { await page.close(); }
});

test("a disabled shop opens its settings without becoming the emergency-pause selection", async () => {
  const {page,selected} = await shopPickerPage();
  try {
    await page.getByRole("button",{name:"Выбрать магазин",exact:true}).click();
    await page.locator("dialog[open]").getByRole("button",{name:/Отключённый магазин/}).click();
    await page.getByRole("heading",{name:"Настройки магазина",exact:true}).waitFor();
    assert.equal(await page.locator(".shop-picker strong").innerText(), "Отключённый магазин");
    assert.deepEqual(selected, []);
  } finally { await page.close(); }
});

test("mobile viewport stays at 1x during pinch and double tap while touch scrolling and input still work", {timeout:20000}, async () => {
  const {page} = await shopPickerPage({width:390,height:844}, false, {isMobile:true,hasTouch:true});
  const client = await page.context().newCDPSession(page);
  try {
    const touch = (type, points) => client.send("Input.dispatchTouchEvent", {type,touchPoints:points});
    await touch("touchStart", [{id:1,x:165,y:330},{id:2,x:225,y:330}]);
    for (let step=1;step<=5;step++) await touch("touchMove", [
      {id:1,x:165-step*10,y:330},{id:2,x:225+step*10,y:330},
    ]);
    await touch("touchEnd", []);
    assert.ok(Math.abs(await page.evaluate(() => visualViewport.scale) - 1) < 0.01);
    const point = await page.locator(".overview-health .status-copy p").evaluate(el => {
      const box = el.getBoundingClientRect();
      return {x:box.x+box.width/2,y:box.y+box.height/2};
    });
    await page.touchscreen.tap(point.x, point.y);
    await page.touchscreen.tap(point.x, point.y);
    assert.ok(Math.abs(await page.evaluate(() => visualViewport.scale) - 1) < 0.01);
    await touch("touchStart", [{id:3,x:195,y:600}]);
    for (let step=1;step<=6;step++) await touch("touchMove", [{id:3,x:195,y:600-step*50}]);
    await touch("touchEnd", []);
    await page.waitForFunction(() => window.scrollY > 50, null, {timeout:5000});
    await page.evaluate(() => window.scrollTo(0,0));
    await page.locator(".overview-stock-actions").getByRole("button",{name:"Каталог",exact:true}).click();
    const search = page.getByRole("searchbox",{name:"Найти товар",exact:true});
    await search.fill("Тестовый");
    assert.equal(await search.inputValue(), "Тестовый");
    assert.equal(await search.evaluate(el => getComputedStyle(el).fontSize), "16px");
    assert.ok(Math.abs(await page.evaluate(() => visualViewport.scale) - 1) < 0.01);
  } finally { await client.detach(); await page.close(); }
});

test("gesture guards allow normal wheel and single-touch movement", async () => {
  const page = await pageWithSDK({hasTouch:true});
  try {
    await page.goto(base);
    await page.locator(".auth-screen").waitFor();
    const result = await page.evaluate(() => {
      const cancelled = event => { document.dispatchEvent(event); return event.defaultPrevented; };
      const touch = id => new Touch({identifier:id,target:document.body,clientX:100+id*50,clientY:200});
      return {
        scroll:cancelled(new WheelEvent("wheel",{cancelable:true,deltaY:100})),
        trackpadZoom:cancelled(new WheelEvent("wheel",{cancelable:true,deltaY:100,ctrlKey:true})),
        singleTouch:cancelled(new TouchEvent("touchmove",{cancelable:true,touches:[touch(1)]})),
        pinch:cancelled(new TouchEvent("touchmove",{cancelable:true,touches:[touch(1),touch(2)]})),
        webkitGesture:cancelled(new Event("gesturestart",{cancelable:true})),
      };
    });
    assert.deepEqual(result, {scroll:false,trackpadZoom:true,singleTouch:false,pinch:true,webkitGesture:true});
  } finally { await page.close(); }
});

for(const width of [390,1280]){
test(`profile shows stale timestamps and refreshes wallet and rating at width ${width}`, async()=>{
  const page=await pageWithSDK({viewport:{width,height:900}});
  let refreshed=false,unavailable=false;
  await page.route("https://telegram.org/js/telegram-web-app.js",route=>
    route.fulfill({status:200,contentType:"application/javascript",
      body:sdk.replace('initData:""','initData:"signed-test-data"')}));
  await page.route("**/api/**",route=>{
    const url=new URL(route.request().url()),p=url.pathname;
    if(unavailable&&p.endsWith("/profile"))return route.fulfill({status:503,
      contentType:"application/json",body:JSON.stringify({error:"Playerok недоступен"})});
    const data={
      "/api/session":{selected_shop:1,user:{id:123,name:"Владелец"},
        shops:[{id:1,name:"Shop",enabled:true,role:"owner"}],can_register:false},
      "/api/shops/1":{id:1,name:"Shop",role:"owner",enabled:true},
      "/api/shops/1/overview":{products:0,available:0,waiting:0,paused:false},
      "/api/shops/1/products":{products:[]},
      "/api/shops/1/profile":{username:"Shop",rating:refreshed?4.9:4.5,reviews_count:11,
        balance:{total:35400,available:14100,on_hold:21300},stale:!refreshed,
        checked_at:refreshed?"2026-10-20T12:03:00Z":"2026-10-20T12:00:00Z"},
      "/api/shops/1/reviews":{total:1,next_cursor:null,
        reviews:[{id:"one",rating:5,text:"Спасибо!",buyer:"Покупатель"}]},
    }[p];
    return route.fulfill({status:data?200:404,contentType:"application/json",
      body:JSON.stringify(data||{error:"Unexpected request"})});
  });
  try{
    await page.clock.install();
    await page.goto(base);
    await page.locator(".overview-shortcuts .shop-action").filter({hasText:"Баланс и отзывы"}).click();
    await page.locator(".shop-wallet").getByText("Не обновлено",{exact:true}).waitFor();
    await page.locator(".shop-rating").getByText("4,5",{exact:true}).waitFor();
    assert.match(await page.locator(".shop-wallet").innerText(),/Проверено:/);
    assert.match(await page.locator(".shop-reputation").innerText(),/Рейтинг не обновлён/);
    refreshed=true;
    await page.clock.runFor(3*60*1000);
    await page.locator(".shop-rating").getByText("4,9",{exact:true}).waitFor();
    await page.locator(".shop-wallet").getByText("Обновлено",{exact:true}).waitFor();
    assert.doesNotMatch(await page.locator(".shop-reputation").innerText(),/Рейтинг не обновлён/);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    if(process.env.VENDORA_PROFILE_SCREENSHOT){
      await page.screenshot({path:`${process.env.VENDORA_PROFILE_SCREENSHOT}-${width}.png`,fullPage:true});
    }
    unavailable=true;
    await page.clock.runFor(3*60*1000);
    await page.locator(".shop-wallet").getByText("Не обновлено",{exact:true}).waitFor();
    assert.match(await page.locator(".shop-wallet").innerText(),/354,00/);
    await page.clock.runFor(3*60*1000);
    await page.locator(".shop-wallet").getByText("Не удалось получить баланс Playerok.",{exact:true}).waitFor();
    assert.doesNotMatch(await page.locator(".shop-wallet").innerText(),/354,00/);
    await page.locator(".shop-rating").getByText("—",{exact:true}).waitFor();
  }finally{await page.close();}
});
}


test("overview puts shop health and warnings before shortcuts on mobile", async () => {
  const page=await pageWithSDK({viewport:{width:390,height:844}});
  await page.route("https://telegram.org/js/telegram-web-app.js",route=>
    route.fulfill({status:200,contentType:"application/javascript",
      body:sdk.replace('initData:""', 'initData:"signed-test-data"')}));
  const product={id:10,name:"Rockstar",kind:"account",enabled:true,available:1,low_stock:2};
  await page.route("**/api/**",route=>{
    const url=new URL(route.request().url()).pathname;
    const data={
      "/api/session":{selected_shop:1,user:{id:123,name:"Продавец"},
        shops:[{id:1,name:"Elysium",enabled:true,role:"owner"}],can_register:false},
      "/api/shops/1/overview":{products:1,available:1,waiting:2,today_orders:4,
        paused:false,last_poll:"22.10.2026 12:00 UTC",last_error:""},
      "/api/shops/1/overview/revenue":{today_revenue_cents:7250},
      "/api/shops/1/products":{products:[product]},
    }[url];
    return route.fulfill({status:data?200:404,contentType:"application/json",
      body:JSON.stringify(data||{error:"Not mocked"})});
  });
  try {
    await page.goto(base);
    await page.locator(".overview-health").waitFor();
    const sections=await page.locator("#main > *").evaluateAll(nodes=>
      nodes.map(node=>node.className));
    assert.deepEqual(sections,["panel overview-health","overview-today",
      "panel overview-alert","panel overview-stock","overview-shortcuts"]);
    assert.equal(await page.locator(".overview-alert.is-empty").count(),0);
    const warningCard=page.locator(".overview-alert");
    assert.equal(await warningCard.evaluate(node=>getComputedStyle(node).borderTopColor),
      "rgb(43, 102, 116)");
    assert.equal(await warningCard.locator(".panel-title > .badge.warn")
      .evaluate(node=>getComputedStyle(node).borderTopColor),"rgb(54, 102, 106)");
    assert.equal(await warningCard.getByRole("heading",{name:"Пополните остатки"}).count(),1);
    await page.getByText("Автовыдача включена",{exact:true}).waitFor();
    await page.locator(".overview-stat").filter({hasText:"Продажи после комиссии"})
      .getByText(/72,50/).waitFor();
    assert.equal(await page.getByText("Приостановить выдачу",{exact:true}).isVisible(),false);
    await page.locator(".overview-automation-control summary").click();
    assert.equal(await page.getByText("Приостановить выдачу",{exact:true}).isVisible(),true);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>window.innerWidth),false);
  } finally { await page.close(); }
});


test("empty catalog card uses blue teal palette instead of warning amber", async () => {
  const page=await pageWithSDK({viewport:{width:390,height:844}});
  await page.route("https://telegram.org/js/telegram-web-app.js",route=>
    route.fulfill({status:200,contentType:"application/javascript",
      body:sdk.replace('initData:""', 'initData:"signed-test-data"')}));
  await page.route("**/api/**",route=>{
    const path=new URL(route.request().url()).pathname;
    const data={
      "/api/session":{selected_shop:1,user:{id:123,name:"Продавец"},
        shops:[{id:1,name:"Elysium",enabled:true,role:"owner"}],can_register:false},
      "/api/shops/1/overview":{products:0,available:0,waiting:0,today_orders:0,
        paused:false,last_poll:"Проверено",last_error:""},
      "/api/shops/1/overview/revenue":{today_revenue_cents:0},
      "/api/shops/1/products":{products:[]},
    }[path];
    return route.fulfill({status:data?200:404,contentType:"application/json",
      body:JSON.stringify(data||{})});
  });
  try {
    await page.goto(base);
    const card=page.locator(".overview-alert.is-empty");
    await card.waitFor();
    await card.getByRole("heading",{name:"Добавьте первый товар"}).waitFor();
    assert.equal(await card.getByRole("button",{name:"Добавить товар"}).count(),1);
    assert.equal(await card.evaluate(node=>getComputedStyle(node).borderTopColor),"rgb(43, 102, 116)");
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
  } finally { await page.close(); }
});


test("compact catalog filters and safely performs a bulk pause on mobile", async () => {
  const page=await pageWithSDK({viewport:{width:390,height:844}});
  await page.route("https://telegram.org/js/telegram-web-app.js",route=>
    route.fulfill({status:200,contentType:"application/javascript",
      body:sdk.replace('initData:""', 'initData:"signed-test-data"')}));
  let products=[
    {id:1,name:"Photoshop",kind:"link",enabled:true,has_link:true,active_listings:1,
      available:0,low_stock:2,bonus_available:0,created_at:"2026-10-20",revision:"a".repeat(64)},
    {id:2,name:"Car Parking",kind:"account",enabled:true,has_link:false,active_listings:1,
      available:1,low_stock:2,bonus_available:0,created_at:"2026-10-21",revision:"b".repeat(64)},
    {id:3,name:"Rockstar",kind:"account",enabled:false,has_link:false,active_listings:1,
      available:4,low_stock:2,bonus_available:0,created_at:"2026-10-22",revision:"c".repeat(64)}
  ];
  const actions=[];
  await page.route("**/api/**",route=>{
    const url=new URL(route.request().url()).pathname;
    if(url==="/api/shops/1/products/bulk"&&route.request().method()==="POST"){
      const body=route.request().postDataJSON();actions.push(body);
      products=products.map(product=>body.items.some(item=>item.id===product.id)
        ?{...product,enabled:body.action==="enable",revision:"d".repeat(64)}:product);
      return route.fulfill({status:200,contentType:"application/json",
        body:JSON.stringify({updated:body.items.length,deleted_stock:0})});
    }
    const data={
      "/api/session":{selected_shop:1,user:{id:123,name:"Продавец"},
        shops:[{id:1,name:"Elysium",enabled:true,role:"owner"}],can_register:false},
      "/api/shops/1/overview":{products:3,available:5,waiting:0,today_orders:0,
        paused:false,last_poll:"Проверено",last_error:""},
      "/api/shops/1/overview/revenue":{today_revenue_cents:0},
      "/api/shops/1/products":{products},
    }[url];
    return route.fulfill({status:data?200:404,contentType:"application/json",
      body:JSON.stringify(data||{error:"Not mocked"})});
  });
  try {
    await page.goto(base);
    await page.locator(".bottom-nav").getByRole("button",{name:"Товары",exact:true}).click();
    await page.locator(".catalog-page").waitFor();
    assert.equal(await page.locator(".product-row").count(),3);
    assert.equal(await page.locator(".product-row").first().getByText("Мало товара").isVisible(),true);
    await page.getByRole("button",{name:"Активные · 2"}).click();
    assert.equal(await page.locator(".product-row").count(),2);
    await page.getByRole("button",{name:"Все · 3"}).click();
    await page.getByLabel("Сортировка товаров").selectOption("name");
    assert.equal(await page.locator(".product-row .product-name").first().innerText(),"Car Parking");
    await page.getByRole("button",{name:"Выбрать",exact:true}).click();
    await page.getByRole("checkbox",{name:"Выбрать Photoshop"}).check();
    await page.getByRole("button",{name:"На паузу",exact:true}).click();
    await page.getByRole("dialog").getByRole("button",{name:"Приостановить",exact:true}).click();
    await page.getByRole("status").getByText("Обновлено товаров: 1").waitFor();
    assert.equal(actions.length,1);
    assert.equal(actions[0].action,"pause");
    assert.deepEqual(actions[0].items,[{id:1,revision:"a".repeat(64)}]);
    assert.equal(await page.locator(".product-row").filter({hasText:"Photoshop"})
      .getByText("На паузе",{exact:true}).count(),1);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
  } finally { await page.close(); }
});


test("mobile inbox searches messages, highlights unread and keeps message previews unchanged", async () => {
  const {page}=await shopPickerPage({width:390,height:844});
  const chats=[
    {id:"11111111-1111-4111-8111-111111111111",buyer:"Alice",unread:3,
      last_message:{text:"Электронная почта: sample@example.test 🔑 Пароль: pass789",
        created_at:"2026-10-22T10:00:00Z"}},
    {id:"22222222-2222-4222-8222-222222222222",buyer:"Bob",unread:0,
      automation:{needs_attention:true},last_message:{text:"Помогите с заказом",
        created_at:"2026-10-22T09:00:00Z"}},
    {id:"33333333-3333-4333-8333-333333333333",buyer:"Charlie",unread:0,
      last_message:{text:"Спасибо, всё работает",created_at:"2026-10-22T08:00:00Z"}}
  ];
  await page.route("**/api/shops/1/chats",route=>route.fulfill({
    status:200,contentType:"application/json",body:JSON.stringify({chats,next_cursor:null}),
  }));
  try {
    await page.locator(".bottom-nav").getByRole("button",{name:"Сообщения",exact:true}).click();
    await page.locator(".chat-row").first().waitFor();
    assert.equal(await page.locator(".chat-row").count(),3);
    const first=page.locator(".chat-row").filter({hasText:"Alice"});
    assert.equal(await first.locator(".chat-row-bottom small").textContent(),
      "Электронная почта: sample@example.test 🔑 Пароль: pass789");
    assert.equal(await first.locator(".chat-row-bottom small").getAttribute("title"),
      "Электронная почта: sample@example.test 🔑 Пароль: pass789");
    assert.equal(await first.getAttribute("class").then(s=>s.includes("is-unread")),true);
    await page.getByRole("button",{name:"Непрочитанные · 1",exact:true}).click();
    assert.equal(await page.locator(".chat-row").count(),1);
    await page.getByRole("checkbox",{name:"Требуется помощь",exact:true}).check();
    assert.equal(await page.locator(".chat-row").count(),1);
    assert.equal(await page.locator(".chat-row").first().getByText("Bob").isVisible(),true);
    await page.getByRole("button",{name:"Все · 3",exact:true}).click();
    await page.getByRole("searchbox",{name:"Поиск по чатам"}).fill("pass789");
    assert.equal(await page.locator(".chat-row").count(),1);
    assert.equal(await page.locator(".chat-row").first().getByText("Alice").isVisible(),true);
    await page.getByRole("searchbox",{name:"Поиск по чатам"}).fill("unknown search");
    await page.getByText("Чаты не найдены",{exact:true}).waitFor();
    await page.getByRole("button",{name:"Очистить поиск",exact:true}).click();
    assert.equal(await page.locator(".chat-row").count(),3);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
  } finally { await page.close(); }
});

test("primary stock TXT import ignores a slower outdated file read", async () => {
  const page=await pageWithSDK({viewport:{width:390,height:844}});
  await page.route("https://telegram.org/js/telegram-web-app.js",route=>
    route.fulfill({status:200,contentType:"application/javascript",
      body:sdk.replace('initData:""','initData:"signed-test-data"')}));
  const uploads=[];
  const product={id:10,name:"Game keys",kind:"account",enabled:true,available:0,low_stock:1,
    bonus_available:0,template:"Ключ: {payload}",schema:{},revision:"product-r1",listings:[]};
  await page.route("**/api/**",route=>{
    const request=route.request(),p=new URL(request.url()).pathname;
    if(p==="/api/shops/1/products/10/stock"&&request.method()==="POST"){
      uploads.push(request.postDataJSON());
      return route.fulfill({status:200,contentType:"application/json",
        body:JSON.stringify({added:1,restored:0,duplicates:0})});
    }
    const data={
      "/api/session":{selected_shop:1,user:{id:123,name:"Продавец"},
        shops:[{id:1,name:"Магазин",enabled:true,role:"owner"}],can_register:false},
      "/api/shops/1/overview":{products:1,available:0,waiting:0,paused:false},
      "/api/shops/1/products":{products:[product]},
      "/api/shops/1/products/10":product,
      "/api/shops/1/products/10/stock":{total:0,offset:0,next_offset:null,
        clearable:0,revision:"stock-r1",units:[]}
    }[p];
    return route.fulfill({status:data?200:404,contentType:"application/json",
      body:JSON.stringify(data||{error:"Not mocked"})});
  });
  try{
    await page.goto(base);
    await page.locator(".bottom-nav").getByRole("button",{name:"Товары",exact:true}).click();
    await page.locator(".product-row").click();
    await page.locator(".product-action").filter({hasText:"Автовыдача"}).click();
    await page.locator(".product-action").filter({hasText:"Основной склад"}).click();
    await page.getByRole("button",{name:"Пополнить склад"}).click();
    await page.evaluate(()=>{
      const original=File.prototype.arrayBuffer;
      File.prototype.arrayBuffer=function(){
        const file=this;
        const delay=file.name==="first.txt"?350:10;
        return new Promise((resolve,reject)=>
          setTimeout(()=>original.call(file).then(resolve,reject),delay));
      };
    });
    const picker=page.getByLabel("Выбрать TXT-файл");
    await picker.setInputFiles({name:"first.txt",mimeType:"text/plain",buffer:Buffer.from("old-key")});
    await picker.setInputFiles({name:"second.txt",mimeType:"text/plain",buffer:Buffer.from("latest-key")});
    await page.getByLabel("Данные для загрузки").evaluate(input=>
      new Promise(resolve=>setTimeout(resolve,500)));
    assert.equal(await page.getByLabel("Данные для загрузки").inputValue(),"latest-key");
    await page.getByRole("button",{name:"Загрузить",exact:true}).click();
    await page.getByText("Добавлено: 1",{exact:false}).waitFor();
    assert.equal(uploads.length,1);
    assert.equal(uploads[0].text,"latest-key");
  }finally{await page.close();}
});

test("bonus edits made during save remain unsaved and block navigation", async () => {
  const page=await pageWithSDK({viewport:{width:390,height:844}});
  await page.route("https://telegram.org/js/telegram-web-app.js",route=>
    route.fulfill({status:200,contentType:"application/javascript",
      body:sdk.replace('initData:""','initData:"signed-test-data"')}));
  const product={id:10,name:"Game keys",kind:"account",enabled:true,available:2,
    low_stock:1,bonus_available:0,template:"Спасибо! {payload}",
    schema:{},revision:"product-r1",listings:[]};
  let rule={enabled:false,trigger:"purchase",kind:"text",payload:"Исходный подарок",
    template:"Подарок: {bonus}",revision:"bonus-r1",history:[]};
  const writes=[];
  let releasePatch;
  let notifyPatch;
  const patchArrived=new Promise(resolve=>{notifyPatch=resolve;});
  await page.route("**/api/**",async route=>{
    const request=route.request(),p=new URL(request.url()).pathname;
    if(p==="/api/shops/1/products/10/bonus"&&request.method()==="PATCH"){
      const submitted=request.postDataJSON();
      writes.push(submitted);
      await new Promise(resolve=>{releasePatch=resolve;notifyPatch();});
      rule={...rule,...submitted,revision:"bonus-r2"};
      return route.fulfill({status:200,contentType:"application/json",body:JSON.stringify(rule)});
    }
    const data={
      "/api/session":{selected_shop:1,user:{id:123,name:"Продавец"},
        shops:[{id:1,name:"Магазин",enabled:true,role:"owner"}],can_register:false},
      "/api/shops/1/overview":{products:1,available:2,waiting:0,paused:false},
      "/api/shops/1/products":{products:[product]},
      "/api/shops/1/products/10":product,
      "/api/shops/1/products/10/bonus":rule,
      "/api/shops/1/products/10/bonus/stock":{total:0,offset:0,next_offset:null,units:[]}
    }[p];
    return route.fulfill({status:data?200:404,contentType:"application/json",
      body:JSON.stringify(data||{error:"Not mocked"})});
  });
  try{
    await page.goto(base);
    await page.locator(".bottom-nav").getByRole("button",{name:"Товары",exact:true}).click();
    await page.locator(".product-row").click();
    await page.locator(".product-action").filter({hasText:"Подарки покупателям"}).click();
    await page.getByRole("heading",{name:"Подарок покупателю"}).waitFor();
    const payload=page.getByLabel("Содержимое бонуса");
    await payload.fill("Первое изменение");
    await page.getByRole("button",{name:"Сохранить бонус"}).click();
    await patchArrived;
    await page.locator(".product-section-nav").getByRole("button",{name:"К товару"}).click();
    assert.equal(await page.getByRole("heading",{name:"Подарок покупателю"}).count(),1);
    await page.locator(".bottom-nav").getByRole("button",{name:"Товары",exact:true}).click();
    await page.getByText("Дождитесь завершения операции.",{exact:true}).waitFor();
    assert.equal(await page.getByRole("dialog").count(),0);
    await payload.fill("Второе изменение");
    releasePatch();releasePatch=null;
    await page.getByText("Настройки бонуса сохранены",{exact:true}).waitFor();
    assert.equal(writes.length,1);
    assert.equal(writes[0].payload,"Первое изменение");
    assert.equal(await payload.inputValue(),"Второе изменение");
    await page.locator(".bottom-nav").getByRole("button",{name:"Товары",exact:true}).click();
    await page.getByText("Выйти без сохранения?",{exact:true}).waitFor();
  }finally{
    releasePatch?.();
    await page.close();
  }
});

test("product save blocks internal navigation and deletion until PATCH settles", async () => {
  const page=await pageWithSDK({viewport:{width:390,height:844}});
  await page.route("https://telegram.org/js/telegram-web-app.js",route=>
    route.fulfill({status:200,contentType:"application/javascript",
      body:sdk.replace('initData:""','initData:"signed-test-data"')}));
  let product={id:10,name:"Original",kind:"account",enabled:true,available:2,
    low_stock:1,bonus_available:0,template:"Thanks {payload}",schema:{},
    revision:"r1",listings:[],republication_mode:"free"};
  let release,started;
  const patchStarted=new Promise(resolve=>{started=resolve;});
  let deletes=0;
  await page.route("**/api/**",async route=>{
    const req=route.request(),p=new URL(req.url()).pathname;
    if(p==="/api/shops/1/products/10"&&req.method()==="PATCH"){
      const changes=req.postDataJSON();
      await new Promise(resolve=>{release=resolve;started();});
      product={...product,...changes,revision:"r2"};
      return route.fulfill({status:200,contentType:"application/json",body:JSON.stringify(product)});
    }
    if(p==="/api/shops/1/products/10"&&req.method()==="DELETE"){
      deletes++;return route.fulfill({status:200,contentType:"application/json",body:'{"deleted":0}'});
    }
    const data={
      "/api/session":{selected_shop:1,user:{id:123,name:"Продавец"},
        shops:[{id:1,name:"Магазин",enabled:true,role:"owner"}],can_register:false},
      "/api/shops/1/overview":{products:1,available:2,waiting:0,paused:false},
      "/api/shops/1/products":{products:[product]},
      "/api/shops/1/products/10":product
    }[p];
    return route.fulfill({status:data?200:404,contentType:"application/json",
      body:JSON.stringify(data||{error:"Not mocked"})});
  });
  try{
    await page.goto(base);
    await page.locator(".bottom-nav").getByRole("button",{name:"Товары",exact:true}).click();
    await page.locator(".product-row").click();
    await page.locator(".product-action").filter({hasText:"Дополнительно"}).click();
    await page.getByRole("heading",{name:"Удаление товара"}).waitFor();
    await page.getByLabel("Название товара").fill("Updated");
    await page.getByRole("button",{name:"Сохранить изменения"}).click();
    await patchStarted;
    await page.getByRole("button",{name:"Удалить товар"}).click();
    assert.equal(deletes,0);
    assert.equal(await page.getByRole("dialog").count(),0);
    await page.locator(".product-section-nav").getByRole("button",{name:"К товару"}).click();
    assert.equal(await page.getByRole("heading",{name:"Удаление товара"}).count(),1);
    await page.locator(".bottom-nav").getByRole("button",{name:"Товары",exact:true}).click();
    await page.getByText("Дождитесь завершения операции.",{exact:true}).waitFor();
    release();release=null;
    await page.getByText("Изменения сохранены",{exact:true}).waitFor();
    assert.equal(product.name,"Updated");
  }finally{release?.();await page.close();}
});

test("successful bulk write followed by failed GET offers only catalog refresh", async () => {
  const page=await pageWithSDK({viewport:{width:390,height:844}});
  await page.route("https://telegram.org/js/telegram-web-app.js",route=>
    route.fulfill({status:200,contentType:"application/javascript",
      body:sdk.replace('initData:""','initData:"signed-test-data"')}));
  let writes=0,failNextGet=false;
  const product={id:10,name:"Example key",kind:"account",enabled:true,available:3,
    low_stock:1,created_at:"2026-10-20",revision:"a".repeat(64),active_listings:1};
  await page.route("**/api/**",route=>{
    const req=route.request(),p=new URL(req.url()).pathname;
    if(p==="/api/shops/1/products/bulk"&&req.method()==="POST"){
      writes++;product.enabled=false;product.revision="b".repeat(64);failNextGet=true;
      return route.fulfill({status:200,contentType:"application/json",
        body:'{"updated":1,"deleted_stock":0}'});
    }
    if(p==="/api/shops/1/products"&&req.method()==="GET"&&failNextGet){
      failNextGet=false;
      return route.fulfill({status:503,contentType:"application/json",
        body:'{"error":"Временная ошибка"}'});
    }
    const data={
      "/api/session":{selected_shop:1,user:{id:123,name:"Продавец"},
        shops:[{id:1,name:"Магазин",enabled:true,role:"owner"}],can_register:false},
      "/api/shops/1/overview":{products:1,available:3,waiting:0,paused:false},
      "/api/shops/1/products":{products:[product]}
    }[p];
    return route.fulfill({status:data?200:404,contentType:"application/json",
      body:JSON.stringify(data||{error:"Not mocked"})});
  });
  try{
    await page.goto(base);
    await page.locator(".bottom-nav").getByRole("button",{name:"Товары",exact:true}).click();
    await page.locator(".product-row").waitFor();
    await page.getByRole("button",{name:"Выбрать",exact:true}).click();
    await page.getByRole("checkbox",{name:"Выбрать Example key"}).check();
    await page.getByRole("button",{name:"На паузу"}).click();
    await page.getByRole("dialog").getByRole("button",{name:"Приостановить"}).click();
    await page.getByRole("heading",{name:"Изменения применены, но каталог не обновился"}).waitFor();
    assert.equal(writes,1);
    assert.equal(await page.locator(".catalog-bulk").count(),0);
    await page.getByRole("button",{name:"Обновить каталог"}).click();
    await page.locator(".product-row").getByText("Выдача отключена").waitFor();
    assert.equal(writes,1);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
  }finally{await page.close();}
});

test("creating a product validates whitespace and keeps the modal open during POST", async () => {
  const page=await pageWithSDK({viewport:{width:390,height:844}});
  await page.route("https://telegram.org/js/telegram-web-app.js",route=>
    route.fulfill({status:200,contentType:"application/javascript",
      body:sdk.replace('initData:""','initData:"signed-test-data"')}));
  let release,started,posts=0;
  const postStarted=new Promise(resolve=>{started=resolve;});
  const product={id:55,name:"New key",kind:"account",enabled:true,available:0,
    bonus_available:0,low_stock:1,template:"Thanks {payload}",schema:{},
    revision:"r1",listings:[]};
  await page.route("**/api/**",async route=>{
    const req=route.request(),p=new URL(req.url()).pathname;
    if(p==="/api/shops/1/products"&&req.method()==="POST"){
      posts++;
      assert.equal(req.postDataJSON().name,"New key");
      await new Promise(resolve=>{release=resolve;started();});
      return route.fulfill({status:201,contentType:"application/json",body:JSON.stringify(product)});
    }
    const data={
      "/api/session":{selected_shop:1,user:{id:123,name:"Продавец"},
        shops:[{id:1,name:"Магазин",enabled:true,role:"owner"}],can_register:false},
      "/api/shops/1/overview":{products:0,available:0,waiting:0,paused:false},
      "/api/shops/1/products":{products:[]},
      "/api/shops/1/products/55":product
    }[p];
    return route.fulfill({status:data?200:404,contentType:"application/json",
      body:JSON.stringify(data||{error:"Not mocked"})});
  });
  try{
    await page.goto(base);
    await page.locator(".bottom-nav").getByRole("button",{name:"Товары",exact:true}).click();
    await page.getByRole("button",{name:"Новый товар"}).click();
    const popup=page.getByRole("dialog");
    const name=popup.getByLabel("Название товара");
    await name.fill("   ");
    await popup.getByRole("button",{name:"Создать товар"}).click();
    await popup.getByText("Укажите название товара.").waitFor();
    assert.equal(posts,0);
    await name.fill("  New key  ");
    await popup.getByRole("button",{name:"Создать товар"}).click();
    await postStarted;
    assert.equal(await popup.getByRole("button",{name:"Отмена"}).isDisabled(),true);
    assert.equal(await popup.getByRole("button",{name:"Закрыть окно"}).isDisabled(),true);
    await page.keyboard.press("Escape");
    assert.equal(await popup.isVisible(),true);
    assert.equal(posts,1);
    release();release=null;
    await page.locator(".product-head h1").getByText("New key").waitFor();
    assert.equal(posts,1);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
  }finally{release?.();await page.close();}
});
test("mobile catalog keeps bulk actions sticky and restores keyboard focus after selection", async () => {
  // Exercise the short and tall phone viewports independently. The UI-review
  // desktop screenshot must not resize the page *before* mobile assertions.
  for(const [width,height] of [[320,690],[390,690],[390,844]]){
    const page=await pageWithSDK({viewport:{width,height}});
    await page.route("https://telegram.org/js/telegram-web-app.js",route=>
      route.fulfill({status:200,contentType:"application/javascript",
        body:sdk.replace('initData:""','initData:"signed-test-data"')}));
    const products=Array.from({length:45},(_,i)=>({
      id:i+1,name:"Game activation key "+String(i+1).padStart(2,"0"),
      kind:"account",enabled:true,available:6,low_stock:2,active_listings:1,
      created_at:"2026-10-20",revision:String(i+1).padStart(64,"0")
    }));
    await page.route("**/api/**",route=>{
      const p=new URL(route.request().url()).pathname;
      const data={
        "/api/session":{selected_shop:1,user:{id:123,name:"Продавец"},
          shops:[{id:1,name:"Магазин",enabled:true,role:"owner"}],can_register:false},
        "/api/shops/1/overview":{products:45,available:270,waiting:0,paused:false},
        "/api/shops/1/products":{products}
      }[p];
      return route.fulfill({status:data?200:404,contentType:"application/json",
        body:JSON.stringify(data||{error:"Not mocked"})});
    });
    try{
      await page.goto(base);
      await page.locator(".bottom-nav").getByRole("button",{name:"Товары",exact:true}).click();
      await page.locator(".catalog-page").waitFor();
      const filters=await page.locator(".catalog-filters .filter").evaluateAll(nodes=>
        nodes.map(node=>({font:parseFloat(getComputedStyle(node).fontSize),
          height:node.getBoundingClientRect().height})));
      assert.equal(filters.length,4);
      assert.ok(filters.every(item=>item.font>=11&&item.height>=40),
        JSON.stringify({width,filters}));
      const low=page.locator(".catalog-filters").getByRole("button",{name:"Мало товара · 0"});
      await low.focus();
      await page.keyboard.press("Enter");
      assert.equal(await low.getAttribute("aria-pressed"),"true");
      assert.equal(await low.evaluate(node=>document.activeElement===node),true);
      await page.locator(".catalog-filters").getByRole("button",{name:"Все · 45"}).click();
      await page.getByRole("button",{name:"Выбрать",exact:true}).click();
      const selection=page.getByRole("checkbox",{name:"Выбрать Game activation key 30"});
      await selection.focus();
      await page.keyboard.press("Space");
      assert.equal(await selection.isChecked(),true);
      assert.equal(await selection.evaluate(node=>document.activeElement===node),true);
      await visualScreenshot(page,"catalog-selection-phone-"+width+(height===844?"-tall":""));
      // The dock must never overlap Telegram's real bottom navigation.
      const measure=()=>page.locator(".catalog-bulk").evaluate(node=>{
        const r=node.getBoundingClientRect();
        const nav=document.querySelector(".bottom-nav").getBoundingClientRect();
        const chips=document.querySelector(".catalog-filters");
        const actions=[...node.querySelectorAll(".catalog-bulk-actions .button")];
        return {top:r.top,bottom:r.bottom,dockHeight:r.height,navTop:nav.top,
          viewportHeight:innerHeight,scrollY:window.scrollY,
          pageWidth:document.documentElement.scrollWidth,
          chipsHeight:chips.getBoundingClientRect().height,
          chipOverflow:getComputedStyle(chips).overflowX,
          actionsTop:actions.map(button=>button.getBoundingClientRect().top),
          position:getComputedStyle(node).position};
      });
      const geometry=await measure();
      assert.equal(geometry.position,"fixed");
      assert.ok(geometry.top>=0&&geometry.bottom<=geometry.navTop-5,
        JSON.stringify({width,geometry}));
      assert.ok(geometry.dockHeight<=66,JSON.stringify({width,geometry}));
      assert.ok(geometry.chipsHeight<=50&&geometry.chipOverflow==="auto",
        JSON.stringify({width,geometry}));
      assert.equal(new Set(geometry.actionsTop).size,1);
      assert.equal(geometry.pageWidth<=width,true);
      assert.equal(await page.locator(".catalog-summary")
        .getByRole("button",{name:"Выбрать все найденные"}).count(),1);
      assert.equal(await page.locator(".catalog-summary")
        .getByRole("button",{name:"Снять выбор"}).count(),1);
      assert.equal(await page.getByRole("button",{name:"Включить"})
        .locator(".catalog-short-label").innerText(),"Вкл");
      assert.equal(await page.getByRole("button",{name:"На паузу"})
        .locator(".catalog-short-label").innerText(),"Пауза");
      assert.equal(await page.getByRole("button",{name:"Архивировать"})
        .locator(".catalog-short-label").innerText(),"Архив");
      await page.evaluate(async()=>{
        window.scrollTo(0,document.documentElement.scrollHeight);
        // ResizeObservers, CSS viewport units and scroll position settle on
        // successive frames. Do not assert against an intermediate layout.
        await new Promise(resolve=>requestAnimationFrame(resolve));
        await new Promise(resolve=>requestAnimationFrame(resolve));
      });
      const scrolled=await measure();
      assert.ok(scrolled.top>=0 && scrolled.bottom<=scrolled.navTop-5,
        JSON.stringify({width,height,scrolled}));
      const lastRow=await page.locator(".catalog-select-row").last().boundingBox();
      assert.ok(lastRow.y+lastRow.height<=scrolled.top,
        JSON.stringify({width,height,lastRow,scrolled}));
      // Capture desktop only AFTER all phone measurements. Playwright viewport
      // changes and screenshots cannot perturb the mobile layout under test.
      if(width===390 && height===844 && process.env.VENDORA_UI_SCREENSHOTS){
        await page.setViewportSize({width:1280,height:900});
        await page.evaluate(()=>window.scrollTo(0,0));
        await visualScreenshot(page,"catalog-selection-desktop");
      }
    }finally{await page.close();}
  }
});

test("delivery editor shows preview errors and locks schema with existing stock on mobile", async () => {
  for(const width of [320,390]){
    const page=await pageWithSDK({viewport:{width,height:844}});
    await page.route("https://telegram.org/js/telegram-web-app.js",route=>
      route.fulfill({status:200,contentType:"application/javascript",
        body:sdk.replace('initData:""','initData:"signed-test-data"')}));
    const product={id:10,name:"Activation key",kind:"account",enabled:true,available:2,
      low_stock:1,bonus_available:0,template:"Ваш ключ: {payload}",schema:{},
      revision:"revision-1",listings:[],republication_mode:"free"};
    const previews=[];
    await page.route("**/api/**",route=>{
      const request=route.request(),p=new URL(request.url()).pathname;
      if(p==="/api/shops/1/products/10/preview"&&request.method()==="POST"){
        const value=request.postDataJSON();
        previews.push(value);
        const invalid=value.template.includes("{unknown}");
        return route.fulfill({status:invalid?400:200,contentType:"application/json",
          body:JSON.stringify(invalid?{error:"Неизвестная переменная {unknown}"}:
            {real:false,text:"Ваш ключ: DEMO-1234"})});
      }
      const data={
        "/api/session":{selected_shop:1,user:{id:123,name:"Продавец"},
          shops:[{id:1,name:"Магазин",enabled:true,role:"owner"}],can_register:false},
        "/api/shops/1/overview":{products:1,available:2,waiting:0,paused:false},
        "/api/shops/1/products":{products:[product]},
        "/api/shops/1/products/10":product
      }[p];
      return route.fulfill({status:data?200:404,contentType:"application/json",
        body:JSON.stringify(data||{error:"Not mocked"})});
    });
    try {
      await page.goto(base);
      await page.locator(".bottom-nav").getByRole("button",{name:"Товары",exact:true}).click();
      await page.locator(".product-row").click();
      await page.locator(".product-action").filter({hasText:"Автовыдача"}).click();
      await page.locator(".product-action").filter({hasText:"Сообщение покупателю"}).click();
      await page.locator(".preview-accordion .delivery-preview-state")
        .getByText("Пример готов",{exact:true}).waitFor();
      const advanced=page.locator(".product-form-advanced");
      await advanced.locator("summary").click();
      assert.equal(await page.getByLabel("Имена полей через запятую").isDisabled(),true);
      assert.equal(await page.getByLabel("Формат данных").isDisabled(),true);
      await advanced.getByText("Для изменения полей сначала освободите или очистите основной склад.",
        {exact:false}).waitFor();
      await visualScreenshot(page,"delivery-fields-phone-"+width);
      const message=page.getByLabel("Текст сообщения покупателю");
      assert.equal(await message.isEnabled(),true);
      await message.fill("Ваш ключ: {unknown}");
      await page.locator(".delivery-preview-state")
        .getByText("Ошибка в настройках",{exact:true}).waitFor();
      assert.equal(await page.locator(".preview-accordion").getAttribute("open"),"");
      await page.locator(".preview-bubble.error")
        .getByText("Неизвестная переменная {unknown}",{exact:true}).waitFor();
      await visualScreenshot(page,"delivery-error-phone-"+width);
      if(width===390 && process.env.VENDORA_UI_SCREENSHOTS){
        await page.setViewportSize({width:1280,height:900});
        await visualScreenshot(page,"delivery-error-desktop");
        await page.setViewportSize({width,height:844});
      }
      await message.fill("Ваш ключ: {payload}");
      await page.locator(".delivery-preview-state")
        .getByText("Пример готов",{exact:true}).waitFor();
      assert.ok(previews.some(item=>item.template.includes("{unknown}")));
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    } finally { await page.close(); }
  }
});

test("primary TXT errors cannot upload stale keys and manual paste recovers on mobile", async () => {
  for(const width of [320,390]){
    const page=await pageWithSDK({viewport:{width,height:844}});
    await page.route("https://telegram.org/js/telegram-web-app.js",route=>
      route.fulfill({status:200,contentType:"application/javascript",
        body:sdk.replace('initData:""','initData:"signed-test-data"')}));
    const product={id:10,name:"Game keys",kind:"account",enabled:true,available:0,
      low_stock:1,bonus_available:0,template:"Ключ: {payload}",schema:{},
      revision:"product-r1",listings:[]};
    const uploads=[];
    await page.route("**/api/**",route=>{
      const req=route.request(),p=new URL(req.url()).pathname;
      if(p==="/api/shops/1/products/10/stock"&&req.method()==="POST"){
        uploads.push(req.postDataJSON());
        return route.fulfill({status:200,contentType:"application/json",
          body:JSON.stringify({added:1,restored:0,duplicates:0})});
      }
      const data={
        "/api/session":{selected_shop:1,user:{id:123,name:"Продавец"},
          shops:[{id:1,name:"Магазин",enabled:true,role:"owner"}],can_register:false},
        "/api/shops/1/overview":{products:1,available:0,waiting:0,paused:false},
        "/api/shops/1/products":{products:[product]},
        "/api/shops/1/products/10":product,
        "/api/shops/1/products/10/stock":{total:0,offset:0,next_offset:null,
          clearable:0,revision:"stock-r1",units:[]}
      }[p];
      return route.fulfill({status:data?200:404,contentType:"application/json",
        body:JSON.stringify(data||{error:"Not mocked"})});
    });
    try{
      await page.goto(base);
      await page.locator(".bottom-nav").getByRole("button",{name:"Товары",exact:true}).click();
      await page.locator(".product-row").click();
      await page.locator(".product-action").filter({hasText:"Автовыдача"}).click();
      await page.locator(".product-action").filter({hasText:"Основной склад"}).click();
      await page.getByRole("button",{name:"Пополнить склад"}).click();
      const popup=page.getByRole("dialog");
      const text=popup.getByLabel("Данные для загрузки");
      const picker=popup.getByLabel("Выбрать TXT-файл");
      const submit=popup.getByRole("button",{name:"Загрузить",exact:true});
      await text.fill("OLD-KEY");
      await picker.setInputFiles({name:"oversized.txt",mimeType:"text/plain",
        buffer:Buffer.alloc(1000001,65)});
      await popup.getByText("Файл должен быть не больше 1 МБ.").waitFor();
      assert.equal(await text.inputValue(),"");
      assert.equal(await submit.isDisabled(),true);
      await picker.setInputFiles({name:"invalid-utf8.txt",mimeType:"text/plain",
        buffer:Buffer.from([0xff,0xfe,0xfa])});
      await popup.getByText("Не удалось прочитать файл. Сохраните его в UTF-8.").waitFor();
      assert.equal(await text.inputValue(),"");
      assert.equal(await submit.isDisabled(),true);
      assert.equal(uploads.length,0);
      await text.fill("MANUAL-KEY");
      assert.equal(await submit.isEnabled(),true);
      await popup.getByText(/Непустых строк: 1 из 1000 · Размер TXT:/).waitFor();
      await visualScreenshot(page,"primary-stock-phone-"+width);
      if(width===390 && process.env.VENDORA_UI_SCREENSHOTS){
        await page.setViewportSize({width:1280,height:900});
        await visualScreenshot(page,"primary-stock-desktop");
        await page.setViewportSize({width,height:844});
      }
      await submit.click();
      await popup.getByText("Добавлено: 1",{exact:false}).waitFor();
      assert.equal(uploads.length,1);
      assert.equal(uploads[0].text,"MANUAL-KEY");
      assert.equal(await text.inputValue(),"");
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    }finally{await page.close();}
  }
});


for(const width of [320,390,1280]) {
  test("last stock unit deletion returns to nearest nonempty page at "+width+"px", async () => {
    const page=await pageWithSDK({viewport:{width,height:844}});
    await page.goto(base);
    await page.evaluate(async () => {
      const host=document.createElement("main");
      document.querySelector("#app").replaceChildren(host);
      window.stockUnits=Array.from({length:41},(_,i)=>({id:i+1,payload:"demo-unit-"+(i+1)}));
      window.stockReads=[];
      window.stockDeletes=[];
      const ctx={
        current:()=>true,
        async api(endpoint,options={}) {
          if(options.method==="DELETE"){
            const id=Number(endpoint.split("/").pop());
            window.stockDeletes.push(id);
            window.stockUnits=window.stockUnits.filter(row=>row.id!==id);
            return {ok:true};
          }
          const offset=Number(new URL(endpoint,"http://local").searchParams.get("offset")||0);
          window.stockReads.push(offset);
          return {units:window.stockUnits.slice(offset,offset+20),total:window.stockUnits.length,
            next_offset:offset+20<window.stockUnits.length?offset+20:null,
            clearable:true,revision:"stock-test-revision"};
        },
      };
      const {renderStock}=await import("/assets/stock.js");
      await renderStock(host,ctx,10,()=>({schema:{fields:[]},bonus_available:0}),
        ()=>{},()=>true);
    });
    try {
      const container=page.locator("#app main");
      await container.getByRole("button",{name:"Следующая"}).click();
      await container.getByText("Единица #21",{exact:true}).waitFor();
      await container.getByRole("button",{name:"Следующая"}).click();
      await container.getByText("Единица #41",{exact:true}).waitFor();
      await visualScreenshot(page,"stock-last-page-before-"+width);
      await container.getByRole("button",{name:"Убрать единицу 41"}).click();
      const popup=page.getByRole("dialog");
      await popup.getByRole("button",{name:"Убрать",exact:true}).click();
      await container.getByText("Единица #21",{exact:true}).waitFor();
      assert.equal(await container.getByText("Единица #40",{exact:true}).count(),1);
      assert.equal(await container.getByText("Единица #1",{exact:true}).count(),0);
      assert.equal(await container.locator(".pagination .hint").innerText(),"21–40 из 40");
      assert.equal(await container.getByRole("button",{name:"Следующая"}).isDisabled(),true);
      assert.deepEqual(await page.evaluate(()=>window.stockDeletes),[41]);
      assert.deepEqual(await page.evaluate(()=>window.stockReads),[0,20,40,40,20]);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
      await visualScreenshot(page,"stock-nearest-page-"+width);
    } finally { await page.close(); }
  });
}

for(const width of [320,390,1280]) {
  test("product overview offers direct inventory management at "+width+"px", async () => {
    const {page}=await shopPickerPage({width,height:844});
    await page.route("**/api/shops/1/products/11/stock?*",route=>route.fulfill({
      status:200,contentType:"application/json",body:JSON.stringify({
        units:[{id:1,payload:"demo-key"}],total:1,offset:0,next_offset:null,
        clearable:true,revision:"r1",
      }),
    }));
    try {
      const nav=page.locator(width<700?".bottom-nav":".sidebar");
      await nav.getByRole("button",{name:width<700?"Товары":"Товары и склад",exact:true}).click();
      await page.locator(".product-row").click();
      await page.locator(".product-health").waitFor();
      assert.equal(await page.locator(".product-action").filter({hasText:"Основной склад"}).count(),1);
      await page.locator(".product-action").filter({hasText:"Основной склад"}).click();
      await page.getByRole("heading",{name:"Свободные единицы"}).waitFor();
      assert.equal(await page.locator(".stock-unit").count(),1);
      assert.equal(await page.locator(".product-section-nav").getByRole("button",{name:"К автовыдаче"}).count(),1);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
      await visualScreenshot(page,"product-stock-direct-"+width);
    } finally { await page.close(); }
  });
}

test("primary TXT import distinguishes duplicates and validates live byte and row limits", async () => {
  const page=await pageWithSDK({viewport:{width:390,height:844}});
  await page.goto(base);
  await page.evaluate(async () => {
    const host=document.createElement("main");
    document.querySelector("#app").replaceChildren(host);
    window.stockPosts=[];
    const ctx={
      current:()=>true,
      async api(endpoint,options={}) {
        if(options.method==="POST"){
          window.stockPosts.push(options.body.text);
          return {added:1,restored:1,duplicates:2,other_product:1,unavailable:1};
        }
        return {units:[],total:0,next_offset:null,clearable:false,revision:"r1"};
      },
    };
    const {renderStock}=await import("/assets/stock.js");
    await renderStock(host,ctx,10,()=>({schema:{fields:[]},bonus_available:0}),
      ()=>{},()=>true);
  });
  try {
    await page.getByRole("button",{name:"Пополнить склад"}).click();
    const popup=page.getByRole("dialog");
    const data=popup.getByLabel("Данные для загрузки");
    await data.fill("KEY-ONE\n\nKEY-TWO\nKEY-THREE");
    await popup.getByText(/Непустых строк: 3 из 1000 · Размер TXT:/).waitFor();
    assert.equal(await popup.locator(".stock-import-summary.over-limit").count(),0);
    await data.fill(Array.from({length:1001},(_,i)=>"KEY-"+i).join("\n"));
    assert.equal(await popup.locator(".stock-import-summary.over-limit").count(),1);
    await popup.getByRole("button",{name:"Загрузить",exact:true}).click();
    await popup.getByText("Добавьте от 1 до 1000 непустых строк.",{exact:true}).waitFor();
    assert.deepEqual(await page.evaluate(()=>window.stockPosts),[]);
    await data.fill("KEY-ONE\nKEY-TWO\nKEY-THREE");
    await popup.getByRole("button",{name:"Загрузить",exact:true}).click();
    await popup.getByText(/Импорт завершён/).waitFor();
    await popup.getByText(/Добавлено: 1 \(новые единицы\)/).waitFor();
    await popup.getByText(/Вернулись на склад: 1/).waitFor();
    await popup.getByText(/Пропущено \(совпадения в основном складе\): 2/).waitFor();
    await popup.getByText(/В основном складе другого товара: 1/).waitFor();
    await popup.getByText(/Связаны с заказами или недоступны: 1/).waitFor();
    assert.equal(await data.inputValue(),"");
    assert.deepEqual(await page.evaluate(()=>window.stockPosts),["KEY-ONE\nKEY-TWO\nKEY-THREE"]);
    await visualScreenshot(page,"stock-import-result-390");
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
  } finally { await page.close(); }
});

test("primary stock import cannot be closed or resubmitted before the server responds", async () => {
  const page=await pageWithSDK({viewport:{width:390,height:844}});
  await page.route("https://telegram.org/js/telegram-web-app.js",route=>
    route.fulfill({status:200,contentType:"application/javascript",
      body:sdk.replace('initData:""','initData:"signed-test-data"')}));
  const product={id:10,name:"Keys",kind:"account",enabled:true,available:0,
    low_stock:1,bonus_available:0,template:"Ключ: {payload}",schema:{},
    revision:"product-r1",listings:[]};
  let release,arrived,writes=0;
  const requestArrived=new Promise(resolve=>{arrived=resolve;});
  await page.route("**/api/**",async route=>{
    const req=route.request(),p=new URL(req.url()).pathname;
    if(p==="/api/shops/1/products/10/stock"&&req.method()==="POST"){
      writes++;
      await new Promise(resolve=>{release=resolve;arrived();});
      return route.fulfill({status:200,contentType:"application/json",
        body:JSON.stringify({added:1,restored:0,duplicates:0})});
    }
    const data={
      "/api/session":{selected_shop:1,user:{id:123,name:"Продавец"},
        shops:[{id:1,name:"Магазин",enabled:true,role:"owner"}],can_register:false},
      "/api/shops/1/overview":{products:1,available:0,waiting:0,paused:false},
      "/api/shops/1/products":{products:[product]},
      "/api/shops/1/products/10":product,
      "/api/shops/1/products/10/stock":{total:0,offset:0,next_offset:null,
        clearable:0,revision:"stock-r1",units:[]}
    }[p];
    return route.fulfill({status:data?200:404,contentType:"application/json",
      body:JSON.stringify(data||{error:"Not mocked"})});
  });
  try{
    await page.goto(base);
    await page.locator(".bottom-nav").getByRole("button",{name:"Товары",exact:true}).click();
    await page.locator(".product-row").click();
    await page.locator(".product-action").filter({hasText:"Автовыдача"}).click();
    await page.locator(".product-action").filter({hasText:"Основной склад"}).click();
    await page.getByRole("button",{name:"Пополнить склад"}).click();
    const popup=page.getByRole("dialog");
    await popup.getByLabel("Данные для загрузки").fill("NEW-KEY");
    await popup.getByRole("button",{name:"Загрузить",exact:true}).click();
    await requestArrived;
    assert.equal(await popup.getByRole("button",{name:"Закрыть",exact:true}).isDisabled(),true);
    assert.equal(await popup.getByRole("button",{name:"Закрыть окно"}).isDisabled(),true);
    assert.equal(await popup.getByRole("button",{name:"Загрузить",exact:true}).isDisabled(),true);
    await page.keyboard.press("Escape");
    assert.equal(await popup.isVisible(),true);
    await page.locator(".bottom-nav").getByRole("button",{name:"Обзор",exact:true})
      .evaluate(node=>node.click());
    await page.getByText("Дождитесь завершения операции.",{exact:true}).waitFor();
    assert.equal(writes,1);
    release();release=null;
    await popup.getByText("Добавлено: 1",{exact:false}).waitFor();
    assert.equal(await popup.getByLabel("Данные для загрузки").inputValue(),"");
    assert.equal(writes,1);
  }finally{release?.();await page.close();}
});


test("bonus TXT upload matches primary stock on phones and desktop", async () => {
  for(const width of [320,390,1280]){
    const page=await pageWithSDK({viewport:{width,height:844}});
    await page.route("https://telegram.org/js/telegram-web-app.js",route=>
      route.fulfill({status:200,contentType:"application/javascript",
        body:sdk.replace('initData:""','initData:"signed-test-data"')}));
    const product={id:10,name:"Keys",kind:"account",enabled:true,available:2,
      bonus_available:0,low_stock:1,template:"{payload}",schema:{},
      revision:"revision-1",listings:[]};
    const bonus={enabled:false,trigger:"purchase",kind:"unique",
      template:"Ваш подарок {bonus}",payload:"",revision:"",history:[],available:0};
    let units=[],writes=[];
    await page.route("**/api/**",route=>{
      const request=route.request(),p=new URL(request.url()).pathname;
      if(p==="/api/shops/1/products/10/bonus/stock"&&request.method()==="POST"){
        const body=request.postDataJSON();writes.push(body);
        units=[{id:1,payload:body.text}];
        return route.fulfill({status:200,contentType:"application/json",
          body:JSON.stringify({added:1,duplicates:0,already_bonus:0,repeated_lines:0})});
      }
      const data={
        "/api/session":{selected_shop:1,user:{id:123,name:"Продавец"},
          shops:[{id:1,name:"Магазин",enabled:true,role:"owner"}],can_register:false},
        "/api/shops/1/overview":{products:1,available:2,waiting:0,paused:false},
        "/api/shops/1/products":{products:[product]},
        "/api/shops/1/products/10":product,
        "/api/shops/1/products/10/bonus":bonus,
        "/api/shops/1/products/10/bonus/stock":{
          total:units.length,offset:0,next_offset:null,units}
      }[p];
      return route.fulfill({status:data?200:404,contentType:"application/json",
        body:JSON.stringify(data||{error:"Not mocked"})});
    });
    try{
      await page.goto(base);
      await page.locator(width<700?".bottom-nav":".sidebar").getByRole("button",{name:width<700?"Товары":"Товары и склад",exact:true}).click();
      await page.locator(".product-row").click();
      await page.locator(".product-action").filter({hasText:"Подарки покупателям"}).click();
      await page.locator("details.product-accordion").filter({hasText:"Бонусный склад"})
        .locator("summary").click();
      await page.getByRole("button",{name:"Пополнить бонусный склад"}).click();
      const popup=page.getByRole("dialog");
      const input=popup.getByLabel("Список уникальных бонусов");
      const file=popup.getByLabel("Выбрать файл с бонусами");
      const submit=popup.getByRole("button",{name:"Добавить на склад"});
      const uploadZone=popup.locator(".upload-zone");
      assert.equal(await uploadZone.count(),1);
      assert.equal(await uploadZone.locator('input[type="file"]').count(),1);
      assert.equal(await uploadZone.locator("svg.icon").count(),1);
      assert.equal(await uploadZone.getByText("Выберите TXT-файл",{exact:true}).count(),1);
      assert.equal(await uploadZone.getByText("UTF-8 · до 1 МБ",{exact:true}).count(),1);
      assert.equal(await popup.getByText("Или вставьте данные",{exact:true}).count(),1);
      assert.equal(await popup.locator(".modal-actions .button.secondary").count(),1);
      assert.equal(await popup.locator(".modal-actions .button.primary").count(),1);
      const placement=await popup.evaluate(modal=>{
        const upload=modal.querySelector(".upload-zone").getBoundingClientRect();
        const text=modal.querySelector("textarea.upload-text").getBoundingClientRect();
        const footer=modal.querySelector(".modal-actions").getBoundingClientRect();
        const close=modal.querySelector(".modal-actions .secondary").getBoundingClientRect();
        const send=modal.querySelector(".modal-actions .primary").getBoundingClientRect();
        return {uploadTop:upload.top,uploadBottom:upload.bottom,textTop:text.top,
          footerTop:footer.top,textBottom:text.bottom,closeHeight:close.height,
          sendHeight:send.height,footerWidth:footer.width,overflow:modal.scrollWidth>modal.clientWidth};
      });
      assert.ok(placement.uploadTop<placement.textTop&&placement.uploadBottom<placement.textTop,
        JSON.stringify(placement));
      assert.equal(placement.overflow,false);
      assert.ok(Math.abs(placement.closeHeight-placement.sendHeight)<2,
        JSON.stringify(placement));
      await input.fill("STALE-KEY");
      await file.setInputFiles({name:"huge.txt",mimeType:"text/plain",
        buffer:Buffer.alloc(1000001,65)});
      await popup.getByText("Файл должен быть не больше 1 МБ.").waitFor();
      assert.equal(await input.inputValue(),"");
      assert.equal(await submit.isDisabled(),true);
      await file.setInputFiles({name:"invalid.txt",mimeType:"text/plain",
        buffer:Buffer.from([0xff,0xfe,0xfa])});
      await popup.getByText("Нужен TXT-файл UTF-8.").waitFor();
      assert.equal(await submit.isDisabled(),true);
      assert.equal(writes.length,0);
      await input.fill("MANUAL-BONUS");
      await popup.getByText("Подготовлено бонусов: 1 из 1000.").waitFor();
      if(process.env.VENDORA_UI_SCREENSHOTS){
        const folder=path.resolve(__dirname,"../../data/ui-review");
        fs.mkdirSync(folder,{recursive:true});
        await page.screenshot({path:path.join(folder,"bonus-unified-"+width+".png"),
          animations:"disabled"});
      }
      assert.equal(await submit.isEnabled(),true);
      await submit.click();
      await popup.waitFor({state:"hidden"});
      assert.deepEqual(writes,[{text:"MANUAL-BONUS"}]);
      assert.equal(product.available,2);
      await page.getByText("Результат загрузки",{exact:true}).waitFor();
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    }finally{await page.close();}
  }
});

test("bonus import blocks navigation and duplicate POST until server confirms it", async () => {
  const page=await pageWithSDK({viewport:{width:390,height:844}});
  await page.route("https://telegram.org/js/telegram-web-app.js",route=>
    route.fulfill({status:200,contentType:"application/javascript",
      body:sdk.replace('initData:""','initData:"signed-test-data"')}));
  const product={id:10,name:"Keys",kind:"account",enabled:true,available:1,
    bonus_available:0,low_stock:1,template:"{payload}",schema:{},
    revision:"revision-1",listings:[]};
  const bonus={enabled:false,trigger:"purchase",kind:"unique",
    template:"Подарок {bonus}",payload:"",revision:"",history:[],available:0};
  let release,arrived,writes=0,units=[];
  const requestArrived=new Promise(resolve=>{arrived=resolve;});
  await page.route("**/api/**",async route=>{
    const request=route.request(),p=new URL(request.url()).pathname;
    if(p==="/api/shops/1/products/10/bonus/stock"&&request.method()==="POST"){
      writes++;
      await new Promise(resolve=>{release=resolve;arrived();});
      units=[{id:1,payload:"NEW-BONUS"}];
      return route.fulfill({status:200,contentType:"application/json",
        body:JSON.stringify({added:1,duplicates:0,already_bonus:0,repeated_lines:0})});
    }
    const data={
      "/api/session":{selected_shop:1,user:{id:123,name:"Продавец"},
        shops:[{id:1,name:"Магазин",enabled:true,role:"owner"}],can_register:false},
      "/api/shops/1/overview":{products:1,available:1,waiting:0,paused:false},
      "/api/shops/1/products":{products:[product]},
      "/api/shops/1/products/10":product,
      "/api/shops/1/products/10/bonus":bonus,
      "/api/shops/1/products/10/bonus/stock":{
        total:units.length,offset:0,next_offset:null,units}
    }[p];
    return route.fulfill({status:data?200:404,contentType:"application/json",
      body:JSON.stringify(data||{error:"Not mocked"})});
  });
  try{
    await page.goto(base);
    await page.locator(".bottom-nav").getByRole("button",{name:"Товары",exact:true}).click();
    await page.locator(".product-row").click();
    await page.locator(".product-action").filter({hasText:"Подарки покупателям"}).click();
    await page.locator("details.product-accordion").filter({hasText:"Бонусный склад"})
      .locator("summary").click();
    await page.getByRole("button",{name:"Пополнить бонусный склад"}).click();
    const popup=page.getByRole("dialog");
    await popup.getByLabel("Список уникальных бонусов").fill("NEW-BONUS");
    await popup.getByRole("button",{name:"Добавить на склад"}).click();
    await requestArrived;
    assert.equal(await popup.getByRole("button",{name:"Закрыть",exact:true}).isDisabled(),true);
    assert.equal(await popup.getByRole("button",{name:"Закрыть окно"}).isDisabled(),true);
    assert.equal(await popup.getByRole("button",{name:"Добавить на склад"}).isDisabled(),true);
    await page.keyboard.press("Escape");
    assert.equal(await popup.isVisible(),true);
    await page.locator(".bottom-nav").getByRole("button",{name:"Обзор",exact:true})
      .evaluate(node=>node.click());
    await page.getByText("Дождитесь завершения операции.",{exact:true}).waitFor();
    assert.equal(writes,1);
    release();release=null;
    await popup.waitFor({state:"hidden"});
    await page.getByText("Результат загрузки",{exact:true}).waitFor();
    assert.equal(writes,1);
  }finally{release?.();await page.close();}
});


for(const width of [320,390]){
  test("failed Telegram notification save restores confirmed preferences at "+width+"px", async () => {
    const page=await pageWithSDK({viewport:{width,height:844}});
    await page.route("https://telegram.org/js/telegram-web-app.js",route=>
      route.fulfill({status:200,contentType:"application/javascript",
        body:sdk.replace('initData:""','initData:"signed-test-data"')}));
    const shop={id:1,name:"Test store",enabled:true,role:"owner",last_poll:"Проверено"};
    const categories={purchases:true,orders:true,errors:true,messages:true,
      stock:true,promotions:true,other:true};
    const labels={purchases:"Покупки",orders:"Заказы",errors:"Ошибки",
      messages:"Сообщения",stock:"Склад",promotions:"Продвижение",other:"Прочее"};
    let saved={enabled:true,categories:{...categories}},reject=true,attempts=0;
    await page.route("**/api/**",route=>{
      const request=route.request(),p=new URL(request.url()).pathname,method=request.method();
      if(p==="/api/shops/1/notification-settings"){
        if(method==="PUT"){
          attempts++;
          if(reject)return route.fulfill({status:503,contentType:"application/json",
            body:JSON.stringify({error:"Сохранение временно недоступно"})});
          const next=request.postDataJSON();
          saved={enabled:next.enabled,categories:{...next.categories}};
          return route.fulfill({status:200,contentType:"application/json",body:JSON.stringify(saved)});
        }
        if(reject&&attempts)return route.fulfill({status:503,contentType:"application/json",
          body:JSON.stringify({error:"Не удалось перечитать настройки"})});
        return route.fulfill({status:200,contentType:"application/json",
          body:JSON.stringify({...saved,labels})});
      }
      const data={
        "/api/session":{selected_shop:1,user:{id:3,name:"Продавец"},shops:[shop],can_register:false},
        "/api/shops/1":shop,
        "/api/shops/1/overview":{products:0,available:0,waiting:0,paused:false},
        "/api/shops/1/products":{products:[]}
      }[p];
      return route.fulfill({status:data?200:404,contentType:"application/json",
        body:JSON.stringify(data||{error:"Not mocked"})});
    });
    try{
      await page.goto(base);
      await page.locator(".bottom-nav").getByRole("button",{name:"Настройки",exact:true}).click();
      const panel=page.locator(".notification-settings");
      const purchases=panel.getByRole("switch",{name:"Покупки",exact:true});
      await purchases.waitFor();
      await purchases.uncheck();
      const failure=panel.locator(".reply-save-error");
      await failure.waitFor({state:"visible"});
      assert.match(await failure.innerText(),/Не удалось сохранить уведомления/);
      assert.match(await failure.innerText(),/последние подтверждённые настройки/);
      await visualScreenshot(page,"notifications-error-phone-"+width);
      if(width===390 && process.env.VENDORA_UI_SCREENSHOTS){
        await page.setViewportSize({width:1280,height:900});
        await visualScreenshot(page,"notifications-error-desktop");
        await page.setViewportSize({width,height:844});
      }
      assert.equal(await purchases.isChecked(),true);
      assert.equal(await panel.locator(".notification-selected-count").innerText(),"Выбрано 7 из 7");
      assert.equal(await panel.locator(".notification-state").innerText(),"Включены");
      assert.equal(await panel.getAttribute("aria-busy"),"false");
      reject=false;
      await purchases.uncheck();
      await page.waitForFunction(()=>document.querySelector(".notification-selected-count")?.textContent==="Выбрано 6 из 7"
        && document.querySelector(".notification-settings")?.getAttribute("aria-busy")==="false");
      assert.equal(await failure.isHidden(),true);
      assert.equal(await purchases.isChecked(),false);
      assert.equal(saved.categories.purchases,false);
      assert.equal(attempts,2);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    }finally{await page.close();}
  });
}


for (const width of [320,390,1280]) {
  test("employee permissions are understandable and safely saved at "+width+"px", async () => {
    const page=await pageWithSDK({viewport:{width,height:780}});
    await page.route("https://telegram.org/js/telegram-web-app.js",route=>
      route.fulfill({status:200,contentType:"application/javascript",
        body:sdk.replace('initData:""','initData:"signed-test-data"')}));
    let allowed=["orders","chats"],failNext=true;
    const writes=[],apiErrors=[];
    await page.route("**/api/**",route=>{
      const request=route.request(),p=new URL(request.url()).pathname;
      const json=(body,status=200)=>route.fulfill({
        status,contentType:"application/json",body:JSON.stringify(body)});
      if(p==="/api/session")return json({user:{id:123,name:"Владелец"},
        shops:[{id:1,name:"Магазин",enabled:true,role:"owner"}],selected_shop:1,can_register:false});
      if(p==="/api/shops/1/overview")return json({products:1,available:4,waiting:0,paused:false,last_poll:"Проверено",last_error:""});
      if(p==="/api/shops/1/products")return json({products:[]});
      if(p==="/api/shops/1/overview/revenue")return json({today_revenue_cents:0});
      if(p==="/api/shops/1")return json({id:1,name:"Магазин",role:"owner",enabled:true,last_poll:"Проверено",last_error:""});
      if(p==="/api/shops/1/notification-settings")return json({enabled:true,
        categories:{purchases:true,orders:true,errors:true,messages:true,stock:true,promotions:true,other:true},
        labels:{purchases:"Покупки",orders:"Заказы",errors:"Ошибки",messages:"Сообщения",stock:"Склад",promotions:"Продвижение",other:"Другие"}});
      if(p==="/api/shops/1/members"&&request.method()==="GET")
        return json({members:[{user_id:222,role:"manager",display_name:"Сотрудник магазина с длинным именем для мобильного экрана",
          permissions:allowed}]});
      if(p==="/api/shops/1/members/222/permissions"&&request.method()==="PUT"){
        const body=request.postDataJSON();writes.push(body);
        if(failNext){failNext=false;apiErrors.push(p);return json({error:"Сохранение временно недоступно"},503);}
        allowed=body.permissions;return json({ok:true});
      }
      throw new Error("Unexpected employee UX request: "+p);
    });
    try {
      await page.goto(base);
      // Wait for the initial overview render: navigation is suppressed while
      // the first route is loading, even if the bottom-nav buttons exist.
      await page.locator(".overview-health").waitFor();
      await page.locator(width<700?".bottom-nav":".sidebar")
        .getByRole("button",{name:width<700?"Настройки":"Настройки магазина",exact:true}).click();
      await page.locator(".shop-access").getByText("Участники",{exact:true}).click();
      await page.getByRole("heading",{name:"Участники",exact:true}).waitFor();
      const member=page.locator(".member-row");
      assert.match(await member.innerText(),/Разрешено разделов: 2 из 8/);
      await member.getByRole("button",{name:"Настроить права"}).click();
      const popup=page.getByRole("dialog");
      await popup.getByText("Выбрано 2 из 8").waitFor();
      assert.equal(await popup.locator(".member-permission-group").count(),3);
      const save=popup.getByRole("button",{name:"Сохранить",exact:true});
      assert.equal(await save.isDisabled(),true);
      const options=popup.locator(".member-permission");
      assert.equal(await options.count(),8);
      assert.ok((await options.evaluateAll(nodes=>
        nodes.map(node=>node.getBoundingClientRect().height))).every(height=>height>=42));
      await popup.getByRole("checkbox",{name:"Склад и бонусы"}).check();
      const selectedCheckbox=popup.getByRole("checkbox",{name:"Склад и бонусы"});
      // The selected row has no permanent fill or border after pointer exit.
      await page.mouse.move(0,0);
      assert.deepEqual(await selectedCheckbox.evaluate(input=>{
        const style=getComputedStyle(input.closest(".member-permission"));
        return [style.backgroundColor,style.borderTopStyle,style.outlineStyle];
      }),["rgba(0, 0, 0, 0)","none","none"]);
      // Keyboard navigation keeps a visible focus indicator on the checkbox only.
      await page.keyboard.press("Tab");
      const keyboardFocused=popup.locator(".member-permission input:focus-visible");
      assert.equal(await keyboardFocused.count(),1);
      assert.equal(await keyboardFocused.evaluate(input=>getComputedStyle(input).outlineStyle),"solid");
      await popup.getByText("Выбрано 3 из 8").waitFor();
      assert.equal(await save.isEnabled(),true);
      await popup.getByRole("button",{name:"Снять все"}).click();
      await popup.getByText("Выбрано 0 из 8").waitFor();
      await popup.getByText(/Без выбранных прав сотрудник не сможет/).waitFor();
      await popup.getByRole("button",{name:"Все права"}).click();
      await popup.getByText("Выбрано 8 из 8").waitFor();
      await popup.getByRole("button",{name:"Снять все"}).click();
      await popup.getByRole("checkbox",{name:"Заказы и выдача"}).check();
      await popup.getByRole("checkbox",{name:"Склад и бонусы"}).check();
      await popup.getByText("Выбрано 2 из 8").waitFor();
      // Count alone does not imply unchanged permissions.
      assert.equal(await save.isEnabled(),true);
      if(process.env.VENDORA_UI_SCREENSHOTS){
        const directory=path.resolve(__dirname,"../../data/ui-review");
        fs.mkdirSync(directory,{recursive:true});
        await page.screenshot({path:path.join(directory,"members-permissions-"+width+".png"),animations:"disabled"});
      }
      const rects=await popup.evaluate(dialog=>({
        width:document.documentElement.scrollWidth,
        dialog:dialog.getBoundingClientRect().toJSON(),
        actions:[...dialog.querySelectorAll(".modal-actions .button")].map(b=>b.getBoundingClientRect().toJSON())
      }));
      assert.ok(rects.width<=width,JSON.stringify(rects));
      assert.ok(rects.actions.every(rect=>rect.x>=0&&rect.right<=width&&rect.height>=40),JSON.stringify(rects));
      await save.click();
      await popup.getByText(/Не удалось сохранить права: Сохранение временно недоступно/).waitFor();
      assert.equal(await popup.getByRole("checkbox",{name:"Склад и бонусы"}).isChecked(),true);
      assert.equal(await save.isEnabled(),true);
      assert.equal(writes.length,1);
      await save.click();
      await popup.waitFor({state:"detached"});
      await page.locator(".member-row").getByText("Разрешено разделов: 2 из 8").waitFor();
      assert.equal(await popup.count(),0);
      assert.equal(writes.length,2);
      assert.deepEqual([...writes[1].permissions].sort(),["orders","stock"]);
      assert.deepEqual(allowed,["orders","stock"]);
      assert.equal(apiErrors.length,1);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    } finally { await page.close(); }
  });
}

for(const width of [320,390]){
test(`mobile product creation remains readable and pending POST cannot be dismissed at ${width}px`, async()=>{
  const page=await pageWithSDK({viewport:{width,height:760}});
  await page.route("https://telegram.org/js/telegram-web-app.js",route=>
    route.fulfill({status:200,contentType:"application/javascript",
      body:sdk.replace('initData:""','initData:"signed-test-data"')}));
  const created={id:31,name:"Game key",kind:"account",enabled:true,available:0,
    low_stock:1,bonus_available:0,template:"Ключ: {payload}",schema:{},
    revision:"r1",listings:[],republication_mode:"free"};
  let posts=0,release,signal;
  const started=new Promise(resolve=>{signal=resolve;});
  await page.route("**/api/**",async route=>{
    const req=route.request(),p=new URL(req.url()).pathname;
    if(p==="/api/shops/1/products"&&req.method()==="POST"){
      posts++;
      assert.equal(req.postDataJSON().name,"Game key");
      await new Promise(resolve=>{release=resolve;signal();});
      return route.fulfill({status:201,contentType:"application/json",body:JSON.stringify(created)});
    }
    const data={
      "/api/session":{selected_shop:1,user:{id:123,name:"Продавец"},
        shops:[{id:1,name:"Магазин",enabled:true,role:"owner"}],can_register:false},
      "/api/shops/1/overview":{products:0,available:0,waiting:0,paused:false,last_poll:"Проверено"},
      "/api/shops/1/products":{products:[]},
      "/api/shops/1/products/31":created
    }[p];
    return route.fulfill({status:data?200:404,contentType:"application/json",
      body:JSON.stringify(data||{error:"Unexpected request"})});
  });
  try{
    await page.goto(base);
    await page.locator(".overview-health").waitFor();
    await page.locator(".bottom-nav").getByRole("button",{name:"Товары",exact:true}).click();
    await page.locator(".catalog-page").waitFor();
    await page.getByRole("button",{name:"Новый товар"}).click();
    const popup=page.getByRole("dialog");
    const shapes=await popup.locator(".kind-option").evaluateAll(nodes=>nodes.map(node=>{
      const r=node.getBoundingClientRect();
      return {left:r.left,right:r.right,top:r.top,bottom:r.bottom,height:r.height};
    }));
    assert.equal(shapes.length,2);
    assert.ok(shapes.every(r=>r.left>=0&&r.right<=width&&r.height>=65),JSON.stringify(shapes));
    if(width===320)assert.ok(shapes[1].top>=shapes[0].bottom,JSON.stringify(shapes));
    await popup.getByLabel("Название товара").fill("  Game key  ");
    await popup.getByRole("button",{name:"Создать товар"}).click();
    await started;
    assert.equal(await popup.getAttribute("data-pending"),"true");
    assert.equal(await popup.getByRole("button",{name:"Отмена"}).isDisabled(),true);
    await page.keyboard.press("Escape");
    assert.equal(await popup.isVisible(),true);
    // A programmatic route activation must not silently dismiss a pending modal.
    await page.evaluate(()=>document.querySelector(".bottom-nav .nav-item").click());
    await page.getByText("Дождитесь завершения операции.",{exact:true}).waitFor();
    assert.equal(await popup.isVisible(),true);
    assert.equal(posts,1);
    release();release=null;
    await page.locator(".product-head h1").getByText("Game key").waitFor();
    assert.equal(posts,1);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
  }finally{release?.();await page.close();}
});

test(`mobile catalog cannot leave or repeat a pending bulk pause at ${width}px`,async()=>{
  const page=await pageWithSDK({viewport:{width,height:760}});
  await page.route("https://telegram.org/js/telegram-web-app.js",route=>
    route.fulfill({status:200,contentType:"application/javascript",
      body:sdk.replace('initData:""','initData:"signed-test-data"')}));
  let writes=0,release,signal;
  const started=new Promise(resolve=>{signal=resolve;});
  const product={id:11,name:"Game key",kind:"account",enabled:true,available:4,
    low_stock:1,created_at:"2026-10-20",revision:"a".repeat(64),active_listings:1};
  await page.route("**/api/**",async route=>{
    const req=route.request(),p=new URL(req.url()).pathname;
    if(p==="/api/shops/1/products/bulk"&&req.method()==="POST"){
      writes++;
      assert.equal(req.postDataJSON().action,"pause");
      await new Promise(resolve=>{release=resolve;signal();});
      product.enabled=false;product.revision="b".repeat(64);
      return route.fulfill({status:200,contentType:"application/json",
        body:'{"updated":1,"deleted_stock":0}'});
    }
    const data={
      "/api/session":{selected_shop:1,user:{id:123,name:"Продавец"},
        shops:[{id:1,name:"Магазин",enabled:true,role:"owner"}],can_register:false},
      "/api/shops/1/overview":{products:1,available:4,waiting:0,paused:false,last_poll:"Проверено"},
      "/api/shops/1/products":{products:[product]}
    }[p];
    return route.fulfill({status:data?200:404,contentType:"application/json",
      body:JSON.stringify(data||{error:"Unexpected request"})});
  });
  try{
    await page.goto(base);
    await page.locator(".overview-health").waitFor();
    await page.locator(".bottom-nav").getByRole("button",{name:"Товары",exact:true}).click();
    await page.locator(".catalog-page").waitFor();
    await page.getByRole("button",{name:"Выбрать",exact:true}).click();
    await page.getByRole("checkbox",{name:"Выбрать Game key"}).check();
    await page.getByRole("button",{name:"На паузу"}).click();
    await page.getByRole("dialog").getByRole("button",{name:"Приостановить"}).click();
    await started;
    assert.equal(await page.locator(".catalog-bulk").getAttribute("aria-busy"),"true");
    assert.equal(await page.getByRole("button",{name:"Включить"}).isDisabled(),true);
    assert.equal(await page.getByRole("button",{name:"Архивировать"}).isDisabled(),true);
    assert.equal(await page.getByRole("checkbox",{name:"Выбрать Game key"}).isDisabled(),true);
    await page.locator(".bottom-nav").getByRole("button",{name:"Обзор",exact:true}).click();
    await page.getByText("Дождитесь завершения операции.",{exact:true}).waitFor();
    assert.equal(await page.locator(".catalog-page").count(),1);
    assert.equal(writes,1);
    release();release=null;
    await page.getByText("Обновлено товаров: 1",{exact:true}).waitFor();
    await page.locator(".product-row").getByText("Выдача отключена").waitFor();
    assert.equal(await page.locator(".catalog-bulk").isVisible(),false);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    await page.locator(".bottom-nav").getByRole("button",{name:"Обзор",exact:true}).click();
    await page.locator(".overview-health").waitFor();
    assert.equal(writes,1);
  }finally{release?.();await page.close();}
});
}
