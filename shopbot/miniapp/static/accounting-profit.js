import { el, button, field, badge, dialog, busy, toast } from "./ui.js";

const money = value => Number.isSafeInteger(value)
  ? new Intl.NumberFormat("ru-RU",{style:"currency",currency:"RUB"}).format(value/100) : "—";
const reasons = {
  unmatched_sales:"Продажи кошелька без связи со сделкой",
  unmatched_orders:"Выданные заказы без сверки с кошельком",
  unconfirmed_receipts:"Продажи без подтверждённого завершения Playerok",
  missing_costs:"Продажи с неполной себестоимостью",
  unknown_sale_amounts:"Продажи с неизвестной суммой",
  unknown_sale_dates:"Продажи без подтверждённой даты",
  unknown_cost_dates:"Списания без подтверждённой даты",
  unmatched_refunds:"Возвраты без связи со сделкой",
  unknown_refund_amounts:"Возвраты с неизвестной суммой",
  unknown_refund_fees:"Возвраты с несверенной комиссией",
  ambiguous_refunds:"Возвраты, требующие проверки повторного списания",
  unverified_promotions:"Продвижение, требующее сверки списания",
  unmatched_promotion_payments:"Списания за продвижение без подтверждённой связи",
  unknown_promotion_amounts:"Premium и поднятия с неизвестной суммой списания",
  unknown_promotion_fees:"Premium и поднятия с несверенной комиссией",
  unallocated_promotions:"Продвижение без данных для сопоставления с продажей",
  estimated_costs:"Продажи с оценочной себестоимостью",
  observed_rollback_dates:"Отмены с датой обнаружения вместо даты списания",
};

export function profitDetails(data,actions) {
  const report=data.profit;
  if(!report)return null;
  const issues=Object.entries(report.issues||{}).filter(([,count])=>count>0);
  const reconcile=actions.onReconcile&&(report.issues?.unmatched_orders||report.issues?.unmatched_sales||
    report.issues?.unconfirmed_receipts||report.issues?.unknown_sale_amounts||report.issues?.unknown_sale_dates||
    data.reconciliation_pending_count>0)
    ?button("Сверить продажи",()=>busy(reconcile,actions.onReconcile),"primary small","refresh"):null;
  const summary=el("section",{class:"finance-profit-coverage"},
    el("div",{class:"panel-title"},
      el("div",{},el("strong",{text:"Расчёт предварительный"}),
        el("p",{class:"hint",text:"Полностью учтено продаж: "+report.calculated_sales_count+" из "+report.sales_count+
          ". Полнота истории Playerok пока не подтверждена."})),
      badge(report.status==="preliminary"?"По сверенным данным":"Есть пробелы",report.status==="preliminary"?"":"warn")),
    el("div",{class:"finance-profit-facts"},
      el("span",{},"Продажи после комиссии ",el("strong",{text:money(report.net_sales_cents??report.net_receipts_cents)})),
      el("span",{},"Комиссия Playerok (уже учтена) ",el("strong",{text:money(report.commission_cents)})),
      el("span",{},"Себестоимость учтённых продаж ",el("strong",{text:money(report.sale_cost_cents)})),
      Number.isSafeInteger(report.replacement_cost_cents)?el("span",{},"В том числе замены ",el("strong",{text:money(report.replacement_cost_cents)})):null,
      data.delivery_count?el("span",{},"Себестоимость всех выдач ",el("strong",{text:money(data.delivery_count>data.unpriced_count?data.cost_cents:null)})):null,
      el("span",{},"Ручные расходы ",el("strong",{text:money(data.expenses_cents)})),
      report.pending_receipts_cents?el("span",{},"В обработке кошелька ",el("strong",{text:money(report.pending_receipts_cents)})):null,
      el("span",{},"Возвращено ",el("strong",{text:money(report.refunds_cents)})),
      el("span",{},"Продвижение учтённых продаж ",el("strong",{text:money(report.completed_promotion_cents??report.promotion_cents)})),
      report.cancelled_promotion_cents?el("span",{},"Продвижение отменённых сделок ",el("strong",{text:money(report.cancelled_promotion_cents)})):null,
      report.deferred_promotion_cents?el("span",{},"Продвижение до завершения продаж ",el("strong",{text:money(report.deferred_promotion_cents)})):null,
      report.unallocated_promotion_cents?el("span",{},"Продвижение без сопоставления ",el("strong",{text:money(report.unallocated_promotion_cents)})):null));
  if(report.promotion_basis==="next_purchase_same_listing")summary.append(
    el("p",{class:"hint",text:"В прибыли учтены закупочная стоимость выданных товаров, замены и продвижение перед завершёнными продажами. Premium и поднятия сопоставляются по объявлению и времени со следующей покупкой. Расходы перед незавершёнными продажами пока не вычитаются."}));
  if(report.profit_cents===null&&Number.isSafeInteger(report.known_profit_cents))summary.append(
    el("p",{class:"hint",text:"Известная часть результата: "+money(report.known_profit_cents)+
      " — по продажам с полной себестоимостью, за вычетом учтённых расходов периода."}));
  if(report.profit_cents===null&&Number.isSafeInteger(report.known_profit_cents)&&
    [report.calculated_net_sales_cents,report.calculated_promotion_cents,report.calculated_refunds_cents].every(Number.isSafeInteger)){
    summary.append(el("p",{class:"hint",text:"В частичном расчёте: поступления "+money(report.calculated_net_sales_cents)+
      " − себестоимость с заменами "+money(report.sale_cost_cents)+
      " − продвижение "+money(report.calculated_promotion_cents)+
      " − возвраты "+money(report.calculated_refunds_cents)+
      " − ручные расходы "+money(data.expenses_cents)+" = "+money(report.known_profit_cents)+"."}));
    if(report.calculated_net_sales_cents!==report.net_sales_cents)summary.append(
      el("p",{class:"hint",text:"Продажи без полной себестоимости и относящееся к ним продвижение показаны в общих суммах выше, но вместе исключены из частичного расчёта. Укажите цены прошлых выдач, в том числе 0 ₽, если затрат не было."}));
  }
  if(data.reconciliation_pending_count>0){
    summary.append(el("p",{class:"hint",text:"Ожидают сверки суммы или даты завершения: "+data.reconciliation_pending_count+
      ". Старые продажи уточняются автоматически."}));
    if(!issues.length&&reconcile)summary.append(el("div",{class:"stock-actions"},reconcile));
  }
  if(issues.length)summary.append(el("details",{class:"finance-profit-issues",open:report.profit_cents===null},
    el("summary",{text:"Что уточнить в расчёте"}),
    el("ul",{},issues.map(([reason,count])=>el("li",{text:(reasons[reason]||reason)+": "+count}))),
    el("div",{class:"stock-actions"},
      ...(reconcile?[reconcile]:[]),
      button("Проверить сверку",actions.onReview,"secondary small","refresh"),
      report.issues?.missing_costs
        ?button("Указать цены прошлых выдач",actions.onDeliveries,"secondary small","key")
        :button("Настроить себестоимость",actions.onCosts,"secondary small","key"))));
  return summary;
}

export function profitProducts(data) {
  const products=data.profit?.products||[];
  if(!products.length)return null;
  const table=el("table",{class:"finance-profit-table"},
    el("thead",{},el("tr",{},["Товар","Продаж","После комиссии","Себестоимость","Продвижение","Результат"].map(text=>el("th",{scope:"col",text})))),
    el("tbody",{},products.map(row=>{
      const pending=(row.pending_sales_count||0)+(row.unmatched_sales_count||0);
      const settled=row.settled_sales_count??row.sales_count;
      const loss=Boolean(row.cancelled_sales_count);
      const partial=Boolean(row.missing_cost_count);
      const hasResult=Number.isSafeInteger(row.known_profit_cents)&&(settled||loss)&&
        (!partial||row.calculated_sales_count>0||row.known_profit_cents!==0);
      const details=[
        loss?"Отмена с затратами: "+row.cancelled_sales_count:"",
        row.refunds_cents?"Возвращено покупателю: "+money(row.refunds_cents):"",
        row.pending_sales_count?"Ожидают завершения: "+row.pending_sales_count:"",
        row.pending_wallet_sales_count?"Продажа завершена, кошелёк в обработке: "+row.pending_wallet_sales_count:"",
        row.unmatched_sales_count?"Ожидают сверки: "+row.unmatched_sales_count:"",
        row.replacement_cost_cents?"Замены в себестоимости: "+money(row.replacement_cost_cents):"",
        partial?"Сделок без полной себестоимости: "+row.missing_cost_count:"",
      ].filter(Boolean).join(" · ");
      const pendingCount=Math.max(0,(row.sales_count||0)-(settled||0));
      const saleStatus=(settled||0)+" из "+(row.sales_count||0)+" завершено"+
        (pendingCount?" · "+pendingCount+" ожидают или требуют сверки":"");
      return el("tr",{class:hasResult&&row.known_profit_cents<0?"finance-product-loss":""},
        el("th",{scope:"row"},
          el("strong",{text:row.name}),
          el("span",{class:"finance-product-sales",text:saleStatus}),
          details?el("details",{class:"finance-product-details"},
            el("summary",{text:"Подробности продаж"}),
            el("small",{text:details})):null),
        el("td",{"data-label":"Продаж",text:row.sales_count}),
        el("td",{"data-label":"После комиссии",text:settled?money(row.net_receipts_cents):"—"}),
        el("td",{"data-label":"Себестоимость"},
          el("span",{text:settled||loss?money(row.cost_cents):"—"}),
          partial?el("small",{text:"Известная часть"}):null),
        el("td",{"data-label":"Продвижение",text:settled||loss?money(row.promotion_cents??0):"—"}),
        el("td",{"data-label":"Результат"},
          el("span",{text:hasResult?money(row.known_profit_cents):"—"}),
          partial&&hasResult?el("small",{text:"Известная часть · учтено в общем расчёте"}):null,
          null));
    })));
  return el("section",{class:"panel"},el("div",{class:"panel-title"},
    el("div",{},el("h2",{text:"Результат по товарам"}),el("p",{text:"Завершённые продажи · после комиссии и затрат · до общих расходов магазина"}))),
    el("div",{class:"finance-profit-table-scroll",role:"region","aria-label":"Результат по товарам"},table));
}

export function walletCostMatchDialog(ctx,item,onSaved) {
  const refund=item.operation==="REFUND",kind=refund?"refund":"promotion";
  const target=el("input",{type:"text",autocomplete:"off",inputMode:refund?"text":"numeric",value:item.cost_match?.target??""});
  const checked=el("input",{type:"checkbox"});
  const error=el("p",{class:"form-error",role:"alert"});
  const save=button("Подтвердить связь",()=>busy(save,async()=>{
    error.textContent="";
    if(!checked.checked||!target.value.trim()){
      error.textContent="Укажите связанную операцию и подтвердите проверку на Playerok.";return;
    }
    await ctx.api("/finance/wallet/match-cost",{method:"POST",body:{kind,
      target:target.value.trim(),transaction_id:item.transaction_id,confirmed:true,
      expected_target:item.cost_match?.target??null}});
    popup.close();toast(refund?"Связь сохранена для расчёта прибыли":"Списание связано с поднятием для расчёта продвижения продаж");await onSaved();
  }),"primary","check");
  const remove=item.cost_match?button("Удалить связь",()=>busy(remove,async()=>{
    if(!checked.checked){error.textContent="Подтвердите проверку операции, чтобы удалить связь.";return;}
    await ctx.api("/finance/wallet/unmatch-cost",{method:"POST",body:{kind,
      transaction_id:item.transaction_id,expected_target:String(item.cost_match.target),confirmed:true}});
    popup.close();toast("Связь удалена; история изменений сохранена");await onSaved();
  }),"danger","trash"):null;
  const popup=dialog(refund?"Связать возврат со сделкой":"Сверить списание за продвижение",
    el("div",{class:"finance-form"},
      el("p",{text:"Транзакция "+item.transaction_id+" · "+money(item.value_cents)}),
      field(refund?"ID сделки Playerok":"Номер поднятия в истории Vendora",target,
        refund?"Выберите исходную продажу этого магазина. Связь по сумме автоматически не подбирается.":
          "Для сопоставления с объявлением укажите номер поднятия Vendora с таким же тарифом. Расход попадёт в прибыль после завершения следующей продажи этого объявления."),
      el("label",{class:"finance-unit"},checked,el("span",{text:"Проверил на Playerok: это списание относится к указанной операции"})),
      el("p",{class:"hint",text:"Связь будет отмечена как подтверждённая владельцем. Движение денег и статус сделки не изменятся."}),error),
    [button("Отмена",()=>popup.close(),"secondary"),...(remove?[remove]:[]),save]);
}
