import { el, button, field, badge, dialog, busy, toast, confirm, empty, dateTime } from "./ui.js";
import { renderAccountingOverview } from "./accounting-overview.js";
import { walletCostMatchDialog } from "./accounting-profit.js";

const COST_MODES = [
  ["combined", "Комбинированная", "Цена партии, иначе указанная средняя цена"],
  ["fixed", "Фиксированная", "Одна цена за единицу"],
  ["batch", "По партиям", "Только цена конкретной закупки"],
];
const CATEGORY = {advertising:"Реклама",subscriptions:"Подписки",services:"Сервисы",other:"Другое"};
const KIND = {main:"Основной склад",bonus:"Склад бонусов"};

const money = value => Number.isSafeInteger(value)
  ? new Intl.NumberFormat("ru-RU", {style:"currency",currency:"RUB"}).format(value/100)
  : "Не определено";

function parseRubles(text) {
  const value = String(text).trim().replace(",", ".");
  if (!/^(0|[1-9]\d{0,11})(?:\.\d{1,2})?$/.test(value)) {
    throw new Error("Введите сумму в рублях с точностью до копеек.");
  }
  const parts = value.split(".");
  const cents = BigInt(parts[0]) * 100n + BigInt((parts[1] || "").padEnd(2, "0"));
  if (cents > BigInt(Number.MAX_SAFE_INTEGER)) {
    throw new Error("Слишком большая сумма.");
  }
  return Number(cents);
}
function textInput(type, placeholder, value = "") {
  return el("input", {type, placeholder, value:String(value), autocomplete:"off"});
}
function select(rows, value) {
  return el("select", {}, rows.map(([id,label]) => el("option", {value:id, selected:id===value}, label)));
}
function stamp() {
  const now = new Date();
  return [now.getFullYear(), String(now.getMonth()+1).padStart(2,"0"),
    String(now.getDate()).padStart(2,"0")].join("-");
}
function formLayout(...rows) { return el("div",{class:"finance-form"},rows); }
function infoLine(title, value, hint="") {
  return el("div",{class:"finance-info-line"},el("div",{},
    el("strong",{text:title}),hint?el("p",{class:"hint",text:hint}):null),
    el("strong",{text:value}));
}

function expenseDialog(ctx, onSaved) {
  const amount = textInput("text", "Например, 250.50");
  amount.inputMode="decimal";
  const category = select(Object.entries(CATEGORY), "advertising");
  const account = select([["cash","Денежные средства"],["playerok_receivable","Баланс Playerok"]], "cash");
  const memo = el("textarea",{rows:3,placeholder:"За что заплатили"});
  const key = crypto.randomUUID();
  const save = button("Сохранить расход", ()=>busy(save, async ()=>{
    const value = parseRubles(amount.value);
    if (value <= 0) throw new Error("Сумма расхода должна быть больше нуля.");
    await ctx.api("/finance/expenses",{method:"POST",body:{
      amount_cents:value,category:category.value,account:account.value,
      memo:memo.value.trim(),idempotency_key:key,
    }});
    popup.close();
    toast("Расход сохранён");
    await onSaved();
  }),"primary","check");
  const content = formLayout(
    field("Сумма, ₽",amount),
    field("Категория",category),
    field("Откуда списано",account),
    field("Комментарий",memo,"Закупку аккаунтов и ключей добавляйте как партию."),
    el("p",{class:"hint",text:"Повторный запрос не создаст второй расход."})
  );
  const popup = dialog("Добавить расход",content,[
    button("Отмена",()=>popup.close(),"secondary"),save,
  ]);
  amount.focus();
}

async function renderJournal(ctx, host) {
  const [summary, data] = await Promise.all([
    ctx.api("/finance/overview"), ctx.api("/finance/operations?limit=50&offset=0"),
  ]);
  if (!ctx.current()) return;
  const operations = data.operations || [];
  const rows = operations.map(item=>{
    const names = {expense:"Расход",purchase:"Закупка товара",reversal:"Сторно расхода"};
    const label = names[item.kind] || "Запись: " + item.kind;
    const subtitle = (CATEGORY[item.category] || item.category || "") +
      (item.memo ? " · "+item.memo : "");
    const action = item.kind==="expense" && item.source==="manual" && item.status==="confirmed"
      ? button("Удалить расход", ()=>busy(action, async()=> {
          if (!await confirm("Удалить расход?",
            money(item.amount_cents)+" — "+(item.memo || CATEGORY[item.category] || "Без комментария")+
            ". Расход исчезнет из списка и расчётов за исходную дату. История удаления сохранится.",
            "Удалить",true)) return;
          await ctx.api("/finance/expenses/"+item.id,{method:"DELETE"});
          toast("Расход удалён");
          await renderJournal(ctx, host);
        }),"danger","trash") : null;
    return el("div",{class:"finance-entry"},
      el("div",{class:"finance-entry-copy"},el("strong",{text:label}),
        el("small",{text:subtitle || "Без комментария"}),
        el("small",{text:dateTime(item.occurred_at)})),
      el("div",{class:"finance-entry-total"},el("strong",{text:money(item.amount_cents)}),
        badge(item.status==="confirmed"?"Подтверждено":"Требует проверки",
          item.status==="confirmed"?"good":"warn"),action));
  });
  const add = button("Добавить расход",()=>expenseDialog(ctx,()=>renderJournal(ctx,host)),
    "primary","plus");
  host.replaceChildren(
    el("div",{class:"finance-summary"},
      infoLine("Ручные операционные расходы",money(summary.expenses_cents),
        "Закупочные партии учитываются отдельно как стоимость запасов"),
      infoLine("Поступления и расчётная прибыль","В обзоре финансов",
        "Сводный расчёт по сверенным продажам доступен на вкладке «Обзор»")),
    el("section",{class:"panel"},
      el("div",{class:"panel-title"},el("div",{},el("h2",{text:"Журнал операций"}),
        el("p",{text:"Последние 50 финансовых записей магазина"})),add),
      rows.length?el("div",{class:"finance-list"},rows):
        empty("Записей пока нет","Добавьте первый расход или закупочную партию.",null,"wallet")));
}

function deliveryCostDialog(ctx,row,onSaved) {
  const amount=textInput("text","Например, 20.00",
    Number.isSafeInteger(row.cost_cents)?(row.cost_cents/100).toFixed(2):"");
  amount.inputMode="decimal";
  const save=button("Сохранить себестоимость выдачи",()=>busy(save,async()=>{
    await ctx.api("/finance/deliveries/"+encodeURIComponent(row.deal_id)+"/cost",{
      method:"PUT",body:{stock_kind:row.stock_kind,cost_cents:parseRubles(amount.value),
        revision:row.cost_revision??0}});
    popup.close();toast("Себестоимость сохранена");await onSaved();
  }),"primary","check");
  const popup=dialog("Себестоимость прошлой выдачи",formLayout(
    el("p",{text:(row.product_name||"Товар")+" · Сделка "+row.deal_id+
      " · "+(row.stock_kind==="bonus"?"Бонус":"Основной товар")}),
    field("Себестоимость выданной единицы, ₽",amount,
      "Укажите закупочную стоимость именно этой выдачи. 0 ₽ — если товар получен бесплатно."),
    el("p",{class:"hint",text:"Цена применяется только к этой выдаче. Прибыль пересчитается в день поступления по продаже. Стоимость будущих товаров настраивается отдельно."})),
    [button("Отмена",()=>popup.close(),"secondary"),save]);
  amount.focus();
}

async function renderDeliveries(ctx,host,offset=0) {
  const data=await ctx.api("/finance/deliveries?limit=50&offset="+offset);
  if(!ctx.current())return;
  const sums=data.by_source||{};
  const count=kind=>sums[kind]?.count||0;
  const cents=kind=>sums[kind]?.cents||0;
  const sources={
    batch:"Из закупочной партии",fixed:"Установлена вручную",
    estimated:"Оценочная",unknown:"Неизвестна",owner_confirmed:"Указана после выдачи"
  };
  const rows=(data.entries||[]).map(row=>el("div",{class:"finance-entry"},
    el("div",{class:"finance-entry-copy"},
      el("strong",{text:row.product_name||"Товар без названия"}),
      el("small",{text:"Сделка "+row.deal_id+" · "+
        (row.stock_kind==="bonus"?"Бонус":"Основной товар")}),
      el("small",{text:(row.snapshot_missing?"Дата покупки: ":"")+dateTime(row.captured_at)})),
    el("div",{class:"finance-entry-total"},
      el("strong",{text:Number.isSafeInteger(row.cost_cents)
        ?money(row.cost_cents):"Не указана"}),
      badge(sources[row.source]||"Неизвестна",
        row.source==="unknown"?"warn":"neutral"),
      row.cost_cents===null||row.source==="owner_confirmed"
        ?button(row.cost_cents===null?"Указать себестоимость":"Исправить себестоимость",
          ()=>deliveryCostDialog(ctx,row,()=>renderDeliveries(ctx,host,offset)),"secondary small","key")
        :null)));
  const navigate=next=>renderDeliveries(ctx,host,next).catch(error=>toast(error.message,"error"));
  const back=button("Предыдущие",()=>navigate(Math.max(0,offset-50)),
    "secondary","back");
  back.disabled=offset===0;
  const forward=button("Следующие",()=>navigate(offset+50),
    "secondary","right");
  forward.disabled=offset+50>=data.total;
  host.replaceChildren(
    el("section",{class:"panel"},
      el("div",{class:"panel-title"},
        el("div",{},el("h2",{text:"Себестоимость выданных товаров"}),
          el("p",{text:"Здесь также показаны прошлые выдачи без записанной цены. Их себестоимость нужно подтвердить вручную."}))),
      el("div",{class:"finance-summary"},
        infoLine("Из закупочных партий",money(cents("batch")),
          count("batch")+" записей с назначенной закупочной стоимостью"),
        infoLine("Установленная вручную",money(cents("fixed")),
          count("fixed")+" записей с фиксированной себестоимостью"),
        infoLine("Оценочная",money(cents("estimated")),
          count("estimated")+" записей по резервной цене"),
        infoLine("Указана после выдачи",money(cents("owner_confirmed")),
          count("owner_confirmed")+" записей подтверждено владельцем"),
        infoLine("Без себестоимости",String(count("unknown")),
          "Укажите цену в строке выдачи, чтобы рассчитать прибыль")),
      el("p",{class:"hint",text:"Это учёт списанной себестоимости, не выручка и не прибыль. История до включения автоматического учёта неполная."}),
      rows.length?el("div",{class:"finance-list"},rows):
        empty("Выдач пока нет","После подтверждения выдачи себестоимость появится здесь.",null,"wallet"),
      el("div",{class:"finance-form"},back,forward)));
}

async function renderPromotionAudit(ctx,host,offset=0) {
  const data=await ctx.api("/finance/promotions?limit=50&offset="+offset);
  if(!ctx.current())return;
  const stats=data.by_state||{};
  const get=state=>stats[state]||{count:0,tariff_cents:0};
  const names={
    succeeded:"Выполнено",reserved:"Ожидает результата",
    uncertain:"Требует проверки",failed:"Не выполнено"
  };
  const rows=(data.entries||[]).map(record=>el("div",{class:"finance-entry"},
    el("div",{class:"finance-entry-copy"},
      el("strong",{text:record.listing_name||"Лот без названия"}),
      el("small",{text:"Операция №"+record.id+" · "+dateTime(record.created_at)})),
    el("div",{class:"finance-entry-total"},
      el("strong",{text:money(record.tariff_cents)}),
      badge(names[record.state]||"Неизвестное состояние",
        record.state==="succeeded"?"good":
          record.state==="uncertain"||record.state==="reserved"?"warn":"neutral"))));
  const navigate=page=>renderPromotionAudit(ctx,host,page)
    .catch(error=>toast(error.message||"Не удалось загрузить страницу","error"));
  const previous=button("Предыдущие",()=>navigate(Math.max(0,offset-50)),
    "secondary","back");
  previous.disabled=offset===0;
  const next=button("Следующие",()=>navigate(offset+50),"secondary","right");
  next.disabled=offset+50>=data.total;
  host.replaceChildren(
    el("section",{class:"panel"},
      el("div",{class:"panel-title"},
        el("div",{},el("h2",{text:"Поднятие и продвижение"}),
          el("p",{text:"Локальная история запросов продвижения объявлений"}))),
      el("div",{class:"finance-summary"},
        infoLine("Выполненные поднятия",money(get("succeeded").tariff_cents),
          get("succeeded").count+" операций по тарифу"),
        infoLine("Требуют сверки",String(get("uncertain").count),
          "Возможное списание нужно проверить в Playerok"),
        infoLine("Ожидают ответа",String(get("reserved").count),
          "Результат пока не известен"),
        infoLine("Не выполнены",String(get("failed").count),
          "Не учитываются как оплаченные")),
      el("p",{class:"hint",text:"Сумма выполненных поднятий — стоимость выбранных тарифов по данным Vendora, а не подтверждённые списания средств. Она не включена в расходы или прибыль до сверки с финансовой историей Playerok."}),
      rows.length?el("div",{class:"finance-list"},rows):
        empty("Поднятий ещё нет","После использования автоподнятия операции появятся здесь.",null,"trend"),
      el("div",{class:"finance-form"},previous,next)));
}

async function renderWalletTransactions(ctx,host,cursor=null,history=[]) {
  const query=cursor?"?cursor="+encodeURIComponent(cursor):"";
  const data=await ctx.api("/finance/playerok/transactions"+query);
  if(!ctx.current())return;
  const states={CONFIRMED:"Подтверждена",PENDING:"Ожидает",
    PROCESSING:"В обработке",ROLLED_BACK:"Возвращена",FAILED:"Ошибка"};
  const operations={SELL:"Продажа",BUY:"Покупка",REFUND:"Возврат",
    WITHDRAW:"Вывод средств",DEPOSIT:"Пополнение",
    ITEM_PREMIUM_PRIORITY:"Premium",ITEM_DEFAULT_PRIORITY:"Размещение",
    ITEM_CUSTOM_PRIORITY:"Продвижение",ITEM_VIP_PRIORITY:"VIP"};
  const entries=(data.transactions||[]).map(item=>
    el("div",{class:"finance-entry"},
      el("div",{class:"finance-entry-copy"},
        el("strong",{text:operations[item.operation]||"Операция "+item.operation}),
        el("small",{text:"Транзакция "+item.id}),
        el("small",{text:item.completed_at?dateTime(item.completed_at):
          item.created_at?dateTime(item.created_at):"Дата неизвестна"}),
        el("small",{text:"Комиссия операции: "+
          (Number.isSafeInteger(item.fee_cents)?money(item.fee_cents):"не подтверждена")})),
      el("div",{class:"finance-entry-total"},
        el("strong",{text:Number.isSafeInteger(item.value_cents)
          ?money(item.value_cents):"Сумма не определена"}),
        badge(states[item.status]||"Статус не определён",
          item.status==="CONFIRMED"?"good":
            item.status==="FAILED"||item.status==="ROLLED_BACK"?"warn":"neutral"))));
  const navigate=(next,trail)=>renderWalletTransactions(ctx,host,next,trail)
    .catch(error=>toast(error.message||"Не удалось получить историю Playerok","error"));
  const previous=button("Предыдущие",()=>navigate(history.at(-1),history.slice(0,-1)),
    "secondary","back");
  previous.disabled=!history.length;
  const next=button("Следующие",()=>navigate(data.next_cursor,[...history,cursor]),
    "secondary","right");
  next.disabled=!data.next_cursor;
  host.replaceChildren(
    el("section",{class:"panel"},
      el("div",{class:"panel-title"},
        el("div",{},el("h2",{text:"Операции кошелька Playerok"}),
          el("p",{text:"История с площадки, запрошенная без изменений баланса и заказов"}))),
      el("p",{class:"hint",text:"Суммы и комиссии показаны как отдельные операции кошелька по текущему формату API. Пока они не сопоставлены с конкретными сделками, возвратами и выплатами, их нельзя считать выручкой или прибылью Vendora. Данные не сохраняются в финансовый журнал."}),
      entries.length?el("div",{class:"finance-list"},entries):
        empty("Операций не найдено","История пока пуста или Playerok не вернул данные.",null,"wallet"),
      el("div",{class:"finance-form"},previous,next)));
}

async function renderWalletReconciliation(ctx,host,offset=0) {
  const [data,report]=await Promise.all([
    ctx.api("/finance/wallet/observations?limit=50&offset="+offset),
    ctx.api("/finance/wallet/report"),
  ]);
  if(!ctx.current())return;
  const states={CONFIRMED:"Подтверждена",PENDING:"Ожидает",PROCESSING:"В обработке",
    ROLLED_BACK:"Возвращена",FAILED:"Не выполнена"};
  const rows=(data.entries||[]).map(item=>el("div",{class:"finance-entry"},
    el("div",{class:"finance-entry-copy"},
      el("strong",{text:"Транзакция "+item.transaction_id}),
      el("small",{text:item.matched_deal_id?
        "Сверена со сделкой "+item.matched_deal_id:"Не сопоставлена со сделкой"}),
      el("small",{text:item.operation+" · "+item.direction+" · "+
        (item.completed_at?dateTime(item.completed_at):"Дата завершения неизвестна")})),
    el("div",{class:"finance-entry-total"},
      el("strong",{text:Number.isSafeInteger(item.value_cents)?
        money(item.value_cents):"Сумма неизвестна"}),
        badge(states[item.status]||"Статус не определён",
          item.status==="CONFIRMED"?"good":"warn"),
        item.cost_match?el("div",{class:"finance-form"},badge("Связь подтверждена владельцем","good"),
          button("Исправить связь",()=>walletCostMatchDialog(ctx,item,()=>renderWalletReconciliation(ctx,host,offset)),"secondary small","link")):
        item.status==="CONFIRMED"&&item.direction==="OUT"&&
          (item.operation==="REFUND"||/^ITEM_(DEFAULT|PREMIUM|CUSTOM|VIP)_PRIORITY$/.test(item.operation))
          ?button(item.operation==="REFUND"?"Связать возврат":"Сверить списание",()=>walletCostMatchDialog(ctx,item,
            ()=>renderWalletReconciliation(ctx,host,offset)),"secondary small","link"):null)));
  const sync=button(data.state.checkpoint?"Загрузить следующую страницу":
    "Проверить транзакции Playerok",()=>busy(sync,async()=>{
      const result=await ctx.api("/finance/wallet/sync",{method:"POST"});
      toast("Обработано: "+result.received+
        "; новых версий транзакций: "+result.new_observations);
      await renderWalletReconciliation(ctx,host);
  }),"primary","refresh");
  const deal=textInput("text","ID сделки Playerok");
  const link=button("Проверить связь со сделкой",()=>busy(link,async()=>{
    if(!deal.value.trim())throw new Error("Укажите ID сделки.");
    await ctx.api("/finance/wallet/match",{method:"POST",body:{deal_id:deal.value.trim()}});
    toast("Связь подтверждена по ID транзакции Playerok");
    await renderWalletReconciliation(ctx,host,offset);
  }),"secondary","check");
  const previous=button("Предыдущие",()=>renderWalletReconciliation(ctx,host,
    Math.max(0,offset-50)).catch(error=>toast(error.message,"error")),"secondary","back");
  previous.disabled=offset===0;
  const next=button("Следующие",()=>renderWalletReconciliation(ctx,host,offset+50)
    .catch(error=>toast(error.message,"error")),"secondary","right");
  next.disabled=offset+50>=data.total;
  host.replaceChildren(
    el("section",{class:"panel"},
      el("div",{class:"panel-title"},
        el("div",{},el("h2",{text:"Сверка кошелька и сделок"}),
          el("p",{text:"Безопасное сохранение наблюдений и проверка связей"}))),
      el("p",{class:"hint",text:"Vendora автоматически проверяет по 20 транзакций примерно раз в 10 минут. Ручная проверка доступна ниже. Курсор и версии статусов сохраняются; повторные страницы не создают дублей."}),
      el("div",{class:"finance-summary"},
        infoLine("Подтверждено в кошельке",String(report.confirmed_count),
          "Из "+report.observed_count+" наблюдаемых операций"),
        infoLine("Связано со сделками",String(report.matched_count),
          "Связь по ID транзакции, без догадок по сумме"),
        infoLine("Отменено или возвращено",String(report.rolled_back_count),
          "Операции с текущим статусом ROLLED_BACK"),
        infoLine("События возврата",String(report.confirmed_refund_event_count),
          Number.isSafeInteger(report.observed_refund_value_cents)
            ? "Наблюдаемая сумма: "+money(report.observed_refund_value_cents)
            : "Есть возвраты с неизвестной суммой")),
      el("p",{class:"hint",text:"Подтверждённых продаж, связанных со сделками: "+
        report.confirmed_matched_sale_count+
        ". Сумма операций кошелька: "+
        (Number.isSafeInteger(report.confirmed_matched_wallet_value_cents)
          ?money(report.confirmed_matched_wallet_value_cents):"неполная")+
        ". Это НЕ выручка и НЕ прибыль: период наблюдений неполон, комиссии и возвраты не сверены по сделкам."}),
      infoLine("Уникальных транзакций",String(data.total),
        data.state.last_checked_at?
          "Последняя проверка: "+dateTime(data.state.last_checked_at):
          "Синхронизация ещё не выполнялась"),
      sync,
      el("p",{class:"hint",text:"Сопоставить можно только сделку данного магазина, у которой Playerok явно вернул тот же ID транзакции. По сумме или дате соответствие не угадывается."}),
      formLayout(field("ID сделки",deal),link),
      el("p",{class:"hint",text:"Даже подтверждённая связь ещё не означает окончательного зачисления средств. Это журнал технической сверки, не выручка и не прибыль."}),
      rows.length?el("div",{class:"finance-list"},rows):
        empty("История пока не загружена","Нажмите «Проверить транзакции Playerok».",null,"wallet"),
      el("div",{class:"finance-form"},previous,next)));
}

async function renderCostWorkspace(ctx, host, products, selected) {
  const current = products.find(row=>row.id===Number(selected.product)) || products[0];
  if (!current) {
    host.replaceChildren(empty("Сначала добавьте товар",
      "Себестоимость настраивается отдельно для каждого товара.",button("Открыть товары",ctx.catalog,"primary","box")));
    return;
  }
  selected.product=current.id;
  const selectedKind=selected.kind;
  const cost=await ctx.api("/finance/products/"+current.id+"/cost?stock_kind="+selectedKind);
  const batches=await ctx.api("/finance/batches?product_id="+current.id+"&stock_kind="+selectedKind);
  if (!ctx.current()) return;
  const picker=select(products.map(item=>[String(item.id),item.name]),String(current.id));
  const kind=select([["main","Основной склад"],["bonus","Склад бонусов"]],selectedKind);
  picker.addEventListener("change",()=>{selected.product=Number(picker.value);renderCostWorkspace(ctx,host,products,selected);});
  kind.addEventListener("change",()=>{selected.kind=kind.value;renderCostWorkspace(ctx,host,products,selected);});

  const mode=select(COST_MODES.map(([key,name])=>[key,name]),cost.mode);
  const fixed=el("input",{type:"text",inputMode:"decimal",placeholder:"0.00",
    value:cost.fixed_cost_cents===null?"":(cost.fixed_cost_cents/100).toFixed(2)});
  const save=button("Сохранить себестоимость",()=>busy(save,async()=>{
    const value=fixed.value.trim()?parseRubles(fixed.value):null;
    if(mode.value==="fixed" && value===null) throw new Error("Укажите цену за единицу.");
    await ctx.api("/finance/products/"+current.id+"/cost",{method:"PUT",body:{
      mode:mode.value,stock_kind:selectedKind,fixed_cost_cents:value,revision:cost.revision,
    }});
    toast("Настройки себестоимости сохранены");
    await renderCostWorkspace(ctx,host,products,selected);
  }),"primary","check");

  const costHelp=el("div",{class:"finance-help"},el("strong"),el("p",{class:"hint"}));
  function describeMode(){
    const label=COST_MODES.find(row=>row[0]===mode.value);
    costHelp.firstChild.textContent=label?.[1]||"Себестоимость";
    costHelp.lastChild.textContent=label?.[2]||"";
  }
  mode.addEventListener("change",describeMode);
  describeMode();

  const left=el("section",{class:"panel"},
    el("h2",{text:"Себестоимость товара"}),
    el("p",{class:"hint",text:"Можно учитывать товар по закупочным партиям, по фиксированной цене или комбинировать оба способа."}),
    field("Метод учёта",mode),
    field("Цена одной единицы, ₽",fixed,"Для комбинированного режима используется, если цена конкретной единицы неизвестна."),
    costHelp,
    save);

  const rows=[];
  for(const batch of (batches.batches||[])){
    const assign=button("Назначить единицы",()=>{
      busy(assign,()=>assignDialog(ctx,current,selectedKind,batch,
        ()=>renderCostWorkspace(ctx,host,products,selected)));
    },"secondary","box");
    const copy=el("div",{class:"finance-entry-copy"},
      el("strong",{text:batch.title}),
      el("small",{text:"Закупка: "+batch.purchased_at+" · "+
        batch.assigned_count+" из "+batch.quantity+" единиц назначено"}));
    const total=el("div",{class:"finance-entry-total"},
      el("strong",{text:money(batch.total_cents)}),
      batch.remaining>0?assign:badge("Распределена","good"));
    rows.push(el("div",{class:"finance-entry"},copy,total));
  }
  const newBatch=button("Новая закупка",()=>batchDialog(ctx,current,selectedKind,
    ()=>renderCostWorkspace(ctx,host,products,selected)),"secondary","plus");
  const right=el("section",{class:"panel"},
    el("div",{class:"panel-title"},el("div",{},el("h2",{text:"Закупочные партии"}),
      el("p",{text:"Каждая единица получает точную часть стоимости партии"})),newBatch),
    rows.length?el("div",{class:"finance-list"},rows):
      empty("Закупочных партий нет","Добавьте закупку, затем свяжите её с доступными единицами склада.",null,"box"));

  host.replaceChildren(
    el("section",{class:"panel finance-product-picker"},field("Товар",picker),field("Склад",kind)),
    el("div",{class:"finance-columns"},left,right));
}

function batchDialog(ctx, product, kind, onSaved) {
  const title=textInput("text","Например, закупка 19 октября");
  const qty=textInput("number","Количество","1");
  qty.min="1";qty.max="1000000";qty.step="1";
  const amount=textInput("text","Например, 1250.00");
  amount.inputMode="decimal";
  const purchased=textInput("date","",stamp());
  const account=select([["cash","Денежные средства"],["playerok_receivable","Баланс Playerok"]],"cash");
  const note=el("textarea",{rows:2,placeholder:"Примечание к закупке"});
  const key=crypto.randomUUID();
  const save=button("Создать партию",()=>busy(save,async()=>{
    const n=Number(qty.value);
    if(!Number.isSafeInteger(n)||n<=0||n>1000000) throw new Error("Проверьте количество единиц.");
    if(!title.value.trim())throw new Error("Введите название партии.");
    await ctx.api("/finance/batches",{method:"POST",body:{
      product_id:product.id,stock_kind:kind,title:title.value.trim(),quantity:n,
      total_cents:parseRubles(amount.value),purchased_at:purchased.value,
      note:note.value.trim(),account:account.value,idempotency_key:key,
    }});
    popup.close();toast("Закупочная партия создана");
    await onSaved();
  }),"primary","check");
  const content=formLayout(
    el("p",{class:"hint",text:product.name+" · "+KIND[kind]}),
    field("Название",title),
    field("Количество единиц",qty),
    field("Стоимость всей партии, ₽",amount),
    field("Дата закупки",purchased),
    field("Источник списания",account),
    field("Примечание",note),
    el("p",{class:"hint",text:"Стоимость партии распределяется без потери копеек."})
  );
  const popup=dialog("Новая закупочная партия",content,[
    button("Отмена",()=>popup.close(),"secondary"),save,
  ]);
}

async function assignDialog(ctx,product,kind,batch,onSaved) {
  const selected=new Set();
  const list=el("div",{class:"finance-unit-list"});
  const info=el("p",{class:"hint",text:"Загружаем доступные единицы…"});
  let offset=0;
  const previous=button("Назад",()=>busy(previous,()=>load(Math.max(0,offset-20))),"secondary","back");
  const next=button("Далее",()=>busy(next,()=>load(offset+20)),"secondary","right");
  const counter=el("span",{class:"hint"});
  const save=button("Привязать себестоимость",()=>busy(save,async()=>{
    const ids=[...selected];
    if(!ids.length)throw new Error("Выберите хотя бы одну единицу склада.");
    if(ids.length>Math.min(1000,batch.remaining))throw new Error("Выбрано больше единиц, чем осталось в партии.");
    await ctx.api("/finance/batches/"+batch.id+"/assign",{method:"POST",body:{unit_ids:ids}});
    popup.close();toast("Себестоимость привязана к единицам");
    await onSaved();
  }),"primary","check");
  const popup=dialog("Привязать партию «"+batch.title+"»",formLayout(
    el("p",{class:"hint",text:"Можно выбрать доступные единицы из разных страниц. Одна единица не может принадлежать двум закупкам."}),
    info,list,
    el("div",{class:"stock-actions"},previous,counter,next)),
    [button("Отмена",()=>popup.close(),"secondary"),save]);
  async function load(value){
    info.textContent="Загружаем склад…";
    const data=await ctx.api("/finance/products/"+product.id+"/assignable-units?stock_kind="+
      kind+"&offset="+value);
    if(!popup.node.open)return;
    offset=value;
    const units=data.units||[];
    list.replaceChildren(...(units.length?units.map(unit=>{
      const input=el("input",{type:"checkbox",value:String(unit.id),checked:selected.has(unit.id),
        onchange:()=>{
          if(input.checked)selected.add(unit.id);else selected.delete(unit.id);
          updateCounter();
        }});
      return el("label",{class:"finance-unit"},input,el("span",{text:"Единица №"+unit.id}));
    }):[empty("Нет нераспределённых единиц","Загрузите свободный товар на склад или выберите другой товар.",null,"box")]));
    previous.disabled=offset===0;
    next.disabled=data.next_offset===null;
    info.textContent="Осталось в партии: "+batch.remaining+
      " · Свободных без себестоимости: "+data.total;
    updateCounter();
  }
  function updateCounter(){
    counter.textContent="Выбрано: "+selected.size;
    save.disabled=selected.size===0 || selected.size>Math.min(1000,batch.remaining);
  }
  await load(0);
}

export async function renderAccounting(main,ctx) {
  if(ctx.shop?.role!=="owner") {
    main.replaceChildren(empty("Доступ только владельцу",
      "Управляющие не имеют доступа к финансовым данным магазина.",null,"alert"));
    return null;
  }
  const head=el("div",{class:"page-head"},
    el("div",{},el("h1",{text:"Финансовый учёт"}),
      el("p",{text:"Поступления, расчётная прибыль и расходы магазина"})));
  const tabs=el("nav",{class:"finance-tabs","aria-label":"Раздел финансов"});
  const more=el("details",{class:"finance-more"});
  const moreLabel=el("summary",{},"Подробности");
  const moreItems=el("div",{class:"finance-more-menu"});
  more.append(moreLabel,moreItems);
  const content=el("div",{class:"finance-workspace"});
  let active="overview",days=30,generation=0,disposed=false,cleanup=null;
  const selected={product:null,kind:"main"};
  const tabRows=[["overview","Обзор"],["journal","Расходы и журнал"],["costs","Себестоимость и закупки"],
    ["deliveries","Выданные товары"],["promotions","Продвижение"],
    ["wallet","Транзакции Playerok"],["reconciliation","Сверка"]];
  const controls=tabRows.map(([id,name])=>{
    const tab=el("button",{type:"button",class:"filter",onclick:()=>load(id)},name);
    (controlsArePrimary(id)?tabs:moreItems).append(tab);return {id,tab};
  });
  tabs.append(more);
  function controlsArePrimary(id){return ["overview","journal","costs"].includes(id);}
  async function load(id){
    if(disposed||!ctx.current())return;
    const version=++generation;
    cleanup?.();cleanup=null;
    active=id;
    more.open=false;
    controls.forEach(row=>{
      row.tab.classList.toggle("active",row.id===id);
      if(row.id===id)row.tab.setAttribute("aria-current","page");
      else row.tab.removeAttribute("aria-current");
    });
    moreLabel.textContent=controlsArePrimary(id)?"Подробности":tabRows.find(row=>row[0]===id)[1];
    more.classList.toggle("active",!controlsArePrimary(id));
    const scoped={...ctx,current:()=>!disposed&&version===generation&&ctx.current()};
    const host=el("div",{class:"finance-workspace"},el("p",{class:"hint",text:"Загружаем финансовые данные…"}));
    content.replaceChildren(host);
    try{
      if(id==="overview"){
        const release=await renderAccountingOverview(host,scoped,{
          days,onPeriod:value=>{days=value;return load("overview");},
          onExpense:()=>expenseDialog(scoped,()=>load("overview")),
          onJournal:()=>load("journal"),onCosts:()=>load("costs"),onDeliveries:()=>load("deliveries"),
          onReview:()=>load("reconciliation"),
          onReconcile:async()=>{
            const result=await scoped.api("/finance/wallet/reconcile",{method:"POST",body:{},timeout:45000});
            if(!scoped.current())return;
            toast("Сверено продаж: "+result.matched+". Осталось: "+result.remaining+
              (result.failed?". Не удалось проверить: "+result.failed:""));
            await load("overview");
          },
        });
        if(scoped.current())cleanup=release;else release?.();
      }
      else if(id==="journal")await renderJournal(scoped,host);
      else if(id==="deliveries")await renderDeliveries(scoped,host);
      else if(id==="promotions")await renderPromotionAudit(scoped,host);
      else if(id==="wallet")await renderWalletTransactions(scoped,host);
      else if(id==="reconciliation")await renderWalletReconciliation(scoped,host);
      else{
        const result=await ctx.api("/products");
        if(scoped.current())await renderCostWorkspace(scoped,host,result.products||[],selected);
      }
    }catch(error){
      if(scoped.current())host.replaceChildren(empty("Не удалось открыть финансовый раздел",
        error.message,button("Повторить",()=>load(active),"secondary","refresh"),"alert"));
    }
  }
  main.replaceChildren(button("Настройки магазина",ctx.settings,"quiet","back"),head,tabs,content);
  await load(active);
  return {dispose(){disposed=true;generation++;cleanup?.();}};
}
