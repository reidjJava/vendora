import { el, button, badge, empty, loading, busy, confirm, toast, copy, dateTime } from "./ui.js";
import { remote, perform, rubles } from "./actions.js";
import { renderOrderDeliveries } from "./order-deliveries.js";
import { dealStatus } from "./chat-content.js";
export const states = { received:"Новая",waiting_stock:"Ожидает склад",unmapped:"Лот не привязан",paused:"Пауза",queued:"В резерве",sending:"Отправка",uncertain:"Нужна проверка",sent:"Данные отправлены",delivered:"Выдано",held:"Остановлено",cancelled:"Возврат" };
function recoveryAdvice(order) {
  if(order.state==="delivered")return "Выдача завершена. При возврате сохраняйте изоляцию раскрытых данных.";
  if(order.state==="cancelled")return "Отмена или возврат. Сохранённые данные остаются закреплены за этой сделкой. Не возвращайте их в доступный склад; неизвестную отправку передайте на ручной разбор.";
  if(order.unresolved_send||["sending","uncertain"].includes(order.state))return "Результат отправки не подтверждён. Сверьте переписку и все части сохранённой выдачи. Отсутствие сообщения в истории не исключает задержку; при сомнении сохраните резерв и передайте заказ на ручной разбор.";
  if(order.state==="sent"||order.confirmed_messages>0&&order.confirmed_messages===order.total_messages)return "Сообщения подтверждены. Проверьте завершение статуса Playerok; повторная отправка данных не требуется.";
  if(order.state==="held")return "Проверьте оплату и спор на Playerok, затем сверьте переписку. Наличие резерва и сохранённых данных указано выше.";
  if(order.state==="paused")return "Проверьте причину паузы и настройки магазина. Сначала сверьте уже отправленные части и наличие резерва, затем продолжайте обработку.";
  if(order.state==="waiting_stock")return "Пополните склад связанного товара. После этого бот сможет продолжить обработку.";
  if(order.state==="unmapped")return "Привяжите лот к товару, затем проверьте сделку.";
  return "Проверьте доступность магазина и разрешение автовыдачи. Повторная покупка не нужна.";
}
export async function renderOrders(main, ctx) {
  let offset = 0, filter = "", generation = 0, searchTimer = null;
  let currentPage = [], nextOffset = null;
  const results = el("div",{class:"deal-results"});
  const info = el("p",{class:"deal-list-count",role:"status"});
  const search = el("input",{type:"search",placeholder:"Покупатель, товар или ID сделки…",
    "aria-label":"Поиск по всем сделкам магазина",maxLength:120});
  const select = el("select",{"aria-label":"Статус сделок"});
  select.append(el("option",{value:"",text:"Все сделки"}));
  const marketOptions=el("optgroup",{label:"Статус Playerok"});
  for(const value of ["PENDING","PAID","SENT","CONFIRMED","ROLLED_BACK","FAILED"])
    marketOptions.append(el("option",{value,text:dealStatus(value)}));
  const deliveryOptions=el("optgroup",{label:"Состояние выдачи"});
  deliveryOptions.append(el("option",{value:"attention",text:"Требуют внимания"}));
  for(const value of ["waiting_stock","unmapped","paused","queued","sending","uncertain","sent","delivered","held","cancelled"])
    deliveryOptions.append(el("option",{value,text:"Выдача: "+states[value]}));
  select.append(marketOptions,deliveryOptions);
  select.addEventListener("change",()=>{
    filter=select.value;offset=0;clearTimeout(searchTimer);void refresh();
  });
  search.addEventListener("input",()=>{
    // Invalidate an older response immediately while the user is still typing.
    ++generation;offset=0;clearTimeout(searchTimer);
    searchTimer=setTimeout(()=>void refresh(),300);
  });
  const back=button("Назад",()=>{offset=Math.max(0,offset-20);void refresh();},"secondary","back");
  const next=button("Далее",()=>{if(nextOffset!==null){offset=nextOffset;void refresh();}},"secondary","right");
  const pagination=el("nav",{class:"deal-pagination","aria-label":"Страницы сделок"},
    back,el("span",{class:"deal-page-label"}),next);
  function draw(){
    const filtered=currentPage;
    const list=el("div",{class:"resource-list deal-list"});
    for(const order of filtered){
      const status=dealStatus(order.market_status)||"Статус неизвестен";
      const kind=["ROLLED_BACK","FAILED"].includes(order.market_status)?"warn"
        :order.market_status==="CONFIRMED"?"good":"";
      const amount=Number(order.amount);
      list.append(el("button",{type:"button",class:"resource-row deal-row"
        + (["uncertain","held","waiting_stock","unmapped"].includes(order.state)?" needs-review":""),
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
            badge(status,kind),
            badge("Выдача: "+(states[order.state]||"Требует проверки"),
              ["uncertain","held","paused","sending"].includes(order.state)?"warn":"")))));
    }
    if(!filtered.length){
      const active=Boolean(search.value.trim()||filter);
      list.append(empty(active?"Сделки не найдены":"Сделок пока нет",
        active?"Попробуйте другой запрос или измените статус. Поиск охватывает все сделки магазина."
          :"Здесь появятся обнаруженные покупки Playerok.",
        active?button("Сбросить фильтры",()=>{
          search.value="";select.value="";filter="";offset=0;void refresh();search.focus();
        },"secondary","close"):null,"chat"));
    }
    info.textContent="Сделок на странице: "+filtered.length
      +(nextOffset!==null?" · есть следующие":"")
      +(search.value.trim()?" · поиск по всему магазину":"");
    back.disabled=!offset;
    next.disabled=nextOffset===null;
    pagination.querySelector(".deal-page-label").textContent="Страница "+(Math.floor(offset/20)+1);
    results.replaceChildren(list,pagination);
  }
  async function refresh(){
    if(!ctx.current())return;
    const version=++generation;
    info.textContent="Загружаем сделки…";
    back.disabled=next.disabled=true;
    results.replaceChildren(loading());
    try{
      const data=await ctx.api("/orders?offset="+offset+"&state="+encodeURIComponent(filter)
        +"&q="+encodeURIComponent(search.value.trim()));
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
  const reviewed=el("input",{type:"checkbox"});
  const retry=button("Повторить после ручной сверки",()=>busy(retry,async()=>{
    if(!reviewed.checked)return;
    if(await perform(ctx,"retry",id,{reviewed:true})){if(ctx.current()){toast("Запрос обработан");ctx.reload();}}
  }),"danger","refresh");
  retry.disabled=true;
  reviewed.addEventListener("change",()=>{retry.disabled=!reviewed.checked;});
  const review=order.can_retry?el("section",{class:"order-recovery-review"},
    el("p",{text:"Ручной повтор может создать дубликат, если Playerok задержал сообщение. Бот ещё раз сверит историю и использует те же данные."}),
    el("label",{class:"order-review-check"},reviewed,
      el("span",{text:"Я вручную сверил переписку и все части выдачи: сообщения с неподтверждёнными частями не найдены."})),retry):null;
  const marketStatus=dealStatus(order.market_status)||"Статус неизвестен";
  const statusKind=["ROLLED_BACK","FAILED"].includes(order.market_status)?"warn"
    :order.market_status==="CONFIRMED"?"good":"";
  const item=el("div",{class:"order-detail-field order-detail-item"},
    el("span",{text:"Лот"}),el("strong",{text:order.item_name||"Название лота недоступно"}));
  const updated=el("div",{class:"order-detail-field"},
    el("span",{text:"Обновлено"}),el("strong",{text:dateTime(order.updated_at)}));
  const field=(title,text)=>el("div",{class:"order-detail-field"},
    el("span",{text:title}),el("strong",{text}));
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
    el("div",{class:"order-detail-status"},
      el("span",{class:"order-detail-label",text:"Состояние выдачи"}),
      badge(states[order.state]||"Требует проверки",["uncertain","held","paused","sending"].includes(order.state)?"warn":"")),
    el("div",{class:"order-detail-fields"},item,updated),
    el("div",{class:"order-detail-fields order-recovery-facts"},
      field("Последняя попытка отправки",order.delivery_attempted_at?dateTime(order.delivery_attempted_at):"Время не сохранено"),
      field("Уникальный товар",order.has_reserve?"Закреплён за сделкой":"Нет закреплённой единицы"),
      field("Сохранённая выдача",order.has_saved_delivery?"Данные сохранены":"Данных пока нет"),
      field("Подтверждённые сообщения",Number(order.total_messages)>0
        ?Number(order.confirmed_messages||0)+" из "+order.total_messages:"Нет подтверждений")),
    order.reason?el("p",{class:"callout order-reason",text:order.reason}):null,
    el("p",{class:"callout order-recovery-advice",text:recoveryAdvice(order)}),
    el("div",{class:"stock-actions order-detail-actions"},
      order.chat_id?button("Переписка с покупателем",()=>ctx.chat(order.chat_id),"secondary","chat"):null,
      order.history_imported||["cancelled","delivered"].includes(order.state)?null:process),review);
  const reference=el("div",{class:"order-reference"},
    el("span",{class:"mono",text:order.id}),
    button("Копировать ID",()=>{copy(order.id);toast("ID сделки скопирован");},"quiet small","copy"));
  main.replaceChildren(button(ctx.orderBackLabel||"Сделки",ctx.orderBack||ctx.orders,"quiet","back"),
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
