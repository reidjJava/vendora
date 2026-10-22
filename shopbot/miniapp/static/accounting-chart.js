import { el, button } from "./ui.js";
import { money, dayLabel, amount } from "./accounting-format.js";

const integer=Number.isSafeInteger;
const sum=values=>values.every(integer)?values.reduce((a,b)=>a+b,0):null;
const svg=(tag,attrs={},text)=>{
  const node=document.createElementNS("http://www.w3.org/2000/svg",tag);
  Object.entries(attrs).forEach(([key,value])=>node.setAttribute(key,String(value)));
  if(text!==undefined)node.textContent=text;
  return node;
};

function chartDays(data,hasProfit){
  return data.daily.map(point=>({
    day:point.day,
    income:point.calculated_net_sales_cents??point.net_receipts_cents??null,
    profit:hasProfit?(point.known_profit_cents??point.profit_cents??null):null,
    procurement:amount(point,"sale_cost_cents","cost_cents"),
    promotion:amount(point,"calculated_promotion_cents","promotion_cents"),
    expenses:amount(point,"expenses_cents"),
    refunds:amount(point,"calculated_refunds_cents","refunds_cents"),
    sales:point.calculated_sales_count??null,
    unpriced:point.unpriced_count??0,
  })).map(point=>({...point,outgoing:sum([point.procurement,point.promotion,point.expenses,point.refunds])}));
}

export function renderFinanceChart(host,data,state,hasProfit,partialProfit,calendarLabel){
  const daily=chartDays(data,hasProfit);
  if(!daily.length)return ()=>{};
  let width=700;
  const existing=daily.findIndex(point=>point.day===state.day);
  let selected=existing>=0?existing:daily.findLastIndex(point=>[point.income,point.profit,point.outgoing].some(value=>integer(value)&&value!==0));
  if(selected<0)selected=daily.length-1;
  const firstActivity=daily.findIndex(point=>[point.income,point.profit,point.outgoing].some(value=>integer(value)&&value!==0));
  const start=firstActivity<0?0:firstActivity;
  selected=Math.max(start,selected);
  const views={overview:"Продажи и прибыль",profit:"Прибыль",expenses:"Ручные расходы",procurement:"Себестоимость"};
  if(!views[state.view])state.view="overview";
  const select=el("select",{"aria-label":"Показатель графика"},Object.entries(views).map(([value,text])=>el("option",{value,text})));
  select.value=state.view;
  select.addEventListener("change",()=>{state.view=select.value;draw();});
  const modes=[[false,"По дням"],[true,"Накопительно"]].map(([value,label])=>({value,
    node:button(label,()=>{state.cumulative=value;draw();},"quiet small")}));
  const chart=svg("svg",{class:"finance-chart",role:"img","aria-label":"Продажи, затраты и прибыль по дням"});
  const plot=el("div",{class:"finance-chart-plot"},chart);
  const legend=el("div",{class:"finance-chart-legend"});
  const detail=el("div",{class:"finance-chart-detail",role:"status","aria-live":"polite"});
  const empty=el("p",{class:"finance-chart-empty",hidden:true});
  const total=el("span",{class:"finance-chart-total"});
  const subtitle=el("p",{class:"finance-chart-subtitle"});
  const picker=el("input",{type:"range",min:start,max:daily.length-1,step:1,value:selected,
    "aria-label":"День на графике",oninput:()=>{selected=Number(picker.value);draw();}});
  host.append(el("div",{class:"finance-chart-heading"},
    el("div",{},el("h2",{text:"Динамика финансов"}),subtitle),
    el("div",{class:"finance-chart-modes","aria-label":"Режим графика"},modes.map(mode=>mode.node))),
    el("div",{class:"finance-chart-tools"},legend,select),plot,picker,empty,detail,
    el("div",{class:"finance-chart-footer"},
      el("span",{text:partialProfit?"Известная часть · по учтённым продажам":"По подтверждённым продажам"}),
      total));

  function points(){
    if(!state.cumulative)return daily;
    const running={};
    return daily.map(point=>Object.fromEntries(Object.entries(point).map(([key,value])=>{
      if(key==="day")return [key,value];
      running[key]=integer(value)&&running[key]!==null?(running[key]??0)+value:null;
      return [key,running[key]];
    })));
  }
  function draw(){
    const all=points(),active=all[selected],rows=all.slice(start),selectedIndex=selected-start;
    subtitle.textContent=calendarLabel+" · "+(["overview","profit"].includes(state.view)?"после комиссии":"по записанным операциям");
    state.day=active.day;
    modes.forEach(mode=>{mode.node.classList.toggle("active",Boolean(state.cumulative)===mode.value);mode.node.setAttribute("aria-pressed",String(Boolean(state.cumulative)===mode.value));});
    const series=state.view==="overview"?
      [{key:"income",label:"Поступления",kind:"income"},{key:"outgoing",label:"Затраты",kind:"outgoing"},{key:"profit",label:"Прибыль",kind:"profit",line:true}]:
      [{key:state.view,label:views[state.view],kind:state.view==="procurement"?"cost":state.view,line:state.view==="profit"}];
    legend.replaceChildren(...series.map(item=>el("span",{},el("i",{class:"finance-series-key "+item.kind}),item.label)));
    const periodTotal=sum(daily.map(point=>point[state.view==="overview"?"profit":state.view]));
    total.textContent="За период: "+money(periodTotal);
    const context=state.cumulative?dayLabel(daily[0].day)+" — "+dayLabel(active.day):dayLabel(active.day);
    const value=(label,amount,cls="")=>el("div",{class:cls},el("dt",{text:label}),el("dd",{text:money(amount)}));
    const more=el("details",{class:"finance-day-breakdown"},el("summary",{text:"Разбивка затрат"}),
      el("dl",{},value("Аккаунты и подарки",active.procurement),value("Premium и поднятия",active.promotion),
        value("Ручные расходы",active.expenses),active.refunds?value("Возвраты",active.refunds):null));
    more.open=Boolean(state.breakdownOpen);
    more.querySelector("summary").addEventListener("click",()=>{state.breakdownOpen=!more.open;});
    more.addEventListener("toggle",()=>{if(more.isConnected)state.breakdownOpen=more.open;});
    detail.replaceChildren(el("div",{class:"finance-chart-day"},el("strong",{text:context}),
      integer(active.sales)?el("span",{text:"Завершено: "+active.sales}):null,
      active.unpriced?el("span",{class:"finance-unpriced",text:"Без цены: "+active.unpriced}):null),
      el("dl",{class:"finance-day-values"},value("Поступления",active.income),value("Затраты",active.outgoing),value("Прибыль",active.profit,"finance-day-profit"+(active.profit<0?" is-negative":""))),more);
    picker.value=selected;
    picker.setAttribute("aria-valuetext",context+", прибыль: "+money(active.profit));
    const allValues=series.flatMap(item=>rows.map(point=>point[item.key]));
    empty.hidden=allValues.some(value=>integer(value)&&value!==0);
    empty.textContent=hasProfit?"За выбранный период нет ненулевых значений.":
      data.unpriced_count?"Укажите себестоимость прошлых выдач, чтобы увидеть прибыль.":"Завершённые продажи появятся на графике после сверки.";
    const height=264,left=width<400?44:58,right=14,top=18,bottom=33;
    const values=allValues.filter(integer),max=Math.max(0,...values),min=Math.min(0,...values);
    const span=max-min||100,raw=span/4,order=10**Math.floor(Math.log10(raw));
    const tick=[1,2,5,10].find(value=>value*order>=raw)*order;
    const low=Math.floor(min/tick)*tick,high=Math.ceil(max/tick)*tick||tick;
    const y=value=>top+(high-value)/(high-low)*(height-top-bottom);
    const step=(width-left-right)/rows.length,x=i=>left+(i+.5)*step,zero=y(0);
    chart.setAttribute("viewBox",`0 0 ${width} ${height}`);
    chart.replaceChildren(svg("title",{},views[state.view]+" · "+(state.cumulative?"накопительно":"по дням")),
      svg("desc",{},"Выберите дату ползунком или касанием. Поступления после комиссии, затраты и известная прибыль."));
    for(let i=0;i<=Math.round((high-low)/tick);i++){
      const value=low+tick*i,py=y(value);
      chart.append(svg("line",{x1:left,y1:py,x2:width-right,y2:py,class:"finance-chart-grid"+(value===0?" finance-chart-zero":"")}),
        svg("text",{x:left-9,y:py+4,"text-anchor":"end",class:"finance-chart-label"},
          new Intl.NumberFormat("ru-RU",{notation:"compact",maximumFractionDigits:span<100?2:1}).format(value/100)));
    }
    chart.append(svg("rect",{x:x(selectedIndex)-step/2,y:top,width:step,height:height-top-bottom,class:"finance-chart-selection"}));
    const bars=series.filter(item=>!item.line);
    bars.forEach((item,j)=>rows.forEach((point,i)=>{
      const value=point[item.key];
      if(!integer(value)||value===0)return;
      chart.append(svg("rect",{x:x(i)-step*.34+j*(step*.68/bars.length),y:Math.min(y(value),zero),
        width:Math.max(1,step*.56/bars.length),height:Math.max(1,Math.abs(y(value)-zero)),rx:Math.min(3,step*.08),
        class:"finance-chart-bar "+item.kind+(value<0?" negative":"")}));
    }));
    series.filter(item=>item.line).forEach(item=>{
      let path="",drawing=false;
      rows.forEach((point,i)=>{const value=point[item.key];if(!integer(value)){drawing=false;return;}
        path+=(drawing?" L":" M")+x(i)+","+y(value);drawing=true;});
      chart.append(svg("path",{d:path,fill:"none",class:"finance-chart-line "+item.kind}));
      rows.forEach((point,i)=>{
        const value=point[item.key];
        if(integer(value)&&value!==0)chart.append(svg("circle",{cx:x(i),cy:y(value),r:i===selectedIndex?4.5:2.5,
          class:"finance-chart-point "+item.kind+(value<0?" negative":""),"data-value":value,"data-day":point.day}));
      });
    });
    chart.append(svg("line",{x1:x(selectedIndex),y1:top,x2:x(selectedIndex),y2:height-bottom,class:"finance-chart-crosshair"}));
    const ticks=width<400?[0,Math.floor(rows.length/2),rows.length-1]:[0,Math.floor(rows.length/3),Math.floor(rows.length*2/3),rows.length-1];
    [...new Set(ticks)].forEach(i=>chart.append(svg("text",{x:x(i),y:height-7,"text-anchor":i===0?"start":i===rows.length-1?"end":"middle",class:"finance-chart-label"},dayLabel(rows[i].day))));
  }
  function pick(event){
    const bounds=chart.getBoundingClientRect(),left=width<400?44:58;
    const at=(event.clientX-bounds.left)*width/bounds.width;
    const next=Math.max(start,Math.min(daily.length-1,start+Math.floor((at-left)/(width-left-14)*(daily.length-start))));
    if(next!==selected){selected=next;draw();}
  }
  chart.addEventListener("pointerdown",pick);
  chart.addEventListener("pointermove",event=>{if(event.pointerType!=="touch"||event.buttons)pick(event);});
  const observer=new ResizeObserver(entries=>{width=Math.max(210,entries[0].contentRect.width);draw();});
  observer.observe(plot);draw();
  return ()=>observer.disconnect();
}
