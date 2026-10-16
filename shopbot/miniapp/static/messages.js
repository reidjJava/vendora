import { el, button, badge, empty, loading, dateTime, toast, copy } from "./ui.js";

const path = id => "/chats/" + encodeURIComponent(id);
const pageQuery = cursor => cursor ? "?cursor=" + encodeURIComponent(cursor) : "";
const preview = message => message?.text || (message?.attachment ? "📎 Вложение" : "Нет сообщений");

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
  const controller = new AbortController(), rows = new Map();
  let disposed = false, pending = false, next = null, olderLoaded = false, blocked = false;
  const current = () => !disposed && ctx.current();
  const results = el("div", { class: "resource-list chat-list" });
  const status = el("p", { class: "hint", role: "status" });
  const more = button("Загрузить ещё", () => refresh(next), "secondary");
  more.classList.add("chat-more");
  const reload = button("Обновить", () => refresh(), "secondary", "refresh");
  function draw() {
    const chats = [...rows.values()].sort((a,b) =>
      (b.last_message?.created_at || "").localeCompare(a.last_message?.created_at || ""));
    results.replaceChildren(...chats.map(chat => el("button", {
      type: "button", class: "resource-row chat-row", onclick: () => ctx.chat(chat.id),
    }, el("span", { class: "chat-preview" }, el("strong", { text: chat.buyer }),
      el("small", { text: preview(chat.last_message) })),
    el("span", { class: "resource-meta" },
      el("small", { text: chat.last_message?.created_at ? dateTime(chat.last_message.created_at) : "" }),
      chat.unread ? badge(String(chat.unread), "good") : null))));
    if (!chats.length) results.append(empty("Переписок пока нет",
      "Здесь появятся чаты с покупателями выбранного магазина.", null, "chat"));
    more.hidden = !next;
  }
  async function refresh(cursor = null) {
    if (pending || blocked || !current()) return;
    pending = true; more.disabled = reload.disabled = true;
    try {
      const data = await ctx.api("/chats" + pageQuery(cursor), { signal: controller.signal });
      if (!current()) return;
      data.chats.forEach(chat => rows.set(chat.id, chat));
      // Preserve the older-page cursor while polling the newest conversations.
      if (cursor || !olderLoaded) next = data.next_cursor;
      if (cursor) olderLoaded = true;
      status.textContent = "Обновляется автоматически каждые 15 секунд.";
      draw();
    } catch (error) {
      if (current() && error.name !== "AbortError") {
        status.textContent = error.message;
        if (error.status === 403) { blocked = true; rows.clear(); next = null; draw(); }
      }
    } finally { pending = false; more.disabled = reload.disabled = false; }
  }
  main.replaceChildren(el("div", { class: "page-head" }, el("div", {},
    el("h1", { text: "Сообщения" }), el("p", { text: "Переписка с покупателями магазина «" + ctx.shop.name + "»." })), reload),
  status, results, more);
  results.append(loading()); more.hidden = true;
  await refresh();
  const timer = setInterval(() => { if (!document.hidden) refresh(); }, 15000);
  return { dispose() { disposed = true; clearInterval(timer); controller.abort(); } };
}

export async function renderChat(main, ctx, id) {
  main.classList.add("chat-page");
  const controller = new AbortController(), messages = new Map();
  let disposed = false, fetching = false, sending = false, next = null, marked = "", chat = null;
  let uncertain = false, blocked = false;
  const current = () => !disposed && ctx.current();
  const title = el("h1", { text: "Переписка" });
  const status = el("p", { class: "hint", role: "status" });
  const list = el("div", { class: "message-history", "aria-label": "История переписки", tabindex: 0 });
  const input = el("textarea", { rows: 3, maxLength: 4000, "aria-label": "Сообщение покупателю",
    placeholder: "Напишите ответ…", oninput: () => ctx.changed(Boolean(input.value.trim())) });
  const send = button("Отправить", submit, "primary", "right");
  const more = button("Предыдущие сообщения", () => refresh(next), "secondary");
  const reload = button("Обновить переписку", () => refresh(), "secondary", "refresh");
  const external = el("a", { class: "button secondary", target: "_blank", rel: "noopener noreferrer",
    href: "https://playerok.com/chats/" + encodeURIComponent(id), text: "Открыть в Playerok" });
  function checkAccess(error) {
    if (error.status !== 403) return;
    blocked = true; messages.clear(); list.replaceChildren(); input.value = "";
    input.disabled = send.disabled = true; more.hidden = retry.hidden = true; ctx.changed(false);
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
    list.replaceChildren(...sorted.map(message => el("article", {
      class: "message-bubble" + (message.system ? " system" : message.outgoing ? " outgoing" : ""),
      "data-message-id": message.id,
    }, el("small", { class: "message-author", text: message.system ? "Playerok" : message.outgoing ? "Магазин" : chat.buyer }),
    el("p", { text: message.text || (message.system ? "Событие Playerok" : "") }),
    deliveryCard(cards.get(message.id)),
    message.delivery_error ? el("p", { class: "callout warn", text: message.delivery_error }) : null,
    message.attachment ? el("a", { href: external.href, target: "_blank", rel: "noopener noreferrer",
      text: "📎 Посмотреть вложение в Playerok" }) : null,
    el("small", { class: "message-time", text: dateTime(message.created_at) + (message.edited ? " · изменено" : "") }))));
    if (!sorted.length) list.append(empty("Сообщений пока нет", "Вы можете написать покупателю первым.", null, "chat"));
  }
  async function markRead() {
    const last = chat?.last_message?.id;
    if (!last || last === marked || document.hidden || !current()) return;
    try {
      await ctx.api(path(id) + "/read", { method: "POST", body: {}, signal: controller.signal });
      marked = last;
    } catch (error) {
      if (current() && error.name !== "AbortError") { status.textContent = error.message; checkAccess(error); }
    }
  }
  async function refresh(cursor = null) {
    if (fetching || sending || blocked || !current()) return;
    fetching = true; more.disabled = reload.disabled = true;
    const wasBottom = list.scrollHeight - list.scrollTop - list.clientHeight < 80;
    const oldHeight = list.scrollHeight, oldTop = list.scrollTop;
    try {
      const data = await ctx.api(path(id) + pageQuery(cursor), { signal: controller.signal });
      if (!current()) return;
      const first = !chat;
      chat = data.chat; title.textContent = chat.buyer;
      input.disabled = !chat.can_reply || sending;
      send.disabled = !chat.can_reply || sending || uncertain;
      const hasOverlap = data.messages.some(message => messages.has(message.id));
      data.messages.forEach(message => messages.set(message.id, message));
      if (cursor || first || (!hasOverlap && data.next_cursor)) next = data.next_cursor;
      more.hidden = !next;
      status.textContent = uncertain ? "Ответ мог быть отправлен. Проверьте историю перед повторной отправкой."
        : chat.can_reply ? "Новые сообщения появляются автоматически." : "Playerok запретил отправку сообщений в этот чат.";
      draw();
      if (cursor) list.scrollTop = oldTop + list.scrollHeight - oldHeight;
      else if (first || wasBottom) list.scrollTop = list.scrollHeight;
      await markRead();
    } catch (error) {
      if (current() && error.name !== "AbortError") {
        status.textContent = error.message;
        checkAccess(error);
      }
    } finally { fetching = false; more.disabled = reload.disabled = false; }
  }
  async function submit() {
    if (sending || uncertain || blocked || !chat?.can_reply || !input.value.trim() || !current()) return;
    const text = input.value.trim();
    sending = true; send.disabled = true; input.disabled = true;
    try {
      const message = await ctx.api(path(id) + "/messages", { method: "POST", body: { text } });
      if (!current()) return;
      messages.set(message.id, message); input.value = ""; ctx.changed(false); draw();
      list.scrollTop = list.scrollHeight;
      status.textContent = "Сообщение отправлено.";
    } catch (error) {
      if (current()) {
        // Any transport failure can hide a successful mutation. Keep the draft and require review.
        uncertain = error.status === 503 || error.status === 0;
        status.textContent = uncertain ? "Ответ мог быть отправлен. Обновите переписку и проверьте историю. Текст сохранён в поле ввода." : error.message;
        if (uncertain) retry.hidden = false;
        checkAccess(error);
      }
    } finally {
      sending = false;
      if (current()) { input.disabled = blocked || !chat?.can_reply; send.disabled = blocked || !chat?.can_reply || uncertain; }
    }
  }
  const retry = button("Проверил историю — разрешить отправку", () => {
    uncertain = false; retry.hidden = true; send.disabled = !chat?.can_reply;
    toast("Отправка доступна. Перед повтором убедитесь, что ответа ещё нет в чате.");
  }, "secondary"); retry.hidden = true;
  const form = el("form", { class: "message-compose", onsubmit: event => { event.preventDefault(); submit(); } },
    input, el("div", { class: "stock-actions" }, send, retry));
  main.replaceChildren(button("Сообщения", ctx.messages, "quiet", "back"),
    el("div", { class: "page-head" }, title, external),
    el("section", { class: "panel conversation" }, el("div", { class: "stock-actions" }, more, reload), list, status, form));
  list.append(loading()); more.hidden = true; send.disabled = input.disabled = true;
  await refresh();
  const timer = setInterval(() => { if (!document.hidden) refresh(); }, 10000);
  return {
    isDirty: () => Boolean(input.value.trim()), isBusy: () => sending,
    dispose() { disposed = true; clearInterval(timer); controller.abort(); },
  };
}
