const paths = {
  bolt: '<path d="m13 2-9 12h7l-1 8 10-12h-7Z"/>',
  attach: '<path d="m21 11-8.5 8.5a6 6 0 0 1-8.5-8.5l9-9a4 4 0 0 1 5.7 5.7l-9 9a2 2 0 0 1-2.8-2.8l8.5-8.5"/>',
  send: '<path d="m22 2-7 20-4-9-9-4Z"/><path d="m22 2-11 11"/>',
  more: '<circle cx="5" cy="12" r="1"/><circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/>',
  expand: '<path d="M8 3H3v5M16 3h5v5M21 16v5h-5M8 21H3v-5"/>',
  users: '<circle cx="9" cy="7" r="4"/><path d="M2 21v-3a7 7 0 0 1 14 0v3M17 4a4 4 0 0 1 0 8M22 21v-3a7 7 0 0 0-4-6"/>',
  grid: '<rect x="3" y="3" width="7" height="7" rx="2"/><rect x="14" y="3" width="7" height="7" rx="2"/><rect x="3" y="14" width="7" height="7" rx="2"/><rect x="14" y="14" width="7" height="7" rx="2"/>',
  box: '<path d="m12 3 9 5v8l-9 5-9-5V8Z"/><path d="m3 8 9 5 9-5M12 13v8M7.5 5.5l9 5"/>',
  shop: '<path d="M4 10v10h16V10M3 10l2-7h14l2 7"/><path d="M3 10q3 5 6 0 3 5 6 0 3 5 6 0M9 20v-6h6v6"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  back: '<path d="m14 6-6 6 6 6"/>',
  right: '<path d="m9 6 6 6-6 6"/>',
  down: '<path d="m6 9 6 6 6-6"/>',
  check: '<path d="m5 12 4 4L19 6"/>',
  search: '<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 4.5 4.5"/>',
  key: '<circle cx="8" cy="8" r="5"/><path d="m11.5 11.5 8 8M15 15l3-3M18 18l3-3"/>',
  link: '<path d="m10 13 4-4M8 15l-1 1a4 4 0 0 1-5-6l4-4a4 4 0 0 1 6 0M16 9l1-1a4 4 0 0 1 5 6l-4 4a4 4 0 0 1-6 0"/>',
  upload: '<path d="M12 16V3m-5 5 5-5 5 5M4 15v6h16v-6"/>',
  copy: '<rect x="8" y="8" width="12" height="13" rx="2"/><path d="M15 8V3H3v13h5"/>',
  trash: '<path d="M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7M14 10v7"/>',
  refresh: '<path d="M20 7a9 9 0 1 0 1 8M20 2v6h-6"/>',
  pause: '<path d="M8 5v14M16 5v14"/>',
  play: '<path d="m8 4 12 8-12 8Z"/>',
  bell: '<path d="M5 17V9a7 7 0 0 1 14 0v8l2 2H3ZM10 22h4"/>',
  eye: '<path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/>',
  settings: '<path d="M4 6h16M4 12h16M4 18h16"/><circle cx="8" cy="6" r="2"/><circle cx="16" cy="12" r="2"/><circle cx="10" cy="18" r="2"/>',
  chat: '<path d="M4 3h16v14H9l-5 4Z"/><path d="M8 8h8M8 12h5"/>',
  close: '<path d="m6 6 12 12M6 18 18 6"/>',
  alert: '<path d="m12 3 10 18H2Z"/><path d="M12 9v5m0 3v1"/>',
  file: '<path d="M5 2h9l5 5v15H5ZM14 2v6h5M8 12h8M8 16h6"/>',
  gift: '<rect x="3" y="9" width="18" height="12" rx="2"/><path d="M2 9h20v-4H2v4ZM12 5v16M12 5C5 5 6 1 9 2c2 .5 3 3 3 3Zm0 0c7 0 6-4 3-3-2 .5-3 3-3 3Z"/>',
  trend: '<path d="m3 17 6-6 4 4 8-8M15 7h6v6"/>',
  wallet: '<rect x="3" y="5" width="18" height="15" rx="3"/><path d="M3 9h18M15 13h6v4h-6a2 2 0 0 1 0-4Z"/>',
  star: '<path d="m12 2 3.1 6.3 7 1-5 4.9 1.2 6.9-6.3-3.3-6.3 3.3 1.2-6.9-5-4.9 7-1Z"/>',
};
export function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === undefined || value === null) continue;
    if (key.startsWith("on")) node.addEventListener(key.slice(2).toLowerCase(), value);
    else if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key in node && !key.startsWith("aria")) node[key] = value;
    else node.setAttribute(key, String(value));
  }
  for (const child of children.flat(Infinity)) {
    if (child !== null && child !== undefined && child !== false) node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}
export function icon(name, cls = "") {
  const node = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  node.setAttribute("viewBox", "0 0 24 24"); node.setAttribute("fill", "none");
  node.setAttribute("stroke", "currentColor"); node.setAttribute("stroke-width", "1.7");
  node.setAttribute("stroke-linecap", "round"); node.setAttribute("stroke-linejoin", "round");
  node.setAttribute("aria-hidden", "true"); node.setAttribute("class", "icon " + cls);
  node.innerHTML = paths[name] || paths.box;
  return node;
}
export function button(label, onclick, kind = "secondary", glyph = "") {
  return el("button", { type: "button", class: "button " + kind, onclick }, glyph ? icon(glyph) : null, label);
}
export function field(label, input, hint = "") {
  return el("label", { class: "field" }, el("span", { class: "field-label", text: label }), input, hint ? el("span", { class: "hint", text: hint }) : null);
}
export function badge(text, kind = "") { return el("span", { class: "badge " + kind, text }); }
let toastTimer;
export function toast(text, kind = "") {
  const node = document.querySelector("#toast");
  node.replaceChildren(icon(kind === "error" ? "alert" : "check"), el("span", { text }));
  node.className = "visible " + kind;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { node.className = ""; }, 5200);
}
export async function busy(node, callback) {
  if (node.disabled) return;
  node.disabled = true; node.setAttribute("aria-busy", "true");
  try { return await callback(); }
  catch (error) { if (error.name !== "AbortError") toast(error.message || "Не удалось выполнить действие.", "error"); }
  finally { node.disabled = false; node.removeAttribute("aria-busy"); }
}
export function dialog(title, content, actions = []) {
  const node = el("dialog", { class: "modal" });
  const close = () => { if (node.open) node.close(); };
  const closeButton = button("", close, "icon-button", "close");
  closeButton.setAttribute("aria-label", "Закрыть окно");
  node.append(el("div", { class: "modal-head" }, el("h2", { text: title }), closeButton),
    el("div", { class: "modal-body" }, content));
  if (actions.length) node.append(el("div", { class: "modal-actions" }, actions));
  node.addEventListener("click", event => { if (event.target === node) close(); });
  node.addEventListener("close", () => { node.replaceChildren(); node.remove(); });
  document.body.append(node); node.showModal();
  return { node, close };
}
export function confirm(title, text, label = "Подтвердить", danger = false) {
  return new Promise(resolve => {
    let accepted = false;
    const cancel = button("Отмена", () => popup.close());
    const submit = button(label, () => { accepted = true; popup.close(); }, danger ? "danger" : "primary");
    const popup = dialog(title, el("p", { class: "body-copy", text }), [cancel, submit]);
    popup.node.addEventListener("close", () => resolve(accepted), { once: true });
  });
}
export async function copy(value) {
  try { await navigator.clipboard.writeText(value); toast("Скопировано"); }
  catch { toast("Не удалось скопировать. Выделите нужный текст вручную.", "error"); }
}
export function empty(title, text, action = null, glyph = "box") {
  return el("div", { class: "empty" }, el("span", { class: "empty-icon" }, icon(glyph)), el("h2", { text: title }), el("p", { text }), action);
}
export function loading() { return el("div", { class: "loading" }, el("span", { class: "spinner" }), "Загружаем…"); }
export function number(value) { return new Intl.NumberFormat("ru-RU").format(value); }

export function dateTime(value) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? String(value || "—") : new Intl.DateTimeFormat("ru-RU", {dateStyle:"short",timeStyle:"short"}).format(date);
}
