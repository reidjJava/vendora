import { el, icon, button, empty } from "./ui.js";
import { profitDetails, profitProducts } from "./accounting-profit.js";

const money = value => Number.isSafeInteger(value)
  ? new Intl.NumberFormat("ru-RU", {style:"currency", currency:"RUB", maximumFractionDigits:2}).format(value/100)
  : "—";
const dayLabel = day => new Intl.DateTimeFormat("ru-RU", {
  day:"numeric", month:"short", timeZone:"UTC",
}).format(new Date(day + "T12:00:00Z"));
const categoryNames = {advertising:"Реклама", subscriptions:"Подписки", services:"Сервисы", other:"Другое"};
const svgNode = (tag, attrs, text) => {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  Object.entries(attrs).forEach(([key,value]) => node.setAttribute(key, String(value)));
  if (text !== undefined) node.textContent = text;
  return node;
};

function metric(title, value, description, glyph, action, className="") {
  const node = el(action ? "button" : "div", {
    class:"finance-metric " + className, ...(action ? {type:"button", onclick:action} : {}),
  }, el("div", {class:"finance-metric-label"}, title, icon(glyph)),
  el("strong", {text:value}), el("span", {text:description}));
  return node;
}

function costChart(host, points, hasProfit, missingCosts, partialProfit=false, calendarLabel="UTC") {
  let measure=hasProfit||missingCosts?"profit_cents":"expenses_cents", selected=points.length-1, width=600;
  const legend=el("div", {class:"finance-chart-switch", "aria-label":"Показатель графика"});
  const controls=[["profit_cents","Прибыль"],["expenses_cents","Расходы"],["cost_cents","Себестоимость"]].map(([key,label])=>{
    const control=button(label,()=>{measure=key;draw();},"quiet small");
    legend.append(control);return {key,control};
  });
  const total=el("strong", {class:"finance-chart-total"});
  const chart=svgNode("svg", {class:"finance-chart",role:"img","aria-label":"Затраты по дням"});
  const plot=el("div", {class:"finance-chart-plot"},chart);
  const detail=el("div", {class:"finance-chart-detail",role:"status","aria-live":"polite"});
  const dayPicker=el("input", {type:"range", min:0,max:points.length-1,step:1,value:selected,
    "aria-label":"День на графике",oninput:()=>{selected=Number(dayPicker.value);draw();}});
  const noData=el("div", {class:"finance-chart-empty",hidden:true});
  const heading=el("div", {class:"panel-title"},
    el("div", {},el("h2", {text:"Динамика финансов"}),
      el("p", {text:"По записанным операциям · ₽ в день"})),legend);
  host.append(...[heading,
    partialProfit?el("p",{class:"hint",text:"Известная часть прибыли по учтённым данным. Незавершённые продажи и продажи без себестоимости пока не включены."}):null,
    total,plot,noData,dayPicker,detail,
    el("p", {class:"hint finance-chart-footnote",text:"Дни по "+calendarLabel+". Удалённые расходы исключены за исходную дату. Себестоимость показана отдельно от расходов."})].filter(Boolean));
  function draw() {
    const values=points.map(point=>point[measure]);
    controls.forEach(({key,control})=>{
      control.classList.toggle("active",key===measure);
      control.setAttribute("aria-pressed",String(key===measure));
    });
    total.textContent=money(values.every(Number.isSafeInteger)?values.reduce((sum,value)=>sum+value,0):null);
    const active=points[selected];
    detail.replaceChildren(...[el("span", {text:dayLabel(active.day)}),
      el("strong", {text:money(active[measure])}),
      active.unpriced_count&&measure==="cost_cents"
        ? el("span", {class:"finance-unpriced",text:"Без цены: "+active.unpriced_count}) : null].filter(Boolean));
    dayPicker.value=selected;
    dayPicker.setAttribute("aria-valuetext",dayLabel(active.day)+": "+money(active[measure]));
    const hasData=values.some(value=>Number.isSafeInteger(value)&&value!==0);
    noData.hidden=hasData;
    noData.textContent=measure==="profit_cents"?(values.some(value=>!Number.isSafeInteger(value))
      ?missingCosts?"Для графика прибыли укажите себестоимость прошлых выдач. Неизвестная цена не считается нулевой.":
        "Пробелы на графике — дни с неполными данными. Результат по сверенным операциям остаётся предварительным."
      :partialProfit?"Известная часть результата за период равна нулю. Остальные продажи ещё не учтены.":
        "По сверенным операциям результат за период равен нулю."):measure==="expenses_cents"
      ? "За этот период нет ненулевых расходов после учёта отмен."
      : "За этот период нет ненулевой записанной себестоимости. Выдачи без цены в сумму не входят.";
    const height=238,left=64,right=12,top=18,bottom=34;
    const finite=values.filter(Number.isSafeInteger),max=Math.max(0,...finite),min=Math.min(0,...finite);
    const span=max-min||100,rawStep=span/4,order=10**Math.floor(Math.log10(rawStep));
    const tickStep=[1,2,5,10].find(step=>step*order>=rawStep)*order;
    const low=Math.floor(min/tickStep)*tickStep,high=Math.ceil(max/tickStep)*tickStep||tickStep;
    const y=value=>top+(high-value)/(high-low)*(height-top-bottom);
    const step=(width-left-right)/points.length,zero=y(0);
    chart.setAttribute("viewBox",`0 0 ${width} ${height}`);
    chart.replaceChildren(svgNode("title",{},
      (measure==="profit_cents"?"Расчётная прибыль":measure==="expenses_cents"?"Расходы":"Себестоимость")+" за период: "+total.textContent));
    for(let i=0;i<=Math.round((high-low)/tickStep);i++) {
      const value=low+tickStep*i,py=y(value);
      chart.append(svgNode("line",{x1:left,y1:py,x2:width-right,y2:py,class:"finance-chart-grid"}),
        svgNode("text",{x:left-10,y:py+4,"text-anchor":"end",class:"finance-chart-label"},
          new Intl.NumberFormat("ru-RU",{notation:"compact",maximumFractionDigits:span<100?2:1}).format(value/100)));
    }
    if(min<0)chart.append(svgNode("line",{x1:left,y1:zero,x2:width-right,y2:zero,class:"finance-chart-zero"}));
    points.forEach((point,i)=>{
      const value=point[measure],x=left+i*step;
      if(i===selected)chart.append(svgNode("rect",{x,y:top,width:step,height:height-top-bottom,class:"finance-chart-selection"}));
      if(Number.isSafeInteger(value)&&value!==0)chart.append(svgNode("rect",{x:x+step*.16,y:Math.min(y(value),zero),
        width:Math.max(1,step*.68),height:Math.max(1,Math.abs(y(value)-zero)),rx:Math.min(3,step*.12),
        class:"finance-chart-bar"+(value<0?" negative":"")+(measure==="cost_cents"?" cost":"")+(measure==="profit_cents"?" profit":"")}));
    });
    const ticks=width<450?[0,Math.floor(points.length/2),points.length-1]:[0,Math.floor(points.length/3),Math.floor(points.length*2/3),points.length-1];
    ticks.forEach(i=>chart.append(svgNode("text",{x:left+(i+.5)*step,y:height-7,
      "text-anchor":i===0?"start":i===points.length-1?"end":"middle",class:"finance-chart-label"},dayLabel(points[i].day))));
  }
  chart.addEventListener("pointermove",event=>{
    const bounds=chart.getBoundingClientRect();
    const x=(event.clientX-bounds.left)*width/bounds.width;
    const index=Math.max(0,Math.min(points.length-1,Math.floor((x-64)/(width-76)*points.length)));
    if(index!==selected){selected=index;draw();}
  });
  const observer=new ResizeObserver(entries=>{width=Math.max(230,entries[0].contentRect.width);draw();});
  observer.observe(plot);draw();
  return ()=>observer.disconnect();
}

export async function renderAccountingOverview(host,ctx,actions) {
  const data=await ctx.api("/finance/dashboard?days="+actions.days+"&timezone=Europe%2FMoscow");
  const calendarLabel=data.timezone==="Europe/Moscow"?"МСК (UTC+3)":"UTC";
  if(!ctx.current())return null;
  const period=el("div", {class:"finance-period","aria-label":"Период отчёта"},
    [7,30,90].map(days=>el("button",{type:"button",class:"filter"+(days===data.days?" active":""),
      "aria-pressed":String(days===data.days),onclick:()=>actions.onPeriod(days)},days+" дней")));
  const unmatched=data.profit?.issues?.unmatched_orders||0;
  const pending=data.profit?.issues?.unconfirmed_receipts||0;
  const completeProfit=Number.isSafeInteger(data.profit_cents);
  const partialProfit=!completeProfit&&Number.isSafeInteger(data.profit?.known_profit_cents);
  const visibleProfit=completeProfit?data.profit_cents:partialProfit?data.profit.known_profit_cents:null;
  const knownCosts=(data.delivery_count||0)>(data.unpriced_count||0);
  const metrics=el("div", {class:"finance-metrics"},
    metric("Расчётная прибыль",money(visibleProfit),completeProfit
      ? "Предварительно · по сверенным данным":partialProfit?
        "Известная часть · учтено продаж: "+data.profit.calculated_sales_count+" из "+data.profit.sales_count:unmatched?
        "Ждут сверки с кошельком: "+unmatched:data.unpriced_count?
        "Нужна себестоимость прошлых выдач: "+data.unpriced_count:pending?
        "Ожидают подтверждения завершения продажи: "+pending:"Есть пробелы в учёте","trend",
      unmatched||pending?actions.onReview:data.unpriced_count?actions.onDeliveries:null,
      Number.isSafeInteger(visibleProfit)?"":"finance-metric-pending"),
    metric("Ручные расходы",money(data.expenses_cents),"С учётом отмен · открыть журнал","wallet",actions.onJournal),
    metric("Себестоимость всех выдач",money(knownCosts?data.cost_cents:null),data.unpriced_count
      ? "Известная часть · без цены: "+data.unpriced_count
      : data.delivery_count?"Включая незавершённые продажи · товары, бонусы и замены":"Выдачи с записанной ценой отсутствуют",
      "box",actions.onDeliveries),
    metric("Без себестоимости",String(data.unpriced_count),data.unpriced_count?"Указать цену уже проданных товаров"
      : data.delivery_count?"Все записанные выдачи с ценой":"Данных о себестоимости выдач пока нет","key",
      data.unpriced_count?actions.onDeliveries:actions.onCosts,
      data.unpriced_count?"finance-metric-attention":""));
  const chart=el("section", {class:"panel finance-chart-panel"});
  const breakdown=el("section", {class:"panel finance-breakdown"},
    el("div", {class:"panel-title"},el("h2", {text:"На что уходят деньги"}),
      button("Добавить расход",actions.onExpense,"secondary small","plus")));
  const categories=data.categories.filter(row=>row.cents!==0),maximum=Math.max(1,...categories.map(row=>Math.abs(row.cents)));
  if(categories.length)categories.forEach(row=>{
    const fill=el("span", {class:"finance-category-fill"+(row.cents<0?" reversal":"")});
    fill.style.width=Math.abs(row.cents)/maximum*100+"%";
    breakdown.append(el("div", {class:"finance-category"},
      el("div", {class:"finance-category-caption"},el("span",{text:categoryNames[row.category]||row.category}),
        el("strong",{text:money(row.cents)})),el("div",{class:"finance-category-track"},fill)));
  });
  else breakdown.append(empty("Расходов пока нет","Запишите рекламу, подписки и другие затраты магазина.",null,"wallet"));
  const help=el("details", {class:"finance-explanation"},
    el("summary", {},icon("eye"),"Что входит в расчёт"),
    el("div", {},
      el("p", {text:"Прибыль рассчитывается автоматически. Сверка продаж и обновление обзора выполняются каждую минуту; при задержке Playerok данные появятся после успешной проверки."}),
      el("p", {text:"Продажа учитывается после подтверждения покупателем, по сумме продавцу из транзакции Playerok после комиссии. Комиссия повторно не вычитается. Из результата вычитаются связанные возвраты, себестоимость товаров и бонусов, подтверждённые списания за Premium и поднятия, а также ручные расходы периода."}),
      el("p", {text:"При цене 90 ₽ и поступлении 72 ₽ комиссия составляет 18 ₽ (20%). Premium и поднятия сопоставляются по объявлению и времени с последующей покупкой товара. В прибыль они включаются при завершении этой продажи, даже если продвижение оплачено до выбранного периода. Продвижение до незавершённых продаж показано отдельно. Повторно добавлять его ручным расходом не нужно."}),
      el("p", {text:"Расчёт предварительный: история Playerok неполная. Выручка до комиссии и доступный к выводу баланс не подменяются суммой поступлений."}),
      el("p", {text:"Расходы — записи из журнала за выбранный период с учётом отмен. Закупка партии становится запасом; её стоимость показывается здесь по мере выдачи товара."}),
      el("p", {text:"Прибыль относится к дате подтверждения сделки покупателем. Транзакция кошелька при этом может оставаться в обработке; это отображается отдельно и не переносит прибыль на день разблокировки средств."}),
      el("p", {text:"Закупочная стоимость выданного товара, бонусов и замен включается в прибыль завершённой сделки. Стоимость возвращённых пригодных аккаунтов исключается после отметки возврата. Закупка целой партии повторно не вычитается. Старые выдачи не переоцениваются, неизвестные цены не заменяются нулём."}),
      data.estimated_cost_cents?el("p", {text:"В себестоимости есть оценочная часть: "+money(data.estimated_cost_cents)+"."}):null));
  host.replaceChildren(...[el("div",{class:"finance-overview-toolbar"},
    el("div",{},el("h2",{text:"Обзор финансов"}),
      el("p",{class:"hint",text:dayLabel(data.start)+" — "+dayLabel(data.end)+" · "+calendarLabel})),period),
    metrics,data.unpriced_count?el("section",{class:"panel finance-profit-coverage"},
      el("strong",{text:"Заполните себестоимость прошлых выдач"}),
      el("p",{class:"hint",text:"За период выдано единиц: "+data.delivery_count+
        ". Без себестоимости: "+data.unpriced_count+". Прибыль по ним появится после указания цены и сверки поступления с кошельком."}),
      button("Указать себестоимость продаж",actions.onDeliveries,"primary","key")):null,
    profitDetails(data,actions),el("div",{class:"finance-overview-grid"},chart,breakdown),profitProducts(data),help].filter(Boolean));
  const chartPoints=partialProfit?data.daily.map(point=>({...point,
    profit_cents:Number.isSafeInteger(point.known_profit_cents)?point.known_profit_cents:point.profit_cents,
  })):data.daily;
  return costChart(chart,chartPoints,Number.isSafeInteger(visibleProfit),data.unpriced_count,partialProfit,calendarLabel);
}
