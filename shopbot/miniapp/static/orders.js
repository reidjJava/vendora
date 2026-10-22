import { el, button, badge, empty, loading, busy, confirm, toast, copy, dateTime } from "./ui.js";
import { remote, perform, rubles } from "./actions.js";
import { renderOrderDeliveries } from "./order-deliveries.js";
import { dealStatus } from "./chat-content.js";
export const states = { received:"Новая",waiting_stock:"Ожидает склад",unmapped:"Лот не привязан",paused:"Пауза",queued:"В резерве",sending:"Отправка",uncertain:"Нужна проверка",sent:"Данные отправлены",delivered:"Выдано",held:"Остановлено",cancelled:"Возврат" };
export async function renderOrders(main, ctx) {
  let offset = 0, filter = "", generation = 0;
  let currentPage = [], nextOffset = null;
  const results = el("div",{class:"deal-results"});
  const info = el("p",{class:"deal-list-count",role:"status"});
  const search = el("input",{type:"search",placeholder:"Покупатель или название товара…",
    "aria-label":"Поиск сделок на странице"});
  const select = el("select",{"aria-label":"Статус сделок"});
  select.append(el("option",{value:"",text:"Все статусы"}));
  for(const value of ["PENDING","PAID","SENT","CONFIRMED","ROLLED_BACK","FAILED"])
    select.append(el("option",{value,text:dealStatus(value)}));
  select.addEventListener("change",()=>{
    filter=select.value;offset=0;search.value="";void refresh();
  });
  search.addEventListener("input",draw);
  const back=button("Назад",()=>{offset=Math.max(0,offset-20);void refresh();},"secondary","back");
  const next=button("Далее",()=>{if(nextOffset!==null){offset=nextOffset;void refresh();}},"secondary","right");
  const pagination=el("nav",{class:"deal-pagination","aria-label":"Страницы сделок"},
    back,el("span",{class:"deal-page-label"}),next);
  function draw(){
    const query=search.value.trim().toLocaleLowerCase("ru");
    const filtered=currentPage.filter(order => !query
      || String(order.buyer||"").toLocaleLowerCase("ru").includes(query)
      || String(order.item_name||"").toLocaleLowerCase("ru").includes(query)
      || String(order.id||"").toLocaleLowerCase("ru").includes(query));
    const list=el("div",{class:"resource-list deal-list"});
    for(const order of filtered){
      const status=dealStatus(order.market_status)||"Статус неизвестен";
      const kind=["ROLLED_BACK","FAILED"].includes(order.market_status)?"warn"
        :order.market_status==="CONFIRMED"?"good":"";
      const amount=Number(order.amount);
      list.append(el("button",{type:"button",class:"resource-row deal-row",
        onclick:()=>ctx.order(order.id)},
        el("span",{class:"deal-row-body"},
          el("span",{class:"deal-row-heading"},
            el("strong",{class:"deal-buyer",text:order.buyer||"Покупатель"}),
            el("strong",{class:"deal-amount",text:Number.isFinite(amount)
              ?rubles(Math.round(amount*100)):"—"})),
          el("span",{class:"deal-item",text:order.item_name||"Товар без названия",
            title:order.item_name||"Товар без названия"}),
          el("span",{class:"deal-row-foot"},
            el("time",{class:"deal-date",dateTime:order.created_at||"",
              text:dateTime(order.created_at)}),
            badge(status,kind)))));
    }
    if(!filtered.length){
      list.append(empty(query?"Сделки не найдены":"Сделок пока нет",
        query?"Измените запрос. Поиск работает среди сделок на этой странице."
          :"Здесь появятся обнаруженные покупки Playerok.",
        query?button("Очистить поиск",()=>{search.value="";draw();search.focus();},
          "secondary","close"):null,"chat"));
    }
    info.textContent="Показано "+filtered.length+" из "+currentPage.length
      +" · поиск на текущей странице";
    back.disabled=!offset;
    next.disabled=nextOffset===null;
    pagination.querySelector(".deal-page-label").textContent="Страница "+(Math.floor(offset/20)+1);
    results.replaceChildren(list,pagination);
  }
  async function refresh(){
    const version=++generation;
    info.textContent="Загружаем сделки…";
    results.replaceChildren(loading());
    try{
      const data=await ctx.api("/orders?offset="+offset+"&state="+encodeURIComponent(filter));
      if(!ctx.current()||version!==generation)return;
      currentPage=data.orders||[];
      nextOffset=data.next_offset??null;
      draw();
    }catch(error){
      if(ctx.current()&&version===generation){
        info.textContent="Не удалось загрузить";
        results.replaceChildren(empty("Не удалось загрузить сделки",error.message,
          button("Повторить",()=>void refresh(),"secondary","refresh"),"alert"));
      }
    }
  }
  main.replaceChildren(el("div",{class:"page-head deal-list-header"},
    el("div",{},el("h1",{text:"Сделки"}),el("p",{text:"Покупки, статусы и контроль выдачи."}))),
    el("div",{class:"deal-toolbar"},
      el("label",{class:"deal-search"},search),select),
    info,results);
  await refresh();
}
export async function renderOrder(main,ctx,id) {
  const order=await ctx.api("/orders/"+encodeURIComponent(id));if(!ctx.current())return null;
  const process=button("Проверить и продолжить выдачу",()=>busy(process,async()=>{
    if(!(await confirm("Проверить сделку?","Бот проверит покупку и при необходимости продолжит выдачу оплаченного товара.","Проверить")))return;
    await remote(ctx,"/orders/"+encodeURIComponent(id)+"/process");
    if(ctx.current()){toast("Проверка выполнена");ctx.reload();}
  }),"primary","refresh");
  const retry=button("Повторить ту же выдачу",()=>busy(retry,async()=>{
    if(await perform(ctx,"retry",id)){if(ctx.current()){toast("Запрос обработан");ctx.reload();}}
  }),"danger","refresh");
  const marketStatus=dealStatus(order.market_status)||"Статус неизвестен";
  const statusKind=["ROLLED_BACK","FAILED"].includes(order.market_status)?"warn"
    :order.market_status==="CONFIRMED"?"good":"";
  const item=el("div",{class:"order-detail-field order-detail-item"},
    el("span",{text:"Лот"}),el("strong",{text:order.item_name||"Название лота недоступно"}));
  const updated=el("div",{class:"order-detail-field"},
    el("span",{text:"Обновлено"}),el("strong",{text:dateTime(order.updated_at)}));
  const details=el("section",{class:"panel order-detail-panel"},
    el("div",{class:"order-detail-top"},
      el("div",{class:"order-detail-person"},
        el("span",{class:"order-detail-label",text:"Покупатель"}),
        el("strong",{text:order.buyer||"Покупатель"})),
      el("div",{class:"order-detail-price"},
        el("span",{class:"order-detail-label",text:"Сумма"}),
        el("strong",{text:Number.isFinite(Number(order.amount))
          ?rubles(Math.round(Number(order.amount)*100)):"—"}))),
    el("div",{class:"order-detail-status"},
      el("span",{class:"order-detail-label",text:"Статус Playerok"}),
      badge(marketStatus,statusKind)),
    el("div",{class:"order-detail-fields"},item,updated),
    order.reason?el("p",{class:"callout order-reason",text:order.reason}):null,
    el("div",{class:"stock-actions order-detail-actions"},
      order.chat_id?button("Переписка с покупателем",()=>ctx.chat(order.chat_id),"secondary","chat"):null,
      order.history_imported?null:process,order.can_retry?retry:null));
  const reference=el("div",{class:"order-reference"},
    el("span",{class:"mono",text:order.id}),
    button("Копировать ID",()=>{copy(order.id);toast("ID сделки скопирован");},"quiet small","copy"));
  main.replaceChildren(button("Сделки",ctx.orders,"quiet","back"),
    el("div",{class:"page-head order-detail-heading"},
      el("div",{},el("h1",{text:"Сделка"}),reference)),
    details);
  if(ctx.shop?.role==="owner"){
    const costs=el("section",{class:"panel order-finance-panel"},loading());main.append(costs);
    void renderOrderDeliveries(costs,ctx,id);
  }
  if(order.delivery_text)main.append(el("section",{class:"panel order-saved-delivery"},
    el("div",{class:"panel-title"},el("h2",{text:"Сохранённая выдача"}),
      button("Копировать",()=>copy(order.delivery_text),"secondary","copy")),
    el("pre",{class:"delivery-data",text:order.delivery_text})));
  return null;
}
