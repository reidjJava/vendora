import { el, button, field, badge, dialog, busy, toast, confirm, empty } from "./ui.js";
import { KIND, money, parseRubles, textInput, select, stamp, formLayout } from "./finance-ui.js";

const COST_MODES = [
  ["combined", "Комбинированная", "Цена партии, иначе указанная средняя цена"],
  ["fixed", "Фиксированная", "Одна цена за единицу"],
  ["batch", "По партиям", "Только цена конкретной закупки"],
];
export async function renderProductCosts(host, ctx, product, isCurrent=ctx.current, notify=()=>{}) {
  const current=product;
  let dirty=false,saving=false,disposed=false,generation=0;
  const active=()=>!disposed&&isCurrent();
  const scoped={...ctx,current:active};
  async function render(selectedKind="main") {
    const version=++generation;
    const [cost,batches]=await Promise.all([
      ctx.api("/finance/products/"+current.id+"/cost?stock_kind="+selectedKind),
      ctx.api("/finance/batches?product_id="+current.id+"&stock_kind="+selectedKind),
    ]);
    if (!active()||version!==generation) return;
    dirty=false;notify();
    const kind=select([["main","Основной склад"],["bonus","Склад бонусов"]],selectedKind);
    kind.setAttribute("aria-label","Склад себестоимости");
    kind.addEventListener("change",async()=>{
      if(dirty && !(await confirm("Перейти без сохранения?","Несохранённая себестоимость будет потеряна.","Перейти"))){kind.value=selectedKind;return;}
      await refresh(kind.value);
    });
    const purchaseActions=[];
    const mode=select(COST_MODES.map(([key,name])=>[key,name]),cost.mode);
    const fixed=el("input",{type:"text",inputMode:"decimal",placeholder:"0.00",
      value:cost.fixed_cost_cents===null?"":(cost.fixed_cost_cents/100).toFixed(2)});
    const save=button("Сохранить себестоимость",()=>busy(save,async()=>{
      const value=fixed.value.trim()?parseRubles(fixed.value):null;
      if(mode.value==="fixed" && value===null) throw new Error("Укажите цену за единицу.");
      saving=true;[kind,mode,fixed,...purchaseActions].forEach(control=>{control.disabled=true;});notify();
      try {
        const result=await ctx.api("/finance/products/"+current.id+"/cost",{method:"PUT",body:{
          mode:mode.value,stock_kind:selectedKind,fixed_cost_cents:value,revision:cost.revision,
        }});
        dirty=false;
        if(active()){
          toast(result.updated_deliveries
            ?"Себестоимость сохранена. Уточнено прошлых выдач: "+result.updated_deliveries
            :"Настройки себестоимости сохранены");
          await refresh(selectedKind);
        }
      } finally {saving=false;[kind,mode,fixed].forEach(control=>{control.disabled=false;});notify();}
    }),"primary","check");

    const costHelp=el("div",{class:"finance-help"},el("strong"),el("p",{class:"hint"}));
    function describeMode(){
      const label=COST_MODES.find(row=>row[0]===mode.value);
      costHelp.firstChild.textContent=label?.[1]||"Себестоимость";
      costHelp.lastChild.textContent=label?.[2]||"";
    }
    mode.addEventListener("change",describeMode);
    describeMode();
    function changed(){dirty=true;purchaseActions.forEach(action=>{action.disabled=true;});notify();}
    mode.addEventListener("change",changed);fixed.addEventListener("input",changed);

    const left=el("section",{class:"panel"},
      el("h2",{text:"Себестоимость товара"}),
      el("p",{class:"hint",text:"Можно учитывать товар по закупочным партиям, по фиксированной цене или комбинировать оба способа."}),
      field("Метод учёта",mode),
      field("Цена одной единицы, ₽",fixed,"Для комбинированного режима используется, если цена конкретной единицы неизвестна."),
      costHelp,
      el("p",{class:"hint",text:"Сохранённая фиксированная или средняя цена применяется к будущим выдачам и прошлым выдачам этого склада без себестоимости. Уже записанные цены продаж сохраняются."}),
      save);

    const rows=[];
    for(const batch of (batches.batches||[])){
      const assign=button("Назначить единицы",()=>{
        busy(assign,()=>assignDialog(scoped,current,selectedKind,batch,
          ()=>refresh(selectedKind)));
      },"secondary","box");
      purchaseActions.push(assign);
      const copy=el("div",{class:"finance-entry-copy"},
        el("strong",{text:batch.title}),
        el("small",{text:"Закупка: "+batch.purchased_at+" · "+
          batch.assigned_count+" из "+batch.quantity+" единиц назначено"}));
      const total=el("div",{class:"finance-entry-total"},
        el("strong",{text:money(batch.total_cents)}),
        batch.remaining>0?assign:badge("Распределена","good"));
      rows.push(el("div",{class:"finance-entry"},copy,total));
    }
    const newBatch=button("Новая закупка",()=>batchDialog(scoped,current,selectedKind,
      ()=>refresh(selectedKind)),"secondary","plus");
    purchaseActions.push(newBatch);
    const right=el("section",{class:"panel"},
      el("div",{class:"panel-title"},el("div",{},el("h2",{text:"Закупочные партии"}),
        el("p",{text:"Каждая единица получает точную часть стоимости партии"})),newBatch),
      rows.length?el("div",{class:"finance-list"},rows):
        empty("Закупочных партий нет","Добавьте закупку, затем свяжите её с доступными единицами склада.",null,"box"));

    host.replaceChildren(
      el("section",{class:"panel finance-product-picker"},field("Склад",kind)),
      el("div",{class:"finance-columns"},left,right));
  }
  async function refresh(kind="main") {
    try {await render(kind);}
    catch(error){if(active())host.replaceChildren(empty("Не удалось загрузить себестоимость",error.message,
      button("Повторить",()=>refresh(kind),"secondary","refresh"),"alert"));}
  }
  await refresh();
  return {isDirty:()=>dirty||saving,isBusy:()=>saving,dispose(){disposed=true;generation++;}};
}

function batchDialog(ctx, product, kind, onSaved) {
  const title=textInput("text","Например, закупка 19 октября");
  const qty=textInput("number","Количество","1");
  qty.min="1";qty.max="1000000";qty.step="1";
  const amount=textInput("text","Например, 1250.00");
  amount.inputMode="decimal";
  const purchased=textInput("date","",stamp());
  const account=select([["cash","Денежные средства"],["playerok_receivable","Баланс Playerok"]],"cash");
  const note=el("textarea",{rows:2,placeholder:"Примечание к закупке"});
  const key=crypto.randomUUID();
  const save=button("Создать партию",()=>busy(save,async()=>{
    const n=Number(qty.value);
    if(!Number.isSafeInteger(n)||n<=0||n>1000000) throw new Error("Проверьте количество единиц.");
    if(!title.value.trim())throw new Error("Введите название партии.");
    await ctx.api("/finance/batches",{method:"POST",body:{
      product_id:product.id,stock_kind:kind,title:title.value.trim(),quantity:n,
      total_cents:parseRubles(amount.value),purchased_at:purchased.value,
      note:note.value.trim(),account:account.value,idempotency_key:key,
    }});
    popup.close();toast("Закупочная партия создана");
    await onSaved();
  }),"primary","check");
  const content=formLayout(
    el("p",{class:"hint",text:product.name+" · "+KIND[kind]}),
    field("Название",title),
    field("Количество единиц",qty),
    field("Стоимость всей партии, ₽",amount),
    field("Дата закупки",purchased),
    field("Источник списания",account),
    field("Примечание",note),
    el("p",{class:"hint",text:"Стоимость партии распределяется без потери копеек."})
  );
  const popup=dialog("Новая закупочная партия",content,[
    button("Отмена",()=>popup.close(),"secondary"),save,
  ]);
}

async function assignDialog(ctx,product,kind,batch,onSaved) {
  const selected=new Set();
  const list=el("div",{class:"finance-unit-list"});
  const info=el("p",{class:"hint",text:"Загружаем доступные единицы…"});
  let offset=0;
  const previous=button("Назад",()=>busy(previous,()=>load(Math.max(0,offset-20))),"secondary","back");
  const next=button("Далее",()=>busy(next,()=>load(offset+20)),"secondary","right");
  const counter=el("span",{class:"hint"});
  const save=button("Привязать себестоимость",()=>busy(save,async()=>{
    const ids=[...selected];
    if(!ids.length)throw new Error("Выберите хотя бы одну единицу склада.");
    if(ids.length>Math.min(1000,batch.remaining))throw new Error("Выбрано больше единиц, чем осталось в партии.");
    await ctx.api("/finance/batches/"+batch.id+"/assign",{method:"POST",body:{unit_ids:ids}});
    popup.close();toast("Себестоимость привязана к единицам");
    await onSaved();
  }),"primary","check");
  const popup=dialog("Привязать партию «"+batch.title+"»",formLayout(
    el("p",{class:"hint",text:"Можно выбрать доступные единицы из разных страниц. Одна единица не может принадлежать двум закупкам."}),
    info,list,
    el("div",{class:"stock-actions"},previous,counter,next)),
    [button("Отмена",()=>popup.close(),"secondary"),save]);
  async function load(value){
    info.textContent="Загружаем склад…";
    const data=await ctx.api("/finance/products/"+product.id+"/assignable-units?stock_kind="+
      kind+"&offset="+value);
    if(!popup.node.open)return;
    offset=value;
    const units=data.units||[];
    list.replaceChildren(...(units.length?units.map(unit=>{
      const input=el("input",{type:"checkbox",value:String(unit.id),checked:selected.has(unit.id),
        onchange:()=>{
          if(input.checked)selected.add(unit.id);else selected.delete(unit.id);
          updateCounter();
        }});
      return el("label",{class:"finance-unit"},input,el("span",{text:"Единица №"+unit.id}));
    }):[empty("Нет нераспределённых единиц","Загрузите свободный товар на склад или выберите другой товар.",null,"box")]));
    previous.disabled=offset===0;
    next.disabled=data.next_offset===null;
    info.textContent="Осталось в партии: "+batch.remaining+
      " · Свободных без себестоимости: "+data.total;
    updateCounter();
  }
  function updateCounter(){
    counter.textContent="Выбрано: "+selected.size;
    save.disabled=selected.size===0 || selected.size>Math.min(1000,batch.remaining);
  }
  await load(0);
}

