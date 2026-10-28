import { api } from "./api.js";
import { el, icon, button, field, badge, dialog, busy, toast, copy, empty, loading, dateTime } from "./ui.js";
import { remote, perform } from "./actions.js";
import { renderPromotionFinances } from "./promotions.js";

const accessText = "Сотрудники получают стандартный набор прав, который владелец может изменить после приглашения.";
const permissionLabels = {catalog:"Товары",stock:"Склад и бонусы",orders:"Заказы и выдача",chats:"Чаты покупателей",automation:"Автоответы",promotions:"Продвижение",settings:"Настройки магазина",notifications:"Уведомления Telegram"};

export async function renderShops(main,ctx) {
  await ctx.refreshSession(); if(!ctx.current())return null;
  const shops=ctx.session.shops||[];
  const label=shop=>shop.role==="owner"?"Владелец":shop.role==="manager"?"Управляющий":"Сотрудник";
  const list=el("div",{class:"resource-list shops-list","aria-label":"Доступные магазины"});
  for(const shop of shops) {
    list.append(el("section",{class:"panel shop-card shops-list-card"+(shop.enabled?"":" is-disabled")},
      el("div",{class:"shops-card-top"},
        el("div",{class:"shops-card-info"},
          el("h2",{text:shop.name}),
          el("span",{class:"shops-card-role",text:label(shop)})),
        badge(shop.enabled?"Подключён":"Отключён",shop.enabled?"good":"")),
      !shop.enabled?el("p",{class:"shops-disabled-note",
        text:"Автоматизация остановлена. Магазин можно восстановить в управлении."}):null,
      el("div",{class:"shops-card-actions"},
        shop.enabled?button("Открыть",()=>ctx.selectShop(shop,"overview"),"primary","shop"):null,
        button("Управление",()=>ctx.selectShop(shop,"settings"),"secondary","settings"))));
  }
  if(!shops.length)list.append(empty("Подключите первый магазин",
    "Войдите в Playerok по почте и коду или с помощью готового токена.",null,"shop"));
  const header=el("div",{class:"page-head shops-page-head"},
    el("div",{},el("h1",{text:"Магазины"}),
      el("p",{text:"Ваши магазины и магазины, в которые вас пригласили."})),
    ctx.session.can_register?button("Подключить",()=>connectDialog(ctx),"primary","plus"):null);
  const total=el("div",{class:"shops-list-heading"},
    el("h2",{text:"Доступные магазины"}),
    el("span",{class:"shops-total",text:String(shops.length)}));
  const token=el("input",{type:"text",placeholder:"Ссылка приглашения или код",value:ctx.invitation||"",
    autocomplete:"off","aria-label":"Приглашение"});
  const accept=button("Принять приглашение",()=>busy(accept,async()=>{
    const match=token.value.trim().match(/(?:join_)?([A-Za-z0-9_-]{43})(?:$|[&#])/);
    if(!match)throw new Error("Вставьте ссылку приглашения или её код.");
    await api("/invitations/accept",{method:"POST",body:{token:match[1]}});
    token.value="";ctx.invitationConsumed();await ctx.refreshSession();toast("Доступ открыт");ctx.reload();
  }),"secondary","link");
  const invite=el("section",{class:"panel shops-invite","aria-label":"Принять приглашение"},
    el("div",{class:"shops-invite-heading"},
      el("h2",{text:"Вас пригласили в магазин?"}),
      el("p",{text:"Введите ссылку или код, чтобы получить доступ к магазину."})),
    el("div",{class:"shops-invite-controls"},
      field("Приглашение",token),accept),
    el("p",{class:"shops-invite-help",
      text:"Приглашение действительно 24 часа. Доступ появится только после подтверждения."}));
  main.replaceChildren(header,el("section",{class:"shops-list-section"},total,list),invite);
  return null;
}

function shopAction(glyph,title,description,action,status="") {
  return el("button",{type:"button",class:"shop-action",onclick:action},
    el("span",{class:"shop-action-icon"},icon(glyph)),
    el("span",{class:"shop-action-copy"},el("strong",{text:title}),el("small",{text:description})),
    status?badge(status,"good"):null,icon("right"));
}
export function shopShortcuts(ctx) {
  const owner=ctx.shop.role==="owner";
  return el("section",{class:"overview-shortcuts","aria-label":"Управление магазином"},
    el("h2",{text:"Управление магазином"}),
    el("div",{class:"shop-actions"},
      shopAction("trend","Продвижение","Дневной бюджет, расходы и история поднятий",ctx.finances),
      owner?shopAction("wallet","Финансовый учёт","Прибыль, себестоимость и журнал операций",ctx.accounting):null,
      owner?shopAction("star","Баланс и отзывы","Средства на Playerok и репутация продавца",ctx.profile):null));
}
export async function renderShopSettings(main,ctx) {
  const shop=await ctx.api("");if(!ctx.current())return null;
  const check=button("Проверить подключение",()=>busy(check,async()=>{
    const result=await remote(ctx,"/check");toast("Авторизация и сделки проверены: "+result.name);
    if(ctx.current()){await ctx.refreshSession();ctx.reload();}
  }),"secondary","refresh");
  const disable=button("Отключить магазин",()=>busy(disable,async()=>{
    if(await perform(ctx,"disable")){toast("Магазин отключён");await ctx.shopsChanged();}
  }),"danger","pause");
  const restore=button("Восстановить магазин",()=>busy(restore,async()=>{
    await remote(ctx,"/restore");toast("Магазин восстановлен");await ctx.refreshSession();ctx.reload();
  }),"primary","play");
  const remove=button("Удалить магазин",()=>busy(remove,async()=>{
    if(await perform(ctx,"delete")){toast("Магазин удалён");await ctx.shopsChanged();}
  }),"danger","trash");
  const connection=el("section",{class:"panel shop-connection"},
    el("div",{class:"panel-title"},el("div",{},el("h2",{text:"Подключение Playerok"}),
      el("p",{text:shop.name})),badge(shop.enabled?"Подключён":"Отключён",shop.enabled?"good":"")),
    el("p",{class:"hint",text:shop.enabled?"Последняя проверка: "+(shop.last_poll||"Ещё не было")
      :"Автоматизация остановлена. Товары, склад и история сохранены."}),
    shop.last_error?el("p",{class:"callout warn",text:"Подключение требует проверки. "+shop.last_error}):null,
    el("div",{class:"stock-actions"},shop.enabled?check:restore,
      shop.enabled?button("Обновить сессию",()=>connectDialog(ctx,shop.id),"secondary","key"):null));
  const alertState=el("span",{class:"notification-state",text:"Загрузка…"});
  const alerts=el("section",{class:"panel notification-settings","aria-label":"Уведомления Telegram"},
    el("div",{class:"notification-heading"},
      el("span",{class:"notification-heading-icon"},icon("bell")),
      el("div",{class:"notification-heading-copy"},el("h2",{text:"Уведомления Telegram"}),
        el("p",{text:"Выберите, какие события присылать в Telegram."})),alertState));
  const status=el("p",{class:"hint",text:"Загружаем настройки…"});
  alerts.append(status);
  const loadNotificationSettings=()=>{
    status.className="hint";
    status.removeAttribute("role");
    status.textContent="Загружаем настройки…";
    alertState.textContent="Загрузка…";
    return ctx.api("/notification-settings").then(value=>{
    if(!ctx.current())return;
    const categories={...value.categories};
    let enabled=value.enabled;
    let confirmed={enabled:value.enabled,categories:{...value.categories}};
    let pending=false;
    const saveError=el("p",{class:"reply-save-error",role:"alert",hidden:true});
    const inputs=[];
    const note=el("p",{class:"notification-note"});
    const selectedCount=el("span",{class:"notification-selected-count","aria-live":"polite"});
    const master=el("input",{type:"checkbox",class:"switch notification-toggle",role:"switch",
      checked:enabled,"aria-label":"Получать уведомления Telegram"});
    const option=(label,input,description,glyph)=>el("label",{
      class:"notification-option"+(glyph?"":" notification-master")},
      glyph?el("span",{class:"notification-option-icon"},icon(glyph)):null,
      el("span",{class:"notification-option-copy"},el("strong",{text:label}),
        description?el("small",{text:description}):null),input);
    const details={
      purchases:["box","Когда поступает новый заказ"],
      orders:["file","Изменения статуса и передача товара"],
      errors:["alert","Проблемы при обработке заказов"],
      messages:["chat","Новые сообщения от покупателей"],
      stock:["key","Когда заканчиваются данные на складе"],
      promotions:["trend","Результаты продвижения и списания"],
      other:["bell","Остальные события магазина"]
    };
    const sections=el("div",{class:"notification-categories","aria-label":"Типы уведомлений"});
    const chooseAll=button("Выбрать все",()=>{for(const key of Object.keys(categories))categories[key]=true;
      for(const input of inputs)input.checked=true;
      void save();},"quiet small");
    const clearAll=button("Снять все",()=>{for(const key of Object.keys(categories))categories[key]=false;
      for(const input of inputs)input.checked=false;
      void save();},"quiet small");
    const refresh=()=>{
      for(const input of inputs)input.disabled=!enabled||pending;
      master.disabled=pending;
      chooseAll.disabled=clearAll.disabled=!enabled||pending;
      const selected=Object.values(categories).filter(Boolean).length;
      selectedCount.textContent="Выбрано "+selected+" из "+Object.keys(categories).length;
      alerts.classList.toggle("is-paused",!enabled);
      alerts.setAttribute("aria-busy",String(pending));
      alertState.textContent=pending?"Сохраняем…":!enabled?"На паузе":selected?"Включены":"Нет событий";
      alertState.classList.toggle("active",enabled);
      for(const input of inputs)input.closest(".notification-option").classList.toggle("is-selected",input.checked);
      note.textContent="Какие события присылать";
    };
    const save=async()=>{
      if(pending)return;
      pending=true;
      saveError.hidden=true;saveError.textContent="";
      refresh();
      try {
        const updated=await ctx.api("/notification-settings",{
          method:"PUT",body:{enabled,categories:{...categories}}
        });
        if(!ctx.current())return;
        enabled=updated.enabled;
        Object.assign(categories,updated.categories);
        confirmed={enabled,categories:{...categories}};
        toast("Настройки уведомлений сохранены");
      }catch(error){
        if(!ctx.current())return;
        const actual=await ctx.api("/notification-settings").catch(()=>null);
        const restored=actual&&typeof actual.enabled==="boolean"&&actual.categories?actual:confirmed;
        enabled=restored.enabled;
        Object.assign(categories,restored.categories);
        if(actual)confirmed={enabled,categories:{...categories}};
        saveError.textContent="Не удалось сохранить уведомления: "+error.message+
          (actual?" Текущие настройки загружены заново.":" Показаны последние подтверждённые настройки.");
        saveError.hidden=false;
      }finally{
        if(ctx.current()){
          pending=false;master.checked=enabled;
          for(const input of inputs)input.checked=!!categories[input.dataset.category];
          refresh();
        }
      }
    };
    master.addEventListener("change",()=>{enabled=master.checked;void save();});
    for(const [key,label] of Object.entries(value.labels)){
      const input=el("input",{type:"checkbox",class:"switch notification-toggle",role:"switch",
        checked:categories[key],"data-category":key,"aria-label":label});
      inputs.push(input);
      input.addEventListener("change",()=>{categories[key]=input.checked;void save();});
      const [glyph,description]=details[key]||["bell",""];
      sections.append(option(label,input,description,glyph));
    }
    status.replaceWith(option("Получать уведомления Telegram",master,
      "События выбранного магазина"),el("div",{class:"notification-category-heading"},
        el("div",{class:"notification-category-title"},note,selectedCount),
        el("div",{class:"notification-category-actions"},chooseAll,clearAll)),sections,
      saveError,el("div",{class:"notification-footer"},
        el("p",{},icon("users"),el("span",{text:"Только для вас. Уведомления других участников не изменятся."}))));
    refresh();
    }).catch(error=>{
      if(!ctx.current())return;
      alertState.textContent="Не загружены";
      status.className="hint stock-actions";
      status.setAttribute("role","alert");
      status.replaceChildren(
        el("span",{text:"Не удалось загрузить уведомления: "+error.message}),
        button("Повторить",()=>{void loadNotificationSettings();},"secondary small","refresh"));
    });
  };
  void loadNotificationSettings();
  const access=shop.role==="owner"?el("section",{class:"panel shop-access","aria-label":"Доступ к магазину"},
    el("div",{class:"panel-title"},el("div",{},el("h2",{text:"Доступ к магазину"}),
      el("p",{text:"Приглашения сотрудников и их права."}))),
    shopAction("users","Участники","Пригласить сотрудника или настроить доступ",ctx.members)):null;
  const danger=el("details",{class:"shop-danger"},
    el("summary",{},icon("alert"),"Отключение и удаление",icon("down")),
    el("div",{class:"shop-danger-body"},
      el("p",{class:"hint",text:"Отключение сохраняет товары и историю. Удаление магазина безвозвратно удалит его данные из Vendora, но не затронет объявления Playerok."}),
      el("div",{class:"stock-actions"},shop.enabled?disable:null,shop.role==="owner"?remove:null)));
  main.replaceChildren(
    el("div",{class:"page-head shop-settings-head"},el("div",{},el("h1",{text:"Настройки магазина"}),
      el("p",{text:"Подключение, доступ сотрудников и уведомления."})),
      button("Все магазины",ctx.shops,"secondary","shop")),
    el("div",{class:"shop-settings-grid"},connection,access),
    alerts,
    danger);
  return null;
}
export async function renderShopFinances(main,ctx) {
  const shop=await ctx.api("");if(!ctx.current())return null;
  const finances=el("div",{class:"shop-finances"},el("p",{class:"hint",text:"Загружаем расходы…"}));
  main.replaceChildren(
    button("Обзор магазина",ctx.overview,"quiet","back"),
    el("div",{class:"page-head"},el("div",{},el("h1",{text:"Продвижение и расходы"}),
      el("p",{text:"Дневной бюджет и история поднятий всех товаров."}))),
    finances);
  const controller=await renderPromotionFinances(finances,ctx);
  return controller;
}
export function renderShopProfile(main,ctx) {
  const request = new AbortController();
  let disposed = false, timer = null;
  const current = () => !disposed && ctx.current();
  const get = async path => {
    try { return await ctx.api(path,{signal:request.signal}); }
    catch(error){
      if(error.status===403 && current()){
        disposed=true; clearInterval(timer); request.abort();
        main.replaceChildren(empty("Доступ к профилю закрыт",error.message,null,"alert"));
      }
      throw error;
    }
  };
  main.replaceChildren(loading());
  void load().catch(error => {
    if(current() && error.name !== "AbortError") main.replaceChildren(
      empty("Не удалось загрузить профиль",error.message,
        button("Повторить",ctx.reload,"secondary","refresh"),"alert"));
  });
  return {dispose(){ disposed=true; clearInterval(timer); request.abort(); }};
  async function load(){
    const shop=await get("");if(!current())return null;
    main.replaceChildren(
      button("Обзор магазина",ctx.overview,"quiet","back"),
      el("div",{class:"page-head shop-profile-head"},el("div",{},el("h1",{text:"Баланс и отзывы"}),
        el("p",{text:"Данные подключённого продавца Playerok."}))));
    if(shop.role!=="owner"){
      main.append(empty("Доступ только владельцу","Баланс и отзывы аккаунта доступны владельцу магазина.",null,"alert"));
      return null;
    }
    if(!shop.enabled){
      main.append(empty("Магазин отключён","Для обновления баланса и отзывов восстановите подключение Playerok.",
        button("Открыть управление",ctx.settings,"primary","settings"),"pause"));
      return null;
    }
    const wallet=el("section",{class:"panel shop-wallet"},el("p",{class:"hint",text:"Загружаем баланс…"}));
    const reputation=el("section",{class:"panel shop-reputation"},el("p",{class:"hint",text:"Загружаем отзывы…"}));
    const reviewStatus=reputation.firstChild;
    const rating=el("div");
    reputation.append(rating);
    main.append(wallet,reputation);
    // Load both independently: slow review pagination must not block the balance card.
    const reviewsPromise=get("/reviews").then(value=>({status:"fulfilled",value}),
      reason=>({status:"rejected",reason}));
    void loadReviews().catch(failedReviews);
    const money=value=>typeof value==="number"&&Number.isFinite(value)
      ?new Intl.NumberFormat("ru-RU",{style:"currency",currency:"RUB"}).format(value/100)
      :"Недоступно";
    const knownAmount=value=>Number.isSafeInteger(value)&&value>=0;
    let lastProfile=null,lastRating=null,refreshing=false,ratingRefreshing=false;
    let walletExpires=0,ratingExpires=0;
    const expires=profile=>performance.now()+Math.max(0,300-(profile.age_seconds||0))*1000;
    rating.append(el("p",{class:"hint",text:"Загружаем рейтинг…"}));
    function drawWallet(profile,{failed=false}={}){
      if(!profile){
        wallet.replaceChildren(
          el("h2",{text:"Баланс Playerok"}),
          el("p",{class:"hint",text:"Не удалось получить баланс Playerok."}),
          el("p",{class:"hint",text:"Повторим автоматически через 3 минуты."}),
          button("Повторить",()=>void refreshBalance(),"secondary","refresh"));
        return;
      }
      failed=failed||profile.stale===true;
      const balance=profile.balance||{};
      const available=balance.available,onHold=balance.on_hold;
      const total=knownAmount(available)&&knownAmount(onHold)&&Number.isSafeInteger(available+onHold)
        ?available+onHold:null;
      const complete=knownAmount(total);
      const partial=knownAmount(available)||knownAmount(onHold);
      const stat=(name,value)=>el("div",{class:"shop-wallet-stat"},
        el("small",{text:name}),el("strong",{text:money(value)}));
      wallet.replaceChildren(
        el("div",{class:"shop-wallet-label"},icon("wallet"),el("span",{text:"Баланс Playerok"}),
          badge(failed?"Не обновлено":complete?"Обновлено":partial?"Частично":"Нет данных",
            complete&&!failed?"good":"warn")),
        el("div",{class:"shop-wallet-total"},
          el("span",{text:"Общий баланс"}),el("strong",{text:money(total)})),
        el("div",{class:"shop-wallet-grid"},
          stat("Баланс",available),stat("В заморозке",onHold)),
        ...(!complete?[el("p",{class:"hint",text:"Некоторые суммы пока не получены от Playerok."})]:[]),
        el("div",{class:"shop-wallet-footer"},
          el("p",{class:"hint shop-wallet-refresh-note",text:failed
            ?"Не удалось обновить. Показаны данные последней проверки; повторим через 3 минуты."
            :"Баланс обновляется автоматически каждые 3 минуты."}),
          ...(profile.checked_at?[el("span",{class:"hint shop-wallet-checked",
            text:"Проверено: "+dateTime(profile.checked_at)})]:[]),
          ...(failed?[button("Повторить",()=>void refreshBalance(),"secondary small","refresh")]:[])));
    }
    async function refreshBalance(){
      if(!current()||refreshing)return;
      refreshing=true;
      try{
        const profile=await get("/profile?section=balance");
        if(!current())return;
        lastProfile=profile;walletExpires=expires(profile);
        drawWallet(profile);
      }catch(error){
        if(error.status&&![502,503,504].includes(error.status))lastProfile=null;
        if(current())drawWallet(performance.now()<walletExpires?lastProfile:null,{failed:true});
      }finally{refreshing=false;}
    }

    function drawRating(profile,{failed=false}={}){
      const p=profile||{};
      const known=typeof p.rating==="number"&&Number.isFinite(p.rating);
      failed=failed||p.stale===true||!known;
      rating.replaceChildren(
        el("div",{class:"shop-rating-summary"},
          el("div",{class:"shop-rating"},
            el("span",{class:"shop-rating-star",text:"★"}),
            el("strong",{text:typeof p.rating==="number"&&Number.isFinite(p.rating)
              ?p.rating.toLocaleString("ru-RU",{maximumFractionDigits:2}):"—"}),
            el("span",{class:"hint",text:"Рейтинг · "+(Number.isInteger(p.reviews_count)
              ?p.reviews_count+" отзывов":"количество недоступно")})),
          ...(p.checked_at?[el("span",{class:"hint shop-rating-checked",
            text:"Проверено: "+dateTime(p.checked_at)})]:[])),
        ...(failed?[el("div",{class:"shop-rating-status",role:"status"},
          el("p",{class:"hint",text:profile&&known
            ?"Рейтинг не обновлён. Показаны данные последней проверки."
            :"Не удалось загрузить рейтинг Playerok."}),
          button("Повторить",()=>void refreshRating(),"secondary small","refresh"))]:[]));
    }
    async function refreshRating(){
      if(!current()||ratingRefreshing)return;
      ratingRefreshing=true;
      try{
        const profile=await get("/profile?section=rating");
        if(!current())return;
        lastRating=profile;ratingExpires=expires(profile);drawRating(profile);
      }catch(error){
        if(error.status&&![502,503,504].includes(error.status))lastRating=null;
        if(current())drawRating(performance.now()<ratingExpires?lastRating:null,{failed:true});
      }
      finally{ratingRefreshing=false;}
    }
    void refreshBalance();
    void refreshRating();
    timer=setInterval(() => {
      if(!document.hidden){void refreshBalance();void refreshRating();}
    },3*60*1000);
    function failedReviews(){
      if(!current())return;
      reviewStatus.remove();
      reputation.append(el("p",{class:"hint",text:"Не удалось загрузить отзывы Playerok. Попробуйте позже."}),
        button("Повторить",ctx.reload,"secondary","refresh"));
    }
    async function loadReviews(){
      const reviewsResponse=await reviewsPromise;
      if(!current())return null;
      if(reviewsResponse.status==="rejected"){ failedReviews(); return; }
      reviewStatus.remove();
      const first=reviewsResponse.value;
      const list=el("div",{class:"shop-review-list"});
      const footer=el("div",{class:"shop-review-footer"});
      const known=new Set();
      let next=first.next_cursor,loadingMore=false;
      function renderReviews(rows){
        for(const review of rows){
          if(known.has(review.id))continue;
          known.add(review.id);
          const stars=Number.isFinite(review.rating)?Math.max(0,Math.min(5,Math.round(review.rating))):0;
          list.append(el("article",{class:"shop-review"},
            el("div",{class:"shop-review-top"},
              el("strong",{text:review.buyer||"Покупатель"}),
              el("span",{class:"shop-review-stars","aria-label":"Оценка "+review.rating+" из 5",
                text:"★".repeat(stars)+"☆".repeat(5-stars)})),
            review.text?el("p",{text:review.text}):el("p",{class:"hint",text:"Отзыв без комментария"}),
            review.created_at?el("time",{class:"hint shop-review-date",
              dateTime:review.created_at,
              text:new Date(review.created_at).toLocaleDateString("ru-RU")}):null));
        }
      }
      async function more(){
        if(loadingMore||!next)return;
        loadingMore=true;moreButton.disabled=true;
        const cursor=next;next=null;
        try{
          const data=await get("/reviews?cursor="+encodeURIComponent(cursor));
          if(!current())return;
          renderReviews(data.reviews||[]);
          next=data.next_cursor&&data.next_cursor!==cursor?data.next_cursor:null;
          moreButton.hidden=!next;
        }catch(error){
          if(current() && error.name!=="AbortError"){
            next=cursor;toast("Не удалось загрузить отзывы. Повторите попытку.","error");
          }
        }finally{loadingMore=false;moreButton.disabled=false;}
      }
      const moreButton=button("Показать ещё",more,"secondary","down");
      moreButton.hidden=!next;
      renderReviews(first.reviews||[]);
      footer.append(moreButton);
      reputation.append(el("div",{class:"shop-reviews-heading"},
        el("h2",{text:"Отзывы покупателей"}),
        badge(String(first.total??known.size))),
        list,
        ...(!known.size?[el("p",{class:"hint",text:"Опубликованных отзывов пока нет."})]:[]),
        footer);
      return;
    }
  }
}
export async function renderMembers(main,ctx) {
  const data=await ctx.api("/members");if(!ctx.current())return null;
  const invite=button("Пригласить участника",()=>busy(invite,async()=>{
    const result=await remote(ctx,"/invitations");
    if(!ctx.current())return;
    const link=el("input",{type:"text",readOnly:true,value:result.url,"aria-label":"Ссылка приглашения"});
    dialog("Приглашение в магазин",el("div",{},el("p",{class:"body-copy",text:"Ссылка одноразовая и действует 24 часа. Пользователь открывает её в Telegram, переходит в панель и подтверждает приглашение. Доступ получит первый подтвердивший."}),
      field("Передайте ссылку участнику",link),el("p",{class:"callout",text:accessText})),
      [button("Копировать ссылку",()=>copy(result.url),"primary","copy")]);
  }),"primary","plus");
  const revoke=button("Отозвать неиспользованные приглашения",()=>busy(revoke,async()=>{
    if(await perform(ctx,"revoke_invites"))toast("Приглашения отозваны");
  }),"danger","close");
  const list=el("div",{class:"resource-list"});
  for(const member of data.members){
    const remove=button("Отозвать доступ",()=>busy(remove,async()=>{
      if(await perform(ctx,"member_revoke",member.user_id)){toast("Доступ отозван");if(ctx.current())ctx.reload();}
    }),"danger","trash");
    const configure=button("Настроить права",()=>{
      const confirmed=new Set(Array.isArray(member.permissions)?member.permissions:Object.keys(permissionLabels));
      const current=new Set(confirmed);
      const controls=new Map();
      const count=el("span",{class:"member-permission-count",role:"status","aria-live":"polite"});
      const emptyNotice=el("p",{class:"member-permission-empty",text:"Без выбранных прав сотрудник не сможет работать с разделами магазина.",hidden:true});
      const saveError=el("p",{class:"form-error",role:"alert",hidden:true});
      const save=button("Сохранить",()=>busy(save,async()=>{
        saveError.hidden=true;
        try {
          await ctx.api("/members/"+member.user_id+"/permissions",{method:"PUT",body:{permissions:[...current]}});
          if(!ctx.current())return;
          popup.close();toast("Права обновлены");ctx.reload();
        } catch(error) {
          if(!ctx.current())return;
          saveError.textContent="Не удалось сохранить права: "+error.message;
          saveError.hidden=false;
        }
      }),"primary","check");
      const refresh=()=>{
        const changed=Object.keys(permissionLabels).some(key=>current.has(key)!==confirmed.has(key));
        count.textContent="Выбрано "+current.size+" из "+Object.keys(permissionLabels).length;
        emptyNotice.hidden=current.size!==0;
        save.disabled=!changed;
        for(const [key,input] of controls)input.checked=current.has(key);
      };
      const groups=[
        ["Продажи и покупатели","Товары, остатки, заказы и переписки",["catalog","stock","orders","chats"]],
        ["Автоматизация","Автоответы и продвижение товаров",["automation","promotions"]],
        ["Администрирование","Настройки магазина и уведомления",["settings","notifications"]]
      ].map(([title,description,keys])=>el("fieldset",{class:"member-permission-group"},
        el("legend",{text:title}),el("p",{class:"hint",text:description}),
        ...keys.map(key=>{
          const input=el("input",{type:"checkbox",checked:current.has(key)});
          controls.set(key,input);
          input.addEventListener("change",()=>{
            if(input.checked)current.add(key);else current.delete(key);
            saveError.hidden=true;
            refresh();
          });
          return el("label",{class:"member-permission"},input,el("span",{text:permissionLabels[key]}));
        })));
      const setAll=value=>{
        for(const key of Object.keys(permissionLabels)){
          if(value)current.add(key);else current.delete(key);
        }
        saveError.hidden=true;
        refresh();
      };
      const popup=dialog("Права сотрудника",
        el("div",{class:"member-permissions-editor"},
          el("strong",{class:"member-permission-person",text:member.display_name||"Участник",
            title:member.display_name||String(member.user_id)}),
          el("p",{class:"hint",text:"Выберите доступные сотруднику разделы. Изменения вступят в силу после сохранения."}),
          el("div",{class:"member-permission-toolbar"},count,
            el("div",{class:"member-permission-shortcuts"},
              button("Все права",()=>setAll(true),"quiet small"),
              button("Снять все",()=>setAll(false),"quiet small"))),
          ...groups,emptyNotice,saveError),
        [button("Отмена",()=>popup.close(),"secondary"),save]);
      popup.node.classList.add("member-permissions-modal");
      refresh();
    },"secondary","settings");
    const granted=Array.isArray(member.permissions)?member.permissions.length:Object.keys(permissionLabels).length;
    list.append(el("div",{class:"resource-row member-row"},
      el("div",{class:"member-identity"},el("strong",{text:member.display_name||"Участник"}),
        el("small",{text:"ID "+member.user_id}),
        el("span",{class:"member-permission-overview",text:"Разрешено разделов: "+granted+" из "+Object.keys(permissionLabels).length})),
      el("div",{class:"stock-actions member-actions"},configure,remove)));
  }
  main.replaceChildren(button("Магазин",ctx.settings,"quiet","back"),el("div",{class:"page-head"},el("div",{},el("h1",{text:"Участники"}),el("p",{text:"Владелец — вы. Управление доступом доступно только вам."}))),
    el("div",{class:"stock-actions section-label"},invite,revoke),
    data.members.length?list:empty("Пока нет участников","Создайте приглашение, чтобы дать управляющему доступ к магазину.",null,"users"));
  return null;
}

export function connectDialog(ctx,shopId=null) {
  let state=null,method="email",pending=false,closed=false,finished=false,countdown;
  const content=el("div");
  const progress=el("p",{class:"login-progress hidden",role:"status",text:"Выполняется запрос к Playerok. Дождитесь результата…"});
  const popup=dialog(shopId?"Обновить сессию Playerok":"Подключить Playerok",el("div",{},progress,content));
  popup.node.addEventListener("cancel",event=>{if(pending)event.preventDefault();});
  popup.node.addEventListener("click",event=>{if(pending&&event.target===popup.node)event.stopImmediatePropagation();},true);
  popup.node.addEventListener("close",()=>{
    closed=true;clearInterval(countdown);
    if(state?.id&&!finished)api("/login/"+state.id,{method:"DELETE"}).catch(()=>{});
  });
  function lock(value){
    pending=value; popup.node.dataset.pending=String(value); progress.classList.toggle("hidden",!value);
    popup.node.querySelectorAll("button,input").forEach(node=>{node.disabled=value;});
    popup.node.setAttribute("aria-busy",String(value));
  }
  async function request(path,body,resetNode=null) {
    lock(true);
    const status=content.querySelector(".form-error");status.textContent="";
    if(resetNode)resetNode.value="";
    try {
      const result=await api(path,{method:"POST",body,timeout:270000});
      if(closed||!ctx.current())return;
      if(result.stage==="done"){
        finished=true;popup.close();toast(result.message);await ctx.connected(result.shop_id);return;
      }
      state=result;render();
    }catch(error){if(!closed)status.textContent=error.message;}
    finally{if(!closed){lock(false);updateResend();}}
  }
  async function restart() {
    if(state?.id)await api("/login/"+state.id,{method:"DELETE"});
    state=null;render();
  }
  let resend=null,deadline=0;
  function updateResend(){
    if(!resend)return;
    const seconds=Math.max(0,Math.ceil((deadline-Date.now())/1000));
    resend.textContent=seconds?"Повторить через "+seconds+" с":"Отправить код ещё раз";
    resend.disabled=pending||seconds>0;
  }
  function render(){
    clearInterval(countdown);resend=null;
    const error=el("p",{class:"form-error",role:"alert",text:state?.error?state.message:""});
    const stage=state?.stage||"email";
    const cancel=button("Отмена",()=>popup.close());
    if(stage==="otp"||stage==="second_factor"){
      const code=el("input",{type:"text",inputMode:"numeric",autocomplete:"one-time-code",maxLength:6,placeholder:"000000",required:true,"aria-label":"Код входа"});
      const submit=button("Подтвердить код",()=>form.requestSubmit(),"primary","check");
      const form=el("form",{},el("p",{class:"body-copy",text:stage==="otp"?"Введите код из письма Playerok.":"Введите код из приложения-аутентификатора."}),field("6 цифр",code),error,
        el("div",{class:"stock-actions"},cancel,submit));
      form.addEventListener("submit",event=>{event.preventDefault();request("/login/"+state.id+"/code",{code:code.value},code);});
      content.replaceChildren(form);
      if(stage==="otp"){
        resend=button("Отправить код ещё раз",()=>request("/login/"+state.id+"/resend",{}));
        deadline=Date.now()+(state.resend_after||0)*1000;
        content.append(el("div",{class:"stock-actions section-label"},resend));updateResend();
        countdown=setInterval(updateResend,1000);
      }
      content.append(button("Начать заново",()=>busy(cancel,restart),"quiet"));
      code.focus();return;
    }
    if(stage==="ready"){
      content.replaceChildren(el("p",{class:"body-copy",text:"Вход подтверждён. Осталось проверить магазин и сохранить подключение."}),error,
        button("Завершить подключение",()=>request("/login/"+state.id+"/finish",{}),"primary","check"),cancel);
      return;
    }
    const tabs=el("div",{class:"filters section-label"});
    for(const [value,label]of[["email","По почте"],["token","Готовый токен"]]){
      const node=button(label,()=>{method=value;render();},"filter"+(method===value?" active":""));tabs.append(node);
    }
    const input=el("input",{type:"text",autocomplete:"off",required:true,placeholder:method==="email"?"name@example.com":"Значение cookie token","aria-label":method==="email"?"Почта Playerok":"Токен Playerok"});
    const form=el("form",{},tabs,
      el("p",{class:"body-copy",text:shopId?"Войдите в тот же аккаунт Playerok. Название магазина обновится из профиля.":"Название магазина будет получено из аккаунта Playerok."}),
      method==="token"?el("p",{class:"callout",text:"Войдите на playerok.com в Chrome или Edge. Нажмите F12 → Application → Storage → Cookies → https://playerok.com. Найдите cookie token и скопируйте целиком её Value, без token= и кавычек. User-Agent и прокси вводить не нужно."}):null,
      field(method==="email"?"Почта аккаунта":"Токен сессии",input),error);
    form.append(el("div",{class:"stock-actions"},cancel,button(method==="email"?"Получить код":"Подключить",()=>form.requestSubmit(),"primary","key")));
    form.addEventListener("submit",event=>{
      event.preventDefault();
      const value=input.value;const payload={[method]:value,...(shopId?{shop_id:shopId}:{})};
      request("/login",payload,method==="token"?input:null);
    });
    content.replaceChildren(form);input.focus();
  }
  render();
}
