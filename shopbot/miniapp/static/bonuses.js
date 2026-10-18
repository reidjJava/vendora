import {el,button,field,badge,confirm,dialog,busy,toast,dateTime,loading,empty} from "./ui.js";

const kinds=[
  ["unique","Аккаунты и ключи","Каждому покупателю — отдельные данные."],
  ["text","Текст или промокод","Один подарок можно отправлять много раз."],
  ["link","Ссылка","Ссылка на дополнительный материал."],
  ["manual","Вручную","Напоминание продавцу выполнить обещанный подарок."],
];
const states={sent:"Выдан",manual:"Ожидает выдачи",reserved:"Подготовлен",sending:"Отправляется",uncertain:"Нужна проверка"};

export async function renderBonuses(container,ctx,productId,current,onChanged){
  const path="/products/"+productId+"/bonus";
  let base=await ctx.api(path);
  if(!current())return null;
  let dirty=false;
  const toggle=el("input",{type:"checkbox",class:"switch",checked:base.enabled,"aria-label":"Бонус включён"});
  const trigger=el("select",{"aria-label":"Когда выдавать подарок"},
    el("option",{value:"purchase",text:"После успешной покупки"}),
    el("option",{value:"review",text:"После любого честного отзыва"}));
  trigger.value=base.trigger;
  const kind=el("select",{"aria-label":"Тип бонуса"});
  for(const [code,title]of kinds)kind.append(el("option",{value:code,text:title}));
  kind.value=base.kind;
  const payload=el("textarea",{rows:4,value:base.payload,placeholder:"Содержимое подарка","aria-label":"Содержимое бонуса"});
  const template=el("textarea",{rows:4,value:base.template,"aria-label":"Сообщение о бонусе"});
  const preview=el("div",{class:"preview-bubble"});
  const error=el("p",{class:"form-error",role:"alert"});
  const stockPanel=el("section",{class:"panel bonus-stock-panel"});
  let lastImport=null;
  const historyPanel=el("section",{class:"panel"});
  const modeHint=el("p",{class:"hint"});
  const hintReview=el("p",{class:"hint"});
  const payloadField=field("Что получит покупатель",payload,
    "Этот подарок можно выдавать многократно. Для уникальных аккаунтов используйте отдельный склад.");
  const messages=el("section",{class:"panel"},
    el("h2",{text:"Сообщение покупателю"}),
    el("p",{class:"hint",text:"{bonus} — содержимое подарка, {product} — товар, {order_id} — номер сделки."}),
    field("Текст сообщения",template),
    el("div",{class:"preview-label",text:"Предпросмотр"}),preview);
  const save=button("Сохранить бонус",()=>busy(save,saveConfig),"primary","check");
  const configPanel=el("section",{class:"panel"},
    el("div",{class:"panel-title"},el("div",{},el("h2",{text:"Подарок покупателю"}),
      el("p",{text:"Дополнительный бонус, который выдаётся отдельно от основного товара."})),
      toggle),
    field("Когда отправлять подарок",trigger),
    hintReview,
    field("Тип подарка",kind),
    modeHint,payloadField,error,save);
  container.replaceChildren(
    el("div",{class:"bonus-intro"},el("h2",{text:"Бонусы"}),el("p",{class:"hint",
      text:"Добавьте подарок после покупки или честного отзыва. Оценка и текст отзыва не влияют на бонус."})),
    configPanel,stockPanel,messages,historyPanel);

  const values=()=>({enabled:toggle.checked,trigger:trigger.value,kind:kind.value,
    payload:kind.value==="unique"?"":payload.value,template:template.value});
  let original=JSON.stringify({enabled:base.enabled,trigger:base.trigger,
    kind:base.kind,payload:base.kind==="unique"?"":base.payload,template:base.template});
  function notify(){
    dirty=JSON.stringify(values())!==original;
    onChanged(dirty);
  }
  function redraw(){
    const unique=kind.value==="unique";
    stockPanel.hidden=!unique;
    payloadField.hidden=unique;
    const details=kinds.find(k=>k[0]===kind.value);
    modeHint.textContent=details?details[2]:"";
    payload.placeholder=kind.value==="text"?"Например, дополнительная инструкция или код":
      kind.value==="link"?"https://example.com/gift":"Описание подарка и что должен сделать продавец";
    hintReview.textContent=trigger.value==="review"
      ?"Бонус выдаётся за факт опубликованного отзыва — независимо от оценки и содержания. Мы не просим положительных отзывов."
      :"Подарок отправляется после успешной выдачи основного товара.";
    const value=kind.value==="unique"?"Пример: account@example.com:password":
      payload.value.trim()||"Здесь появится подарок";
    preview.textContent=template.value
      .replaceAll("{bonus}",value).replaceAll("{product}","Название товара")
      .replaceAll("{order_id}","DEMO-123");
    notify();
  }
  async function saveConfig(){
    error.textContent="";
    try{
      const changed=await ctx.api(path,{method:"PATCH",body:{...values(),revision:base.revision}});
      if(!current())return;
      base=changed;
      original=JSON.stringify(values());notify();
      toast("Настройки бонуса сохранены");
      renderHistory();
    }catch(failure){error.textContent=failure.message;}
  }
  function importSummary(result){
    const lines=[];
    if(result.added)lines.push("Добавлено новых бонусов: "+result.added);
    if(result.moved)lines.push("Перенесено из основного склада: "+result.moved);
    if(result.already_bonus)lines.push("Уже есть в бонусном складе: "+result.already_bonus);
    if(result.in_primary_product)lines.push(
      "Есть в основном складе этого товара: "+result.in_primary_product);
    if(result.in_other_product)lines.push(
      "Принадлежат основному складу других товаров: "+result.in_other_product);
    if(result.unavailable_primary)lines.push(
      "Проданы, зарезервированы или недоступны в основном складе: "+result.unavailable_primary);
    if(result.repeated_lines)lines.push("Повторяются в загруженном списке: "+result.repeated_lines);
    return el("div",{class:"bonus-import-result",role:"status"},
      el("strong",{text:"Результат загрузки"}),
      ...lines.map(line=>el("p",{text:line})),
      result.movable?el("p",{class:"hint",text:"Свободные аккаунты этого товара можно перенести в бонусы. Это уменьшит основной склад."}):null);
  }
  function renderStock(){
    const available=base.available;
    const add=button("Загрузить бонусы",openImport,"primary","upload");
    const clear=button("Очистить свободные",()=>busy(clear,async()=>{
      if(!await confirm("Очистить бонусный склад?",
        "Удалятся только свободные подарки. Уже выданные и зарезервированные не затрагиваются.",
        "Очистить",true))return;
      try{
        await ctx.api(path+"/stock/clear",{method:"POST",body:{}});
        if(current()){base=await ctx.api(path);renderStock();renderHistory();toast("Свободные бонусы удалены");}
      }catch(failure){toast(failure.message,"error");}
    }),"secondary","trash");
    clear.disabled=!available;
    stockPanel.replaceChildren(
      el("div",{class:"panel-title"},el("div",{},el("h2",{text:"Склад подарков"}),
        el("p",{class:"hint",text:"По одному уникальному бонусу на каждую подходящую сделку."})),
        badge(available+" шт.",available?"good":"warn")),
      el("p",{class:"hint",text:"Аккаунты, уже находящиеся в основном складе, нельзя копировать в бонусы: иначе один аккаунт мог бы попасть двум покупателям."}),
      el("div",{class:"stock-actions"},add,clear),
      lastImport?importSummary(lastImport):null);
  }
  function openImport(){
    const text=el("textarea",{class:"mono upload-text",rows:7,spellcheck:false,
      placeholder:"user1@example.com:password1\nuser2@example.com:password2",
      "aria-label":"Список уникальных бонусов"});
    const upload=el("input",{type:"file",accept:".txt,text/plain","aria-label":"Выбрать файл с бонусами"});
    const status=el("p",{class:"form-error",role:"alert"});
    const resultPanel=el("div",{class:"bonus-import-feedback"});
    let checkedText=null;
    const transfer=button("Перенести свободные аккаунты",()=>busy(transfer,async()=>{
      status.textContent="";
      if(checkedText!==text.value){status.textContent="Список изменился. Сначала проверьте его повторно.";return;}
      if(!await confirm("Перенести аккаунты в бонусный склад?",
        "Свободные аккаунты этого товара будут УДАЛЕНЫ из основного склада и перемещены в бонусный. Они перестанут продаваться как обычный товар. Проданные и зарезервированные аккаунты не затрагиваются.",
        "Перенести"))return;
      try{
        const result=await ctx.api(path+"/stock",{method:"POST",
          body:{text:text.value,transfer_available:true}});
        if(!current())return;
        lastImport=result;base=await ctx.api(path);
        renderStock();popup.close();
        toast("Перенесено: "+result.moved+". На складе бонусов: "+result.available);
      }catch(failure){status.textContent=failure.message||"Не удалось перенести аккаунты.";}
    }),"secondary","check");
    transfer.hidden=true;
    function resetResult(){
      checkedText=null;transfer.hidden=true;resultPanel.replaceChildren();
    }
    text.addEventListener("input",resetResult);
    upload.addEventListener("change",async()=>{
      const file=upload.files?.[0];if(!file)return;
      if(file.size>1000000){status.textContent="Файл больше 1 МБ.";return;}
      try{
        text.value=new TextDecoder("utf-8",{fatal:true}).decode(await file.arrayBuffer());
        resetResult();status.textContent="";
      }catch{status.textContent="Нужен текстовый файл UTF-8.";}
    });
    const submit=button("Добавить на склад",()=>busy(submit,async()=>{
      status.textContent="";
      try{
        const result=await ctx.api(path+"/stock",{method:"POST",body:{text:text.value}});
        if(!current())return;
        lastImport=result;base=await ctx.api(path);
        renderStock();
        if(result.duplicates===0){
          popup.close();toast("Добавлено бонусов: "+result.added);
          return;
        }
        checkedText=text.value;
        resultPanel.replaceChildren(importSummary(result));
        transfer.hidden=!result.movable;
        if(result.movable)transfer.textContent="Перенести "+result.movable+" из основного склада";
      }catch(failure){status.textContent=failure.message||"Не удалось загрузить бонусы.";}
    }),"primary","upload");
    const done=button("Закрыть",()=>popup.close(),"quiet");
    const popup=dialog("Добавить бонусы",el("div",{},
      el("p",{class:"hint",text:"Одна строка — один бонус. Система проверит совпадения с основным складом и покажет причины пропуска. Перенос доступен только после отдельного подтверждения."}),
      field("Вставьте данные",text),field("Или загрузите TXT",upload),
      status,resultPanel),[done,submit,transfer]);
  }
  function renderHistory(){
    const list=el("div",{class:"resource-list"});
    for(const item of base.history){
      const actions=[];
      if(item.state==="manual"){
        const finish=button("Отметить выданным",()=>busy(finish,async()=>{
          if(!await confirm("Подтвердить выдачу?",
            "Убедитесь, что покупатель действительно получил подарок через Playerok.",
            "Отметить выданным"))return;
          try{
            await ctx.api(path+"/manual/"+encodeURIComponent(item.order_id),
              {method:"POST",body:{}});
            if(current()){base=await ctx.api(path);renderHistory();toast("Бонус отмечен выданным");}
          }catch(failure){toast(failure.message,"error");}
        }),"secondary small","check");
        actions.push(finish);
      }
      list.append(el("div",{class:"resource-row bonus-history-row"},
        el("div",{},el("strong",{text:"Сделка "+item.order_id}),
          el("small",{text:dateTime(item.created_at)})),
        el("div",{class:"resource-meta"},
          badge(states[item.state]||item.state,item.state==="uncertain"?"warn":item.state==="sent"?"good":""),
          ...actions)));
    }
    historyPanel.replaceChildren(el("h2",{text:"История бонусов"}),
      base.history.length?list:el("p",{class:"hint",text:"Здесь появятся выданные бонусы и заявки на ручную выдачу."}),
      el("p",{class:"hint",text:"Если отправка отмечена как «Нужна проверка», проверьте чат Playerok. Автоматическая повторная выдача заблокирована."}));
  }
  [toggle,trigger,kind,payload,template].forEach(node=>node.addEventListener("input",redraw));
  redraw();renderStock();renderHistory();
  return {isDirty:()=>dirty};
}
