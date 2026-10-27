import { el, button, badge, empty, loading, dateTime, toast, copy, dialog, icon } from "./ui.js";
import { attachments, contextCard, messageButtons, messageText, dealStatus } from "./chat-content.js";
import { chatControls } from "./chat-controls.js";
import { messageTabs, quickReplies } from "./autoreplies.js";
import { ChatListCache } from "./chat-list-cache.js";

const path = id => "/chats/" + encodeURIComponent(id);
const pageQuery = cursor => cursor ? "?cursor=" + encodeURIComponent(cursor) : "";
const preview = message => message?.text || (message?.attachment ? "📎 Вложение" : "Откройте переписку");
function chatTime(value) {
  const date = new Date(value);
  if (!value || Number.isNaN(date.getTime())) return "";
  const now = new Date();
  return date.toLocaleDateString()===now.toLocaleDateString()
    ? date.toLocaleTimeString("ru-RU",{hour:"2-digit",minute:"2-digit"})
    : date.toLocaleDateString("ru-RU",{day:"numeric",month:"short",...(date.getFullYear()!==now.getFullYear()?{year:"numeric"}:{})});
}

function deliveryCard(delivery) {
  if (!delivery?.fields?.length) return null;
  return el("section", { class: "message-delivery", "aria-label": "Выданные данные товара" },
    el("strong", { text: "Данные товара" }),
    delivery.fields.map(field => el("div", { class: "message-delivery-field" },
      el("div", { class: "message-delivery-label" }, el("span", { text: field.label }),
        button("Копировать", () => copy(field.value), "secondary small", "copy")),
      el("pre", { text: field.value }))));
}

export async function renderMessages(main, ctx) {
  const cache = ctx.chatList || new ChatListCache(), saved = cache.read(ctx.shop.id);
  const controller = new AbortController(), rows = new Map(saved?.rows || []);
  let disposed = false, pending = false, next = saved?.next || null;
  let olderLoaded = saved?.olderLoaded || false, blocked = false;
  let updatedAt = saved?.updatedAt || 0, unreadOnly = Boolean(saved?.unreadOnly);
  const current = () => !disposed && ctx.current();
  const results = el("div", { class:"resource-list chat-list" });
  const status = el("p", { class:"hint", role:"status", hidden:true });
  const summary = el("p", { class:"chat-inbox-summary" });
  const more = button("Загрузить ещё", () => refresh(next), "secondary");
  more.classList.add("chat-more");
  const reload = button("Обновить", () => refresh(), "secondary", "refresh");
  reload.title = "Обновить список чатов";
  const search = el("input", { type:"search", "aria-label":"Поиск по чатам",
    placeholder:"Имя покупателя или текст сообщения…", value:saved?.search || "",
    oninput:() => { draw(); rememberIfLoaded(); } });
  const attention = el("input", { type:"checkbox", "aria-label":"Требуется помощь",
    onchange:() => { if (attention.checked) unreadOnly = false; draw(); rememberIfLoaded(); } });
  attention.checked = Boolean(saved?.attention);
  if (attention.checked) unreadOnly = false;
  const all = button("Все чаты", () => {
    attention.checked = false; unreadOnly = false; draw(); rememberIfLoaded();
  }, "chat-filter-all");
  const unread = button("Непрочитанные", () => {
    attention.checked = false; unreadOnly = true; draw(); rememberIfLoaded();
  }, "chat-filter-unread");
  const attentionCount = el("span", { class:"chat-filter-count" });
  const helpLabel = el("label", { class:"chat-attention-filter" }, attention,
    el("span", { text:"Нужна помощь" }), attentionCount);
  const filters = el("div", { class:"chat-list-filters", "aria-label":"Фильтр переписок" },
    all, unread, helpLabel);
  function remember() {
    cache.save(ctx.shop.id, {
      rows:[...rows],next,olderLoaded,attention:attention.checked,unreadOnly,
      search:search.value,scrollTop:window.scrollY,updatedAt,
    });
  }
  function rememberIfLoaded() { if (updatedAt) remember(); }
  function draw() {
    const allChats = [...rows.values()];
    const unreadCount = allChats.filter(chat => Number(chat.unread) > 0).length;
    const helpCount = allChats.filter(chat => chat.automation?.needs_attention).length;
    all.textContent = "Все · " + allChats.length;
    unread.textContent = "Непрочитанные · " + unreadCount;
    attentionCount.textContent = String(helpCount);
    all.setAttribute("aria-pressed", String(!attention.checked && !unreadOnly));
    unread.setAttribute("aria-pressed", String(unreadOnly));
    const query = search.value.trim().toLocaleLowerCase("ru");
    const chats = allChats.filter(chat => {
      if (attention.checked && !chat.automation?.needs_attention) return false;
      if (unreadOnly && !(Number(chat.unread) > 0)) return false;
      if (!query) return true;
      return String(chat.buyer || "").toLocaleLowerCase("ru").includes(query)
        || String(preview(chat.last_message)).toLocaleLowerCase("ru").includes(query);
    }).sort((a,b) => (b.last_message?.created_at || "").localeCompare(a.last_message?.created_at || ""));
    summary.textContent = "Показано " + chats.length + " из " + allChats.length
      + (next ? " загруженных чатов" : " чатов");
    results.replaceChildren(...chats.map(chat => {
      const unreadMessages = Number(chat.unread) || 0;
      const needsHelp = Boolean(chat.automation?.needs_attention);
      const body = preview(chat.last_message);
      return el("button", {type:"button",
        class:"resource-row chat-row" + (unreadMessages ? " is-unread" : "")
          + (needsHelp ? " needs-attention" : ""),
        onclick:() => ctx.chat(chat.id)},
      el("span",{class:"chat-avatar","aria-hidden":"true",
        text:[...String(chat.buyer || "?")].slice(0,2).join("").toUpperCase()}),
      el("span",{class:"chat-preview"},
        el("span",{class:"chat-row-heading"},
          el("strong",{text:chat.buyer || "Покупатель"}),
          el("span",{class:"chat-row-meta"},
            el("time",{class:"chat-row-time",datetime:chat.last_message?.created_at || "",
              title:chat.last_message?.created_at ? dateTime(chat.last_message.created_at) : "",
              text:chatTime(chat.last_message?.created_at)}),
            unreadMessages ? badge(String(unreadMessages),"good") : null)),
        // Show original message text unchanged; never mask credentials or links in the preview.
        el("span",{class:"chat-row-bottom"},el("small",{text:body,title:body})),
        needsHelp ? badge("Требуется помощь","warn") : null));
    }));
    if (!chats.length) {
      const title = query ? "Чаты не найдены"
        : attention.checked ? "Нет чатов, требующих помощи"
          : unreadOnly ? "Нет непрочитанных чатов" : "Переписок пока нет";
      const description = query
        ? "Среди загруженных чатов нет совпадений. Измените запрос или загрузите ещё."
        : attention.checked ? "Среди загруженных переписок нет обращений, требующих помощи."
          : unreadOnly ? "Среди загруженных переписок нет непрочитанных сообщений."
            : "Здесь появятся чаты с покупателями выбранного магазина.";
      results.append(empty(title, description, query ? button("Очистить поиск", () => {
        search.value=""; draw(); rememberIfLoaded(); search.focus();
      },"secondary","close") : null, "chat"));
    }
    more.hidden = !next;
  }
  async function refresh(cursor = null) {
    if (pending || blocked || !current()) return;
    pending = true; more.disabled = reload.disabled = true;
    results.setAttribute("aria-busy","true");
    try {
      const data = await ctx.api("/chats" + pageQuery(cursor), { signal:controller.signal });
      if (!current()) return;
      if (!cursor && !olderLoaded) rows.clear();
      data.chats.forEach(chat => rows.set(chat.id, chat));
      // Preserve the older-page cursor while polling the newest conversations.
      if (cursor || !olderLoaded) next = data.next_cursor;
      if (cursor) olderLoaded = true;
      updatedAt = Date.now();
      status.textContent = ""; status.hidden = true;
      draw(); remember();
    } catch (error) {
      if (current() && error.name !== "AbortError") {
        status.textContent = error.message; status.hidden = false;
        if (error.status === 403) {
          blocked = true; rows.clear(); next = null; cache.clear(); draw();
        } else if (!updatedAt) {
          results.replaceChildren(empty("Не удалось загрузить переписки",
            "Проверьте подключение и повторите загрузку.",
            button("Повторить загрузку",()=>void refresh(),"secondary","refresh"),"alert"));
        }
      }
    } finally {
      pending = false; more.disabled = reload.disabled = false;
      results.setAttribute("aria-busy","false");
    }
  }
  main.classList.add("chat-inbox-page");
  main.replaceChildren(el("div", {class:"chat-list-header"},
    el("h1", {text:"Сообщения"}),reload),
    messageTabs(ctx,"chats"),
    el("div",{class:"chat-inbox-tools"},
      el("label",{class:"chat-inbox-search"},icon("search"),search),filters),
    summary,status,results,more);
  if (saved) {
    draw();
    window.scrollTo({top:saved.scrollTop || 0,behavior:"instant"});
  } else { results.append(loading()); more.hidden = true; }
  void refresh();
  const resume = () => { if (!document.hidden) void refresh(); };
  document.addEventListener("visibilitychange",resume);
  window.addEventListener("online",resume);
  const timer = setInterval(() => { if (!document.hidden) refresh(); }, 15000);
  return {dispose() {
    if (current() && !blocked && cache.read(ctx.shop.id)) remember();
    document.removeEventListener("visibilitychange",resume);
    window.removeEventListener("online",resume);
    disposed = true; clearInterval(timer); controller.abort();
    main.classList.remove("chat-inbox-page");
  }};
}

export async function renderChat(main, ctx, id) {
  main.classList.add("chat-page");
  document.body.classList.add("chat-open");
  const controller = new AbortController(), messages = new Map();
  let disposed = false, fetching = false, sending = false, next = null, marked = "", chat = null;
  let uncertain = false, blocked = false, marking = false;
  let preparing = false;
  let paginationFrame = 0;
  let pagingStarted = false;
  let previousScrollTop = 0;
  const loadedCursors = new Set();
  const messageNodes = new Map(), dateNodes = new Map();
  const images = [];
  const current = () => !disposed && ctx.current();
  const dirty = () => Boolean(input.value.trim() || images.length);
  const title = el("h1", { text: "Переписка" });
  const automationLabel = el("small", {class:"chat-automation-label"});
  const status = el("p", { class: "hint", role: "status" });
  function setStatus(message, state = "") {
    status.textContent = message;
    status.dataset.state = state;
  }
  const list = el("div", { class: "message-history", "aria-label": "История переписки", tabindex: 0 });
  function loadOlderNearTop() {
    if (!current() || document.hidden || blocked || sending || !chat || !next || list.scrollTop > 120) return;
    // Without a manual button, a short page must fill the viewport itself.
    if (!pagingStarted && list.scrollHeight > list.clientHeight) return;
    void refresh(next);
  }
  function scheduleOlder() {
    cancelAnimationFrame(paginationFrame);
    paginationFrame = requestAnimationFrame(loadOlderNearTop);
  }
  function onHistoryScroll() {
    if (list.scrollTop < previousScrollTop) pagingStarted = true;
    previousScrollTop = list.scrollTop;
    if (pagingStarted) scheduleOlder();
  }
  list.addEventListener("scroll", onHistoryScroll, {passive:true});
  function scrollAnchor() {
    const top = list.getBoundingClientRect().top;
    const node = [...list.querySelectorAll("[data-message-id]")]
      .find(item => item.getBoundingClientRect().bottom > top);
    return node ? {
      id:node.dataset.messageId,
      offset:node.getBoundingClientRect().top-top+Math.min(0,list.scrollTop),
    } : null;
  }
  function restoreAnchor(anchor) {
    if (!anchor) return;
    const node = [...list.querySelectorAll("[data-message-id]")]
      .find(item => item.dataset.messageId === anchor.id);
    if (node) {
      const offset = node.getBoundingClientRect().top-list.getBoundingClientRect().top;
      list.scrollTop = Math.max(0,list.scrollTop+offset-anchor.offset);
    }
  }
  const input = el("textarea", { rows: 1, maxLength: 4000, "aria-label": "Сообщение покупателю",
    placeholder: "Напишите ответ…", oninput: () => { resizeInput(); ctx.changed(dirty()); } });
  function resizeInput() {
    input.style.height = "auto";
    input.style.height = Math.min(120, input.scrollHeight) + "px";
  }
  const imageDrafts = el("div", { class:"chat-image-drafts" });
  const picker = el("input", { type:"file", accept:"image/jpeg,image/png,image/gif,image/webp",
    multiple:true, hidden:true, "aria-label":"Прикрепить изображения", onchange:selectImages });
  const attach = button("Изображения", () => picker.click(), "secondary", "attach");
  attach.classList.add("chat-attach");
  attach.setAttribute("aria-label", "Добавить изображения");
  attach.title = "Добавить изображения";
  const deals = el("div", { class:"chat-deals", "aria-label":"Текущее состояние сделок", "aria-live":"polite" });
  const send = button("Отправить", submit, "primary", "send");
  const quick = button("", () => quickReplies(ctx, id, input, () => [...messages.values()]
    .filter(message => !message.outgoing && !message.system && !message.deleted)
    .sort((a,b) => b.created_at.localeCompare(a.created_at) || b.id.localeCompare(a.id))[0], current, () => chat)
    .catch(error => { if (current()) toast(error.message, "error"); }), "secondary chat-quick", "bolt");
  quick.setAttribute("aria-label", "Быстрые ответы"); quick.title = "Быстрые ответы";
  send.classList.add("chat-send"); send.setAttribute("aria-label", "Отправить");
  const reload = button("", () => refresh(), "quiet chat-refresh", "refresh");
  reload.setAttribute("aria-label", "Обновить переписку");
  reload.title = "Обновить переписку";
  const external = el("a", { class: "button secondary", target: "_blank", rel: "noopener noreferrer",
    href: "https://playerok.com/chats/" + encodeURIComponent(id), text: "Playerok",
    "aria-label":"Открыть в Playerok" });
  const menu = button("", () => {
    const automation = chat?.automation || {};
    const chatPaused = automation.paused || (automation.paused_until || "") > new Date().toISOString();
    const change = (label, body) => {
      const action = button(label, async () => {
        action.disabled = true;
        try {
          const result = await ctx.api("/automation/chats/" + encodeURIComponent(id), {method:"PATCH", body});
          if (current()) {
            chat.automation = result;
            ctx.chatList?.patch(ctx.shop.id, id, {automation:result});
            drawAutomation(); popup.close();
          }
        } catch (error) { if (current()) toast(error.message, "error"); }
        finally { action.disabled = false; }
      }, "secondary"); return action;
    };
    const popup = dialog("Действия чата", el("div", { class:"chat-menu-actions" },
      el("p", { class:"hint", text:"Магазин «" + ctx.shop.name + "»" }),
      change(chatPaused ? "Возобновить автоответы" : "Приостановить автоответы", {paused:!chatPaused}),
      change(automation.needs_attention ? "Помощь оказана" : "Требуется помощь", {needs_attention:!automation.needs_attention}), external));
    external.onclick = () => popup.close();
  }, "quiet", "more");
  menu.setAttribute("aria-label", "Действия чата"); menu.title = "Действия чата";
  const viewport = window.visualViewport;
  function syncViewport() {
    if (!current()) return;
    const atBottom = list.scrollHeight-list.scrollTop-list.clientHeight < 80;
    main.style.setProperty("--chat-height", Math.round(viewport?.height || window.innerHeight) + "px");
    main.style.setProperty("--chat-top", Math.round(viewport?.offsetTop || 0) + "px");
    if (document.activeElement === input && atBottom) list.scrollTop = list.scrollHeight;
  }
  viewport?.addEventListener("resize", syncViewport);
  viewport?.addEventListener("scroll", syncViewport);
  window.addEventListener("resize", syncViewport);
  function checkAccess(error) {
    if (error.status !== 403) return;
    ctx.chatList?.clear();
    blocked = true; messages.clear(); list.replaceChildren(); input.value = ""; clearImages();
    deals.replaceChildren(); attach.disabled = true;
    input.disabled = send.disabled = true; retry.hidden = true; ctx.changed(false);
  }
  function clearImages() {
    images.forEach(image => URL.revokeObjectURL(image.preview)); images.length = 0;
    imageDrafts.replaceChildren(); picker.value = "";
  }
  function drawImages() {
    imageDrafts.replaceChildren(...images.map((image, index) => {
      const remove = button("Убрать", () => {
        URL.revokeObjectURL(image.preview); images.splice(index,1); drawImages(); ctx.changed(dirty());
      }, "quiet small");
      remove.disabled = sending || uncertain;
      return el("div", { class:"chat-image-draft" }, el("img", { src:image.preview, alt:image.name }),
        el("span", { text:image.name }), remove);
    }));
  }
  async function selectImages() {
    if (sending || preparing || blocked || uncertain || !chat?.can_reply || !current()) return;
    const files = [...picker.files]; picker.value = "";
    const size = images.reduce((total,image) => total + image.size,0) + files.reduce((total,file) => total + file.size,0);
    if (images.length + files.length > 4 || files.some(file => file.size > 5*1024*1024) || size > 10*1024*1024) {
      toast("До четырёх изображений: до 5 МБ каждое и до 10 МБ вместе.", "error"); return;
    }
    if (files.some(file => !["image/jpeg","image/png","image/gif","image/webp"].includes(file.type))) {
      toast("Выберите изображения JPEG, PNG, GIF или WebP.", "error"); return;
    }
    preparing = true; attach.disabled = send.disabled = true;
    try {
      const added = await Promise.all(files.map(async file => {
        const data = await new Promise((resolve,reject) => {
          const reader = new FileReader(); reader.onload = () => resolve(String(reader.result).split(",")[1]);
          reader.onerror = () => reject(new Error("Не удалось прочитать изображение.")); reader.readAsDataURL(file);
        });
        return {name:file.name,data,size:file.size,file};
      }));
      if (!current() || blocked) return;
      images.push(...added.map(image => ({...image,preview:URL.createObjectURL(image.file)})));
      drawImages(); ctx.changed(dirty());
    } catch (error) { if (current()) toast(error.message,"error"); }
    finally { preparing = false; if (current()) updateControls(); }
  }
  function updateControls() {
    input.disabled = blocked || !chat?.can_reply || sending;
    send.disabled = input.disabled || uncertain || preparing;
    attach.disabled = send.disabled;
    quick.disabled = send.disabled;
    drawImages();
  }
  const controls = chatControls(ctx, path(id), current, mutate, checkAccess);
  async function mutate(endpoint, options) {
    if (!current()) return null;
    if (blocked) throw new Error("Доступ к чату закрыт. Откройте переписку заново.");
    if (uncertain) throw new Error("Результат предыдущего действия неизвестен. Проверьте сделку в Playerok и обновите переписку перед повтором.");
    if (sending || preparing) throw new Error("Дождитесь завершения отправки или загрузки изображений.");
    sending = true; updateControls(); draw();
    try {
      const result = await ctx.api(endpoint, options);
      if (!current()) return null;
      chat.deals = (chat.deals || []).map(row => row.id === result.id ? {...row,...result} : row);
      for (const message of messages.values()) if (message.deal?.id === result.id) message.deal = {...message.deal,...result};
      return result;
    } catch (error) {
      if (current()) {
        uncertain = error.status === 503 || error.status === 0;
        setStatus(uncertain ? "Результат действия неизвестен. Обновите переписку и проверьте результат перед повтором." : error.message, uncertain ? "warning" : "error");
        retry.hidden = !uncertain;
        checkAccess(error); toast(status.textContent, "error");
      }
      throw error;
    } finally {
      sending = false;
      if (current()) { updateControls(); draw(); }
    }
  }
  function draw() {
    const sorted = [...messages.values()].sort((a,b) =>
      a.created_at.localeCompare(b.created_at) || a.id.localeCompare(b.id));
    const deliveries = new Map(), anchors = new Map(), paidAnchors = new Set();
    for (const message of sorted) {
      if (!message.deleted && message.delivery?.fields?.length) {
        const deal = message.delivery.deal_id;
        deliveries.set(deal, message.delivery);
        if (!anchors.has(deal)) anchors.set(deal, message.id);
      }
    }
    // Loading an older page may reveal the payment before an already loaded SENT event.
    for (const message of sorted) {
      if (!message.deleted && message.event === "ITEM_PAID" && deliveries.has(message.deal_id)
        && !paidAnchors.has(message.deal_id)) {
        anchors.set(message.deal_id, message.id);
        paidAnchors.add(message.deal_id);
      }
    }
    const cards = new Map([...deliveries].map(([deal,delivery]) => [anchors.get(deal),delivery]));
    const entries = [];
    let previousDay = "";
    for (const message of sorted) {
      const date = new Date(message.created_at);
      if (!Number.isNaN(date.getTime())) {
        const day = date.toLocaleDateString("ru-RU", {day:"numeric",month:"long",year:"numeric"});
        if (day !== previousDay) {
          if (!dateNodes.has(day)) dateNodes.set(day,el("div", {class:"message-date",text:day}));
          entries.push(dateNodes.get(day));
        }
        previousDay = day;
      }
      const signature = JSON.stringify([message,cards.get(message.id),chat.buyer]);
      let cached = messageNodes.get(message.id);
      if (!cached || cached.signature!==signature) {
      const node = el("article", {
      class: "message-bubble" + (message.system ? " system" : message.outgoing ? " outgoing" : ""),
      "data-message-id": message.id,
    }, el("small", { class: "message-author", text: message.system ? "Playerok" : message.automation_rule ? "Автоответ · " + message.automation_rule : message.outgoing ? "Магазин / сотрудник" : chat.buyer }),
    messageText(message.text || (message.system ? "Событие Playerok" : "")),
    contextCard(message, controls.openDeal),
    deliveryCard(cards.get(message.id)),
    message.delivery_error ? el("p", { class: "callout warn", text: message.delivery_error }) : null,
    attachments(message), messageButtons(message, controls.openDeal),
    message.attachment && !message.attachments?.length ? el("p", { class:"hint", text:"Вложение недоступно: Playerok не вернул ссылку." }) : null,
    el("footer", {class:"message-footer"}, el("small", { class: "message-time", title:dateTime(message.created_at),
      text: (Number.isNaN(date.getTime()) ? "" : date.toLocaleTimeString("ru-RU", {hour:"2-digit",minute:"2-digit"})) + (message.edited ? " · изменено" : "")
      + (message.outgoing ? message.read ? " · прочитано" : " · отправлено" : "") })));
        cached = {signature,node};
        messageNodes.set(message.id,cached);
      }
      entries.push(cached.node);
    }
    // Keep existing bubbles and images attached: replacing the scroll container's
    // contents interrupts touch momentum and loses the mobile browser's anchor.
    entries.forEach((node,index) => {
      if (list.children[index]!==node) list.insertBefore(node,list.children[index]||null);
    });
    while (list.children.length>entries.length) list.lastElementChild.remove();
    const currentDeals = chat?.deals || [];
    deals.replaceChildren(...currentDeals.map(deal => {
      const label = dealStatus(deal.status) + (deal.has_problem ? " · Открыта проблема" : "");
      const control = button("", () => controls.openDeal(deal.id), "chat-deal-card");
      control.dataset.state = deal.has_problem ? "problem" : deal.status;
      control.title = (deal.name || "Сделка") + " · " + label;
      control.setAttribute("aria-label", control.title);
      control.append(el("span", {class:"chat-deal-product"},
        el("small", {text:"Сделка"}), el("strong", {class:"chat-deal-name",text:deal.name || "Товар"})),
      el("span", {class:"chat-deal-summary"},
        el("span", {class:"chat-deal-badge",text:dealStatus(deal.status)}),
        deal.has_problem ? el("small", {text:"Открыта проблема"}) : null), icon("right"));
      return control;
    }));
    if (!sorted.length) list.append(empty("Сообщений пока нет", "Вы можете написать покупателю первым.", null, "chat"));
  }
  async function markRead() {
    const last = chat?.last_message?.id;
    if (!last || last === marked || marking || document.hidden || !current()) return;
    marking = true;
    try {
      await ctx.api(path(id) + "/read", { method: "POST", body: {}, signal: controller.signal });
      if (!current()) return;
      marked = last;
      ctx.chatList?.patch(ctx.shop.id, id, {unread:0});
    } catch (error) {
      if (current() && error.name !== "AbortError") { setStatus(error.message, "error"); checkAccess(error); }
    } finally { marking = false; }
  }
  async function refresh(cursor = null) {
    if (fetching || sending || blocked || !current()) return;
    fetching = true; reload.disabled = true;
    let loaded = false;
    try {
      const data = await ctx.api(path(id) + pageQuery(cursor), { signal: controller.signal });
      if (!current()) return;
      const wasBottom = list.scrollHeight - list.scrollTop - list.clientHeight < 80;
      const anchor = scrollAnchor();
      const first = !chat;
      chat = data.chat; title.textContent = chat.buyer;
      ctx.chatList?.patch(ctx.shop.id, id, {
        ...chat,unread:marked && marked===chat.last_message?.id ? 0 : chat.unread,
      });
      drawAutomation();
      updateControls();
      data.messages.forEach(message => messages.set(message.id, message));
      if (cursor) { loadedCursors.add(cursor); pagingStarted = true; }
      // Live polling must never rewind the cursor or reopen exhausted history.
      if (cursor || first) next = loadedCursors.has(data.next_cursor) ? null : data.next_cursor;
      setStatus(uncertain ? "Ответ мог быть отправлен. Проверьте историю перед повторной отправкой."
        : chat.can_reply ? "" : "Playerok запретил отправку сообщений в этот чат.",
        uncertain ? "warning" : chat.can_reply ? "" : "warning");
      draw();
      if (cursor) restoreAnchor(anchor);
      else if (first || wasBottom) list.scrollTop = list.scrollHeight;
      else restoreAnchor(anchor);
      previousScrollTop = list.scrollTop;
      loaded = true;
      void markRead();
    } catch (error) {
      if (current() && error.name !== "AbortError") {
        setStatus(error.message, "error");
        checkAccess(error);
      }
    } finally {
      fetching = false; reload.disabled = false;
      if (loaded) scheduleOlder();
    }
  }
  function drawAutomation() {
    const automation = chat?.automation;
    automationLabel.textContent = automation ? (automation.active ? "Автоответы активны" : "Автоответы приостановлены")
      + (automation.needs_attention ? " · Требуется помощь" : "") : ctx.shop.name;
  }
  async function submit() {
    if (sending || preparing || uncertain || blocked || !chat?.can_reply || !dirty() || !current()) return;
    const text = input.value.trim();
    const uploadTokens = [];
    let messageStarted = false;
    sending = true; updateControls();
    send.setAttribute("aria-busy", "true");
    setStatus(images.length ? "Загружаю изображение…" : "Отправляю сообщение…", "sending");
    try {
      const body = { text };
      if (images.length) {
        body.image_uploads = [];
        // Keep individual HTTP bodies small enough for the public gateway.
        // Only the final /messages request can send anything to the buyer.
        const partSize = 512 * 1024;
        for (let index = 0; index < images.length; index++) {
          const image = images[index];
          let uploadId;
          for (let offset = 0; offset < image.data.length; offset += partSize) {
            const part = {name:image.name,data:image.data.slice(offset,offset+partSize),
              offset,total:image.data.length};
            if (uploadId) part.upload_id = uploadId;
            const result = await ctx.api(path(id) + "/images", {method:"POST",body:part});
            if (!current()) return;
            uploadId = result.upload_id;
            if (!uploadTokens.includes(uploadId)) uploadTokens.push(uploadId);
            if (result.received !== offset + part.data.length) throw new Error("Не удалось загрузить изображение. Повторите отправку.");
            setStatus("Загружаю изображение " + (index+1) + " из " + images.length + " · "
              + Math.round(result.received / image.data.length * 100) + "%", "sending");
          }
          body.image_uploads.push(uploadId);
        }
      }
      messageStarted = true;
      setStatus("Отправляю сообщение…", "sending");
      const message = await ctx.api(path(id) + "/messages", { method: "POST", body, timeout:120000 });
      if (!current()) return;
      if (message.chat_automation) { chat.automation = message.chat_automation; drawAutomation(); }
      ctx.chatList?.patch(ctx.shop.id, id, {last_message:message,automation:chat.automation});
      messages.set(message.id, message); input.value = ""; resizeInput(); clearImages(); ctx.changed(false); draw();
      list.scrollTop = list.scrollHeight;
      setStatus("Сообщение отправлено.", "success");
    } catch (error) {
      if (current()) {
        if (!messageStarted && uploadTokens.length) {
          ctx.api(path(id) + "/images/cancel", {method:"POST",body:{uploads:uploadTokens},timeout:10000}).catch(()=>{});
        }
        // Any transport failure can hide a successful mutation. Keep the draft and require review.
        uncertain = messageStarted && (error.status === 503 || error.status === 0);
        setStatus(uncertain ? "Ответ мог быть отправлен. Обновите переписку и проверьте историю. Черновик сохранён."
          : (!messageStarted && images.length ? "Изображение не отправлено. " : "") + (error.message || "Не удалось отправить сообщение."),
          uncertain ? "warning" : "error");
        if (uncertain) retry.hidden = false;
        checkAccess(error);
        toast(status.textContent, "error");
      }
    } finally {
      sending = false;
      send.removeAttribute("aria-busy");
      if (current()) updateControls();
    }
  }
  const retry = button("Проверил историю — разрешить отправку", () => {
    uncertain = false; retry.hidden = true; updateControls(); draw();
    toast("Отправка доступна. Перед повтором убедитесь, что ответа ещё нет в чате.");
  }, "secondary"); retry.hidden = true;
  const form = el("form", { class: "message-compose", onsubmit: event => { event.preventDefault(); submit(); } },
    imageDrafts, el("div", { class:"chat-compose-row" }, input, quick, attach, send), picker, retry);
  const back = button("", ctx.messages, "quiet", "back");
  back.setAttribute("aria-label", "Сообщения"); back.title = "К списку переписок";
  main.replaceChildren(el("div", { class: "chat-header" }, back,
    el("div", {class:"chat-heading"}, title, automationLabel), reload, menu), deals,
    el("section", { class: "panel conversation" }, list, status, form));
  syncViewport();
  list.append(loading()); attach.disabled = send.disabled = input.disabled = true;
  void refresh();
  const timer = setInterval(() => { if (!document.hidden) refresh(); }, 10000);
  return {
    isDirty: dirty, isBusy: () => sending || preparing,
    dispose() {
      disposed = true; document.body.classList.remove("chat-open");
      cancelAnimationFrame(paginationFrame); list.removeEventListener("scroll", onHistoryScroll);
      viewport?.removeEventListener("resize", syncViewport);
      viewport?.removeEventListener("scroll", syncViewport); window.removeEventListener("resize", syncViewport);
      clearInterval(timer); controller.abort(); clearImages();
    },
  };
}
