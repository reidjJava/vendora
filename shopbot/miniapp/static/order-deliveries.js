import { el, icon, badge, button, field, dialog, busy, toast, empty } from "./ui.js";
import { money, parseRubles, select } from "./finance-ui.js";

export async function renderOrderDeliveries(host,ctx,id){
  const path="/finance/orders/"+encodeURIComponent(id)+"/deliveries";
  host.classList.add("delivery-panel");
  function entry(title,detail,cost,returned,glyph,action,note=""){
    return el("div",{class:"finance-entry delivery-entry"+(returned?" has-return":"")},
      el("span",{class:"delivery-entry-icon","aria-hidden":"true"},icon(glyph)),
      el("div",{class:"delivery-entry-copy"},el("strong",{text:title}),el("small",{text:detail}),
        returned?badge(returned,"good"):null,note?el("p",{class:"delivery-note",text:note}):null),
      el("div",{class:"delivery-entry-meta"},el("strong",{text:money(cost)}),action));
  }
  async function refresh(){
    try{
      const data=await ctx.api(path);
      if(!ctx.current())return;
      const base=data.base.map(row=>{
        const actions=[];
        if(row.cost_cents===null||row.source==="owner_confirmed")actions.push(
          button(row.cost_cents===null?"Указать себестоимость":"Изменить себестоимость",()=>costDialog(row),"quiet small"));
        if(!row.snapshot_missing)actions.push(
          button(row.returned?"Изменить возврат":"Учесть возврат",()=>baseReturnDialog(row),"quiet small"));
        return entry(row.stock_kind==="bonus"?"Бонус от магазина":"Основная выдача",
          row.returned?"Стоимость исключена из затрат":row.cost_cents===null?
            (data.history_imported?"Из истории Playerok · закупочная цена не передаётся":"Себестоимость выдачи не записана"):
            row.source==="owner_confirmed"?"Цена указана владельцем":"Учтено автоматически",
          row.returned?0:row.cost_cents,row.returned?"Вернулся на склад":"",row.stock_kind==="bonus"?"gift":"key",
          el("div",{class:"delivery-entry-actions"},...actions));
      });
      const rows=data.entries.map(row=>entry(row.kind==="bonus"?"Дополнительный бонус":"Замена аккаунта",
        row.quantity+" шт. × "+money(row.unit_cost_cents),
        (row.quantity-row.returned_quantity)*row.unit_cost_cents,
        row.returned_quantity?"Вернулось: "+row.returned_quantity+" из "+row.quantity:"",
        row.kind==="bonus"?"gift":"refresh",
        button(row.returned_quantity?"Изменить возврат":"Учесть возврат",()=>returnDialog(row),"quiet small"),row.note));
      host.replaceChildren(
        el("div",{class:"delivery-heading"},el("div",{},el("h2",{text:"Выдачи и себестоимость"}),
          el("p",{text:"Все аккаунты и подарки, переданные по этой сделке"})),
          button("Добавить выдачу",()=>addDialog(),"secondary","plus")),
        el("div",{class:"delivery-summary"},
          el("div",{},el("span",{class:"delivery-eyebrow",text:"ЗАТРАТЫ НА СДЕЛКУ"}),
            el("div",{class:"delivery-summary-value",text:data.main_delivery_status==="pending"?"Выдача не подтверждена":money(data.total_cost_cents)}),
            el("p",{text:data.main_delivery_status==="pending"?"После подтверждённой отправки бот запишет себестоимость автоматически.":
              data.bot_delivery_unconfirmed?(data.total_cost_cents===null?
                "На Playerok товар отмечен переданным, но бот не подтвердил отправку. Укажите стоимость фактически выданного аккаунта.":
                "Стоимость указана вручную. Отправка ботом не подтверждена."):
              data.total_cost_cents===null?(data.history_imported?
                "В истории Playerok нет закупочной цены. Укажите её у основной выдачи; если затрат не было — 0 ₽.":
                "Укажите отсутствующую себестоимость в списке выдач ниже."):
              "Включая замены и бонусы, за вычетом пригодных возвратов"})),
          el("span",{class:"delivery-summary-icon","aria-hidden":"true"},icon("box"))),
        el("div",{class:"delivery-history"},...base,...rows,
          !base.length&&!rows.length?el("p",{class:"delivery-empty",text:"Здесь появятся выданные товары. Если замену или бонус уже передали вручную — добавьте их."}):null),
        el("details",{class:"delivery-help"},el("summary",{},icon("eye"),"Как считаются затраты"),
          el("p",{text:"Бот записывает себестоимость при подтверждённой отправке. Для старых и ручных выдач укажите закупочную цену отдельно или сохраните цену в карточке товара — она заполнит прошлые выдачи без цены. Уже записанные цены сохранятся."}),
          el("p",{text:"Добавляйте только новые аккаунты или дополнительные подарки. Повторная отправка тех же данных не увеличивает затраты."}),
          el("p",{text:"Аккаунт остался у покупателя или утрачен — его стоимость остаётся затратой. Вернулся пригодным для продажи — отметьте возврат."})),
        );
    }catch(error){if(ctx.current())host.replaceChildren(empty("Не удалось загрузить выдачи",error.message,
      button("Повторить",refresh,"secondary","refresh")));}
  }
  function modal(title,content,actions){
    const popup=dialog(title,content,actions);popup.node.classList.add("delivery-modal");return popup;
  }
  function preview(){return el("div",{class:"delivery-preview","aria-live":"polite"});}
  function confirmation(text){
    const input=el("input",{type:"checkbox"});
    return {input,node:el("label",{class:"delivery-confirm"},input,el("span",{text}))};
  }
  function costDialog(row){
    const price=el("input",{type:"text",inputMode:"decimal",placeholder:"Например, 4,00",
      value:row.cost_cents===null?"":(row.cost_cents/100).toFixed(2)});
    const error=el("p",{class:"form-error",role:"alert"});
    const save=button("Сохранить себестоимость",()=>busy(save,async()=>{
      error.textContent="";
      try{
        await ctx.api("/finance/deliveries/"+encodeURIComponent(id)+"/cost",{method:"PUT",body:{
          stock_kind:row.stock_kind,cost_cents:parseRubles(price.value),revision:row.cost_revision||0}});
        popup.close();toast("Себестоимость сохранена, прибыль пересчитана");await refresh();
      }catch(reason){error.textContent=reason.message;}
    }),"primary","check");
    const popup=modal(row.stock_kind==="bonus"?"Себестоимость бонуса":"Себестоимость основной выдачи",
      el("div",{class:"delivery-form"},
        el("p",{class:"delivery-intro",text:"Укажите закупочную стоимость фактически переданного аккаунта на момент продажи. Замены и дополнительные бонусы учитываются отдельно."}),
        field("Себестоимость, ₽",price,"Если закупочных затрат не было, укажите 0."),error),
      [button("Отмена",()=>popup.close(),"secondary"),save]);
  }
  function addDialog(){
    const kind=select([["replacement","Замена аккаунта"],["bonus","Дополнительный бонус"]],"replacement");
    const qty=el("input",{type:"number",value:"1",min:1,max:10000,step:1});
    const price=el("input",{type:"text",inputMode:"decimal",placeholder:"Например, 4,00"});
    const note=el("textarea",{rows:2,maxLength:500,placeholder:"Например, первый аккаунт не подошёл"});
    const total=preview(),error=el("p",{class:"form-error",role:"alert"});
    function update(){
      error.textContent="";
      try{
        const amount=parseRubles(price.value)*Number(qty.value);
        total.replaceChildren(el("span",{text:"Добавится к затратам"}),el("strong",{text:
          Number.isSafeInteger(amount)&&Number.isSafeInteger(Number(qty.value))&&Number(qty.value)>0&&Number(qty.value)<=10000?money(amount):"Проверьте количество"}));
      }catch{total.replaceChildren(el("span",{text:"Добавится к затратам"}),el("strong",{text:"Укажите цену"}));}
    }
    qty.addEventListener("input",update);price.addEventListener("input",update);update();
    const key=crypto.randomUUID();
    const save=button("Учесть выдачу",()=>busy(save,async()=>{
      error.textContent="";
      try{
        const quantity=Number(qty.value);
        if(!Number.isSafeInteger(quantity)||quantity<1||quantity>10000)throw new Error("Укажите количество от 1 до 10 000.");
        const unitCost=parseRubles(price.value);
        if(!Number.isSafeInteger(unitCost*quantity))throw new Error("Общая стоимость слишком большая. Проверьте сумму.");
        await ctx.api(path,{method:"POST",body:{kind:kind.value,quantity,
          unit_cost_cents:unitCost,note:note.value.trim(),idempotency_key:key}});
        popup.close();toast("Выдача добавлена в затраты");await refresh();
      }catch(reason){error.textContent=reason.message;}
    }),"primary","check");
    const popup=modal("Добавить выдачу",el("div",{class:"delivery-form"},
      el("p",{class:"delivery-intro",text:"Уже передали замену или подарок? Запишите их стоимость — прибыль пересчитается автоматически."}),
      field("Что выдали",kind),el("div",{class:"delivery-form-grid"},field("Количество, шт.",qty),
        field("Цена за единицу, ₽",price,"Закупочная стоимость на момент передачи")),
      total,el("details",{class:"delivery-help"},el("summary",{},"Добавить примечание"),field("Примечание",note)),
      el("p",{class:"delivery-footnote",text:"Это учёт уже выданного товара. Аккаунты покупателю не отправляются."}),error),
      [button("Отмена",()=>popup.close(),"secondary"),save]);
  }
  function baseReturnDialog(row){
    const check=confirmation(row.returned?"Отметка была ошибочной: аккаунт не пригоден для продажи":
      "Аккаунт вернулся и пригоден для повторной продажи");
    const error=el("p",{class:"form-error",role:"alert"});
    const effect=preview();effect.append(el("span",{text:row.returned?"Вернётся в затраты":"Уйдёт из затрат"}),
      el("strong",{text:money(row.cost_cents)}));
    const save=button(row.returned?"Вернуть в затраты":"Учесть возврат",()=>busy(save,async()=>{
      error.textContent="";
      if(!check.input.checked){error.textContent="Подтвердите состояние аккаунта.";return;}
      try{
        await ctx.api("/finance/orders/"+encodeURIComponent(id)+"/base/"+row.stock_kind+"/return",
          {method:"PUT",body:{returned:!row.returned,revision:row.return_revision,confirmed:true}});
        popup.close();toast("Затраты сделки пересчитаны");await refresh();
      }catch(reason){error.textContent=reason.message;}
    }),"primary","check");
    const popup=modal(row.returned?"Исправить возврат":"Аккаунт вернулся?",el("div",{class:"delivery-form"},
      el("p",{class:"delivery-intro",text:row.returned?"Стоимость снова будет учитываться в этой сделке.":
        "Уберите стоимость из затрат, если аккаунт действительно можно продать ещё раз."}),
      effect,check.node,el("p",{class:"delivery-footnote",text:"Данные аккаунта добавьте на склад товара отдельно. Возврат денег покупателю здесь не оформляется."}),error),
      [button("Отмена",()=>popup.close(),"secondary"),save]);
  }
  function returnDialog(row){
    const qty=el("input",{type:"number",value:String(row.returned_quantity||1),min:0,max:row.quantity,step:1});
    const check=confirmation("Вернувшиеся аккаунты пригодны для повторной продажи");
    const effect=preview(),error=el("p",{class:"form-error",role:"alert"});
    function update(){
      const change=(Number(qty.value)-row.returned_quantity)*row.unit_cost_cents;
      effect.replaceChildren(el("span",{text:change<0?"Вернётся в затраты":"Уйдёт из затрат"}),
        el("strong",{text:Number.isSafeInteger(change)?money(Math.abs(change)):"—"}));
    }
    qty.addEventListener("input",update);update();
    const save=button("Сохранить возврат",()=>busy(save,async()=>{
      error.textContent="";
      const quantity=Number(qty.value);
      if(!Number.isSafeInteger(quantity)||quantity<0||quantity>row.quantity){error.textContent="Укажите количество от 0 до "+row.quantity+".";return;}
      if(!check.input.checked){error.textContent="Подтвердите пригодность аккаунтов.";return;}
      try{
        await ctx.api(path+"/"+row.id+"/return",{method:"PUT",body:{quantity,
          revision:row.revision,confirmed:true}});
        popup.close();toast("Затраты сделки пересчитаны");await refresh();
      }catch(reason){error.textContent=reason.message;}
    }),"primary","check");
    const popup=modal("Возврат аккаунтов",el("div",{class:"delivery-form"},
      el("p",{class:"delivery-intro",text:"В этой выдаче: "+row.quantity+" шт. Ранее отмечено вернувшимися: "+row.returned_quantity+"."}),
      field("Сколько всего вернулось, шт.",qty,"Общее количество, включая уже отмеченные возвраты"),
      effect,check.node,el("p",{class:"delivery-footnote",text:"Данные пригодных аккаунтов добавьте на склад товара отдельно. Утраченные или оставшиеся у покупателя аккаунты остаются затратой."}),error),
      [button("Отмена",()=>popup.close(),"secondary"),save]);
  }
  await refresh();
}
