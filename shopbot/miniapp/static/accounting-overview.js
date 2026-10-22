import { el, icon, button } from "./ui.js";
import { profitDetails, profitProducts } from "./accounting-profit.js";
import { renderFinanceChart } from "./accounting-chart.js";
import { money, dayLabel, amount } from "./accounting-format.js";

const integer=Number.isSafeInteger;
function metric(title,value,description,glyph,action,className=""){
  return el(action?"button":"div",{class:"finance-metric "+className,...(action?{type:"button",onclick:action}:{})},
    el("div",{class:"finance-metric-label"},title,icon(glyph)),el("strong",{text:value}),el("span",{text:description}));
}

function costsBreakdown(data,actions){
  const profit=data.profit||{};
  const rows=[
    {name:"Аккаунты и подарки",value:amount(profit,"sale_cost_cents"),kind:"procurement",action:actions.onDeliveries},
    {name:"Premium и поднятия",value:amount(profit,"calculated_promotion_cents","promotion_cents"),kind:"promotion",action:actions.onReview},
    {name:"Ручные расходы",value:amount(data,"expenses_cents"),kind:"expenses",action:actions.onJournal},
  ];
  const refunds=amount(profit,"calculated_refunds_cents","refunds_cents");
  if(refunds!==0)rows.push({name:"Возвраты",value:refunds,kind:"refunds",action:actions.onReview});
  const positive=rows.reduce((sum,row)=>sum+(integer(row.value)?Math.max(0,row.value):0),0);
  const leader=rows.every(row=>integer(row.value))&&positive>0
    ?rows.filter(row=>row.value>0).sort((a,b)=>b.value-a.value)[0]:null;
  const stack=el("div",{class:"finance-cost-stack","aria-hidden":"true"},rows.filter(row=>row.value>0).map(row=>{
    const segment=el("span",{class:row.kind});segment.style.width=row.value/positive*100+"%";return segment;
  }));
  return el("section",{class:"panel finance-breakdown"},
    el("div",{class:"panel-title"},el("h2",{text:"На что уходят деньги"}),icon("wallet")),
    leader?el("p",{class:"finance-cost-insight",
      text:"Больше всего на «"+leader.name+"»: "+money(leader.value)+
        " ("+Math.round(leader.value/positive*100)+"% известных затрат)" }):null,stack,
    el("div",{class:"finance-cost-rows"},rows.map(row=>el("button",{type:"button",class:"finance-cost-row",onclick:row.action},
      el("span",{},el("i",{class:row.kind}),row.name),el("strong",{text:money(row.value)})))),
    profit.replacement_cost_cents?el("p",{class:"finance-small-note",text:"Замены: "+money(profit.replacement_cost_cents)+" · включены в аккаунты"}):null,
    el("div",{class:"finance-cost-footer"},button("Журнал расходов",actions.onJournal,"quiet small","right")));
}

export async function renderAccountingOverview(host,ctx,actions){
  const data=await ctx.api("/finance/dashboard?days="+actions.days+"&timezone=Europe%2FMoscow");
  if(!ctx.current())return null;
  const report=data.profit||{};
  const state=actions.chartState||{};
  const calendar=data.timezone==="Europe/Moscow"?"МСК (UTC+3)":"UTC";
  const complete=integer(data.profit_cents),partial=!complete&&integer(report.known_profit_cents);
  const result=complete?data.profit_cents:partial?report.known_profit_cents:null;
  const income=report.net_sales_cents??report.net_receipts_cents??null;
  const sales=report.settled_sales_count??(report.products?.length?
    report.products.reduce((sum,row)=>sum+(row.settled_sales_count??0),0):report.calculated_sales_count??0);
  const pending=report.issues?.unconfirmed_receipts||0;
  const promotion=amount(report,"calculated_promotion_cents","promotion_cents");
  const refunds=amount(report,"calculated_refunds_cents","refunds_cents");
  const cost=[report.sale_cost_cents,promotion,data.expenses_cents,refunds].every(integer)?report.sale_cost_cents+promotion+data.expenses_cents+refunds:null;
  const average=sales&&integer(income)?integer(report.commission_cents)
    ?"Средний чек: "+money(Math.round((income+report.commission_cents)/sales))
    :"На продажу после комиссии: "+money(Math.round(income/sales)):"После подтверждения покупателем";
  const period=el("div",{class:"finance-period","aria-label":"Период отчёта"},[7,30,90].map(days=>el("button",{
    type:"button",class:"filter"+(days===data.days?" active":""),"aria-pressed":String(days===data.days),onclick:()=>actions.onPeriod(days)},days+" дней")));
  const details=el("details",{class:"finance-reconciliation"},
    el("summary",{},el("span",{},icon("check"),"Как считается прибыль"),
      el("span",{class:"finance-reconciliation-status",text:data.unpriced_count?"Без цены: "+data.unpriced_count:
        partial?"Есть уточнения":pending?"Ожидают завершения: "+pending:"Предварительный расчёт"}),icon("down")),
    el("div",{class:"finance-reconciliation-body"},profitDetails(data,actions),
      data.unpriced_count?button("Указать себестоимость продаж",actions.onDeliveries,"secondary small","key"):null,
      el("details",{class:"finance-explanation"},el("summary",{},icon("eye"),"Что входит в расчёт"),
        el("div",{},
          el("p",{text:"Доход учитывается после подтверждения покупателем, по дате завершения сделки. В обработке кошелька — часть уже учтённых поступлений."}),
          el("p",{text:"Комиссия повторно не вычитается. Себестоимость включает товары, бонусы и замены. Закупка партии не списывается повторно."}),
          el("p",{text:"Premium и поднятия относятся к следующей покупке того же объявления. Затраты перед незавершёнными продажами пока не уменьшают прибыль. История Playerok может быть неполной."})))));
  const showDetails=()=>{state.detailsOpen=true;details.open=true;details.scrollIntoView({block:"nearest",behavior:"smooth"});};
  details.open=Boolean(state.detailsOpen);
  details.querySelector("summary").addEventListener("click",()=>{state.detailsOpen=!details.open;});
  details.addEventListener("toggle",()=>{if(details.isConnected)state.detailsOpen=details.open;});
  const covered=report.calculated_sales_count??sales;
  const totalSales=report.sales_count??covered;
  const gaps=totalSales>covered||data.unpriced_count>0||
    Object.values(report.issues||{}).some(value=>Number(value)>0);
  const insightMessage=totalSales>covered
    ?"В расчёте учтено "+covered+" из "+totalSales+" продаж. Остальные ещё проверяются или не завершены."
    :data.unpriced_count>0
      ?"Не для всех выдач указана себестоимость. Прибыль может измениться после уточнения."
      :totalSales>0
        ?"Расчёт предварительный: данные Playerok могут уточняться."
        :"Пока нет достаточно данных для расчёта прибыли.";
  const sellerInsight=el("section",{class:"finance-seller-insight"+(gaps?" needs-review":""),
    "aria-label":"Полнота финансовых данных"},
    el("div",{class:"finance-seller-insight-copy"},
      el("strong",{text:gaps?"Проверьте полноту данных":"О расчёте прибыли"}),
      el("p",{text:insightMessage})),
    button(gaps?"Что уточнить":"Как считается прибыль",showDetails,"secondary small",
      gaps?"alert":"info"));
  const profitDescription=partial?"Известная часть · учтено продаж: "+report.calculated_sales_count+" из "+report.sales_count:
    complete?"По учтённым продажам":data.unpriced_count?"Нужна себестоимость прошлых выдач: "+data.unpriced_count:
      pending?"Ожидают подтверждения завершения продажи: "+pending:"Нет завершённых продаж";
  const metrics=el("div",{class:"finance-metrics"},
    metric("Расчётная прибыль",money(result),profitDescription,"trend",showDetails,
      "finance-metric-primary"+(!integer(result)?" finance-metric-pending":"")+(result<0?" is-negative":"")),
    metric("После комиссии",money(income),report.commission_cents?"Комиссия Playerok: "+money(report.commission_cents):"Поступления от завершённых продаж","wallet",showDetails),
    metric(refunds?"Затраты и возвраты":"Затраты",money(cost),"Себестоимость, продвижение и ручные расходы","box",showDetails),
    metric("Завершено продаж",String(sales),average,"check",actions.onReview));
  const chart=el("section",{class:"panel finance-chart-panel"});
  host.classList.add("finance-overview");
  host.replaceChildren(
    el("div",{class:"finance-overview-toolbar"},el("div",{},el("h2",{text:"Обзор финансов"}),
      el("p",{class:"hint",text:dayLabel(data.start)+" — "+dayLabel(data.end)+" · "+calendar})),
      el("div",{class:"finance-overview-actions"},period,button("Добавить расход",actions.onExpense,"secondary small","plus"))),
    ...[metrics,sellerInsight,details,profitProducts(data),
      el("div",{class:"finance-overview-grid"},costsBreakdown(data,actions),chart)].filter(Boolean));
  return renderFinanceChart(chart,data,state,integer(result),partial,calendar);
}
