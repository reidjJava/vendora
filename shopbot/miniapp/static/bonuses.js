import { renderBonusStock } from "./bonus-stock.js";
import {el,button,field,badge,confirm,busy,toast,dateTime} from "./ui.js";

const kinds=[
  ["unique","Аккаунты и ключи","Каждому покупателю — отдельные данные."],
  ["text","Текст или промокод","Один подарок можно отправлять много раз."],
  ["link","Ссылка","Ссылка на дополнительный материал."],
  ["manual","Вручную","Напоминание продавцу выполнить обещанный подарок."],
];
const states={sent:"Выдан",manual:"Ожидает выдачи",reserved:"Подготовлен",sending:"Отправляется",uncertain:"Нужна проверка"};

export async function renderBonuses(container,ctx,productId,current,onChanged,onStockChanged=()=>{}){
  const path="/products/"+productId+"/bonus";
  let base=await ctx.api(path);
  if(!current())return null;
  let dirty=false,saving=false,stockImportBusy=false;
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
  const stockPanel=el("section",{class:"bonus-stock-panel"});
  const historyPanel=el("section",{class:"product-accordion-body"});
  const stockDetails=el("details",{class:"product-accordion"},
    el("summary",{},el("strong",{text:"Бонусный склад"}),el("span",{class:"hint",text:"Аккаунты, ключи и промокоды"})),
    stockPanel);
  const historyDetails=el("details",{class:"product-accordion"},
    el("summary",{},el("strong",{text:"История подарков"}),el("span",{class:"hint",text:"Просмотр и ручная выдача"})),
    historyPanel);
  const modeHint=el("p",{class:"hint"});
  const hintReview=el("p",{class:"hint"});
  const payloadField=field("Что получит покупатель",payload,
    "Этот подарок можно выдавать многократно. Для уникальных аккаунтов используйте отдельный склад.");
  const messages=el("section",{class:"product-accordion-body"},
    el("h2",{text:"Сообщение покупателю"}),
    el("p",{class:"hint",text:"{bonus} — содержимое подарка, {product} — товар, {order_id} — номер сделки."}),
    field("Текст сообщения",template),
    el("div",{class:"preview-label",text:"Предпросмотр"}),preview);
  const messageDetails=el("details",{class:"product-accordion"},
    el("summary",{},el("strong",{text:"Сообщение о подарке"}),el("span",{class:"hint",text:"Шаблон и предпросмотр"})),
    messages);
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
    el("p",{class:"hint",text:"Настройте дополнительный подарок за покупку или любой честный отзыв. Оценка и текст отзыва не влияют на выдачу."}),
    configPanel,stockDetails,messageDetails,historyDetails);

  const values=()=>({enabled:toggle.checked,trigger:trigger.value,kind:kind.value,
    payload:kind.value==="unique"?"":payload.value,template:template.value});
  let original=JSON.stringify({enabled:base.enabled,trigger:base.trigger,
    kind:base.kind,payload:base.kind==="unique"?"":base.payload,template:base.template});
  function notify(){
    dirty=JSON.stringify(values())!==original;
    onChanged(dirty||saving||stockImportBusy);
  }
  function redraw(){
    const unique=kind.value==="unique";
    stockDetails.hidden=!unique;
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
    const snapshot=values();
    saving=true;
    onChanged(true);
    try{
      const changed=await ctx.api(path,{method:"PATCH",body:{...snapshot,revision:base.revision}});
      if(!current())return;
      base=changed;
      // The form can change while the request is in flight. Only acknowledge
      // the values actually saved, never the potentially newer unsaved draft.
      original=JSON.stringify({enabled:changed.enabled,trigger:changed.trigger,
        kind:changed.kind,payload:changed.kind==="unique"?"":changed.payload,
        template:changed.template});
      notify();
      toast("Настройки бонуса сохранены");
      renderHistory();
    }catch(failure){error.textContent=failure.message;}
    finally{saving=false;notify();}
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
  function stockBusyChanged(value){
    stockImportBusy=value;
    onChanged(dirty||saving||stockImportBusy);
  }
  redraw();
  void renderBonusStock(stockPanel,ctx,productId,current,onStockChanged,stockBusyChanged);
  renderHistory();
  return {isDirty:()=>dirty||saving||stockImportBusy,isBusy:()=>saving||stockImportBusy};
}
