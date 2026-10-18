import { api } from "./api.js";
import { el, icon, button, field, badge, dialog, busy, toast, copy, empty } from "./ui.js";
import { remote, perform } from "./actions.js";
import { renderPromotionFinances } from "./promotions.js";

const accessText = "Управляющий может работать с товарами, складом, сделками, поднятиями и подключением магазина. Получает в Telegram уведомления о покупках, выдаче и сообщениях покупателей. Список участников, приглашения, отзыв доступа и удаление магазина доступны только владельцу.";

export async function renderShops(main,ctx) {
  await ctx.refreshSession(); if(!ctx.current())return null;
  const list=el("div",{class:"resource-list"});
  for(const shop of ctx.session.shops)list.append(el("div",{class:"panel shop-card"},
    el("div",{class:"panel-title"},el("div",{},el("h2",{text:shop.name}),el("p",{class:"hint",text:shop.role==="owner"?"Владелец":"Управляющий"})),
      badge(shop.enabled?"Подключён":"Отключён",shop.enabled?"good":"")),
    el("div",{class:"stock-actions"},
      shop.enabled?button("Открыть",()=>ctx.selectShop(shop,"overview"),"primary","shop"):null,
      button("Управление",()=>ctx.selectShop(shop,"settings"),"secondary","settings"))));
  if(!ctx.session.shops.length)list.append(empty("Подключите первый магазин","Войдите в Playerok по почте и коду или с помощью готового токена.",null,"shop"));
  main.replaceChildren(el("div",{class:"page-head"},el("div",{},el("h1",{text:"Магазины"}),el("p",{text:"Ваши магазины и магазины, в которые вас пригласили."})),
    ctx.session.can_register?button("Подключить",()=>connectDialog(ctx),"primary","plus"):null),list);
  const token=el("input",{type:"text",placeholder:"Ссылка приглашения или код",value:ctx.invitation||"",autocomplete:"off","aria-label":"Приглашение"});
  const accept=button("Принять приглашение",()=>busy(accept,async()=>{
    const match=token.value.trim().match(/(?:join_)?([A-Za-z0-9_-]{43})(?:$|[&#])/);
    if(!match)throw new Error("Вставьте ссылку приглашения или её код.");
    await api("/invitations/accept",{method:"POST",body:{token:match[1]}});
    token.value="";ctx.invitationConsumed();await ctx.refreshSession();toast("Доступ открыт");ctx.reload();
  }),"secondary","link");
  main.append(el("section",{class:"panel"},el("h2",{text:"Вас пригласили в магазин?"}),
    field("Приглашение",token,"Приглашение действует 24 часа. Проверьте ссылку и нажмите «Принять приглашение», чтобы получить доступ."),accept));
  return null;
}
export async function renderShopSettings(main,ctx) {
  const shop=await ctx.api("");if(!ctx.current())return null;
  const finances=el("div",{class:"shop-finances"},el("section",{class:"panel"},el("p",{class:"hint",text:"Загружаем бюджет и историю поднятий…"})));
  const check=button("Проверить подключение",()=>busy(check,async()=>{
    const result=await remote(ctx,"/check");toast("Авторизация и сделки проверены: "+result.name);
    if(ctx.current()){await ctx.refreshSession();ctx.reload();}
  }),"primary","refresh");
  const disable=button("Отключить магазин",()=>busy(disable,async()=>{
    if(await perform(ctx,"disable")){toast("Магазин отключён");await ctx.shopsChanged();}
  }),"danger","pause");
  const restore=button("Восстановить магазин",()=>busy(restore,async()=>{
    await remote(ctx,"/restore");toast("Магазин восстановлен");await ctx.refreshSession();ctx.reload();
  }),"primary","play");
  const remove=button("Удалить магазин",()=>busy(remove,async()=>{
    if(await perform(ctx,"delete")){toast("Магазин удалён");await ctx.shopsChanged();}
  }),"danger","trash");
  main.replaceChildren(el("div",{class:"page-head"},el("div",{},el("h1",{text:"Управление магазином"}),el("p",{text:shop.name}))),
    el("section",{class:"panel"},el("div",{class:"panel-title"},el("h2",{text:"Подключение Playerok"}),badge(shop.enabled?"Подключён":"Отключён",shop.enabled?"good":"")),
      el("p",{class:"hint",text:shop.enabled?"Последняя проверка: "+(shop.last_poll||"Ещё не было"):"Выдача и поднятия остановлены. Каталог, склад и история сохранены."}),
      shop.last_error?el("p",{class:"callout warn",text:"Ошибка: "+shop.last_error}):null,
      el("div",{class:"stock-actions"},shop.enabled?check:restore,
        shop.enabled?button("Обновить сессию",()=>connectDialog(ctx,shop.id),"secondary","key"):null)),
    finances,
    shop.role==="owner"?el("section",{class:"panel"},el("h2",{text:"Доступ к магазину"}),el("p",{class:"callout",text:accessText}),
      button("Участники",ctx.members,"secondary","users")):document.createDocumentFragment(),
    el("section",{class:"panel"},el("h2",{text:"Управление данными"}),
      el("p",{class:"callout",text:"Отключение сохраняет данные. Удаление магазина полностью очищает его данные в Vendora и не удаляет объявления на Playerok."}),
      el("div",{class:"stock-actions"},shop.enabled?disable:null,shop.role==="owner"?remove:null)));
  let financeControls=null;
  try {
    financeControls=await renderPromotionFinances(finances,ctx);
  }catch(error){
    if(ctx.current())finances.replaceChildren(el("section",{class:"panel"},
      el("h2",{text:"Продвижение и расходы"}),
      el("p",{class:"hint",text:"Не удалось загрузить бюджет и историю. Остальные настройки магазина доступны."}),
      button("Повторить",ctx.reload,"secondary","refresh")));
  }
  return {isDirty:()=>Boolean(financeControls?.isDirty?.())};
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
    list.append(el("div",{class:"resource-row member-row"},el("div",{},el("strong",{text:member.display_name||"Участник"}),
      el("small",{text:"ID "+member.user_id})),remove));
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
