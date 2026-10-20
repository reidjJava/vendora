import { el, button, field, dialog, busy, toast, empty } from "./ui.js";
import { money, parseRubles, select } from "./finance-ui.js";

export async function renderOrderDeliveries(host,ctx,id){
  const path="/finance/orders/"+encodeURIComponent(id)+"/deliveries";
  async function refresh(){
    try{
      const data=await ctx.api(path);
      if(!ctx.current())return;
      const rows=data.entries.map(row=>el("div",{class:"finance-entry"},
        el("div",{class:"finance-entry-copy"},
          el("strong",{text:row.kind==="bonus"?"Дополнительный бонус":"Замена"}),
          el("small",{text:row.quantity+" шт. × "+money(row.unit_cost_cents)+
            (row.returned_quantity?" · Возвращено пригодных: "+row.returned_quantity:"")}),
          row.note?el("small",{text:row.note}):null),
        el("div",{class:"finance-entry-total"},
          el("strong",{text:money((row.quantity-row.returned_quantity)*row.unit_cost_cents)}),
          button("Возврат на склад",()=>returnDialog(row),"secondary small","box"))));
      const base=data.base.map(row=>el("div",{class:"finance-entry"},
        el("div",{class:"finance-entry-copy"},el("strong",{text:row.stock_kind==="bonus"?"Автоматический бонус":"Основная выдача"}),
          el("small",{text:row.returned?"Возвращён пригодным для продажи":money(row.cost_cents)})),
        button(row.returned?"Исправить возврат":"Возврат на склад",()=>baseReturnDialog(row),"secondary small","box")));
      host.replaceChildren(el("div",{class:"panel-title"},el("h2",{text:"Выдачи и себестоимость"}),
        button("Учесть замену или бонус",()=>addDialog(),"secondary","plus")),
        ...base,
        el("p",{class:"hint",text:"Здесь записываются уже выданные замены и дополнительные бонусы. Основную выдачу и автоматический бонус повторно добавлять не нужно. Повторная отправка тех же данных не создаёт затрат."}),
        ...rows,
        el("strong",{text:"Всего по сделке: "+money(data.total_cost_cents)}));
    }catch(error){if(ctx.current())host.replaceChildren(empty("Не удалось загрузить выдачи",error.message,
      button("Повторить",refresh,"secondary","refresh")));}
  }
  function addDialog(){
    const kind=select([["replacement","Замена"],["bonus","Дополнительный бонус"]],"replacement");
    const qty=el("input",{type:"number",value:"1",min:1,max:10000,step:1});
    const price=el("input",{type:"text",inputMode:"decimal",placeholder:"Например, 4.00"});
    const note=el("textarea",{rows:2,maxLength:500,placeholder:"Причина замены или примечание"});
    const key=crypto.randomUUID();
    const save=button("Записать выдачу",()=>busy(save,async()=>{
      const quantity=Number(qty.value);
      if(!Number.isSafeInteger(quantity)||quantity<1||quantity>10000)throw new Error("Проверьте количество.");
      await ctx.api(path,{method:"POST",body:{kind:kind.value,quantity,
        unit_cost_cents:parseRubles(price.value),note:note.value.trim(),idempotency_key:key}});
      popup.close();toast("Себестоимость выдачи учтена");await refresh();
    }),"primary","check");
    const popup=dialog("Учесть дополнительную выдачу",el("div",{class:"finance-form"},
      field("Тип выдачи",kind),field("Количество выданных единиц",qty),
      field("Себестоимость одной единицы, ₽",price),field("Примечание",note),
      el("p",{class:"hint",text:"Укажите цену на момент передачи. Эта запись учитывает затраты и не отправляет аккаунты покупателю."})),
      [button("Отмена",()=>popup.close(),"secondary"),save]);
  }
  function baseReturnDialog(row){
    const confirmed=el("input",{type:"checkbox"});
    const save=button("Сохранить отметку",()=>busy(save,async()=>{
      if(!confirmed.checked)throw new Error("Подтвердите изменение затрат.");
      await ctx.api("/finance/orders/"+encodeURIComponent(id)+"/base/"+row.stock_kind+"/return",
        {method:"PUT",body:{returned:!row.returned,revision:row.return_revision,confirmed:true}});
      popup.close();toast("Затраты сделки пересчитаны");await refresh();
    }),"primary","check");
    const popup=dialog(row.returned?"Исправить ошибочную отметку":"Вернуть стоимость из затрат",
      el("div",{class:"finance-form"},el("label",{class:"field"},confirmed,el("span",{text:row.returned?
        "Аккаунт не вернулся пригодным: его стоимость снова станет затратой":"Аккаунт вернулся и пригоден для повторной продажи"})),
        el("p",{class:"hint",text:"Эта отметка меняет себестоимость сделки. Данные аккаунта добавляются на склад товара отдельно."})),
      [button("Отмена",()=>popup.close(),"secondary"),save]);
  }
  function returnDialog(row){
    const qty=el("input",{type:"number",value:String(row.returned_quantity),min:0,max:row.quantity,step:1});
    const confirmed=el("input",{type:"checkbox"});
    const save=button("Сохранить возврат",()=>busy(save,async()=>{
      if(!confirmed.checked)throw new Error("Подтвердите пригодность вернувшихся аккаунтов.");
      await ctx.api(path+"/"+row.id+"/return",{method:"PUT",body:{quantity:Number(qty.value),
        revision:row.revision,confirmed:true}});
      popup.close();toast("Затраты сделки пересчитаны");await refresh();
    }),"primary","check");
    const popup=dialog("Возврат пригодных аккаунтов",el("div",{class:"finance-form"},
      field("Всего вернулось пригодных единиц из этой выдачи",qty),
      el("label",{class:"field"},confirmed,el("span",{text:"Эти аккаунты пригодны для повторной продажи"})),
      el("p",{class:"hint",text:"Стоимость вернувшихся единиц исключается из затрат. Данные для повторной выдачи добавьте в склад товара отдельно. Утраченные аккаунты оставьте в затратах."})),
      [button("Отмена",()=>popup.close(),"secondary"),save]);
  }
  await refresh();
}
