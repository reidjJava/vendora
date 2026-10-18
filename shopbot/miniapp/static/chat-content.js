import { el, button, badge, number, dialog, copy, icon } from "./ui.js";

export const dealStatus = value => ({PAID:"Оплачено",SENT:"Товар передан",CONFIRMED:"Завершена",
  ROLLED_BACK:"Возврат",FAILED:"Отменена",PENDING:"Ожидает оплаты"})[value] || value;

export function safeURL(value) {
  try {
    const url = new URL(value);
    return url.protocol === "https:" && !url.username && !url.password ? url.href : null;
  } catch { return null; }
}
export function externalLink(text, url, className = "") {
  const href = safeURL(url);
  return href ? el("a", { href, text, class:className, target:"_blank", rel:"noopener noreferrer",
    referrerPolicy:"no-referrer" }) : null;
}
export function messageText(text) {
  const node = el("p");
  // Construct text nodes: message HTML and URLs never become executable markup.
  const pattern = /https:\/\/[^\s<>]+/g;
  let offset = 0;
  for (const match of String(text || "").matchAll(pattern)) {
    node.append(document.createTextNode(text.slice(offset, match.index)));
    node.append(externalLink(match[0], match[0]) || document.createTextNode(match[0]));
    offset = match.index + match[0].length;
  }
  node.append(document.createTextNode(String(text || "").slice(offset)));
  return node;
}
export function attachments(message) {
  if (message.deleted) return null;
  return el("div", { class:"message-attachments" }, (message.attachments || []).map(item => {
    const url = safeURL(item.url);
    if (!url) return null;
    if (item.kind !== "image") return externalLink("📎 " + item.name, url, "message-file");
    const image = el("img", { src:url, alt:item.name || "Изображение из переписки", loading:"lazy",
      referrerPolicy:"no-referrer", onerror:() => { image.hidden = true; fallback.hidden = false; } });
    const fallback = el("span", { text:"Открыть изображение", hidden:true });
    const open = button("", () => {
      const large = el("img", { src:url, alt:item.name || "Изображение", referrerPolicy:"no-referrer" });
      dialog("Изображение", el("div", { class:"chat-lightbox" }, large,
        externalLink("Открыть оригинал", url)));
    }, "message-image");
    open.setAttribute("aria-label", "Посмотреть изображение");
    open.append(image, fallback);
    return open;
  }));
}
export function contextCard(message, openDeal) {
  if (message.deleted) return null;
  const item = message.item, deal = message.deal, transaction = message.transaction;
  if (!item && !deal && !transaction && !message.event_by && !message.event_to && !message.token_amount) return null;
  return el("section", { class:"message-context" },
    item ? el("div", {}, el("strong", { text:item.name }),
      item.price !== undefined ? el("span", { text:" · " + number(item.price) + " ₽" }) : null,
      externalLink("Открыть товар", item.url)) : null,
    deal ? button("Сделка · " + dealStatus(deal.status) + (deal.has_problem ? " · Открыта проблема" : ""),
      () => openDeal(deal.id), "secondary small") : null,
    transaction ? el("p", { text:"Операция: " + transaction.operation + " · " +
      number(transaction.amount) + " ₽ · " + transaction.status }) : null,
    message.event_by ? el("p", { text:"Инициатор: " + message.event_by }) : null,
    message.event_to ? el("p", { text:"Получатель: " + message.event_to }) : null,
    message.token_amount ? badge("Токены Playerok: " + number(message.token_amount)) : null);
}
export function messageButtons(message, openDeal) {
  if (message.deleted || !message.buttons?.length) return null;
  return el("div", { class:"message-buttons" }, message.buttons.map(item => {
    const link = externalLink(item.text, item.url, "button secondary small");
    if (link) return link;
    if (message.deal?.id) return button(item.text, () => openDeal(message.deal.id), "secondary small");
    // These buttons run platform-only flows (balance, lottery, external review).
    // Expose their actual label and type instead of pretending a mutation succeeded.
    return el("span", { class:"hint", text:item.text + " · действие Playerok" });
  }));
}
export function messageActions(message, edit, remove, disabled) {
  if (message.deleted || !message.outgoing) return null;
  const copyText = message.text ? button("Копировать", () => copy(message.text), "quiet small") : null;
  const editButton = message.can_edit ? button("Изменить", () => edit(message), "quiet small") : null;
  const removeButton = message.can_delete ? button("Удалить", () => remove(message), "quiet small") : null;
  for (const control of [editButton, removeButton]) if (control) control.disabled = disabled;
  return el("details", { class:"message-actions" },
    el("summary", {"aria-label":"Действия с сообщением", title:"Действия с сообщением",
      onclick:event => { if (disabled) event.preventDefault(); }}, icon("more")),
    el("div", {}, copyText, editButton, removeButton));
}
