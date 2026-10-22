import { el, button, badge, empty, loading, busy, confirm, toast, copy, dateTime } from "./ui.js";
import { remote, perform, rubles } from "./actions.js";
import { renderOrderDeliveries } from "./order-deliveries.js";
import { dealStatus } from "./chat-content.js";
export const states = { received:"Новая",waiting_stock:"Ожидает склад",unmapped:"Лот не привязан",paused:"Пауза",queued:"В резерве",sending:"Отправка",uncertain:"Нужна проверка",sent:"Данные отправлены",delivered:"Выдано",held:"Остановлено",cancelled:"Возврат" };
export async function renderOrders(main, ctx) {
  let offset = 0, filter = "", generation = 0;
  const results = el("div");
  const select = el("select", {"aria-label":"Статус сделок"});
  select.append(el("option",{value:"",text:"Все статусы"}));
  for (const value of ["PENDING","PAID","SENT","CONFIRMED","ROLLED_BACK","FAILED"])
    select.append(el("option",{value,text:dealStatus(value)}));
  select.addEventListener("change",()=>{filter=select.value;offset=0;refresh();});
  async function refresh() {
    const version=++generation;results.replaceChildren(loading());
    try {
      const data=await ctx.api("/orders?offset="+offset+"&state="+encodeURIComponent(filter));
      if (!ctx.current()||version!==generation) return;
      const list=el("div",{class:"resource-list"});
      for (const order of data.orders) list.append(el("button",{type:"button",class:"resource-row",onclick:()=>ctx.order(order.id)},
        el("div",{},el("strong",{text:order.buyer}),
          el("small",{text:order.item_name || "Товар без названия"}),
          el("small",{},el("time",{dateTime:order.created_at || "",text:dateTime(order.created_at)}))),
        el("div",{class:"resource-meta"},el("strong",{text:rubles(Math.round(order.amount*100))}),
          badge(dealStatus(order.market_status) || "Статус неизвестен",
            ["ROLLED_BACK","FAILED"].includes(order.market_status)?"warn":order.market_status==="CONFIRMED"?"good":""))));
      if (!data.orders.length) list.append(empty("Сделок пока нет","Здесь появятся обнаруженные покупки Playerok.",null,"chat"));
      const back=button("Назад",()=>{offset=Math.max(0,offset-20);refresh();});
      const next=button("Далее",()=>{offset=data.next_offset;refresh();});
      back.disabled=!offset;next.disabled=data.next_offset===null;
      results.replaceChildren(list,el("div",{class:"pagination"},back,next));
    } catch(error){if(ctx.current())results.replaceChildren(empty("Не удалось загрузить сделки",error.message,button("Повторить",refresh)));}
  }
  main.replaceChildren(el("div",{class:"page-head"},el("div",{},el("h1",{text:"Сделки"}),el("p",{text:"Покупки, статусы и контроль выдачи."}))),
    el("div",{class:"toolbar"},select),results);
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
  const details=el("dl",{class:"details"});
  for(const [label,value] of [["Покупатель",order.buyer],["Сумма",rubles(Math.round(order.amount*100))],["Статус Playerok",dealStatus(order.market_status)||"Статус неизвестен"],["Лот",order.item_name||"Название лота недоступно"],["Обновлено",dateTime(order.updated_at)]])
    details.append(el("dt",{text:label}),el("dd",{text:value}));
  main.replaceChildren(button("Сделки",ctx.orders,"quiet","back"),
    el("div",{class:"page-head"},el("div",{},el("h1",{text:"Сделка"}),el("p",{class:"mono",text:order.id}))),
    el("section",{class:"panel"},details,order.reason?el("p",{class:"callout",text:order.reason}):null,
      el("div",{class:"stock-actions"},order.chat_id?button("Переписка с покупателем",()=>ctx.chat(order.chat_id),"secondary","chat"):null,order.history_imported?null:process,order.can_retry?retry:null)));
  if(ctx.shop?.role==="owner"){
    const costs=el("section",{class:"panel"},loading());main.append(costs);
    void renderOrderDeliveries(costs,ctx,id);
  }
  if(order.delivery_text)main.append(el("section",{class:"panel"},el("div",{class:"panel-title"},el("h2",{text:"Сохранённая выдача"}),button("Копировать",()=>copy(order.delivery_text),"secondary","copy")),
    el("pre",{class:"delivery-data",text:order.delivery_text})));
  return null;
}
