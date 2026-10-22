import { el, icon, button, field, badge, busy, dialog, toast, dateTime } from "./ui.js";
import { remote, perform, money, rubles } from "./actions.js";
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
export async function renderPromotionFinances(container,ctx,{onChanged=dirty=>ctx.changed(dirty)}={}) {
  const data=await ctx.api("/listings");
  if(!ctx.current())return null;
  const budget=data.budget;
  const amount=el("input",{type:"text",inputMode:"decimal",value:String(budget.cents/100),
    "aria-label":"Дневной бюджет продвижения в рублях"});
  const error=el("p",{class:"form-error",role:"alert"});
  const initialAmount=amount.value;
  let dirty=false;
  amount.addEventListener("input",()=>{
    dirty=amount.value!==initialAmount;
    onChanged(dirty);
  });
  const save=button("Сохранить дневной лимит",()=>busy(save,async()=>{
    error.textContent="";
    try{
      const updated=await perform(ctx,"budget",null,{cents:money(amount.value,1000000),revision:budget.revision});
      if(updated&&ctx.current()){
        dirty=false;onChanged(false);toast("Лимит продвижения сохранён");ctx.reload();
      }
    }catch(failure){error.textContent=failure.message;}
  }),"primary","check");
  const remaining=Math.max(0,budget.cents-budget.spent-budget.reserved);
  const used=budget.spent+budget.reserved;
  const stats=el("div",{class:"promotion-budget-stats"},
    el("div",{class:"promotion-budget-stat"},
      el("span",{text:"Потрачено сегодня"}),el("strong",{text:rubles(budget.spent)})),
    el("div",{class:"promotion-budget-stat"},
      el("span",{text:"В ожидании"}),el("strong",{text:rubles(budget.reserved)})),
    el("div",{class:"promotion-budget-stat promotion-budget-stat-remaining"},
      el("span",{text:"Осталось на сегодня"}),el("strong",{text:rubles(remaining)})));
  const progressFill=el("span",{class:"promotion-progress-fill"});
  progressFill.style.width=(budget.cents>0?Math.min(100,Math.max(0,used/budget.cents*100)):0)+"%";
  const progress=budget.cents>0?el("div",{class:"promotion-progress"},
    el("div",{class:"promotion-progress-label"},
      el("span",{text:"Использовано и зарезервировано"}),
      el("strong",{text:rubles(used)+" из "+rubles(budget.cents)})),
    el("div",{class:"promotion-progress-track",role:"progressbar",
      "aria-label":"Доля использованного и зарезервированного бюджета",
      "aria-valuemin":0,"aria-valuemax":100,
      "aria-valuenow":Math.round(Math.min(100,Math.max(0,used/budget.cents*100)))},
      progressFill)):null;
  const budgetPanel=el("section",{class:"panel promotion-budget-panel"},
    el("div",{class:"promotion-panel-heading"},
      el("div",{},el("h2",{text:"Дневной бюджет"}),
        el("p",{text:"Один лимит на платные поднятия и обновления Premium. Перевыставление после продажи оплачивается отдельно и не ограничено этим бюджетом."})),
      badge(budget.cents===0?"Платные поднятия выключены":
        used>=budget.cents?"Лимит исчерпан":"Лимит установлен",
        budget.cents===0?"":used<budget.cents?"good":"warn")),
    stats,
    budget.cents===0?el("p",{class:"promotion-budget-note",role:"status"},
      icon("pause"),el("span",{text:"Лимит 0 ₽ — платные поднятия отключены для всех товаров магазина. Перевыставление после продажи продолжает работать."})):progress,
    el("div",{class:"promotion-budget-editor"},
      field("Дневной лимит, ₽",amount),
      save),
    el("p",{class:"promotion-budget-hint",
      text:"Настройки отдельных поднятий находятся в карточках товаров. Лимит общий; сутки считаются по UTC."}),
    error);
  const history=el("div",{class:"resource-list promotion-history-list"});
  for(const operation of budget.operations){
    const status={succeeded:"Выполнено",failed:"Без списания",uncertain:"Требует проверки",reserved:"В обработке"}[operation.state]||operation.state;
    const severity=operation.state==="uncertain"?"warn":operation.state==="succeeded"?"good":"";
    history.append(el("div",{class:"promotion-operation"},
      el("div",{class:"promotion-operation-main"},
        el("strong",{text:operation.name}),
        operation.purpose==="republication"?el("small",{text:"Перевыставление после продажи · вне дневного бюджета"}):null,
        el("time",{text:dateTime(operation.created_at)})),
      el("div",{class:"promotion-operation-meta"},
        el("strong",{text:rubles(operation.cost)}),
        badge(status,severity))));
  }
  const historyPanel=el("section",{class:"panel promotion-history-panel"},
    el("div",{class:"promotion-panel-heading"},
      el("div",{},el("h2",{text:"История продвижения"}),
        el("p",{text:"Поднятия, обновления Premium и операции, требующие проверки."})),
      budget.operations.length?badge(String(budget.operations.length)):null),
    budget.operations.length?history:el("div",{class:"promotion-history-empty"},
      el("span",{class:"promotion-history-empty-icon"},icon("trend")),
      el("div",{},el("strong",{text:"Операций пока нет"}),
        el("p",{text:"Включите автоподнятие в настройках нужного товара, чтобы начать продвижение."}))),
    button(budget.operations.length?"К товарам":"Настроить продвижение товара",
      ctx.catalog,"secondary","box"));
  container.replaceChildren(budgetPanel,historyPanel);
  return {isDirty:()=>dirty};
}

export async function renderListing(main,ctx,id,{embedded=false,onChanged=dirty=>ctx.changed(dirty),onUpdated=()=>ctx.reload()}={}) {
  const row=await ctx.api("/listings/"+id); if(!ctx.current())return null;
  let dirty=false, checked=null, budget=null, checking=false;
  const initialMode=row.bump_enabled?(row.bump_mode||"interval"):"off";
  let selectedMode=initialMode, availableOffers=[];
  const enabled=el("input",{type:"checkbox",class:"switch",checked:Boolean(row.enabled),"aria-label":"Объявление подключено"});
  const interval=el("input",{type:"number",min:30,max:10080,step:1,value:row.bump_minutes||240,"aria-label":"Минимальная пауза в минутах"});
  const threshold=el("input",{type:"number",min:1,max:1000,step:1,value:row.bump_position_threshold||5,"aria-label":"Порог места в списке"});
  const cost=el("input",{type:"text",inputMode:"decimal",value:String(row.bump_max_cost/100),"aria-label":"Максимальная цена за поднятие в рублях"});
  const tariffSelect=el("select",{"aria-label":"Услуга обновления Premium",disabled:true},
    el("option",{value:"",text:"Сначала проверьте объявление"}));
  const consent=el("input",{type:"checkbox","aria-label":"Подтверждаю обновление Premium",disabled:true});
  const consentLabel=el("span",{text:"Я сверил услугу и стоимость с кнопкой «Обновить Премиум» на Playerok."});
  const error=el("p",{class:"form-error",role:"alert"});
  const diagnosticsError=el("p",{class:"form-error",role:"alert"});
  const budgetError=el("p",{class:"form-error",role:"alert"});
  const checkResult=el("div",{class:"lot-check-result","aria-live":"polite"});
  const offerInfo=el("p",{class:"lot-assist",text:"Стоимость уточним после проверки объявления."});
  const budgetStatus=el("div",{class:"lot-budget-status","aria-live":"polite"},el("p",{class:"hint",text:"Загружаем лимит расходов магазина…"}));
  const budgetInput=el("input",{type:"text",inputMode:"decimal",value:"0",disabled:true,"aria-label":"Общий дневной бюджет в рублях"});
  const summaryTitle=el("strong");
  const summaryBody=el("p");
  const summary=el("div",{class:"lot-forecast","aria-live":"polite"},summaryTitle,summaryBody);
  const modeRadios=[];
  const modeCards=el("div",{class:"lot-mode-grid",role:"radiogroup","aria-label":"Как поднимать объявление"});
  for(const [value,title,description,glyph] of [
    ["off","Не поднимать","Продавать без автоматического продвижения.","pause"],
    ["position","Когда опустится ниже","Проверять место и платить только при необходимости.","eye"],
    ["interval","Через определённое время","Поднимать регулярно, даже если место хорошее.","refresh"]
  ]){
    const radio=el("input",{type:"radio",name:"lot-mode-"+id,value,checked:selectedMode===value});
    const tile=el("label",{class:"lot-mode-card"},radio,
      el("span",{class:"lot-mode-icon"},icon(glyph)),
      el("span",{class:"lot-mode-copy"},el("strong",{text:title}),el("small",{text:description})),
      el("span",{class:"lot-mode-indicator", "aria-hidden":"true"}));
    modeCards.append(tile);modeRadios.push(radio);
  }
  const positionBlock=el("div",{class:"lot-mode-body"});
  const intervalBlock=el("div",{class:"lot-mode-body"});
  const limitsBlock=el("div",{class:"lot-mode-body"});
  const consentRow=el("label",{class:"lot-confirm-choice"},consent,consentLabel);
  const checkButton=button("Проверить объявление бесплатно",()=>refreshDiagnostics(),"secondary","refresh");
  checkButton.classList.add("lot-full-action");
  const tariffsHelp=el("p",{class:"lot-assist",text:"Сначала сравните найденную цену с ценой в окне «Поднять в топ» на Playerok. Если цены отличаются, не включайте автоматику."});
  const pickedOffer=()=>availableOffers.find(offer=>offer.id===tariffSelect.value)||null;
  const useOfferPrice=button("Установить эту цену как лимит",()=>{
    const offer=pickedOffer();
    if(!offer)return;
    cost.value=String(offer.cost/100);
    update();
  },"secondary small");
  useOfferPrice.disabled=true;
  const positionHint=el("p",{class:"hint",text:"Например: при пороге 5 бот пропустит места 1–5 и рассмотрит поднятие с 6-го. Место берётся из API Playerok и может не совпадать с видимой выдачей."});
  const placePresets=el("div",{class:"lot-presets"});
  for(const n of [3,5,10]){
    const preset=button("Топ-"+n,()=>{threshold.value=String(n);update();},"secondary small");
    placePresets.append(preset);
  }
  const minInterval=el("div",{class:"lot-inline-help",text:"От 30 минут до 7 дней. Для начала рекомендуем 4 часа."});
  const checkStep=(n,title,description)=>el("div",{class:"lot-step-heading"},
    el("span",{class:"lot-step-number",text:String(n)}),
    el("div",{},el("h3",{text:title}),el("p",{text:description})));
  positionBlock.append(
    checkStep(1,"Проверяем Premium","Убедимся, что объявление активно, и посмотрим место и стоимость. Денег не спишем."),
    checkButton,diagnosticsError,checkResult,
    el("div",{class:"lot-step-divider"}),
    checkStep(2,"Когда нужно поднять?","Выбери, насколько высоко хочешь видеть объявление."),
    field("Поднять, если объявление ниже этого места",threshold),placePresets,positionHint,
    el("div",{class:"lot-step-divider"}),
    checkStep(3,"Какую услугу оплачивать?","Выбери обновление Premium, а не покупку другого продвижения."),
    field("Найденная услуга",tariffSelect),offerInfo,useOfferPrice,tariffsHelp,consentRow);
  intervalBlock.append(
    el("p",{class:"lot-assist",text:"Этот способ оплачивает продвижение регулярно, независимо от текущего места. Если нужен контроль расходов, лучше выберите режим «Когда опустится ниже»."}));
  const budgetSave=button("Изменить дневной лимит",()=>busy(budgetSave,async()=>{
    budgetError.textContent="";
    if(!budget){budgetError.textContent="Не удалось получить текущий лимит. Повторите позже.";return;}
    try{
      const value=money(budgetInput.value,1000000);
      const done=await perform(ctx,"budget",null,{cents:value,revision:budget.revision});
      if(done&&ctx.current()){await refreshBudget();toast("Дневной лимит обновлён");}
    }catch(failure){budgetError.textContent="Не удалось сохранить лимит. Попробуйте ещё раз.";}
  }),"secondary small");
  limitsBlock.append(
    checkStep(4,"Защита от лишних трат","Ограничения действуют для каждого платного поднятия."),
    field("Не дороже за один раз, ₽",cost,"Если Playerok запросит больше этой суммы, оплата не пройдёт."),
    field("Минимальная пауза между поднятиями",interval,
      "В минутах: 240 = 4 часа, 1440 = 1 день."),minInterval,
    el("div",{class:"lot-budget-box"},
      el("h3",{text:"Общий лимит магазина на день"}),budgetStatus,
      el("div",{class:"lot-budget-edit"},field("Лимит в день, ₽",budgetInput),budgetSave),
      budgetError,el("p",{class:"hint",text:"Один общий лимит на все товары. 0 ₽ запрещает платные поднятия. Сутки считаются по UTC."})));
  const save=button("Сохранить настройки",()=>busy(save,async()=>{
    error.textContent="";
    try{
      const params=values();
      if(selectedMode==="position"){
        const offer=pickedOffer();
        if(!checked||checked.status!=="APPROVED"||checked.priority!=="PREMIUM"||
            !Number.isInteger(checked.priority_position)||checked.priority_position<1){
          error.textContent="Не удалось подтвердить активный Premium и место объявления. Нажмите «Проверить объявление».";return;
        }
        if(!offer||!consent.checked){error.textContent="Сначала проверьте услугу обновления Premium и подтвердите её стоимость.";return;}
        if(offer.cost>params.cost){error.textContent="Цена услуги выше лимита за один раз. Измените лимит или выберите другой тариф.";return;}
      }
      if(await perform(ctx,"listing_save",id,params)){
        dirty=false;onChanged(false);toast(selectedMode==="off"?"Автоподнятие выключено":"Настройки продвижения сохранены");
        await onUpdated();
      }
    }catch(failure){error.textContent=failure.message||"Не удалось сохранить настройки.";}
  }),"primary","check");
  const manual=button("Поднять вручную",()=>busy(manual,async()=>{
    if(dirty){toast("Сначала сохраните изменения объявления.","error");return;}
    try{
      const done=await perform(ctx,"bump",id,{max_cost:row.bump_max_cost});
      if(done&&ctx.current()){toast(done.message||"Запрос обработан");await onUpdated();}
    }catch(failure){toast(failure.message||"Не удалось поднять объявление.","error");}
  }),"secondary","upload");
  const stop=button("Снять с продажи на Playerok",()=>busy(stop,async()=>{
    if(await perform(ctx,"discontinue",id)){if(ctx.current()){dirty=false;onChanged(false);toast("Объявление снято с продажи");await onUpdated();}}
  }),"danger","trash");
  const review=el("div",{class:"lot-review"});
  if(row.uncertain.length){
    review.append(el("h3",{text:"Проверьте прошлое списание"}),
      el("p",{class:"callout warn",text:"Результат предыдущей оплаты неизвестен. Повторы заблокированы, пока вы не проверите списание в Playerok."}));
    for(const charged of [true,false]){
      const node=button(charged?"Деньги списались":"Деньги не списались",()=>busy(node,async()=>{
        if(await perform(ctx,"review",id,{charged})){if(ctx.current())await onUpdated();}
      }),"secondary");
      review.append(node);
    }
  }
  const enabledRow=el("div",{class:"lot-enabled-row"},
    el("div",{},el("strong",{text:"Объявление подключено"}),
      el("p",{text:"Если выключить, остановятся и выдача, и продвижение этого объявления."})),enabled);
  const settingsPanel=el("section",{class:"panel lot-config-panel"},
    el("div",{class:"lot-intro"},el("div",{},
      el("h2",{text:"Автоподнятие на Playerok"}),
      el("p",{text:"Выберите удобный способ. При необходимости бот поднимет объявление, соблюдая ваши лимиты."})),
      badge(row.bump_enabled?"Включено":"Выключено",row.bump_enabled?"good":"")),
    modeCards,positionBlock,intervalBlock,limitsBlock,summary,error,
    el("div",{class:"lot-save-actions"},save));
  const extras=el("details",{class:"lot-extras"},
    el("summary",{},el("span",{text:"Дополнительные действия"}),icon("down")),
    el("div",{class:"lot-extras-body"},
      enabledRow,el("p",{class:"hint",text:"Поднять вручную можно независимо от расписания. Playerok может списать деньги; перед действием появится подтверждение."}),
      manual,review,stop,el("p",{class:"hint",text:"ID объявления: "+row.item_id})));
  main.replaceChildren(...(embedded?[]:[
    button("К настройкам магазина",ctx.settings,"quiet","back"),
    el("div",{class:"page-head"},el("h1",{text:row.name}))]),
    settingsPanel,extras);

  function values(){
    return {
      enabled:enabled.checked,mode:selectedMode,
      interval:selectedMode==="off"?0:(interval.value===""?null:Number(interval.value)),
      cost:money(cost.value,100000),threshold:threshold.value===""?null:Number(threshold.value),
      renewal_tariff_id:selectedMode==="position"?tariffSelect.value:"",
      confirmed:selectedMode==="position"&&consent.checked,revision:row.revision
    };
  }
  const original=JSON.stringify(values());
  function formatMinutes(n){
    return n===240?"4 часа":n===60?"1 час":n===1440?"1 день":n>=60&&n%60===0?(n/60)+" ч":n+" мин";
  }
  function summaryUpdate(){
    let costText="";try{costText=rubles(money(cost.value,100000));}catch{costText="указанного лимита";}
    if(selectedMode==="off"){
      summaryTitle.textContent="Автоматическое поднятие выключено";
      summaryBody.textContent="Объявление остаётся в продаже. Автоматических расходов не будет.";
    }else if(selectedMode==="interval"){
      summaryTitle.textContent="По расписанию: каждые "+formatMinutes(Number(interval.value));
      summaryBody.textContent="Бот будет поднимать объявление регулярно, даже если оно уже находится наверху. За раз — не дороже "+costText+".";
    }else{
      const place=threshold.value||"—";
      summaryTitle.textContent="Когда объявление окажется ниже "+place+"-го места";
      summaryBody.textContent="Бот проверяет место каждые 10 минут и при необходимости поднимает объявление. Не чаще, чем раз в "+formatMinutes(Number(interval.value))+", и не дороже "+costText+" за раз.";
    }
    if(selectedMode!=="off"&&!enabled.checked)summaryBody.textContent+=" Объявление отключено, поэтому автоматических действий не будет.";
    if(selectedMode!=="off"&&budget&&budget.cents===0)summaryBody.textContent+=" Общий дневной лимит 0 ₽: платных поднятий не будет.";
  }
  function update(){
    positionBlock.hidden=selectedMode!=="position";
    intervalBlock.hidden=selectedMode!=="interval";
    limitsBlock.hidden=selectedMode==="off";
    for(const radio of modeRadios)radio.closest(".lot-mode-card").classList.toggle("selected",radio.checked);
    save.textContent=selectedMode==="off"?"Сохранить и выключить":selectedMode==="position"?"Сохранить и включить":"Сохранить расписание";
    summaryUpdate();
    try{dirty=JSON.stringify(values())!==original;}catch{dirty=true;}
    onChanged(dirty);
  }
  async function refreshBudget(){
    try{
      const data=await ctx.api("/listings");
      if(!ctx.current()||!main.isConnected)return;
      budget=data.budget;
      budgetInput.disabled=false;
      budgetInput.value=String(budget.cents/100);
      budgetStatus.replaceChildren(
        badge(budget.cents?"Лимит "+rubles(budget.cents):"Лимит 0 ₽",budget.cents?"good":"warn"),
        el("span",{text:"Потрачено сегодня: "+rubles(budget.spent)+". В ожидании: "+rubles(budget.reserved)+". "}));
      summaryUpdate();
    }catch{
      budgetStatus.replaceChildren(el("span",{class:"hint",text:"Не удалось загрузить дневной лимит. Повторите позже."}));
    }
  }
  function populateOffers(data){
    checked=data;
    availableOffers=(data.tariffs||[]).filter(t=>t.type==="PREMIUM"&&
      (t.booster_type===null||t.booster_type==="POSITION")&&Number.isInteger(t.cost)&&t.cost>0);
    const saved=row.bump_renewal_tariff_id||"";
    const previous=tariffSelect.value||saved;
    tariffSelect.replaceChildren(el("option",{value:"",text:"Выберите услугу"}));
    for(const offer of availableOffers){
      tariffSelect.append(el("option",{value:offer.id,
        text:(offer.name||"Premium")+" — "+rubles(offer.cost)}));
    }
    const found=availableOffers.some(offer=>offer.id===previous);
    tariffSelect.value=found?previous:availableOffers.length===1?availableOffers[0].id:"";
    tariffSelect.disabled=!availableOffers.length;
    consent.checked=false;
    consent.disabled=!availableOffers.length;
    updateOffer();
  }
  function updateOffer(){
    const offer=pickedOffer();
    useOfferPrice.disabled=!offer;
    if(!offer){offerInfo.textContent="Подходящее обновление Premium не найдено. Автоматические списания останутся выключены.";consent.disabled=true;}
    else{
      consent.disabled=false;
      offerInfo.replaceChildren(
        el("strong",{text:"Playerok предлагает "+rubles(offer.cost)}),
        el("span",{text:" за обновление. Проверьте, что цена совпадает с кнопкой «Поднять в топ» на сайте."}));
      consentLabel.textContent="Я сверил с Playerok: кнопка «Обновить Премиум» стоит "+rubles(offer.cost)+".";
    }
  }
  async function refreshDiagnostics(){
    if(checking)return;
    checking=true;checkButton.disabled=true;checkButton.setAttribute("aria-busy","true");
    diagnosticsError.textContent="";
    checkResult.replaceChildren(el("p",{class:"hint",text:"Проверяем объявление…"}));
    try{
      const data=await ctx.api("/listings/"+id+"/promotion-diagnostics");
      if(!ctx.current()||!main.isConnected)return;
      populateOffers(data);
      const active=data.status==="APPROVED"&&data.priority==="PREMIUM";
      const position=Number.isInteger(data.priority_position)&&data.priority_position>0
        ?data.priority_position:null;
      checkResult.replaceChildren(
        el("div",{class:"lot-verified-row"},
          badge(active?"Premium активен":data.priority==="PREMIUM"?"Объявление не опубликовано":"Premium не активен",active?"good":"warn"),
          el("strong",{text:position!==null?"Место по данным Playerok: "+position:"Место не определено"})),
        el("p",{class:"hint",text:"Проверено: "+dateTime(data.checked_at)+". Место по API может отличаться от фактического места в выдаче."}));
      if(!active||position===null){
        diagnosticsError.textContent="Для автоматического поднятия по месту нужен опубликованный лот с активным Premium и определённым местом.";
      }
      if(!availableOffers.length){
        diagnosticsError.textContent+=" Не удалось найти подходящую услугу обновления.";
      }
      update();
    }catch{
      checked=null;availableOffers=[];tariffSelect.disabled=true;consent.checked=false;consent.disabled=true;
      tariffSelect.replaceChildren(el("option",{value:"",text:"Проверка пока недоступна"}));
      checkResult.replaceChildren();
      diagnosticsError.textContent="Не удалось проверить объявление. Повторите попытку позже.";
      update();
    }finally{checking=false;checkButton.disabled=false;checkButton.removeAttribute("aria-busy");}
  }
  for(const radio of modeRadios)radio.addEventListener("change",()=>{
    if(!radio.checked)return;
    selectedMode=radio.value;error.textContent="";update();
    if(selectedMode==="position"&&!checked)void refreshDiagnostics();
  });
  [enabled,interval,threshold,cost].forEach(node=>node.addEventListener("input",update));
  tariffSelect.addEventListener("change",()=>{consent.checked=false;updateOffer();update();});
  consent.addEventListener("change",update);
  update();
  void refreshBudget();
  if(selectedMode==="position")void refreshDiagnostics();
  return {row,isDirty:()=>dirty};
}
