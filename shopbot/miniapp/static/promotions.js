import { el, button, field, badge, empty, busy, dialog, toast, dateTime } from "./ui.js";
import { remote, perform, money, rubles } from "./actions.js";
export function listingRow(row,ctx) {
  return el("button",{type:"button",class:"resource-row",onclick:()=>ctx.open(row.product_id)},
    el("div",{},el("strong",{text:row.name}),el("small",{text:row.product_name||row.item_id})),
    badge(row.enabled?(row.bump_enabled?"Автоподнятие":"Привязан"):"Отключён",row.enabled?"good":""));
}
export function bindDialog(ctx,productId,onDone) {
  const reference=el("input",{type:"text",placeholder:"https://playerok.com/products/…",autocomplete:"off","aria-label":"Ссылка лота Playerok"});
  const error=el("p",{class:"form-error",role:"alert"});
  const submit=button("Привязать",()=>busy(submit,async()=>{
    error.textContent="";
    try {await remote(ctx,"/products/"+productId+"/bind",{reference:reference.value});
      popup.close();if(ctx.current()){toast("Лот привязан");await onDone();}
    }catch(failure){error.textContent=failure.message;}
  }),"primary","link");
  const popup=dialog("Привязать лот Playerok",el("div",{},field("Ссылка или ID объявления",reference,"Лот должен принадлежать подключённому аккаунту Playerok."),error),[submit]);
}
export async function renderPromotions(main,ctx) {
  const data=await ctx.api("/listings");if(!ctx.current())return null;
  const budget=data.budget;
  const amount=el("input",{type:"text",inputMode:"decimal",value:String(budget.cents/100),"aria-label":"Дневной бюджет в рублях"});
  const error=el("p",{class:"form-error",role:"alert"});
  const save=button("Сохранить бюджет",()=>busy(save,async()=>{
    error.textContent="";
    try {
      const result=await perform(ctx,"budget",null,{cents:money(amount.value,1000000),revision:budget.revision});
      if(result&&ctx.current()){dirty=false;ctx.changed(false);toast("Бюджет сохранён");ctx.reload();}
    }catch(failure){error.textContent=failure.message;}
  }),"primary","check");
  let dirty=false;amount.addEventListener("input",()=>{dirty=amount.value!==String(budget.cents/100);ctx.changed(dirty);});
  const list=el("div",{class:"resource-list"});
  data.listings.forEach(row=>list.append(listingRow(row,ctx)));
  if(!data.listings.length)list.append(empty("Нет привязанных лотов","Откройте товар и привяжите объявление Playerok.",button("Открыть товары",ctx.catalog,"primary","box")));
  const history=el("div",{class:"resource-list"});
  for(const row of budget.operations)history.append(el("div",{class:"resource-row"},
    el("div",{},el("strong",{text:row.name}),el("small",{text:dateTime(row.created_at)})),
    el("div",{class:"resource-meta"},el("strong",{text:rubles(row.cost)}),
      badge({succeeded:"Выполнено",failed:"Не списано",uncertain:"Нужна проверка",reserved:"В работе"}[row.state]||row.state,row.state==="uncertain"?"warn":""))));
  main.replaceChildren(el("div",{class:"page-head"},el("div",{},el("h1",{text:"Бюджет и история"}),el("p",{text:"Общий лимит расходов и выполненные операции. Настройки конкретных лотов находятся в карточках товаров."}))),
    el("section",{class:"panel"},el("h2",{text:"Дневной бюджет"}),
      el("p",{class:"callout",text:"Списано сегодня: "+rubles(budget.spent)+". Ожидает результата: "+rubles(budget.reserved)+". Сутки по UTC."}),
      field("Лимит в ₽",amount,"От 0 до 10 000 ₽. Ноль запрещает платные поднятия. Лимит одной операции задаётся в лоте."),error,save),
    el("h2",{class:"section-label",text:"Перейти к товару"}),list,
    el("h2",{class:"section-label",text:"Последние операции"}),budget.operations.length?history:el("p",{class:"hint",text:"Поднятий пока не было."}));
  return {isDirty:()=>dirty};
}
export async function renderListing(main,ctx,id,{embedded=false,onChanged=dirty=>ctx.changed(dirty),onUpdated=()=>ctx.reload()}={}) {
  const row=await ctx.api("/listings/"+id);if(!ctx.current())return null;
  let dirty=false;
  const enabled=el("input",{type:"checkbox",checked:Boolean(row.enabled),class:"switch","aria-label":"Привязка включена"});
  const mode=el("select",{"aria-label":"Режим автоподнятия"},
    el("option",{value:"off",text:"Выключено"}),
    el("option",{value:"interval",text:"По интервалу"}),
    el("option",{value:"position",text:"По позиции в выдаче"}));
  mode.value=row.bump_enabled?(row.bump_mode||"interval"):"off";
  const interval=el("input",{type:"number",min:30,max:10080,value:row.bump_minutes||240});
  const threshold=el("input",{type:"number",min:1,max:1000,value:row.bump_position_threshold||5});
  const cost=el("input",{type:"text",inputMode:"decimal",value:String(row.bump_max_cost/100)});
  const tariffSelect=el("select",{"aria-label":"Подтверждённый тариф обновления Premium"});
  function tariffs(offers=[]){
    const chosen=tariffSelect.value||row.bump_renewal_tariff_id||"";
    tariffSelect.replaceChildren(el("option",{value:"",text:"Выберите тариф после проверки Premium"}));
    if(chosen)tariffSelect.append(el("option",{value:chosen,text:"Сохранённый тариф: "+chosen}));
    for(const offer of offers.filter(t=>t.type==="PREMIUM"&&
      (t.booster_type===null||t.booster_type==="POSITION")&&t.cost>0)){
      if(![...tariffSelect.options].some(option=>option.value===offer.id))
        tariffSelect.append(el("option",{value:offer.id,
          text:(offer.name||"Premium")+" · "+rubles(offer.cost)+" · "+offer.id}));
    }
    tariffSelect.value=chosen;
  }
  tariffs();
  const consent=el("input",{type:"checkbox","aria-label":"Подтверждаю тариф обновления Premium"});
  const positional=el("div",{class:"lot-position-settings"},
    field("Поднимать, если позиция больше",threshold,"Например, 5 — поднимать начиная с позиции 6."),
    field("Тариф обновления Premium",tariffSelect,
      "Сначала нажмите «Проверить Premium и позицию» ниже. Сверьте выбранный тариф и цену с кнопкой «Обновить Премиум» на Playerok."),
    el("label",{class:"lot-consent"},consent,
      el("span",{text:"Я проверил на Playerok, что этот тариф — «Обновить Премиум», и разрешаю автоматические списания в пределах лимитов."})));
  const error=el("p",{class:"form-error",role:"alert"});
  function toggleMode(){
    positional.hidden=mode.value!=="position";
  }
  toggleMode();
  const values=()=>({
    enabled:enabled.checked,mode:mode.value,
    interval:mode.value==="off"?0:(interval.value===""?null:Number(interval.value)),
    cost:money(cost.value,100000),threshold:threshold.value===""?null:Number(threshold.value),
    renewal_tariff_id:mode.value==="position"?tariffSelect.value:"",
    confirmed:mode.value==="position"&&consent.checked,revision:row.revision,
  });
  const original=JSON.stringify(values());
  function changed(){try{dirty=JSON.stringify(values())!==original;}catch{dirty=true;}onChanged(dirty);}
  [enabled,mode,interval,threshold,cost,tariffSelect,consent].forEach(node=>node.addEventListener("input",()=>{
    if(node===mode)toggleMode();
    changed();
  }));
  const save=button("Сохранить настройки",()=>busy(save,async()=>{
    error.textContent="";
    try {if(await perform(ctx,"listing_save",id,values())){dirty=false;onChanged(false);toast("Настройки сохранены");await onUpdated();}}
    catch(failure){error.textContent=failure.message;}
  }),"primary","check");
  const bump=button("Поднять сейчас",()=>busy(bump,async()=>{
    if(dirty)throw new Error("Сначала сохраните изменения лота.");
    const result=await perform(ctx,"bump",id,{max_cost:row.bump_max_cost});
    if(result&&ctx.current()){toast(result.message||"Запрос обработан");await onUpdated();}
  }),"secondary","upload");
  const stop=button("Снять с продажи",()=>busy(stop,async()=>{
    if(await perform(ctx,"discontinue",id)){if(ctx.current()){dirty=false;onChanged(false);toast("Лот снят с продажи");await onUpdated();}}
  }),"danger","trash");
  const review=el("div",{class:"panel"});
  if(row.uncertain.length){
    review.append(el("h2",{text:"Проверьте списание в Playerok"}),el("p",{class:"callout warn",text:"Прошлая операция имеет неизвестный результат. Поднятия заблокированы до проверки истории списаний."}));
    for(const charged of [true,false]){
      const node=button(charged?"Списание было":"Списания не было",()=>busy(node,async()=>{
        if(await perform(ctx,"review",id,{charged})){if(ctx.current())await onUpdated();}
      }));review.append(node);
    }
  }
  const diagnosticsResult=el("div",{class:"resource-list"});
  const diagnosticsError=el("p",{class:"form-error",role:"alert"});
  const diagnosticsHint=el("p",{class:"hint",text:"Проверка только читает данные Playerok и не покупает продвижение. Позиция API может отличаться от места в выдаче покупателей."});
  const check=button("Проверить Premium и позицию",()=>busy(check,async()=>{
    diagnosticsError.textContent="";
    try {
      const data=await ctx.api("/listings/"+id+"/promotion-diagnostics");
      if(!ctx.current())return;
      tariffs(data.tariffs||[]);
      const status=data.priority||"Неизвестен";
      const position=data.priority_position===null?"Не предоставлена":String(data.priority_position);
      const expiry=data.status_expiration_date?dateTime(data.status_expiration_date):"Не предоставлен";
      if(data.position_fields_available===false){
        diagnosticsResult.replaceChildren(el("p",{class:"hint",text:"Playerok не поддерживает запрос расширенных полей. Позиция и срок статуса недоступны; показаны основные данные."}));
      }else diagnosticsResult.replaceChildren();
      const statusRows=el("div",{class:"resource-list"});
      statusRows.replaceChildren(
        el("div",{class:"resource-row"},el("div",{},
          el("strong",{text:"Приоритет: "+status}),
          el("small",{text:"Статус лота: "+(data.status||"неизвестен")}),
          el("small",{text:"Позиция приоритета (API): "+position}),
          el("small",{text:"Порядок (sequence): "+(data.sequence===null?"не предоставлен":String(data.sequence))}),
          el("small",{text:"Дата окончания статуса (API): "+expiry}),
          el("small",{text:"Проверено: "+dateTime(data.checked_at)}))),
        el("h3",{text:"Тарифы, доступные через API"}));
      diagnosticsResult.append(statusRows);
      if(!data.tariffs.length)diagnosticsResult.append(el("p",{class:"hint",text:"Тарифы не предоставлены."}));
      for(const tariff of data.tariffs){
        const detail=[tariff.type||"Тип неизвестен","Механизм: "+(tariff.booster_type||"не указан"),
          "Период API: "+(tariff.period===null?"не указан":String(tariff.period))].join(" · ");
        diagnosticsResult.append(el("div",{class:"resource-row"},
          el("div",{},el("strong",{text:tariff.name||tariff.id}),el("small",{text:detail})),
          el("strong",{text:rubles(tariff.cost)})));
      }
    }catch(failure){if(ctx.current())diagnosticsError.textContent=failure.message;}
  }),"secondary","search");
  const diagnostics=el("section",{class:"panel"},
    el("h2",{text:"Диагностика Premium"}),diagnosticsHint,check,diagnosticsError,diagnosticsResult);
  main.replaceChildren(...(embedded?[]:[button("Бюджет и история",ctx.promotions,"quiet","back"),
    el("div",{class:"page-head"},el("div",{},el("h1",{text:row.name}),el("p",{text:row.item_id})))]),
    el("section",{class:"panel"},el("div",{class:"switch-row"},el("div",{},el("h2",{text:"Привязка лота"}),el("p",{text:"Выключение привязки также останавливает расписание."})),enabled),
      field("Режим автоподнятия",mode,"По позиции: проверка каждые 10 минут, оплата только при ухудшении позиции."),
      field("Интервал / минимальная пауза между платежами, мин.",interval,
        "От 30 до 10 080 минут. Для режима по позиции рекомендуем 240 минут и более."),
      field("Максимум за поднятие, ₽",cost,"От 0 до 1000 ₽. Для платных поднятий также установите дневной бюджет."),positional,
      el("p",{class:"callout",text:"Последний результат: "+row.last_bump_result}),error,
      el("div",{class:"stock-actions"},save,bump,stop)),diagnostics,row.uncertain.length?review:document.createDocumentFragment());
  return {row,isDirty:()=>dirty};
}
