const test=require("node:test");
const assert=require("node:assert/strict");
const fs=require("node:fs");
const path=require("node:path");
const http=require("node:http");
const {chromium}=require("playwright");

const root=path.resolve(__dirname,"../../shopbot/miniapp/static");
let browser,server,origin;
const sockets=new Set();
test.before(async()=>{
  server=http.createServer((req,res)=>{
    const uri=new URL(req.url,"http://localhost");
    const name=uri.pathname==="/"?"index.html":uri.pathname.slice(8);
    if(uri.pathname!=="/"&&(!uri.pathname.startsWith("/assets/")||!/^[a-z0-9.-]+$/.test(name))){
      res.writeHead(404);res.end();return;
    }
    const filename=path.join(root,name);
    if(!fs.existsSync(filename)){res.writeHead(404);res.end();return;}
    res.writeHead(200,{"Content-Type":name.endsWith(".js")?"application/javascript":
      name.endsWith(".css")?"text/css":name.endsWith(".svg")?"image/svg+xml":
      name.endsWith(".png")?"image/png":"text/html; charset=utf-8"});
    const bytes=fs.readFileSync(filename);
    res.end(name==="index.html"?bytes.toString().replaceAll("__ASSET_VERSION__","finance-test"):bytes);
  });
  server.on("connection",socket=>{sockets.add(socket);socket.on("close",()=>sockets.delete(socket));});
  await new Promise(resolve=>server.listen(0,"127.0.0.1",resolve));
  origin="http://127.0.0.1:"+server.address().port;
  browser=await chromium.launch({headless:true});
});
test.after(async()=>{
  await browser?.close();sockets.forEach(socket=>socket.destroy());
  await new Promise(resolve=>server.close(resolve));
});

async function setup(width,role="owner",seeded=false,productResults=null){
  const page=await browser.newPage({viewport:{width,height:840},isMobile:width<600,hasTouch:width<600});
  const errors=[],calls=[];
  page.on("pageerror",error=>errors.push(error.message));
  await page.route("https://telegram.org/js/telegram-web-app.js",route=>
    route.fulfill({status:200,contentType:"application/javascript",body:
      'window.Telegram={WebApp:{initData:"test",ready(){},expand(){},BackButton:{hide(){},show(){},onClick(){}},disableClosingConfirmation(){},enableClosingConfirmation(){}}};'}));
  const product={id:10,name:"Rockstar",kind:"account",enabled:true,available:2,low_stock:1};
  const rows=[],batches=[],extras=[];
  const activeRows=()=>rows.filter(row=>!row.deleted &&
    !rows.some(original=>original.id===row.reversal_of && original.deleted));
  const walletRecords=seeded?[{transaction_id:"refund-review",operation:"REFUND",direction:"OUT",status:"CONFIRMED",
    value_cents:1200,fee_cents:0,created_at:"2026-10-20T12:00:00Z",completed_at:"2026-10-20T12:01:00Z"}]:[];
  let walletMatch=null;
  let policy={revision:0,mode:"combined",fixed_cost_cents:0};
  await page.route("**/api/**",async route=>{
    const req=route.request();
    const url=new URL(req.url());
    const endpoint=url.pathname.replace(/^\/api\/shops\/1/,"");
    const method=req.method();
    let body={};
    try{body=req.postDataJSON()||{};}catch{}
    calls.push({endpoint,method,body});
    const send=(data,status=200)=>route.fulfill({status,contentType:"application/json",body:JSON.stringify(data)});
    if(endpoint==="/api/session")return send({selected_shop:1,user:{id:123,name:"Продавец"},shops:[{id:1,name:"Elysium",enabled:true,role}],can_register:false});
    if(endpoint==="/overview")return send({products:1,available:2,waiting:0,paused:false,last_poll:"ok",last_error:""});
    if(endpoint===""&&method==="GET")return send({id:1,name:"Elysium",enabled:true,role,last_poll:"ok",last_error:""});
    if(endpoint==="/orders")return send({orders:[{id:"safe-deal",buyer:"Buyer",amount:90,
      item_name:"Rockstar",market_status:"SENT",created_at:"2026-10-20T12:00:00Z"}],next_offset:null});
    if(endpoint==="/orders/safe-deal")return send({id:"safe-deal",buyer:"Buyer",amount:90,
      item_name:"Rockstar",state:"delivered",market_status:"SENT",updated_at:"2026-10-20T12:00:00Z"});
    if(endpoint.startsWith("/finance/orders/safe-deal/deliveries")){
      if(method==="POST"&&!extras.some(row=>row.key===body.idempotency_key))extras.push({
        id:extras.length+1,kind:body.kind,quantity:body.quantity,unit_cost_cents:body.unit_cost_cents,
        returned_quantity:0,revision:1,note:body.note,key:body.idempotency_key});
      if(method==="PUT"){
        const row=extras.find(row=>row.id===Number(endpoint.split("/").at(-2)));
        row.returned_quantity=body.quantity;row.revision++;
      }
      const total=extras.reduce((sum,row)=>sum+(row.quantity-row.returned_quantity)*row.unit_cost_cents,0);
      return send({base:[{stock_kind:"main",cost_cents:400,returned:0,return_revision:0}],
        entries:extras,extra_cost_cents:total,total_cost_cents:400+total});
    }
    if(endpoint==="/products")return send({products:[product]});
    if(endpoint==="/products/10")return send({...product,listings:[],revision:"product-v1",schema:[],template:""});
    if(endpoint==="/finance/overview")return send({expenses_cents:activeRows().reduce((sum,row)=>sum+(row.kind==="expense"?row.amount_cents:row.kind==="reversal"?-row.amount_cents:0),0),revenue_cents:null,profit_cents:null});
    if(endpoint==="/finance/dashboard"){
      const days=Number(url.searchParams.get("days")||30);
      const end=new Date(),daily=Array.from({length:days},(_,i)=>{
        const date=new Date(end);date.setUTCDate(date.getUTCDate()-days+1+i);
        return {day:date.toISOString().slice(0,10),
          expenses_cents:seeded?(i===days-2?-8000:i%4===0?12500+(i%5)*3500:0):activeRows().reduce((sum,row)=>sum+(row.kind==="expense"?row.amount_cents:-row.amount_cents),0)*(i===days-1?1:0),
          cost_cents:seeded?23000+(i%7)*4200:100,unpriced_count:seeded&&i===days-1?2:0,
          net_receipts_cents:seeded?80000:0,
          profit_cents:seeded?80000-(23000+(i%7)*4200)-(i===days-2?-8000:i%4===0?12500+(i%5)*3500:0):null};
      });
      const expenses=daily.reduce((sum,row)=>sum+row.expenses_cents,0);
      return send({days,start:daily[0].day,end:daily.at(-1).day,timezone:"UTC",
        expenses_cents:expenses,
        cost_cents:daily.reduce((sum,row)=>sum+row.cost_cents,0),estimated_cost_cents:seeded?14000:0,
        delivery_count:seeded?57:1,unpriced_count:seeded?2:0,
        categories:seeded?[{category:"advertising",cents:Math.round(expenses*.6)},
          {category:"subscriptions",cents:Math.round(expenses*.3)},
          {category:"services",cents:expenses-Math.round(expenses*.6)-Math.round(expenses*.3)}]:[],
        daily,revenue_cents:null,profit_cents:seeded?daily.reduce((sum,row)=>sum+row.profit_cents,0):null,
        profit:{status:seeded?"preliminary":"incomplete",sales_count:seeded?57:0,calculated_sales_count:seeded?57:0,
          net_receipts_cents:seeded?days*80000:0,refunds_cents:0,promotion_cents:0,
          profit_cents:seeded?daily.reduce((sum,row)=>sum+row.profit_cents,0):null,
          known_profit_cents:seeded?daily.reduce((sum,row)=>sum+row.profit_cents,0):null,
          issues:seeded?{estimated_costs:3}:{},
          products:productResults??(seeded?[{product_id:10,name:"Rockstar",sales_count:57,net_receipts_cents:days*80000,
            cost_cents:daily.reduce((sum,row)=>sum+row.cost_cents,0),refunds_cents:0,
            known_profit_cents:days*80000-daily.reduce((sum,row)=>sum+row.cost_cents,0),missing_cost_count:0}]:[])},
        history_complete:false});
    }
    if(endpoint==="/finance/operations")return send({operations:activeRows().slice().reverse()});
    if(endpoint==="/finance/playerok/transactions"){
      if(url.searchParams.get("cursor")==="wallet-page-2")return send({transactions:[
        {id:"txn-second",operation:"REFUND",status:"ROLLED_BACK",direction:"OUT",
          value_cents:null,fee_cents:null,created_at:"2026-10-20T12:00:00Z",
          completed_at:null,settlement_verified:false}],
        next_cursor:null,reconciliation:"not_imported"});
      return send({transactions:[{id:"txn-first",operation:"SELL",status:"CONFIRMED",
        direction:"IN",value_cents:12525,fee_cents:505,
        created_at:"2026-10-20T09:00:00Z",completed_at:"2026-10-20T09:01:00Z",
        settlement_verified:false}],
        next_cursor:"wallet-page-2",reconciliation:"not_imported"});
    }
    if(endpoint==="/finance/wallet/report")return send({
      observed_count:walletRecords.length,confirmed_count:walletRecords.length,
      matched_count:walletMatch?1:0,rolled_back_count:0,pending_count:0,failed_count:0,
      confirmed_matched_sale_count:walletMatch?1:0,
      confirmed_matched_wallet_value_cents:walletMatch?12345:0,
      confirmed_refund_event_count:0,observed_refund_value_cents:0,
      needs_amount_review:0,revenue_cents:null,profit_cents:null,
      refunds_matched_to_deals:false,history_complete:false,
      state:{checkpoint:"",last_checked_at:null}
    });
    if(endpoint==="/finance/wallet/observations")return send({
      entries:walletRecords.map(item=>({...item,matched_deal_id:walletMatch})),
      total:walletRecords.length,limit:50,offset:0,
      state:{checkpoint:"",last_checked_at:walletRecords.length?"2026-10-20T09:00:00Z":null,
        reconciliation:"observations_only",history_complete:false}
    });
    if(endpoint==="/finance/wallet/sync"&&method==="POST"){
      const added=walletRecords.length===0?1:0;
      if(added)walletRecords.push({
        transaction_id:"wallet-1",operation:"SELL",direction:"IN",
        status:"CONFIRMED",value_cents:12345,fee_cents:567,
        created_at:"2026-10-20T09:00:00Z",completed_at:"2026-10-20T09:01:00Z",
        observed_at:"2026-10-20T09:02:00Z"
      });
      return send({received:1,new_observations:added,next_cursor:null,has_more:false,
        reconciliation:"observations_only",history_complete:false});
    }
    if(endpoint==="/finance/wallet/match"&&method==="POST"){
      if(body.deal_id!=="test-deal")return send({error:"Неизвестная сделка."},400);
      walletMatch="test-deal";
      return send({verified:true,deal_id:"test-deal",transaction_id:"wallet-1"});
    }
    if(endpoint==="/finance/wallet/match-cost"&&method==="POST"){
      const row=walletRecords.find(item=>item.transaction_id===body.transaction_id);
      row.cost_match={kind:body.kind,target:body.target,source:"owner_confirmed"};
      return send(row.cost_match);
    }
    if(endpoint==="/finance/wallet/unmatch-cost"&&method==="POST"){
      walletRecords.find(item=>item.transaction_id===body.transaction_id).cost_match=null;
      return send({removed:true});
    }
    if(endpoint==="/finance/promotions")return send({total:2,payment_verified:false,
      reconciliation:"awaiting_playerok_payment_evidence",
      by_state:{succeeded:{count:1,tariff_cents:350},
        uncertain:{count:1,tariff_cents:700},
        reserved:{count:0,tariff_cents:0},failed:{count:0,tariff_cents:0}},
      entries:[{id:14,listing_name:"Тестовый лот",state:"succeeded",tariff_cents:350,
        created_at:"2026-10-20T10:00:00Z"},
        {id:15,listing_name:"Неизвестный результат",state:"uncertain",tariff_cents:700,
          created_at:"2026-10-20T11:00:00Z"}]});
    if(endpoint==="/finance/deliveries")return send({total:1,history_complete:false,
      scope:"captured_deliveries_only",
      by_source:{batch:{count:1,cents:100},fixed:{count:0,cents:0},
        estimated:{count:0,cents:0},unknown:{count:0,cents:0}},
      entries:[{deal_id:"safe-deal",stock_kind:"main",cost_cents:100,source:"batch",
        captured_at:"2026-10-20T10:00:00Z",product_name:"Rockstar"}]});
    if(endpoint==="/finance/expenses"&&method==="POST"){
      const existing=rows.find(row=>row.idempotency_key===body.idempotency_key);
      if(existing)return send(existing,201);
      const result={...body,id:rows.length+1,kind:"expense",source:"manual",status:"confirmed",occurred_at:"2026-10-19T12:00:00Z"};
      rows.push(result);return send(result,201);
    }
    if(endpoint.startsWith("/finance/expenses/")&&method==="DELETE"){
      const id=Number(endpoint.split("/")[3]);
      const row=rows.find(row=>row.id===id);
      if(!row)return send({error:"Финансовая операция не найдена."},400);
      row.deleted=true;
      return send({deleted:true,operation_id:id});
    }
    if(endpoint.startsWith("/finance/expenses/")&&endpoint.endsWith("/reverse")){
      const id=Number(endpoint.split("/")[3]);const old=rows.find(row=>row.id===id);
      const reversal={...old,id:rows.length+1,kind:"reversal",reversal_of:id};
      rows.push(reversal);return send(reversal);
    }
    if(endpoint==="/finance/products/10/cost"&&method==="GET")
      return send({product_id:10,stock_kind:url.searchParams.get("stock_kind"),...policy});
    if(endpoint==="/finance/products/10/cost"&&method==="PUT"){
      policy={revision:policy.revision+1,mode:body.mode,fixed_cost_cents:body.fixed_cost_cents};
      return send({product_id:10,stock_kind:body.stock_kind,...policy});
    }
    if(endpoint==="/finance/batches"&&method==="GET")return send({batches});
    if(endpoint==="/finance/batches"&&method==="POST"){
      const value={...body,id:batches.length+1,remaining:body.quantity,assigned_count:0};
      batches.push(value);return send(value,201);
    }
    if(endpoint.startsWith("/finance/batches/")&&endpoint.endsWith("/assign")){
      const id=Number(endpoint.split("/")[3]),batch=batches.find(row=>row.id===id);
      batch.assigned_count+=body.unit_ids.length;
      batch.remaining=batch.quantity-batch.assigned_count;
      return send(batch);
    }
    if(endpoint==="/finance/products/10/assignable-units"){
      const offset=Number(url.searchParams.get("offset")||0);
      const available=[101,102].filter((_,i)=>!batches.some(batch=>batch.assigned_count>i));
      return send({units:available.slice(offset,offset+20).map(id=>({id})),
        total:available.length,offset,next_offset:null});
    }
    if(endpoint==="/products/10/stock")return send({units:[{id:101},{id:102}],total:2});
    if(endpoint==="/products/10/bonus/stock")return send({units:[{id:201}],total:1});
    return send({error:"Unexpected "+endpoint},404);
  });
  await page.goto(origin);
  return {page,errors,calls,rows,batches};
}

async function openFinanceDetails(page){
  const details=page.locator(".finance-reconciliation");
  await details.waitFor();
  if(!await details.evaluate(node=>node.open))await page.locator(".finance-reconciliation > summary").click();
}

for(const width of [390,1280]){
  test("owner can add/delete expense and configure costing at "+width+"px",async()=>{
    const {page,errors,calls,rows}=await setup(width);
    const trigger=page.getByRole("button",{name:"Финансовый учёт",exact:true});
    if(width<600){
      await page.getByRole("button",{name:"Обзор",exact:true}).click();
      await page.getByRole("button",{name:"Финансовый учёт"}).click();
    }else await trigger.click();
    await page.getByRole("heading",{name:"Финансовый учёт"}).waitFor();
    await page.getByRole("heading",{name:"Обзор финансов"}).waitFor();
    await page.getByRole("button",{name:"Добавить расход"}).click();
    const modal=page.locator("dialog[open]");
    await modal.getByLabel("Сумма, ₽").fill("120,25");
    await modal.getByLabel("Комментарий").fill("Тестовый расход");
    await modal.getByRole("button",{name:"Сохранить расход"}).click();
    await page.locator(".finance-breakdown .finance-cost-row strong").getByText("120,25", {exact:false}).waitFor();
    assert.equal(rows[0].amount_cents,12025);
    assert.ok(calls.find(x=>x.endpoint==="/finance/expenses"&&x.body.idempotency_key));
    await page.getByRole("button",{name:"Расходы и журнал",exact:true}).click();
    const remove=page.getByRole("button",{name:"Удалить расход",exact:true});
    await remove.click();
    await page.locator("dialog[open]").getByRole("button",{name:"Отмена",exact:true}).click();
    assert.ok(!calls.some(x=>x.method==="DELETE"));
    assert.ok(!rows[0].deleted);
    let failDelete=true;
    await page.route("**/finance/expenses/1",route=>{
      if(route.request().method()==="DELETE"&&failDelete){
        failDelete=false;
        return route.fulfill({status:500,contentType:"application/json",
          body:JSON.stringify({error:"Не удалось удалить расход"})});
      }
      return route.fallback();
    });
    await remove.click();
    await page.locator("dialog[open]").getByRole("button",{name:"Удалить",exact:true}).click();
    await page.locator("#toast").getByText("Не удалось удалить расход",{exact:false}).waitFor();
    assert.ok(!rows[0].deleted);
    await remove.click();
    await page.locator("dialog[open]").getByRole("button",{name:"Удалить",exact:true}).click();
    await page.getByText("Записей пока нет",{exact:true}).waitFor();
    assert.ok(rows[0].deleted);
    assert.ok(calls.some(x=>x.endpoint==="/finance/expenses/1"&&x.method==="DELETE"));
    assert.equal(await page.locator(".finance-entry").count(),0);
    await page.getByLabel("Раздел финансов").getByRole("button",{name:"Обзор",exact:true}).click();
    await page.getByRole("heading",{name:"Обзор финансов"}).waitFor();
    assert.equal(await page.getByText("120,25",{exact:false}).count(),0);
    assert.equal(await page.getByRole("button",{name:"Себестоимость и закупки"}).count(),0);
    await page.getByRole("button",{name:width<600?"Товары":"Товары и склад",exact:true}).click();
    await page.locator(".product-row").filter({hasText:"Rockstar"}).click();
    await page.locator(".product-action").filter({hasText:"Себестоимость"}).click();
    await page.getByRole("button",{name:"Сохранить себестоимость"}).waitFor();
    assert.equal(await page.getByLabel("Цена одной единицы, ₽").inputValue(),"0.00");
    await page.getByLabel("Цена одной единицы, ₽").fill("23.45");
    await page.getByRole("button",{name:"Сохранить себестоимость"}).click();
    assert.equal(calls.find(x=>x.endpoint==="/finance/products/10/cost"&&x.method==="PUT").body.fixed_cost_cents,2345);
    await page.getByRole("button",{name:"Новая закупка"}).click();
    const batchModal=page.locator("dialog[open]");
    await batchModal.getByLabel("Название").fill("Новая партия");
    await batchModal.getByLabel("Количество единиц").fill("2");
    await batchModal.getByLabel("Стоимость всей партии, ₽").fill("9.99");
    await batchModal.getByRole("button",{name:"Создать партию"}).click();
    await page.getByText("Новая партия").waitFor();
    assert.equal(calls.find(x=>x.endpoint==="/finance/batches"&&x.method==="POST").body.total_cents,999);
    assert.ok(calls.find(x=>x.endpoint==="/finance/batches"&&x.method==="POST").body.idempotency_key);
    await page.getByRole("button",{name:"Назначить единицы"}).click();
    const unitModal=page.locator("dialog[open]");
    await unitModal.getByText("Единица №101").click();
    const assignmentResponse=page.waitForResponse(response=>
      new URL(response.url()).pathname.endsWith("/finance/batches/1/assign")&&
      response.request().method()==="POST");
    await unitModal.getByRole("button",{name:"Привязать себестоимость"}).click();
    await assignmentResponse;
    assert.deepEqual(calls.find(x=>x.endpoint==="/finance/batches/1/assign").body.unit_ids,[101]);
    await unitModal.waitFor({state:"hidden"});
    if(width<600)await page.getByRole("button",{name:"Обзор",exact:true}).click();
    await page.getByRole("button",{name:"Финансовый учёт",exact:width>=600}).click();
    await page.getByRole("heading",{name:"Обзор финансов"}).waitFor();
    await page.locator(".finance-more > summary").click();
    await page.getByRole("button",{name:"Выданные товары"}).click();
    await page.getByText("safe-deal").waitFor();
    await page.getByText("История до включения автоматического учёта неполная",{exact:false}).waitFor();
    assert.ok(calls.some(x=>x.endpoint==="/finance/deliveries"));
    await page.locator(".finance-more > summary").click();
    await page.getByRole("navigation",{name:"Раздел финансов"}).getByRole("button",{name:"Продвижение",exact:true}).click();
    await page.getByRole("heading",{name:"Поднятие и продвижение"}).waitFor();
    await page.getByText("Тестовый лот").waitFor();
    await page.getByText("Тарифы из этой истории повторно не вычитаются.",{exact:false}).waitFor();
    assert.ok(calls.some(x=>x.endpoint==="/finance/promotions"));
    await page.locator(".finance-more > summary").click();
    await page.getByRole("button",{name:"Транзакции Playerok"}).click();
    await page.getByRole("heading",{name:"Операции кошелька Playerok"}).waitFor();
    await page.getByText("txn-first").waitFor();
    await page.getByText("Комиссия операции",{exact:false}).waitFor();
    await page.getByRole("button",{name:"Следующие"}).click();
    await page.getByText("txn-second").waitFor();
    await page.getByText("Сумма не определена").waitFor();
    await page.getByRole("button",{name:"Предыдущие"}).click();
    await page.getByText("txn-first").waitFor();
    assert.ok(calls.filter(x=>x.endpoint==="/finance/playerok/transactions").length>=3);
    await page.locator(".finance-more > summary").click();
    await page.getByRole("button",{name:"Сверка",exact:true}).click();
    await page.getByRole("heading",{name:"Сверка кошелька и сделок"}).waitFor();
    await page.getByText("Сделки и транзакции проверяются автоматически",{exact:false})
      .waitFor();
    assert.ok(calls.some(x=>x.endpoint==="/finance/wallet/report"));

    await page.getByRole("button",{name:"Проверить транзакции Playerok"}).click();
    await page.getByText("Транзакция wallet-1").waitFor();
    await page.getByLabel("ID сделки").fill("test-deal");
    await page.getByRole("button",{name:"Проверить связь со сделкой"}).click();
    await page.getByText("Сверена со сделкой test-deal").waitFor();
    assert.ok(calls.find(x=>x.endpoint==="/finance/wallet/sync"&&x.method==="POST"));
    assert.deepEqual(calls.find(x=>x.endpoint==="/finance/wallet/match").body,
      {deal_id:"test-deal"});
    assert.deepEqual(errors,[]);
    await page.close();
  });
}

for(const width of [320,390,1280]){
for(const knownProfit of [20800,0,-1000,null]){
  test(`known profit ${knownProfit} stays visible with pending sales at ${width}px`,async()=>{
    const {page,errors}=await setup(width);
    const count=knownProfit===null?0:3;
    await page.route("**/api/shops/1/finance/dashboard?**",route=>{
      const days=Number(new URL(route.request().url()).searchParams.get("days"));
      const daily=Array.from({length:days},(_,i)=>{
        const date=new Date();date.setUTCDate(date.getUTCDate()-days+1+i);
        return {day:date.toISOString().slice(0,10),expenses_cents:0,cost_cents:0,
          unpriced_count:0,profit_cents:null,
          known_profit_cents:knownProfit===null?null:i===days-1?knownProfit:0};
      });
      return route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({
        days,start:daily[0].day,end:daily.at(-1).day,daily,categories:[],expenses_cents:0,
        cost_cents:0,estimated_cost_cents:0,delivery_count:14,unpriced_count:0,profit_cents:null,
        profit:{profit_cents:null,known_profit_cents:knownProfit,status:"incomplete",
          sales_count:14,calculated_sales_count:count,net_receipts_cents:null,refunds_cents:0,
          promotion_cents:0,issues:{unconfirmed_receipts:14-count},products:[]}})});
    });
    try{
      const navigation=page.locator(width<700?".bottom-nav":".sidebar");
      if(width<700)await page.locator(".overview-shortcuts .shop-action").filter({hasText:"Финансовый учёт"}).click();
      else await navigation.getByRole("button",{name:"Финансовый учёт",exact:true}).click();
      const metric=page.locator(".finance-metric").filter({hasText:"Расчётная прибыль"});
      const value=knownProfit===null?"—":new Intl.NumberFormat("ru-RU",{style:"currency",currency:"RUB",maximumFractionDigits:2}).format(knownProfit/100);
      await metric.locator("strong").filter({hasText:value}).waitFor();
      if(knownProfit===null){
        assert.match(await metric.innerText(),/Ожидают подтверждения завершения продажи: 14/);
      }else{
        assert.match(await metric.innerText(),/Известная часть · учтено продаж: 3 из 14/);
        assert.equal(await metric.evaluate(el=>el.classList.contains("finance-metric-pending")),false);
        assert.equal(await page.locator(".finance-chart-total").innerText(),"За период: "+value);
        assert.ok(await page.getByText("Известная часть · по учтённым продажам",{exact:false}).isVisible());
        if(knownProfit!==0)assert.equal(await page.locator(".finance-chart-point.profit").count(),1);
        else {await page.getByRole("combobox",{name:"Показатель графика"}).selectOption("profit");assert.match(await page.locator(".finance-chart-empty").innerText(),/За выбранный период нет ненулевых значений/);}
      }
      await openFinanceDetails(page);
      assert.match(await page.locator(".finance-profit-issues").innerText(),new RegExp("Продажи без подтверждённого завершения Playerok: "+(14-count)));
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
      if(process.env.FINANCE_PARTIAL_SCREENSHOT&&knownProfit===20800){
        await page.screenshot({path:process.env.FINANCE_PARTIAL_SCREENSHOT+"-"+width+".png",fullPage:true});
      }
      assert.deepEqual(errors,[]);
    }finally{await page.close();}
  });
}
}

for(const width of [390,1280]){
  test("buyer-confirmed sales appear on both dates while wallet transactions process at "+width+"px",async()=>{
    const {page,errors}=await setup(width);
    const dates=["2026-10-20","2026-10-21"];
    await page.route("**/api/shops/1/finance/dashboard?**",route=>{
      const daily=Array.from({length:7},(_,i)=>{
        const day="2026-10-"+String(16+i).padStart(2,"0"),sold=dates.includes(day);
        return {day,expenses_cents:0,cost_cents:sold?2000:0,unpriced_count:0,
          profit_cents:sold?5200:0,known_profit_cents:sold?5200:0,
          pending_receipts_cents:sold?7200:0};
      });
      return route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({
        days:7,start:daily[0].day,end:daily.at(-1).day,daily,categories:[],expenses_cents:0,
        cost_cents:4000,delivery_count:2,unpriced_count:0,estimated_cost_cents:0,profit_cents:10400,
        profit:{profit_cents:10400,known_profit_cents:10400,status:"preliminary",sales_count:2,
          calculated_sales_count:2,net_sales_cents:14400,net_receipts_cents:14400,pending_receipts_cents:14400,
          refunds_cents:0,promotion_cents:0,issues:{},products:[]}})});
    });
    await page.route("**/api/shops/1/finance/wallet/observations?**",route=>route.fulfill({status:200,
      contentType:"application/json",body:JSON.stringify({entries:dates.map((day,i)=>({
        transaction_id:"processing-"+i,matched_deal_id:"sale-"+i,operation:"SELL",direction:"IN",
        value_cents:7200,fee_cents:1800,status:"PROCESSING",completed_at:null,
        deal_status:"CONFIRMED",deal_confirmed_at:day+"T13:00:00Z"})),total:2,
        state:{checkpoint:"",last_checked_at:"2026-10-22T00:00:00Z"}})}));
    try{
      if(width<700)await page.locator(".overview-shortcuts .shop-action").filter({hasText:"Финансовый учёт"}).click();
      else await page.locator(".sidebar").getByRole("button",{name:"Финансовый учёт",exact:true}).click();
      await page.locator(".finance-metric").filter({hasText:"Расчётная прибыль"}).locator("strong").filter({hasText:"104,00"}).waitFor();
      await openFinanceDetails(page);
      await page.locator(".finance-profit-facts").getByText("В обработке кошелька",{exact:false}).waitFor();
      assert.equal(await page.locator(".finance-chart-point.profit").count(),2);
      const dayPicker=page.getByRole("slider",{name:"День на графике"});
      for(const [index,label] of [["4","20"],["5","21"]]){
        await dayPicker.fill(index);
        assert.match(await page.locator(".finance-chart-detail").innerText(),new RegExp(label+".*52,00","s"));
      }
      await page.locator(".finance-more > summary").click();
      await page.getByRole("button",{name:"Сверка",exact:true}).click();
      await page.getByText("Продажа завершена:",{exact:false}).first().waitFor();
      assert.equal(await page.getByText("Продажа завершена:",{exact:false}).count(),2);
      assert.equal(await page.getByText("В обработке",{exact:true}).count(),2);
      assert.equal(await page.getByText("Транзакция кошелька ещё не завершена",{exact:false}).count(),2);
      assert.deepEqual(errors,[]);
    }finally{await page.close();}
  });

  test("reconciliation refreshes already linked pending receipts at "+width+"px",async()=>{
    const {page,errors}=await setup(width);
    let pending=11,checks=0;
    await page.route("**/api/shops/1/finance/wallet/reconcile",route=>{
      assert.equal(route.request().method(),"POST");
      const checked=Math.min(10,pending);
      pending-=checked;checks++;
      return route.fulfill({status:200,contentType:"application/json",
        body:JSON.stringify({checked,matched:checked,failed:0,remaining:pending})});
    });
    await page.route("**/api/shops/1/finance/dashboard?**",route=>{
      const days=Number(new URL(route.request().url()).searchParams.get("days"));
      const known=20800+(11-pending)*7000,profit=pending?null:known;
      const daily=Array.from({length:days},(_,i)=>{
        const date=new Date();date.setUTCDate(date.getUTCDate()-days+1+i);
        return {day:date.toISOString().slice(0,10),expenses_cents:0,cost_cents:0,
          unpriced_count:0,profit_cents:pending?null:i===days-1?known:0,
          known_profit_cents:i===days-1?known:0};
      });
      return route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({
        days,start:daily[0].day,end:daily.at(-1).day,daily,categories:[],expenses_cents:0,
        cost_cents:0,delivery_count:14,unpriced_count:0,estimated_cost_cents:0,profit_cents:profit,
        profit:{profit_cents:profit,known_profit_cents:known,status:pending?"incomplete":"preliminary",
          sales_count:14,calculated_sales_count:14-pending,net_receipts_cents:profit,
          refunds_cents:0,promotion_cents:0,issues:pending?{unconfirmed_receipts:pending}:{},products:[]}})});
    });
    try{
      if(width<700)await page.locator(".overview-shortcuts .shop-action").filter({hasText:"Финансовый учёт"}).click();
      else await page.locator(".sidebar").getByRole("button",{name:"Финансовый учёт",exact:true}).click();
      const metric=page.locator(".finance-metric").filter({hasText:"Расчётная прибыль"});
      await metric.locator("strong").filter({hasText:"208,00"}).waitFor();
      await openFinanceDetails(page);
      await page.getByRole("button",{name:"Сверить продажи",exact:true}).click();
      await metric.locator("strong").filter({hasText:"908,00"}).waitFor();
      assert.match(await metric.innerText(),/13 из 14/);
      await openFinanceDetails(page);
      await page.getByRole("button",{name:"Сверить продажи",exact:true}).click();
      await metric.locator("strong").filter({hasText:"978,00"}).waitFor();
      assert.equal(checks,2);
      assert.equal(await page.locator(".finance-profit-issues").count(),0);
      assert.deepEqual(errors,[]);
    }finally{await page.close();}
  });

  test("saving product cost makes past sale profit visible at "+width+"px",async()=>{
    const {page,errors}=await setup(width);
    let saved=false;
    await page.route("**/api/shops/1/finance/products/10/cost*",route=>{
      const request=route.request(),method=request.method();
      if(method==="PUT"){
        assert.equal(request.postDataJSON().fixed_cost_cents,2000);
        saved=true;
      }
      return route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({
        product_id:10,stock_kind:"main",mode:"combined",revision:saved?1:0,
        fixed_cost_cents:saved?2000:0,...(method==="PUT"?{updated_deliveries:1}:{})})});
    });
    await page.route("**/api/shops/1/finance/dashboard?**",route=>{
      const days=Number(new URL(route.request().url()).searchParams.get("days"));
      const daily=Array.from({length:days},(_,i)=>{
        const date=new Date();date.setUTCDate(date.getUTCDate()-days+1+i);
        return {day:date.toISOString().slice(0,10),expenses_cents:0,
          cost_cents:saved&&i===days-1?2000:0,unpriced_count:!saved&&i===days-1?1:0,
          profit_cents:saved?(i===days-1?5200:0):null};
      });
      return route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({
        days,start:daily[0].day,end:daily.at(-1).day,daily,categories:[],expenses_cents:0,
        cost_cents:saved?2000:0,estimated_cost_cents:0,delivery_count:1,unpriced_count:saved?0:1,
        profit_cents:saved?5200:null,profit:{profit_cents:saved?5200:null,
          known_profit_cents:saved?5200:null,status:saved?"preliminary":"incomplete",
          sales_count:1,calculated_sales_count:saved?1:0,net_receipts_cents:7200,
          refunds_cents:0,promotion_cents:0,issues:saved?{}:{missing_costs:1},products:[]}})});
    });
    const openFinance=()=>width<600
      ?page.locator(".overview-shortcuts .shop-action").filter({hasText:"Финансовый учёт"}).click()
      :page.locator(".sidebar").getByRole("button",{name:"Финансовый учёт",exact:true}).click();
    try{
      await openFinance();
      await page.getByText("Нужна себестоимость прошлых выдач: 1",{exact:true}).waitFor();
      await page.getByRole("button",{name:width<600?"Товары":"Товары и склад",exact:true}).click();
      await page.locator(".product-row").filter({hasText:"Rockstar"}).click();
      await page.locator(".product-action").filter({hasText:"Себестоимость"}).click();
      await page.getByLabel("Цена одной единицы, ₽").fill("20");
      await page.getByRole("button",{name:"Сохранить себестоимость",exact:true}).click();
      await page.locator("#toast").getByText("Себестоимость сохранена. Уточнено прошлых выдач: 1",{exact:true}).waitFor();
      if(width<600){
        await page.locator(".bottom-nav").getByRole("button",{name:"Обзор",exact:true}).click();
      }
      await openFinance();
      const metric=page.locator(".finance-metric").filter({hasText:"Расчётная прибыль"});
      await metric.locator("strong").filter({hasText:"52,00"}).waitFor();
      assert.equal(await page.getByText("Нужна себестоимость прошлых выдач: 1",{exact:true}).count(),0);
      assert.deepEqual(errors,[]);
    }finally{await page.close();}
  });
}

for(const width of [320,390,1280]){
  test("financial overview shows real cost series and fits "+width+"px",async()=>{
    const {page,errors,calls}=await setup(width,"owner",true);
    if(width<600)await page.getByRole("button",{name:"Обзор",exact:true}).click();
    await page.getByRole("button",{name:"Финансовый учёт",exact:width>=600}).click();
    await page.getByRole("heading",{name:"Динамика финансов"}).waitFor();
    await page.getByRole("combobox",{name:"Показатель графика"}).selectOption("expenses");
    await page.locator(".finance-chart-bar").first().waitFor();
    assert.ok(await page.locator(".finance-chart-bar.negative").count());
    assert.ok(await page.getByText("Расчёт предварительный",{exact:true}).count());
    await page.getByRole("combobox",{name:"Показатель графика"}).selectOption("profit");
    await page.locator(".finance-chart-point.profit").first().waitFor();
    await page.getByRole("button",{name:"7 дней",exact:true}).click();
    await page.locator('button[aria-pressed="true"]').filter({hasText:"7 дней"}).waitFor();
    assert.ok(calls.some(row=>row.endpoint==="/finance/dashboard"));
    await page.getByRole("combobox",{name:"Показатель графика"}).selectOption("procurement");
    await page.locator(".finance-chart-bar.cost").first().waitFor();
    await page.getByRole("slider",{name:"День на графике"}).fill("0");
    assert.ok(await page.locator(".finance-chart-detail strong").textContent());
    await page.getByRole("button",{name:"30 дней",exact:true}).click();
    await page.getByRole("button",{name:"30 дней",exact:true}).and(page.locator('[aria-pressed="true"]')).waitFor();
    await page.locator(".finance-reconciliation-status").getByText("Без цены: 2",{exact:true}).waitFor();
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    assert.equal(await page.locator(".finance-chart-detail").textContent().then(text=>text.includes("null")),false);
    await openFinanceDetails(page);
      await page.getByText("Что входит в расчёт",{exact:true}).click();
    await page.getByText("Комиссия повторно не вычитается",{exact:false}).waitFor();
    await openFinanceDetails(page);
      await page.getByText("Что входит в расчёт",{exact:true}).click();
    if(process.env.FINANCE_SCREENSHOTS){
      const folder=path.resolve(__dirname,"../../data/finance-preview");
      fs.mkdirSync(folder,{recursive:true});
      await page.screenshot({path:path.join(folder,"overview-"+width+".png"),fullPage:true});
      if(width===1280)await page.locator(".finance-overview-grid").screenshot({path:path.join(folder,"chart-desktop.png")});
    }
    await page.getByRole("button",{name:"Указать себестоимость продаж",exact:true}).click();
    await page.getByRole("heading",{name:"Себестоимость выданных товаров"}).waitFor();
    assert.deepEqual(errors,[]);
    await page.close();
  });
}

for(const width of [390,1280]){
  test("three sales without costs can be completed after delivery at "+width+"px",async()=>{
    const {page,calls,errors}=await setup(width);
    const entries=Array.from({length:3},(_,i)=>({deal_id:"past-sale-"+i,stock_kind:"main",
      cost_cents:null,source:"unknown",cost_revision:0,product_name:"Rockstar",
      captured_at:new Date().toISOString()}));
    await page.route("**/api/shops/1/finance/**",async route=>{
      const url=new URL(route.request().url()),endpoint=url.pathname.split("/finance")[1];
      const send=data=>route.fulfill({status:200,contentType:"application/json",body:JSON.stringify(data)});
      const missing=entries.filter(row=>row.cost_cents===null).length;
      const known=entries.filter(row=>row.cost_cents!==null);
      const cost=known.reduce((sum,row)=>sum+row.cost_cents,0);
      const profit=missing?null:21600-cost;
      if(endpoint==="/dashboard"){
        const days=Number(url.searchParams.get("days")||30);
        const daily=Array.from({length:days},(_,i)=>{
          const date=new Date();date.setUTCDate(date.getUTCDate()-days+1+i);
          const last=i===days-1;
          return {day:date.toISOString().slice(0,10),expenses_cents:0,cost_cents:last?cost:0,
            sale_cost_cents:last?cost:0,net_receipts_cents:last?21600:0,
            unpriced_count:last?missing:0,profit_cents:last?profit:0};
        });
        return send({days,start:daily[0].day,end:daily.at(-1).day,timezone:"UTC",
          delivery_count:3,unpriced_count:missing,cost_cents:cost,expenses_cents:0,
          estimated_cost_cents:0,profit_cents:profit,categories:[],daily,
          profit:{status:missing?"incomplete":"preliminary",profit_cents:profit,
            known_profit_cents:known.length?known.length*7200-cost:null,
            calculated_sales_count:known.length,sales_count:3,net_receipts_cents:21600,
            sale_cost_cents:cost,refunds_cents:0,promotion_cents:0,
            issues:missing?{missing_costs:missing}:{},products:[]}});
      }
      if(endpoint==="/deliveries")return send({entries,total:3,by_source:{
        unknown:{count:missing,cents:0},owner_confirmed:{count:known.length,cents:cost}}});
      if(endpoint.startsWith("/deliveries/")&&route.request().method()==="PUT"){
        const body=route.request().postDataJSON();
        calls.push({endpoint:"/finance"+endpoint,method:"PUT",body});
        const row=entries.find(row=>endpoint==="/deliveries/"+row.deal_id+"/cost");
        assert.equal(body.revision,row.cost_revision);
        row.cost_cents=body.cost_cents;row.source="owner_confirmed";row.cost_revision++;
        return send({revision:row.cost_revision});
      }
      return route.fallback();
    });
    if(width<600)await page.getByRole("button",{name:"Обзор",exact:true}).click();
    await page.getByRole("button",{name:"Финансовый учёт",exact:width>=600}).click();
    await page.locator(".finance-reconciliation-status").getByText("Без цены: 3",{exact:true}).waitFor();
    await openFinanceDetails(page);
    assert.ok(await page.getByText("Полностью учтено продаж: 0 из 3",{exact:false}).count());
    assert.equal(await page.locator(".finance-chart-point.profit").count(),0);
    assert.equal(await page.locator(".finance-metric-pending > strong").textContent(),"—");
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    if(process.env.FINANCE_SCREENSHOTS){
      const folder=path.resolve(__dirname,"../../data/finance-preview");
      fs.mkdirSync(folder,{recursive:true});
      await page.screenshot({path:path.join(folder,"missing-costs-"+width+".png"),fullPage:true});
    }
    await page.getByRole("button",{name:"Указать себестоимость продаж",exact:true}).click();
    for(let i=0;i<3;i++){
      await page.locator(".finance-entry").filter({hasText:"past-sale-"+i})
        .getByRole("button",{name:"Указать себестоимость",exact:true}).click();
      const modal=page.locator("dialog[open]");
      if(i===0){
        await modal.getByRole("button",{name:"Сохранить себестоимость выдачи"}).click();
        await page.locator("#toast").getByText("Введите сумму в рублях",{exact:false}).waitFor();
        assert.equal(calls.filter(row=>row.method==="PUT"&&row.endpoint.includes("/deliveries/")).length,0);
      }
      await modal.getByLabel("Себестоимость выданной единицы, ₽").fill("20,00");
      await modal.getByRole("button",{name:"Сохранить себестоимость выдачи"}).click();
      await page.locator(".finance-entry").filter({hasText:"past-sale-"+i})
        .getByRole("button",{name:"Исправить себестоимость",exact:true}).waitFor();
    }
    await page.getByLabel("Раздел финансов").getByRole("button",{name:"Обзор",exact:true}).click();
    await page.locator(".finance-chart-point.profit").first().waitFor();
    const metric=page.locator(".finance-metric").filter({hasText:"Расчётная прибыль"});
    assert.match((await metric.locator("strong").textContent()).replace(/\s/g,""),/156,00/);
    assert.equal(await page.getByText("Заполните себестоимость прошлых выдач",{exact:true}).count(),0);
    assert.ok(await page.getByText("Полностью учтено продаж: 3 из 3",{exact:false}).count());
    assert.equal(calls.filter(row=>row.method==="PUT"&&row.endpoint.includes("/deliveries/")).length,3);
    assert.deepEqual(errors,[]);
    await page.close();
  });
}

test("wallet refund matching requires explicit owner confirmation",async()=>{
  const {page,calls,errors}=await setup(390,"owner",true);
  await page.getByRole("button",{name:"Обзор",exact:true}).click();
  await page.getByRole("button",{name:"Финансовый учёт"}).click();
  await page.locator(".finance-more > summary").click();
  await page.getByRole("button",{name:"Сверка",exact:true}).click();
  await page.getByRole("button",{name:"Связать возврат",exact:true}).click();
  const modal=page.locator("dialog[open]");
  await modal.getByLabel("ID сделки Playerok").fill("test-deal");
  await modal.getByRole("button",{name:"Подтвердить связь",exact:true}).click();
  assert.equal(calls.filter(row=>row.endpoint==="/finance/wallet/match-cost").length,0);
  await modal.getByRole("checkbox").check();
  await modal.getByRole("button",{name:"Подтвердить связь",exact:true}).click();
  await page.getByText("Связь подтверждена владельцем",{exact:true}).waitFor();
  assert.equal(calls.filter(row=>row.endpoint==="/finance/wallet/match-cost").length,1);
  await page.getByRole("button",{name:"Исправить связь",exact:true}).click();
  await page.locator("dialog[open]").getByRole("checkbox").check();
  await page.locator("dialog[open]").getByRole("button",{name:"Удалить связь",exact:true}).click();
  await page.getByRole("button",{name:"Связать возврат",exact:true}).waitFor();
  assert.equal(calls.filter(row=>row.endpoint==="/finance/wallet/unmatch-cost").length,1);
  assert.deepEqual(errors,[]);
  await page.close();
});
test("manager cannot open accounting section",async()=>{
  const {page,errors}=await setup(1280,"manager");
  assert.equal(await page.getByRole("button",{name:"Финансовый учёт",exact:true}).count(),0);
  assert.deepEqual(errors,[]);
  await page.close();
});

for(const width of [390,1280]){
  test("unmatched sales show recorded costs and can be reconciled at "+width+"px",async()=>{
    const {page,errors}=await setup(width);
    let matched=false,reconciliations=0;
    await page.route("**/api/shops/1/finance/**",async route=>{
      const url=new URL(route.request().url()),endpoint=url.pathname.split("/finance")[1];
      const send=data=>route.fulfill({status:200,contentType:"application/json",body:JSON.stringify(data)});
      if(endpoint==="/wallet/reconcile"){
        assert.equal(route.request().method(),"POST");
        assert.deepEqual(route.request().postDataJSON(),{});
        matched=true;reconciliations++;
        return send({checked:10,matched:10,failed:0,remaining:0});
      }
      if(endpoint!=="/dashboard")return route.fallback();
      const days=Number(url.searchParams.get("days")||30),profit=matched?52000:null;
      const daily=Array.from({length:days},(_,i)=>{
        const date=new Date();date.setUTCDate(date.getUTCDate()-days+1+i);
        return {day:date.toISOString().slice(0,10),expenses_cents:0,
          cost_cents:i===days-1?20000:0,sale_cost_cents:matched&&i===days-1?20000:0,
          unpriced_count:0,profit_cents:profit};
      });
      return send({days,start:daily[0].day,end:daily.at(-1).day,daily,categories:[],
        delivery_count:10,unpriced_count:0,cost_cents:20000,expenses_cents:0,
        estimated_cost_cents:0,profit_cents:profit,profit:{profit_cents:profit,
          known_profit_cents:profit,status:matched?"preliminary":"incomplete",
          sales_count:10,calculated_sales_count:matched?10:0,
          sale_cost_cents:matched?20000:0,net_receipts_cents:matched?72000:null,
          refunds_cents:0,promotion_cents:0,issues:matched?{}:{unmatched_orders:10},products:[]}});
    });
    try{
      if(width<600)await page.getByRole("button",{name:"Обзор",exact:true}).click();
      await page.getByRole("button",{name:"Финансовый учёт",exact:width>=600}).click();
      await openFinanceDetails(page);
      const cost=page.locator(".finance-profit-facts > span").filter({hasText:"Себестоимость всех выдач"});
      await cost.locator("strong").filter({hasText:"200,00"}).waitFor();
      assert.equal(await page.locator(".finance-metric-pending > strong").textContent(),"—");
      assert.match(await page.locator(".finance-profit-coverage").first().innerText(),/0 из 10/);
      await openFinanceDetails(page);
      await page.getByRole("button",{name:"Сверить продажи",exact:true}).click();
      await page.locator(".finance-metric").filter({hasText:"Расчётная прибыль"})
        .locator("strong").filter({hasText:"520,00"}).waitFor();
      assert.equal(reconciliations,1);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
      assert.deepEqual(errors,[]);
    }finally{await page.close();}
  });
}

test("product costs guard unsaved edits and save the selected bonus policy",async()=>{
  const {page,calls,errors}=await setup(1280);
  await page.getByRole("button",{name:"Товары и склад",exact:true}).click();
  await page.locator(".product-row").filter({hasText:"Rockstar"}).click();
  await page.locator(".product-action").filter({hasText:"Себестоимость"}).click();
  await page.getByLabel("Цена одной единицы, ₽").fill("17,50");
  await page.getByRole("button",{name:"К товару",exact:true}).click();
  await page.locator("dialog[open]").getByRole("button",{name:"Отмена",exact:true}).click();
  assert.equal(await page.getByLabel("Цена одной единицы, ₽").inputValue(),"17,50");
  await page.getByRole("button",{name:"Сохранить себестоимость",exact:true}).click();
  await page.getByLabel("Цена одной единицы, ₽").waitFor();
  await page.getByLabel("Склад себестоимости",{exact:true}).selectOption("bonus");
  await page.getByLabel("Метод учёта").selectOption("fixed");
  await page.getByLabel("Цена одной единицы, ₽").fill("0");
  await page.getByRole("button",{name:"Сохранить себестоимость",exact:true}).click();
  await page.waitForFunction(()=>document.querySelector("#toast")?.textContent.includes("сохранены"));
  const saves=calls.filter(row=>row.endpoint==="/finance/products/10/cost"&&row.method==="PUT");
  assert.equal(saves.length,2);
  assert.equal(saves[0].body.stock_kind,"main");
  assert.equal(saves[0].body.fixed_cost_cents,1750);
  assert.equal(saves[1].body.stock_kind,"bonus");
  assert.equal(saves[1].body.fixed_cost_cents,0);
  assert.deepEqual(errors,[]);
  await page.close();
});

test("manager product card does not expose cost controls or request financial data",async()=>{
  const {page,calls,errors}=await setup(1280,"manager");
  await page.getByRole("button",{name:"Товары и склад",exact:true}).click();
  await page.locator(".product-row").filter({hasText:"Rockstar"}).click();
  await page.getByRole("heading",{name:"Rockstar",exact:true}).waitFor();
  assert.equal(await page.locator(".product-action").filter({hasText:"Себестоимость"}).count(),0);
  assert.ok(!calls.some(row=>row.endpoint.startsWith("/finance/")));
  assert.deepEqual(errors,[]);
  await page.close();
});

test("profit overview refreshes automatically and stops after leaving finance",async()=>{
  const {page,calls,errors}=await setup(1280);
  await page.clock.install();
  await page.getByRole("button",{name:"Финансовый учёт",exact:true}).click();
  await page.getByRole("heading",{name:"Обзор финансов"}).waitFor();
  const reads=()=>calls.filter(row=>row.endpoint==="/finance/dashboard").length;
  const initial=reads();
  await page.clock.fastForward(60000);
  await page.getByRole("heading",{name:"Обзор финансов"}).waitFor();
  assert.equal(reads(),initial+1);
  await page.getByRole("button",{name:"Товары и склад",exact:true}).click();
  await page.getByRole("heading",{name:"Товары и склад",exact:true}).waitFor();
  const afterLeaving=reads();
  await page.clock.fastForward(60000);
  assert.equal(reads(),afterLeaving);
  assert.deepEqual(errors,[]);
  await page.close();
});


for(const width of [390,1280]){
  test("product report shows pending sales without inventing receipts at "+width+"px",async()=>{
    const pending={product_id:20,name:"Adobe full pack",sales_count:1,settled_sales_count:0,
      pending_sales_count:1,cancelled_sales_count:0,unmatched_sales_count:0,
      net_receipts_cents:0,cost_cents:0,refunds_cents:0,known_profit_cents:0,missing_cost_count:0};
    const confirmed={...pending,product_id:10,name:"Car Parking",sales_count:2,settled_sales_count:2,
      pending_sales_count:0,net_receipts_cents:14400,cost_cents:800,known_profit_cents:13600};
    const {page,errors}=await setup(width,"owner",true,[confirmed,pending]);
    if(width<600)await page.getByRole("button",{name:"Обзор",exact:true}).click();
    await page.getByRole("button",{name:"Финансовый учёт",exact:width>=600}).click();
    const table=page.locator(".finance-profit-table");
    await table.getByText("Adobe full pack",{exact:true}).waitFor();
    const row=table.locator("tbody tr").filter({hasText:"Adobe full pack"});
    await row.locator(".finance-product-details summary").click();
    await row.getByText("Ожидают завершения: 1",{exact:true}).waitFor();
    assert.equal(await row.locator('td[data-label="После комиссии"]').innerText(),"—");
    assert.equal(await row.locator('td[data-label="Результат"]').innerText(),"—");
    assert.equal(await table.locator("tbody tr").count(),2);
    assert.deepEqual(errors,[]);
    await page.close();
  });
}


for(const width of [390,1280]){
  test("owner records three replacements, a bonus and reusable returns at "+width+"px",async()=>{
    const {page,calls,errors}=await setup(width);
    await page.getByRole("button",{name:"Сделки",exact:true}).click();
    await page.locator(".resource-row").filter({hasText:"Buyer"}).click();
    await page.getByRole("heading",{name:"Выдачи и себестоимость"}).waitFor();
    async function add(kind,qty,price){
      await page.getByRole("button",{name:"Добавить выдачу",exact:true}).click();
      const modal=page.locator("dialog[open]");
      if(kind==="replacement"){
        await modal.getByRole("button",{name:"Учесть выдачу",exact:true}).click();
        await modal.getByRole("alert").getByText("Введите сумму",{exact:false}).waitFor();
        assert.equal(calls.filter(row=>row.endpoint.endsWith("/deliveries")&&row.method==="POST").length,0);
      }
      await modal.getByLabel("Что выдали").selectOption(kind);
      await modal.getByLabel("Количество, шт.").fill(qty);
      await modal.getByLabel("Цена за единицу, ₽").fill(price);
      if(kind==="replacement"){
        assert.ok((await modal.locator(".delivery-preview").innerText()).includes("12,00"));
        await modal.screenshot({path:"/tmp/vendora-delivery-form-"+width+".png"});
      }
      await modal.getByRole("button",{name:"Учесть выдачу",exact:true}).click();
      await modal.waitFor({state:"hidden"});
    }
    await add("replacement","3","4");
    await page.locator(".delivery-summary-value").getByText("16,00",{exact:false}).waitFor();
    await add("bonus","1","2");
    await page.locator(".delivery-summary-value").getByText("18,00",{exact:false}).waitFor();
    await page.locator(".delivery-panel").screenshot({path:"/tmp/vendora-delivery-panel-"+width+".png"});
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    await page.locator(".finance-entry").filter({hasText:"Замена"}).getByRole("button",{name:"Учесть возврат"}).click();
    const modal=page.locator("dialog[open]");
    await modal.getByLabel("Сколько всего вернулось, шт.").fill("2");
    await modal.getByRole("checkbox").check();
    await modal.getByRole("button",{name:"Сохранить возврат",exact:true}).click();
    await page.locator(".delivery-summary-value").getByText("10,00",{exact:false}).waitFor();
    assert.equal(calls.filter(row=>row.endpoint.endsWith("/deliveries")&&row.method==="POST").length,2);
    assert.deepEqual(errors,[]);
    await page.close();
  });
}

for(const width of [320,390,1280]){
  test("old released sales can be reconciled onto 18 and 19 Moscow at "+width+"px",async()=>{
    const {page,errors}=await setup(width);
    let reconciled=false;
    await page.route("**/api/shops/1/finance/wallet/reconcile",route=>{
      assert.equal(route.request().method(),"POST");
      reconciled=true;
      return route.fulfill({status:200,contentType:"application/json",
        body:JSON.stringify({checked:3,matched:3,failed:0,remaining:0})});
    });
    await page.route("**/api/shops/1/finance/dashboard?**",route=>{
      assert.equal(new URL(route.request().url()).searchParams.get("timezone"),"Europe/Moscow");
      const daily=Array.from({length:7},(_,i)=>{
        const day="2026-10-"+String(16+i).padStart(2,"0");
        const profit=reconciled?(i===2?14400:i===3?7200:0):(i===4?21600:0);
        return {day,expenses_cents:0,cost_cents:0,unpriced_count:0,
          profit_cents:profit,known_profit_cents:profit};
      });
      return route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({
        days:7,start:daily[0].day,end:daily.at(-1).day,timezone:"Europe/Moscow",daily,
        categories:[],expenses_cents:0,cost_cents:0,delivery_count:3,unpriced_count:0,
        estimated_cost_cents:0,profit_cents:21600,reconciliation_pending_count:reconciled?0:3,
        profit:{profit_cents:21600,known_profit_cents:21600,status:"preliminary",sales_count:3,
          calculated_sales_count:3,net_sales_cents:21600,refunds_cents:0,promotion_cents:0,
          issues:{},products:[]}})});
    });
    try{
      if(width<700)await page.locator(".overview-shortcuts .shop-action").filter({hasText:"Финансовый учёт"}).click();
      else await page.locator(".sidebar").getByRole("button",{name:"Финансовый учёт",exact:true}).click();
      await openFinanceDetails(page);
      await page.getByText("Ожидают сверки суммы или даты завершения: 3",{exact:false}).waitFor();
      assert.equal(await page.locator(".finance-profit-issues").count(),0);
      await openFinanceDetails(page);
      await page.getByRole("button",{name:"Сверить продажи",exact:true}).click();
      await page.waitForFunction(()=>document.querySelectorAll(".finance-chart-point.profit").length===2);
      assert.match(await page.locator(".finance-overview-toolbar").innerText(),/МСК \(UTC\+3\)/);
      assert.match(await page.locator(".finance-chart-subtitle").innerText(),/МСК \(UTC\+3\)/);
      const picker=page.getByRole("slider",{name:"День на графике"});
      for(const [index,day,value] of [["2","18","144,00"],["3","19","72,00"]]){
        await picker.fill(index);
        const detail=await page.locator(".finance-chart-detail").innerText();
        assert.match(detail,new RegExp(day+".*"+value,"s"));
      }
      assert.equal(await page.getByRole("button",{name:"Сверить продажи",exact:true}).count(),0);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
      assert.deepEqual(errors,[]);
    }finally{await page.close();}
  });
}

for(const width of [390,1280]){
  test("profit shows seller net less account cost Premium and top at "+width+"px",async()=>{
    const {page,errors}=await setup(width);
    await page.route("**/api/shops/1/finance/dashboard?**",route=>{
      const daily=Array.from({length:7},(_,i)=>({day:"2026-10-"+String(16+i).padStart(2,"0"),
        expenses_cents:0,cost_cents:i===6?2000:0,unpriced_count:0,
        profit_cents:i===6?3700:0,known_profit_cents:i===6?3700:0}));
      return route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({
        days:7,start:daily[0].day,end:daily.at(-1).day,timezone:"Europe/Moscow",daily,
        categories:[],expenses_cents:0,cost_cents:2000,delivery_count:1,unpriced_count:0,
        estimated_cost_cents:0,profit_cents:3700,reconciliation_pending_count:0,
        profit:{profit_cents:3700,known_profit_cents:3700,status:"preliminary",sales_count:1,
          calculated_sales_count:1,net_sales_cents:7200,commission_cents:1800,
          sale_cost_cents:2000,promotion_cents:1500,refunds_cents:0,issues:{},products:[]}})});
    });
    try{
      if(width<700)await page.locator(".overview-shortcuts .shop-action").filter({hasText:"Финансовый учёт"}).click();
      else await page.locator(".sidebar").getByRole("button",{name:"Финансовый учёт",exact:true}).click();
      const metric=page.locator(".finance-metric").filter({hasText:"Расчётная прибыль"});
      await metric.locator("strong").filter({hasText:"37,00"}).waitFor();
      await openFinanceDetails(page);
      const facts=await page.locator(".finance-profit-facts").innerText();
      assert.match(facts,/Продажи после комиссии.*72,00/s);
      assert.match(facts,/Комиссия Playerok \(уже учтена\).*18,00/s);
      assert.match(facts,/Себестоимость учтённых продаж.*20,00/s);
      assert.match(facts,/Продвижение учтённых продаж.*15,00/s);
      await openFinanceDetails(page);
      await page.getByText("Что входит в расчёт",{exact:true}).click();
      await page.getByText("Комиссия повторно не вычитается.",{exact:false}).waitFor();
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
      assert.deepEqual(errors,[]);
    }finally{await page.close();}
  });
}


for(const width of [320,1280]){
  test("completed profit includes replacements and matched promotion with deferred costs at "+width+"px",async()=>{
    const {page,errors}=await setup(width);
    await page.route("**/api/shops/1/finance/dashboard?**",route=>{
      const daily=Array.from({length:7},(_,i)=>({day:"2026-10-"+String(16+i).padStart(2,"0"),
        expenses_cents:0,cost_cents:i===6?1600:0,unpriced_count:0,
        profit_cents:i===6?1800:0,known_profit_cents:i===6?1800:0}));
      return route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({
        days:7,start:daily[0].day,end:daily.at(-1).day,timezone:"Europe/Moscow",daily,
        categories:[],expenses_cents:0,cost_cents:1600,delivery_count:4,unpriced_count:0,
        estimated_cost_cents:0,profit_cents:1800,reconciliation_pending_count:0,
        profit:{profit_cents:1800,known_profit_cents:1800,status:"preliminary",history_complete:false,
          sales_count:2,calculated_sales_count:1,net_sales_cents:7200,commission_cents:1800,
          sale_cost_cents:1600,replacement_cost_cents:1200,promotion_cents:3800,
          deferred_promotion_cents:2500,unallocated_promotion_cents:0,
          promotion_basis:"next_purchase_same_listing",refunds_cents:0,
          issues:{unconfirmed_receipts:1},products:[{name:"Accounts",sales_count:2,
            settled_sales_count:1,pending_sales_count:1,net_receipts_cents:7200,
            cost_cents:1600,replacement_cost_cents:1200,promotion_cents:3800,
            known_profit_cents:1800,missing_cost_count:0}]}})});
    });
    try{
      if(width<700)await page.locator(".overview-shortcuts .shop-action").filter({hasText:"Финансовый учёт"}).click();
      else await page.locator(".sidebar").getByRole("button",{name:"Финансовый учёт",exact:true}).click();
      await page.waitForSelector(".finance-profit-table");
      await openFinanceDetails(page);
      const facts=await page.locator(".finance-profit-facts").innerText();
      assert.match(facts,/Себестоимость учтённых продаж.*16,00/s);
      assert.match(facts,/В том числе замены.*12,00/s);
      assert.match(facts,/Продвижение учтённых продаж.*38,00/s);
      assert.match(facts,/Продвижение до завершения продаж.*25,00/s);
      const metric=page.locator(".finance-metric").filter({hasText:"Расчётная прибыль"});
      assert.match(await metric.innerText(),/18,00/);
      const row=page.locator(".finance-profit-table tbody tr").first();
      assert.match(await row.locator('[data-label="Продвижение"]').innerText(),/38,00/);
      assert.match(await row.locator('[data-label="Результат"]').innerText(),/18,00/);
      await row.locator(".finance-product-details summary").click();
      assert.match(await row.innerText(),/Замены в себестоимости: 12,00/);
      assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
      assert.deepEqual(errors,[]);
    }finally{await page.close();}
  });
}


for(const width of [320,1280]){
  test("cancelled promotion explains profit 218 and all-issued cost 80 at "+width+"px",async()=>{
    const {page,errors}=await setup(width);
    await page.route("**/api/shops/1/finance/dashboard?**",route=>{
      const daily=Array.from({length:7},(_,i)=>({day:"2026-10-"+String(16+i).padStart(2,"0"),
        expenses_cents:0,cost_cents:i===6?8000:0,unpriced_count:0,
        profit_cents:i===6?21800:0,known_profit_cents:i===6?21800:0}));
      return route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({
        days:7,start:daily[0].day,end:daily.at(-1).day,timezone:"Europe/Moscow",daily,
        categories:[],expenses_cents:0,cost_cents:8000,delivery_count:27,unpriced_count:0,
        estimated_cost_cents:400,profit_cents:null,reconciliation_pending_count:7,
        profit:{profit_cents:null,known_profit_cents:21800,status:"incomplete",history_complete:false,
          sales_count:14,calculated_sales_count:7,net_sales_cents:50400,commission_cents:12600,
          sale_cost_cents:6000,replacement_cost_cents:2400,promotion_cents:22600,
          completed_promotion_cents:20100,cancelled_promotion_cents:2500,
          deferred_promotion_cents:42800,unallocated_promotion_cents:0,
          promotion_basis:"next_purchase_same_listing",refunds_cents:0,
          issues:{unconfirmed_receipts:7,unmatched_sales:4},products:[
            {name:"Car parking simulator",sales_count:8,settled_sales_count:5,pending_sales_count:3,
              net_receipts_cents:36000,cost_cents:6000,replacement_cost_cents:2400,
              promotion_cents:13800,known_profit_cents:16200,missing_cost_count:0},
            {name:"Adobe full pack",sales_count:3,settled_sales_count:2,pending_sales_count:1,
              cancelled_sales_count:1,net_receipts_cents:14400,cost_cents:0,
              promotion_cents:8800,known_profit_cents:5600,missing_cost_count:0}]}})});
    });
    try{
      if(width<700)await page.locator(".overview-shortcuts .shop-action").filter({hasText:"Финансовый учёт"}).click();
      else await page.locator(".sidebar").getByRole("button",{name:"Финансовый учёт",exact:true}).click();
      await page.waitForSelector(".finance-profit-table");
      await openFinanceDetails(page);
      const facts=await page.locator(".finance-profit-facts").innerText();
      assert.match(facts,/Продвижение учтённых продаж.*201,00/s);
      assert.match(facts,/Продвижение отменённых сделок.*25,00/s);
      assert.match(facts,/Себестоимость учтённых продаж.*60,00/s);
      await openFinanceDetails(page);
      const cost=page.locator(".finance-profit-facts > span").filter({hasText:"Себестоимость всех выдач"});
      assert.match(await cost.innerText(),/80,00/);
      const row=page.locator(".finance-profit-table tbody tr").filter({hasText:"Adobe full pack"});
      assert.match(await row.locator('[data-label="Результат"]').innerText(),/56,00/);
      await row.locator(".finance-product-details summary").click();
      assert.match(await row.innerText(),/Отмена с затратами: 1/);
      assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
      assert.deepEqual(errors,[]);
    }finally{await page.close();}
  });
}


for(const width of [320,1280]){
  test("partial profit explains exclusion of unpriced receipts and promotion at "+width+"px",async()=>{
    const {page,errors}=await setup(width);
    await page.route("**/api/shops/1/finance/dashboard?**",route=>{
      const daily=Array.from({length:7},(_,i)=>({day:"2026-10-"+String(16+i).padStart(2,"0"),
        expenses_cents:0,cost_cents:i===6?8000:0,unpriced_count:i===6?11:0,
        profit_cents:null,known_profit_cents:i===6?19300:0}));
      return route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({
        days:7,start:daily[0].day,end:daily.at(-1).day,timezone:"Europe/Moscow",daily,
        categories:[],expenses_cents:0,cost_cents:8000,delivery_count:30,unpriced_count:11,
        estimated_cost_cents:400,profit_cents:null,reconciliation_pending_count:7,
        profit:{profit_cents:null,known_profit_cents:19300,status:"incomplete",history_complete:false,
          sales_count:23,calculated_sales_count:7,net_sales_cents:115200,commission_cents:28800,
          sale_cost_cents:6000,replacement_cost_cents:2400,promotion_cents:50300,
          completed_promotion_cents:45300,cancelled_promotion_cents:5000,
          calculated_net_sales_cents:50400,calculated_promotion_cents:25100,calculated_refunds_cents:0,
          deferred_promotion_cents:42800,promotion_basis:"next_purchase_same_listing",refunds_cents:0,
          issues:{unconfirmed_receipts:7,missing_costs:11},products:[]}})});
    });
    try{
      if(width<700)await page.locator(".overview-shortcuts .shop-action").filter({hasText:"Финансовый учёт"}).click();
      else await page.locator(".sidebar").getByRole("button",{name:"Финансовый учёт",exact:true}).click();
      await openFinanceDetails(page);
      await page.waitForSelector(".finance-profit-coverage");
      const summary=await page.locator(".finance-profit-coverage").filter({hasText:"Расчёт предварительный"}).innerText();
      assert.match(summary,/В частичном расчёте: поступления 504,00.*себестоимость с заменами 60,00.*продвижение 251,00.*= 193,00/s);
      assert.match(summary,/вместе исключены из частичного расчёта/);
      assert.match(summary,/Укажите цены прошлых выдач, в том числе 0/);
      assert.match(summary,/Продажи после комиссии.*1\s*152,00/s);
      assert.match(summary,/Продвижение учтённых продаж.*453,00/s);
      assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
      assert.deepEqual(errors,[]);
    }finally{await page.close();}
  });
}


for(const width of [390,1280]){
  test("historical order is visible without fulfillment controls at "+width+"px",async()=>{
    const {page,calls,errors}=await setup(width);
    await page.route("**/api/shops/1/orders/safe-deal",route=>route.fulfill({
      status:200,contentType:"application/json",body:JSON.stringify({id:"safe-deal",buyer:"Buyer",
        amount:90,item_name:"Old purchase",market_status:"CONFIRMED",state:"delivered",
        history_imported:1,created_at:"2026-10-16T12:00:00Z",updated_at:"2026-10-22T12:00:00Z",
        reason:"Импортировано из истории Playerok; повторная выдача не требуется.",
        delivery_text:"",can_retry:false,chat_id:"chat-1"})}));
    try{
      await page.getByRole("button",{name:"Сделки",exact:true}).click();
      await page.locator(".resource-row").filter({hasText:"Buyer"}).click();
      await page.getByText("Импортировано из истории Playerok; повторная выдача не требуется.",{exact:true}).waitFor();
      assert.equal(await page.getByRole("button",{name:"Проверить и продолжить выдачу",exact:true}).count(),0);
      assert.equal(await page.getByRole("button",{name:"Повторить ту же выдачу",exact:true}).count(),0);
      assert.ok(!calls.some(row=>row.endpoint.endsWith("/process")));
      assert.deepEqual(errors,[]);
    }finally{await page.close();}
  });
}


for(const width of [320,390,1280]){
  test("deal list stays compact and searches full product names at "+width+"px",async()=>{
    const {page,errors}=await setup(width);
    let requests=0;
    const products=[
      {id:"safe-deal",buyer:"Mrufuj",amount:90,market_status:"SENT",
        item_name:"🔥 195 ВИНИЛОВ | 50.000.000$ + 30.000 КОИНОВ + АККАУНТ 228 машин",
        created_at:"2026-10-21T13:26:00Z"},
      {id:"other",buyer:"Alice",amount:150,market_status:"CONFIRMED",
        item_name:"Adobe AE — пожизненная лицензия",created_at:"2026-10-21T12:51:00Z"},
    ];
    await page.route("**/api/shops/1/orders?*",route=>{
      requests++;
      const params=new URL(route.request().url()).searchParams;
      const filter=params.get("state");
      const query=(params.get("q")||"").toLocaleLowerCase("ru");
      const orders=products.filter(x=>(!filter||x.market_status===filter)
        &&(!query||[x.id,x.buyer,x.item_name].some(
          text=>text.toLocaleLowerCase("ru").includes(query))));
      return route.fulfill({status:200,contentType:"application/json",
        body:JSON.stringify({orders,next_offset:null})});
    });
    try{
      await page.getByRole("button",{name:"Сделки",exact:true}).click();
      await page.locator(".deal-row").first().waitFor();
      assert.equal(await page.locator(".deal-row").count(),2);
      assert.equal(await page.locator(".deal-row").first().locator(".deal-item").getAttribute("title"),
        products[0].item_name);
      const before=requests;
      await page.getByRole("searchbox",{name:"Поиск по всем сделкам магазина"}).fill("КОИНОВ");
      await page.locator(".deal-row").getByText("Alice",{exact:true}).waitFor({state:"detached"});
      assert.equal(await page.locator(".deal-row").count(),1);
      assert.ok(requests>before,"global search must request filtered results from the server");
      await page.getByRole("searchbox",{name:"Поиск по всем сделкам магазина"}).fill("not found");
      await page.getByText("Сделки не найдены",{exact:true}).waitFor();
      await page.getByRole("button",{name:"Сбросить фильтры"}).click();
      await page.locator(".deal-row").getByText("Alice",{exact:true}).waitFor();
      assert.equal(await page.locator(".deal-row").count(),2);
      await page.getByRole("combobox",{name:"Статус сделок"}).selectOption("CONFIRMED");
      await page.locator(".deal-row").getByText("Alice",{exact:true}).waitFor();
      assert.equal(await page.locator(".deal-row").count(),1);
      assert.equal(await page.getByRole("searchbox",{name:"Поиск по всем сделкам магазина"}).inputValue(),"");
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
      assert.deepEqual(errors,[]);
    }finally{await page.close();}
  });
}

for(const width of [320,390,1280]){
  test("order detail keeps original delivery and cost records on "+width+"px",async()=>{
    const {page,errors}=await setup(width);
    const body="🎉 Спасибо за покупку!\n📧 Email: example@test.invalid\n🔑 Пароль: sample_password_123";
    await page.route("**/api/shops/1/orders/safe-deal",route=>route.fulfill({
      status:200,contentType:"application/json",body:JSON.stringify({
        id:"safe-deal",buyer:"Mrufuj",amount:90,market_status:"SENT",
        item_name:"🔥 195 ВИНИЛОВ | 50.000.000$ + 30.000 КОИНОВ + АККАУНТ 228 машин",
        updated_at:"2026-10-22T13:27:00Z",delivery_text:body,
        history_imported:true,can_retry:false,
      }),
    }));
    try{
      await page.getByRole("button",{name:"Сделки",exact:true}).click();
      await page.locator(".deal-row").first().click();
      await page.locator(".order-detail-panel").waitFor();
      assert.equal(await page.locator(".order-detail-price").innerText().then(s=>s.includes("90,00")),true);
      assert.equal(await page.locator(".order-detail-item strong").innerText(),
        "🔥 195 ВИНИЛОВ | 50.000.000$ + 30.000 КОИНОВ + АККАУНТ 228 машин");
      assert.equal(await page.locator(".order-saved-delivery pre").innerText(),body);
      await page.getByRole("heading",{name:"Выдачи и себестоимость"}).waitFor();
      assert.equal(await page.getByRole("button",{name:"Проверить и продолжить выдачу",exact:true}).count(),0);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
      assert.deepEqual(errors,[]);
    }finally{await page.close();}
  });
}

for(const width of [320,1280]){
  test("historical order cost can be entered and corrected in its card at "+width+"px",async()=>{
    const {page,errors}=await setup(width);
    const writes=[];
    let cents=null,revision=0;
    await page.route("**/api/shops/1/finance/orders/safe-deal/deliveries",route=>route.fulfill({
      status:200,contentType:"application/json",body:JSON.stringify({
        base:[{stock_kind:"main",cost_cents:cents,cost_revision:revision,
          source:revision?"owner_confirmed":"unknown",snapshot_missing:!revision,returned:0,return_revision:0}],
        entries:[],total_cost_cents:cents,extra_cost_cents:0,history_imported:true,
        main_delivery_status:revision?"recorded":"unrecorded",bot_delivery_unconfirmed:false,
      }),
    }));
    await page.route("**/api/shops/1/finance/deliveries/safe-deal/cost",async route=>{
      const body=route.request().postDataJSON();
      writes.push(body);cents=body.cost_cents;revision++;
      await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({revision})});
    });
    try{
      await page.getByRole("button",{name:"Сделки",exact:true}).click();
      await page.locator(".deal-row").first().click();
      await page.getByText("В истории Playerok нет закупочной цены.",{exact:false}).waitFor();
      assert.equal(await page.getByRole("button",{name:"Учесть возврат",exact:true}).count(),0);
      await page.getByRole("button",{name:"Указать себестоимость",exact:true}).click();
      const modal=page.locator("dialog[open]");
      await modal.getByRole("button",{name:"Сохранить себестоимость"}).click();
      await modal.getByRole("alert").getByText("Введите сумму",{exact:false}).waitFor();
      assert.equal(writes.length,0);
      await modal.getByLabel("Себестоимость, ₽").fill("0");
      await modal.getByRole("button",{name:"Сохранить себестоимость"}).click();
      await page.getByRole("button",{name:"Изменить себестоимость",exact:true}).waitFor();
      assert.ok((await page.locator(".delivery-summary-value").innerText()).includes("0,00"));
      await page.getByRole("button",{name:"Изменить себестоимость",exact:true}).click();
      await modal.getByLabel("Себестоимость, ₽").fill("4");
      await modal.getByRole("button",{name:"Сохранить себестоимость"}).click();
      await page.locator(".delivery-summary-value").getByText("4,00",{exact:false}).waitFor();
      assert.deepEqual(writes,[{stock_kind:"main",cost_cents:0,revision:0},
        {stock_kind:"main",cost_cents:400,revision:1}]);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
      await page.locator(".delivery-panel").screenshot({path:path.join(require("node:os").tmpdir(),"vendora-order-cost-"+width+".png")});
      assert.deepEqual(errors,[]);
    }finally{await page.close();}
  });
}

test("unconfirmed order explains why no delivery costs were captured",async()=>{
  const {page,errors}=await setup(390);
  await page.route("**/api/shops/1/finance/orders/safe-deal/deliveries",route=>route.fulfill({
    status:200,contentType:"application/json",body:JSON.stringify({base:[],entries:[],
      total_cost_cents:null,extra_cost_cents:0,history_imported:false,
      main_delivery_status:"pending",bot_delivery_unconfirmed:true}),
  }));
  try{
    await page.getByRole("button",{name:"Сделки",exact:true}).click();
    await page.locator(".deal-row").first().click();
    await page.locator(".delivery-summary-value").getByText("Выдача не подтверждена").waitFor();
    assert.equal(await page.getByRole("button",{name:"Указать себестоимость",exact:true}).count(),0);
    assert.deepEqual(errors,[]);
  }finally{await page.close();}
});

test("externally marked sent order allows historical price without retrying delivery",async()=>{
  const {page,calls,errors}=await setup(320);
  await page.route("**/api/shops/1/finance/orders/safe-deal/deliveries",route=>route.fulfill({
    status:200,contentType:"application/json",body:JSON.stringify({
      base:[{stock_kind:"main",cost_cents:null,cost_revision:0,source:"unknown",snapshot_missing:1}],
      entries:[],total_cost_cents:null,extra_cost_cents:0,history_imported:false,
      main_delivery_status:"unrecorded",bot_delivery_unconfirmed:true}),
  }));
  try{
    await page.getByRole("button",{name:"Сделки",exact:true}).click();
    await page.locator(".deal-row").first().click();
    await page.getByText("На Playerok товар отмечен переданным, но бот не подтвердил отправку.",{exact:false}).waitFor();
    await page.getByRole("button",{name:"Указать себестоимость",exact:true}).click();
    await page.locator("dialog[open]").getByLabel("Себестоимость, ₽").waitFor();
    assert.equal(calls.filter(x=>x.method!=="GET").length,0);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    assert.deepEqual(errors,[]);
  }finally{await page.close();}
});

for(const width of [320,1280]){
  test("product result shows accounted sales despite a separate missing cost at "+width+"px",async()=>{
    const base={product_id:4,name:"Microsoft office 2024",sales_count:9,settled_sales_count:8,
      calculated_sales_count:8,pending_sales_count:1,cancelled_sales_count:1,
      net_receipts_cents:57600,cost_cents:0,promotion_cents:23900,known_profit_cents:33700,
      missing_cost_count:1};
    const unknown={...base,product_id:5,name:"Только неизвестная цена",sales_count:1,
      settled_sales_count:1,calculated_sales_count:0,pending_sales_count:0,cancelled_sales_count:0,
      net_receipts_cents:7200,promotion_cents:2500,known_profit_cents:0};
    const zero={...base,product_id:6,name:"Без прибыли",calculated_sales_count:1,known_profit_cents:0};
    const {page,errors}=await setup(width,"owner",true,[base,unknown,zero]);
    try{
      if(width<700)await page.locator(".overview-shortcuts .shop-action").filter({hasText:"Финансовый учёт"}).click();
      else await page.locator(".sidebar").getByRole("button",{name:"Финансовый учёт",exact:true}).click();
      const table=page.locator(".finance-profit-table");
      const row=table.locator("tbody tr").filter({hasText:base.name});
      await row.getByText("337,00",{exact:false}).waitFor();
      assert.match(await row.locator('td[data-label="Результат"]').innerText(),/Известная часть · учтено в общем расчёте/);
      assert.match(await row.locator('td[data-label="Себестоимость"]').innerText(),/0,00.*Известная часть/s);
      await row.locator(".finance-product-details summary").click();
      assert.match(await row.innerText(),/Сделок без полной себестоимости: 1/);
      assert.equal(await table.locator("tbody tr").filter({hasText:unknown.name})
        .locator('td[data-label="Результат"] span').innerText(),"—");
      assert.match(await table.locator("tbody tr").filter({hasText:zero.name})
        .locator('td[data-label="Результат"]').innerText(),/0,00.*Известная часть/s);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
      assert.deepEqual(errors,[]);
    }finally{await page.close();}
  });
}

for(const width of [320,390,1280]){
  test("finished finance overview compares income costs and profit at "+width+"px",async()=>{
    const {page,errors}=await setup(width);
    await page.clock.install();
    const source={"2026-09-20":[1,0,0],"2026-09-21":[1,0,2500],"2026-09-28":[2,0,5000],
      "2026-10-05":[1,0,7600],"2026-10-10":[1,0,2500],"2026-10-13":[1,0,0],"2026-10-14":[1,0,2500],
      "2026-10-16":[1,0,3800],"2026-10-17":[2,400,6300],"2026-10-18":[2,1600,6300],
      "2026-10-19":[1,0,5000],"2026-10-20":[3,3200,8800],"2026-10-21":[1,1200,2500],"2026-10-22":[1,0,2500]};
    await page.route("**/api/shops/1/finance/dashboard?**",route=>{
      const days=Number(new URL(route.request().url()).searchParams.get("days"));
      const daily=Array.from({length:days},(_,i)=>{
        const date=new Date("2026-10-22T12:00:00Z");date.setUTCDate(date.getUTCDate()-days+1+i);
        const day=date.toISOString().slice(0,10),[count,cost,promo]=source[day]||[0,0,0];
        return {day,expenses_cents:0,cost_cents:cost,sale_cost_cents:cost,promotion_cents:promo,
          calculated_promotion_cents:promo,calculated_refunds_cents:0,net_receipts_cents:count*7200,
          calculated_net_sales_cents:count*7200,known_profit_cents:count*7200-cost-promo,
          profit_cents:count*7200-cost-promo,settled_sales_count:count,calculated_sales_count:count,unpriced_count:0};
      });
      const total=key=>daily.reduce((a,p)=>a+p[key],0),count=total("calculated_sales_count");
      return route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({
        days,start:daily[0].day,end:daily.at(-1).day,timezone:"Europe/Moscow",daily,categories:[],expenses_cents:0,
        cost_cents:total("cost_cents"),delivery_count:count,unpriced_count:0,profit_cents:null,
        profit:{profit_cents:null,known_profit_cents:total("known_profit_cents"),status:"incomplete",sales_count:count+7,
          calculated_sales_count:count,settled_sales_count:count,net_sales_cents:total("net_receipts_cents"),
          commission_cents:count*1800,sale_cost_cents:total("sale_cost_cents"),replacement_cost_cents:2400,
          promotion_cents:total("promotion_cents"),calculated_promotion_cents:total("promotion_cents"),
          refunds_cents:0,issues:{unconfirmed_receipts:7,unallocated_promotions:2},products:days===90?[
            {name:"Car Parking",sales_count:9,settled_sales_count:6,calculated_sales_count:6,pending_sales_count:3,
              net_receipts_cents:43200,cost_cents:6400,promotion_cents:17600,known_profit_cents:19200,replacement_cost_cents:2400},
            {name:"Microsoft Office",sales_count:11,settled_sales_count:10,calculated_sales_count:10,pending_sales_count:1,cancelled_sales_count:2,
              net_receipts_cents:72000,cost_cents:0,promotion_cents:26400,known_profit_cents:45600},
            {name:"Adobe AE",sales_count:3,settled_sales_count:1,calculated_sales_count:1,pending_sales_count:2,
              net_receipts_cents:7200,cost_cents:0,promotion_cents:2500,known_profit_cents:4700},
            {name:"Adobe Full Pack",sales_count:3,settled_sales_count:2,calculated_sales_count:2,pending_sales_count:1,cancelled_sales_count:1,
              net_receipts_cents:14400,cost_cents:0,promotion_cents:8800,known_profit_cents:5600},
          ]:[]}})});
    });
    try{
      if(width<700)await page.locator(".overview-shortcuts .shop-action").filter({hasText:"Финансовый учёт"}).click();
      else await page.locator(".sidebar").getByRole("button",{name:"Финансовый учёт",exact:true}).click();
      await page.getByRole("button",{name:"90 дней",exact:true}).click();
      const metrics=page.locator(".finance-metrics");
      await metrics.getByText("751,00",{exact:false}).waitFor();
      assert.match(await metrics.innerText(),/1\s*368,00/);
      assert.match(await metrics.innerText(),/617,00/);
      assert.match(await metrics.innerText(),/Средний чек: 90,00/);
      assert.equal(await metrics.locator(".finance-metric").count(),4);
      assert.equal(await page.locator(".finance-reconciliation").evaluate(el=>el.open),false);
      assert.equal(await page.locator(".finance-profit-facts").isVisible(),false);
      assert.ok(await page.locator(".finance-chart-bar.income").count());
      assert.ok(await page.locator(".finance-chart-bar.outgoing").count());
      assert.ok(await page.locator(".finance-chart-line.profit").getAttribute("d"));
      await page.getByRole("slider",{name:"День на графике"}).fill("88");
      assert.match(await page.locator(".finance-chart-detail").innerText(),/21 окт\..*Завершено: 1.*72,00.*37,00.*35,00/s);
      await page.locator(".finance-day-breakdown > summary").click();
      assert.match(await page.locator(".finance-day-breakdown").innerText(),/Аккаунты и подарки.*12,00.*Premium и поднятия.*25,00/s);
      await page.getByRole("button",{name:"Накопительно",exact:true}).click();
      await page.getByRole("slider",{name:"День на графике"}).fill("89");
      assert.match(await page.locator(".finance-chart-detail").innerText(),/Завершено: 19.*1\s*368,00.*617,00.*751,00/s);
      await page.locator(".finance-reconciliation > summary").click();
      await page.clock.fastForward(60000);
      await page.locator(".finance-chart-line.profit").waitFor();
      assert.equal(await page.getByRole("button",{name:"Накопительно",exact:true}).getAttribute("aria-pressed"),"true");
      assert.equal(await page.locator(".finance-reconciliation").evaluate(node=>node.open),true);
      assert.match(await page.locator(".finance-chart-detail").innerText(),/Завершено: 19.*751,00/s);
      await page.locator(".finance-reconciliation > summary").click();
      await page.getByRole("button",{name:"По дням",exact:true}).click();
      await page.getByRole("slider",{name:"День на графике"}).fill("72");
      assert.match(await page.locator(".finance-day-profit.is-negative").innerText(),/-4,00/);
      assert.ok(await page.locator(".finance-chart-bar.outgoing").count());
      await page.locator(".finance-reconciliation > summary").click();
      assert.equal(await page.locator(".finance-profit-facts").isVisible(),true);
      await page.locator(".finance-reconciliation > summary").click();
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
      assert.deepEqual(errors,[]);
      assert.equal(await page.locator(".finance-overview").innerText().then(text=>text.includes("null")),false);
      if(process.env.FINANCE_REDESIGN_SCREENSHOTS){
        await page.getByRole("slider",{name:"День на графике"}).fill("89");
        if(await page.locator(".finance-day-breakdown").evaluate(node=>node.open))await page.locator(".finance-day-breakdown > summary").click();
        await page.locator(".finance-chart-heading h2").click();
        const folder=path.resolve(__dirname,"../../data/finance-preview");fs.mkdirSync(folder,{recursive:true});
        await page.screenshot({path:path.join(folder,"redesign-"+width+".png"),fullPage:true});
        await page.locator(".finance-chart-panel").screenshot({path:path.join(folder,"chart-redesign-"+width+".png")});
      }
    }finally{await page.close();}
  });
}

test("finance chart keeps gaps unknown and does not accumulate across them",async()=>{
  const {page,errors}=await setup(390);
  await page.route("**/api/shops/1/finance/dashboard?**",route=>{
    const daily=Array.from({length:7},(_,i)=>({day:"2026-10-"+(16+i),expenses_cents:i===3?1000:0,
      sale_cost_cents:i===2?null:i===1?2000:0,net_receipts_cents:i===2?null:i===1?7200:0,
      calculated_net_sales_cents:i===2?null:i===1?7200:0,calculated_promotion_cents:0,
      calculated_refunds_cents:0,known_profit_cents:i===2?null:i===1?5200:i===3?-1000:0,
      profit_cents:i===2?null:i===1?5200:i===3?-1000:0,calculated_sales_count:i===1?1:0}));
    return route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({
      days:7,start:daily[0].day,end:daily.at(-1).day,timezone:"Europe/Moscow",daily,categories:[],
      expenses_cents:1000,cost_cents:2000,unpriced_count:1,delivery_count:2,profit_cents:null,
      profit:{known_profit_cents:4200,profit_cents:null,status:"incomplete",sales_count:2,
        calculated_sales_count:1,settled_sales_count:2,net_sales_cents:7200,sale_cost_cents:2000,
        promotion_cents:0,refunds_cents:0,issues:{missing_costs:1},products:[]}})});
  });
  try{
    await page.locator(".overview-shortcuts .shop-action").filter({hasText:"Финансовый учёт"}).click();
    await page.getByRole("combobox",{name:"Показатель графика"}).selectOption("profit");
    const pathValue=await page.locator(".finance-chart-line.profit").getAttribute("d");
    assert.equal((pathValue.match(/M/g)||[]).length,2);
    assert.ok(await page.locator(".finance-chart-point.negative").count());
    await page.getByRole("slider",{name:"День на графике"}).fill("2");
    assert.equal(await page.locator(".finance-day-profit dd").innerText(),"—");
    assert.equal(await page.locator(".finance-day-values > div").nth(1).locator("dd").innerText(),"—");
    await page.getByRole("button",{name:"Накопительно",exact:true}).click();
    await page.getByRole("slider",{name:"День на графике"}).fill("6");
    assert.equal(await page.locator(".finance-day-profit dd").innerText(),"—");
    assert.equal(await page.locator(".finance-chart-point.profit").count(),1);
    assert.deepEqual(errors,[]);
  }finally{await page.close();}
});


for(const width of [390,1280]){
  test("seller-first finance overview prioritizes profit, coverage and product details at "+width+"px",async()=>{
    const product={product_id:10,name:"Car Parking Simulator",sales_count:11,
      settled_sales_count:6,calculated_sales_count:6,pending_sales_count:5,
      net_receipts_cents:43200,cost_cents:6400,promotion_cents:17600,
      known_profit_cents:19200,missing_cost_count:0,replacement_cost_cents:2400,
      refunds_cents:0};
    const {page,errors}=await setup(width,"owner",true,[product]);
    try{
      if(width<600){
        await page.getByRole("button",{name:"Обзор",exact:true}).click();
        await page.getByRole("button",{name:"Финансовый учёт"}).click();
      }else await page.getByRole("button",{name:"Финансовый учёт",exact:true}).click();
      await page.getByRole("heading",{name:"Обзор финансов"}).waitFor();
      const metrics=page.locator(".finance-metrics");
      assert.equal(await metrics.locator(".finance-metric").count(),4);
      assert.equal(await metrics.locator(".finance-metric-primary").count(),1);
      await page.locator(".finance-seller-insight").waitFor();
      assert.match(await page.locator(".finance-seller-insight").innerText(),/себестоимость|учтено|предварительный/i);
      assert.equal(await page.locator(".finance-reconciliation").evaluate(node=>node.open),false);
      await page.locator(".finance-seller-insight").getByRole("button").click();
      assert.equal(await page.locator(".finance-reconciliation").evaluate(node=>node.open),true);
      const breakdown=page.locator(".finance-breakdown");
      await breakdown.waitFor();
      assert.equal(await breakdown.getByRole("heading",{name:"На что уходят деньги"}).count(),1);
      assert.equal(await breakdown.locator(".finance-cost-row").count(),3);
      const cards=page.locator(".finance-profit-table tbody tr");
      assert.equal(await cards.count(),1);
      assert.match(await cards.first().locator(".finance-product-sales").innerText(),/6 из 11 завершено/);
      const details=cards.first().locator(".finance-product-details");
      assert.equal(await details.evaluate(node=>node.open),false);
      await details.locator("summary").click();
      assert.match(await details.innerText(),/Ожидают завершения: 5/);
      assert.match(await details.innerText(),/Замены в себестоимости: 24,00/);
      assert.equal(await page.locator(".finance-profit-table tbody tr").count(),1);
      assert.equal(await page.locator(".finance-overview-grid").count(),1);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
      assert.deepEqual(errors,[]);
    }finally{await page.close();}
  });
}
