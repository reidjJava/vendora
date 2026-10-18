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
      el("p",{class:"hint",text:"Загружайте строки с аккаунтами, ключами или промокодами. Данные шифруются и больше не выдаются другим покупателям."}),
      el("div",{class:"stock-actions"},add,clear));
  }
  function openImport(){
    const text=el("textarea",{class:"mono upload-text",rows:7,spellcheck:false,
      placeholder:"user1@example.com:password1\nuser2@example.com:password2",
      "aria-label":"Список уникальных бонусов"});
    const upload=el("input",{type:"file",accept:".txt,text/plain","aria-label":"Выбрать файл с бонусами"});
    const status=el("p",{class:"form-error",role:"alert"});
    upload.addEventListener("change",async()=>{
      const file=upload.files?.[0];if(!file)return;
      if(file.size>1000000){status.textContent="Файл больше 1 МБ.";return;}
      try{text.value=new TextDecoder("utf-8",{fatal:true}).decode(await file.arrayBuffer());}
      catch{status.textContent="Нужен текстовый файл UTF-8.";}
    });
    const submit=button("Добавить на склад",()=>busy(submit,async()=>{
      status.textContent="";
      try{
        const result=await ctx.api(path+"/stock",{method:"POST",body:{text:text.value}});
        if(!current())return;
        base=await ctx.api(path);
        popup.close();renderStock();toast("Добавлено: "+result.added+". Дубликатов: "+result.duplicates);
      }catch(failure){status.textContent=failure.message;}
    }),"primary","upload");
    const popup=dialog("Добавить бонусы",el("div",{},
      el("p",{class:"hint",text:"Одна строка — один бонус. До 1000 строк или 1 МБ за раз. Не используйте здесь основной склад товаров."}),
      field("Вставьте данные",text),field("Или загрузите TXT",upload),status),[submit]);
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
