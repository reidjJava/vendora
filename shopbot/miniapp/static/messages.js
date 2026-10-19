import { el, button, badge, empty, loading, dateTime, toast, copy, dialog, icon } from "./ui.js";
import { attachments, contextCard, messageButtons, messageText, dealStatus } from "./chat-content.js";
import { chatControls } from "./chat-controls.js";
import { messageTabs, quickReplies } from "./autoreplies.js";
import { ChatListCache } from "./chat-list-cache.js";

const path = id => "/chats/" + encodeURIComponent(id);
const pageQuery = cursor => cursor ? "?cursor=" + encodeURIComponent(cursor) : "";
const preview = message => message?.text || (message?.attachment ? "📎 Вложение" : "Нет сообщений");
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
  let updatedAt = saved?.updatedAt || 0;
  const current = () => !disposed && ctx.current();
  const results = el("div", { class: "resource-list chat-list" });
  const status = el("p", { class: "hint", role: "status", hidden: true });
  const more = button("Загрузить ещё", () => refresh(next), "secondary");
  more.classList.add("chat-more");
  const reload = button("Обновить", () => refresh(), "secondary", "refresh");
  reload.title = "Обновить список чатов";
  const attention = el("input", {type:"checkbox", onchange:draw});
  attention.checked = saved?.attention || false;
  const all = button("Все чаты",()=>{attention.checked=false;draw();},"chat-filter-all");
  all.setAttribute("aria-pressed",String(!attention.checked));
  const filters = el("div", {class:"chat-list-filters","aria-label":"Фильтр переписок"}, all,
    el("label", {class:"chat-attention-filter"}, attention, el("span",{text:"Требуется помощь"})));
  function remember() {
    cache.save(ctx.shop.id, {
      rows:[...rows],next,olderLoaded,attention:attention.checked,scrollTop:window.scrollY,updatedAt,
    });
  }
  function draw() {
    all.setAttribute("aria-pressed",String(!attention.checked));
    const chats = [...rows.values()].filter(chat => !attention.checked || chat.automation?.needs_attention).sort((a,b) =>
      (b.last_message?.created_at || "").localeCompare(a.last_message?.created_at || ""));
    results.replaceChildren(...chats.map(chat => el("button", {
      type: "button", class: "resource-row chat-row", onclick: () => ctx.chat(chat.id),
    }, el("span",{class:"chat-avatar","aria-hidden":"true",text:[...chat.buyer].slice(0,2).join("").toUpperCase()}),
    el("span", { class: "chat-preview" },
      el("span",{class:"chat-row-heading"}, el("strong", { text: chat.buyer }),
        el("time",{class:"chat-row-time",datetime:chat.last_message?.created_at || "",
          title:chat.last_message?.created_at ? dateTime(chat.last_message.created_at) : "",
          text:chatTime(chat.last_message?.created_at)})),
      el("span",{class:"chat-row-bottom"},el("small", { text: preview(chat.last_message) }),
        chat.unread ? badge(String(chat.unread), "good") : null),
      chat.automation?.needs_attention ? badge("Требуется помощь", "warn") : null))));
    if (!chats.length) results.append(empty(attention.checked ? "Нет чатов, требующих помощи" : "Переписок пока нет",
      attention.checked ? "Все загруженные переписки обработаны. При необходимости загрузите следующую страницу." : "Здесь появятся чаты с покупателями выбранного магазина.", null, "chat"));
    more.hidden = !next;
  }
  async function refresh(cursor = null) {
    if (pending || blocked || !current()) return;
    pending = true; more.disabled = reload.disabled = true;
    results.setAttribute("aria-busy", "true");
    try {
      const data = await ctx.api("/chats" + pageQuery(cursor), { signal: controller.signal });
      if (!current()) return;
      if (!cursor && !olderLoaded) rows.clear();
      data.chats.forEach(chat => rows.set(chat.id, chat));
      // Preserve the older-page cursor while polling the newest conversations.
      if (cursor || !olderLoaded) next = data.next_cursor;
      if (cursor) olderLoaded = true;
      updatedAt = Date.now();
      status.textContent = ""; status.hidden = true;
      draw();
      remember();
    } catch (error) {
      if (current() && error.name !== "AbortError") {
        status.textContent = error.message; status.hidden = false;
        if (error.status === 403) {
          blocked = true; rows.clear(); next = null; cache.clear(); draw();
        } else if (!updatedAt) {
          results.replaceChildren(empty("Не удалось загрузить переписки", "Повторите загрузку кнопкой «Обновить».", null, "alert"));
        }
      }
    } finally {
      pending = false; more.disabled = reload.disabled = false;
      results.setAttribute("aria-busy", "false");
    }
  }
  main.replaceChildren(messageTabs(ctx, "chats"), el("div", { class: "chat-list-header" },
    el("h1", { text: "Сообщения" }), filters, reload),
  status, results, more);
  if (saved) {
    draw();
    status.textContent = "Обновляем переписки…"; status.hidden = false;
    window.scrollTo({top:saved.scrollTop || 0,behavior:"instant"});
  } else { results.append(loading()); more.hidden = true; }
  void refresh();
  const resume = () => { if (!document.hidden) void refresh(); };
  document.addEventListener("visibilitychange", resume);
  window.addEventListener("online", resume);
  const timer = setInterval(() => { if (!document.hidden) refresh(); }, 15000);
  return { dispose() {
    if (current() && !blocked && cache.read(ctx.shop.id)) remember();
    document.removeEventListener("visibilitychange", resume);
    window.removeEventListener("online", resume);
    disposed = true; clearInterval(timer); controller.abort();
  } };
}

export async function renderChat(main, ctx, id) {
  main.classList.add("chat-page");
  document.body.classList.add("chat-open");
  const controller = new AbortController(), messages = new Map();
  let disposed = false, fetching = false, sending = false, next = null, marked = "", chat = null;
  let uncertain = false, blocked = false, marking = false;
  let preparing = false, expanded = false;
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
  const expand = button("", () => setExpanded(!expanded), "secondary", "expand");
  expand.classList.add("chat-expand");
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
  function setExpanded(value) {
    expanded = value;
    document.body.classList.toggle("chat-expanded", expanded);
    expand.setAttribute("aria-label", expanded ? "Свернуть чат" : "Развернуть чат");
    expand.setAttribute("aria-pressed", String(expanded));
    expand.title = expanded ? "Свернуть чат" : "Развернуть чат";
    if (expanded) window.scrollTo(0,0);
  }
  setExpanded(false);
  const escape = event => { if (event.key === "Escape" && !document.querySelector("dialog[open]")) setExpanded(false); };
  document.addEventListener("keydown", escape);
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
        status.textContent = uncertain ? "Результат действия неизвестен. Обновите переписку и проверьте результат перед повтором." : error.message;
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
      if (current() && error.name !== "AbortError") { status.textContent = error.message; checkAccess(error); }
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
      status.textContent = uncertain ? "Ответ мог быть отправлен. Проверьте историю перед повторной отправкой."
        : chat.can_reply ? "" : "Playerok запретил отправку сообщений в этот чат.";
      draw();
      if (cursor) restoreAnchor(anchor);
      else if (first || wasBottom) list.scrollTop = list.scrollHeight;
      else restoreAnchor(anchor);
      previousScrollTop = list.scrollTop;
      loaded = true;
      void markRead();
    } catch (error) {
      if (current() && error.name !== "AbortError") {
        status.textContent = error.message;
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
    status.dataset.state = "sending";
    status.textContent = images.length ? "Загружаю изображение…" : "Отправляю сообщение…";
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
            status.textContent = "Загружаю изображение " + (index+1) + " из " + images.length + " · "
              + Math.round(result.received / image.data.length * 100) + "%";
          }
          body.image_uploads.push(uploadId);
        }
      }
      messageStarted = true;
      status.textContent = "Отправляю сообщение…";
      const message = await ctx.api(path(id) + "/messages", { method: "POST", body, timeout:120000 });
      if (!current()) return;
      if (message.chat_automation) { chat.automation = message.chat_automation; drawAutomation(); }
      ctx.chatList?.patch(ctx.shop.id, id, {last_message:message,automation:chat.automation});
      messages.set(message.id, message); input.value = ""; resizeInput(); clearImages(); ctx.changed(false); draw();
      list.scrollTop = list.scrollHeight;
      status.textContent = "Сообщение отправлено.";
    } catch (error) {
      if (current()) {
        if (!messageStarted && uploadTokens.length) {
          ctx.api(path(id) + "/images/cancel", {method:"POST",body:{uploads:uploadTokens},timeout:10000}).catch(()=>{});
        }
        // Any transport failure can hide a successful mutation. Keep the draft and require review.
        uncertain = messageStarted && (error.status === 503 || error.status === 0);
        status.textContent = uncertain ? "Ответ мог быть отправлен. Обновите переписку и проверьте историю. Черновик сохранён."
          : (!messageStarted && images.length ? "Изображение не отправлено. " : "") + (error.message || "Не удалось отправить сообщение.");
        if (uncertain) retry.hidden = false;
        checkAccess(error);
        toast(status.textContent, "error");
      }
    } finally {
      sending = false;
      send.removeAttribute("aria-busy"); status.dataset.state = "";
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
    el("div", {class:"chat-heading"}, title, automationLabel), reload, expand, menu), deals,
    el("section", { class: "panel conversation" }, list, status, form));
  syncViewport();
  list.append(loading()); attach.disabled = send.disabled = input.disabled = true;
  void refresh();
  const timer = setInterval(() => { if (!document.hidden) refresh(); }, 10000);
  return {
    isDirty: dirty, isBusy: () => sending || preparing,
    back() { if (!expanded) return false; setExpanded(false); return true; },
    dispose() {
      disposed = true; setExpanded(false); document.body.classList.remove("chat-open");
      cancelAnimationFrame(paginationFrame); list.removeEventListener("scroll", onHistoryScroll);
      document.removeEventListener("keydown", escape); viewport?.removeEventListener("resize", syncViewport);
      viewport?.removeEventListener("scroll", syncViewport); window.removeEventListener("resize", syncViewport);
      clearInterval(timer); controller.abort(); clearImages();
    },
  };
}
