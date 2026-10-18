import { el, icon, button, badge, field, dialog, empty, busy, toast, number } from "./ui.js";

export function productRow(item, ctx) {
  const unique = item.kind === "account";
  const low = unique && item.available <= item.low_stock;
  return el("button", { type: "button", class: "product-row", onclick: () => ctx.open(item.id) },
    el("span", { class: "product-icon " + (unique ? "" : "program") }, icon(unique ? "key" : "link")),
    el("span", {}, el("span", { class: "product-name", text: item.name }), el("span", { class: "product-kind", text: unique ? "Аккаунт / уникальный ключ" : "Программа / ссылка" }),
      item.bonus_available > 0 ? el("span", { class: "product-kind", text: "Бонусный склад: " + number(item.bonus_available) }) : null),
    el("span", { class: "product-stock" }, el("strong", { text: unique ? number(item.available) + " шт." : item.has_link ? "Готово" : "Нет ссылки" }),
      el("span", { text: unique ? low ? "пора пополнить" : "доступно к выдаче" : "повторная выдача" })),
    badge(!item.enabled ? "На паузе" : low ? "Мало товара" : "Активен", !item.enabled ? "" : low ? "warn" : "good"), icon("right"));
}
export async function renderCatalog(main, ctx) {
  const data = await ctx.api("/products");
  if (!ctx.current()) return;
  let filter = "all";
  const search = el("input", { type: "search", placeholder: "Найти товар…", "aria-label": "Найти товар" });
  const list = el("div");
  const count = el("p", { class: "catalog-meta" });
  const filters = el("div", { class: "filters", "aria-label": "Фильтр товаров" });
  function refresh() {
    const query = search.value.trim().toLocaleLowerCase("ru");
    const products = data.products.filter(item => {
      if (!item.name.toLocaleLowerCase("ru").includes(query)) return false;
      if (filter === "active") return Boolean(item.enabled);
      if (filter === "paused") return !item.enabled;
      if (filter === "low") return item.kind === "account" && item.available <= item.low_stock;
      return true;
    });
    count.textContent = "Показано " + products.length + " из " + data.products.length;
    const rows = el("div", { class: "product-list" });
    products.forEach(item => rows.append(productRow(item, ctx)));
    list.replaceChildren(products.length ? rows : empty(data.products.length ? "Ничего не найдено" : "Здесь будут ваши товары",
      data.products.length ? "Попробуйте другое название или фильтр." : "Добавьте аккаунты, ключи или программу со ссылкой скачивания.",
      data.products.length ? null : button("Создать первый товар", ctx.create, "primary", "plus")));
    for (const node of filters.children) {
      const active = node.dataset.filter === filter;
      node.classList.toggle("active", active); node.setAttribute("aria-pressed", String(active));
    }
  }
  for (const [value, label] of [["all", "Все товары"], ["active", "Активные"], ["paused", "На паузе"], ["low", "Мало товара"]]) {
    const node = el("button", { type: "button", class: "filter", text: label, onclick: () => { filter = value; refresh(); } });
    node.dataset.filter = value; filters.append(node);
  }
  search.addEventListener("input", refresh);
  main.replaceChildren(el("div", { class: "page-head" }, el("div", {}, el("h1", { text: "Товары и склад" }),
    el("p", { text: "Каталог, данные и настройки выдачи." })), button("Новый товар", ctx.create, "primary", "plus")),
    el("div", { class: "toolbar" }, el("label", { class: "search" }, icon("search"), search), filters), count, list);
  refresh();
}
export function createProductDialog(ctx) {
  const name = el("input", { type: "text", placeholder: "Например, ключ активации", maxLength: 100, required: true, autocomplete: "off" });
  const options = el("div", { class: "kind-options" });
  for (const [value, title, text, glyph] of [
    ["account", "Аккаунты и ключи", "Одна единица — одна покупка", "key"],
    ["link", "Программы и ссылки", "Одни данные для всех покупок", "link"],
  ]) options.append(el("label", { class: "kind-option" },
    el("input", { type: "radio", name: "product-kind", value, checked: value === "account" }), icon(glyph),
    el("strong", { text: title }), el("span", { text })));
  const error = el("p", { class: "form-error", role: "alert" });
  const content = el("form", {}, field("Название товара", name), el("fieldset", { class: "kind-fieldset" }, el("legend", { class: "field-label", text: "Как выдавать товар" }), options), error);
  const cancel = button("Отмена", () => popup.close());
  const submit = button("Создать товар", () => content.requestSubmit(), "primary", "plus");
  const popup = dialog("Новый товар", content, [cancel, submit]);
  content.addEventListener("submit", async event => {
    event.preventDefault();
    await busy(submit, async () => {
      error.textContent = "";
      try {
        const kind = content.querySelector('input[name="product-kind"]:checked').value;
        const product = await ctx.api("/products", { method: "POST", body: { name: name.value, kind } });
        popup.close(); toast("Товар создан");
        if (ctx.current()) await ctx.open(product.id);
      } catch (problem) { error.textContent = problem.message; }
    });
  });
  name.focus();
}
