import { el, icon, button, field, badge, confirm, loading, busy, toast, number } from "./ui.js";
import { renderStock, renderLink } from "./stock.js";
import { bindDialog, renderListing } from "./promotions.js";
import { renderBonuses } from "./bonuses.js";

function config(product) {
  return { name: product.name, enabled: product.enabled, low_stock: product.low_stock,
    template: product.template, schema: structuredClone(product.schema) };
}
export async function renderEditor(main, ctx, productId) {
  let base = await ctx.api("/products/" + productId);
  if (!ctx.current()) return null;
  let draft = config(base), tab = "settings", tabVersion = 0, sub = null, saving = false;
  let previewVersion = 0, timer, pendingPreview;
  const listingControllers = new Map();
  const content = el("div", { class: "editor-content" }), errors = el("p", { class: "form-error", role: "alert" });
  const title = el("h1", { text: base.name }), subtitle = el("div", { class: "product-sub" });
  const saveState = el("span", { class: "save-state" });
  const save = button("Сохранить изменения", () => busy(save, async () => {
    errors.textContent = ""; saving = true; const snapshot = structuredClone(draft); notify();
    try {
      const result = await ctx.api("/products/" + productId,
        { method: "PATCH", body: { ...snapshot, revision: base.revision } });
      if (!ctx.current()) return;
      base = result; if (JSON.stringify(draft) === JSON.stringify(snapshot)) draft = config(base); toast("Изменения сохранены"); header();
    } catch (error) {
      errors.textContent = error.message;
    } finally { saving = false; notify(); }
  }).finally(notify), "primary", "check");
  const tabs = el("div", { class: "tabs", role: "tablist", "aria-label": "Настройки товара" });
  const saveBar = el("div", { class: "save-bar" }, saveState, save);
  const archive = button("Удалить товар", () => busy(archive, async () => {
    if (!(await confirm("Удалить товар «" + base.name + "»?", "Свободные данные склада и настройки выдачи этого товара будут удалены. История покупок сохранится.", "Удалить товар", true))) return;
    if (!ctx.current()) return;
    await ctx.api("/products/" + productId, { method: "DELETE" });
    if (ctx.current()) { toast("Товар удалён"); ctx.archiveDone(); }
  }), "danger", "trash");
  function configDirty() { return JSON.stringify(config(base)) !== JSON.stringify(draft); }
  function listingDirty() { return [...listingControllers.values()].some(control => control.isDirty()); }
  function isDirty() { return configDirty() || saving || Boolean(sub?.isDirty?.()) || listingDirty(); }
  function notify() {
    if (!ctx.current()) return;
    ctx.changed(isDirty());
    save.disabled = saving || !configDirty();
    saveState.textContent = saving ? "Сохраняем…" : configDirty() ? "Есть несохранённые изменения" : sub?.isDirty?.() ? "Ссылка ещё не сохранена" : listingDirty() ? "Есть несохранённые настройки лота" : "Изменения сохранены";
  }
  function header() {
    title.textContent = base.name;
    subtitle.replaceChildren(badge(base.kind === "link" ? "Программа / ссылка" : "Аккаунт / уникальный ключ"),
      badge(base.enabled ? "Выдача включена" : "Выдача на паузе", base.enabled ? "good" : ""),
      badge(base.kind === "link" ? base.download_payload ? "Ссылка добавлена" : "Нет ссылки" : "Основной склад: " + number(base.available)),
      badge("Бонусный склад: " + number(base.bonus_available || 0)));
  }
  const tabButtons = {};
  for (const [key, label] of [["settings", "Настройки"], ["stock", base.kind === "link" ? "Ссылка и данные" : "Основной склад"], ["delivery", "Текст выдачи"], ["bonus", "Бонусы"]]) {
    tabButtons[key] = el("button", { type: "button", role: "tab", class: "tab",
      onclick: () => showTab(key) }, label);
    tabs.append(tabButtons[key]);
  }
  async function showTab(key) {
    if (key === tab && content.childNodes.length) return;
    if ((sub?.isDirty?.() || listingDirty()) && !(await confirm("Перейти без сохранения?", "Несохранённые настройки лотов или ссылки будут потеряны.", "Перейти"))) return;
    sub = null; listingControllers.clear(); clearTimeout(timer); pendingPreview?.abort(); previewVersion++;
    tab = key; const version = ++tabVersion;
    const current = () => ctx.current() && tabVersion === version;
    for (const [name, node] of Object.entries(tabButtons)) {
      node.classList.toggle("active", name === key); node.setAttribute("aria-selected", String(name === key));
    }
    errors.textContent = ""; content.replaceChildren(); notify();
    if (key === "settings") renderSettings(current);
    else if (key === "delivery") renderDelivery(current);
    else if (key === "bonus") {
      content.replaceChildren(loading());
      sub = await renderBonuses(content, ctx, productId, current, notify, available => {
        base.bonus_available = available; header();
      });
      notify();
    }
    else if (base.kind === "link") {
      sub = renderLink(content, ctx, productId, () => base, result => {
        base = result; header();
      }, configDirty, notify);
    } else {
      content.replaceChildren(loading());
      await renderStock(content, ctx, productId, () => base, count => {
        base.available = count; header();
      }, current, () => showTab("bonus"));
    }
  }
  function renderSettings(current) {
    const name = el("input", { type: "text", value: draft.name, maxLength: 100, required: true });
    name.addEventListener("input", () => { draft.name = name.value; notify(); });
    const enabled = el("input", { type: "checkbox", class: "switch", checked: draft.enabled,
      "aria-label": "Автовыдача товара" });
    enabled.addEventListener("change", () => { draft.enabled = enabled.checked; notify(); });
    const threshold = el("input", { type: "number", value: draft.low_stock, min: 0, max: 1000, step: 1 });
    threshold.addEventListener("input", () => { draft.low_stock = threshold.value === "" ? null : Number(threshold.value); notify(); });
    const settings = el("section", { class: "panel" },
      field("Название товара", name, "Название в вашем каталоге. На Playerok оно не изменится."),
      el("div", { class: "switch-row" }, el("div", {}, el("h2", { text: "Автовыдача товара" }),
        el("p", { text: "Общая пауза магазина действует и при включённом товаре." })), enabled));
    if (base.kind === "account") settings.append(field("Предупредить о низком остатке", threshold,
      "Уведомление придёт в Telegram, когда доступный остаток достигнет этого количества. От 0 до 1000."));
    const listings = el("section", { class: "panel" },
      el("div", { class: "panel-title" }, el("div", {}, el("h2", { text: "Лоты Playerok и продвижение" }),
        el("p", { text: "Настройки автоподнятия и диагностика Premium для каждого объявления." }))));
    if (!base.listings.length) listings.append(el("p", { class: "hint",
      text: "Привяжите объявление Playerok, чтобы управлять его продвижением прямо из товара." }));
    for (const [index, listing] of base.listings.entries()) {
      const state = badge(listing.enabled ? (listing.bump_enabled ? "Автоподнятие" : "Привязан") : "Отключён",
        listing.enabled ? "good" : "");
      const summary = el("summary", { class: "lot-summary" },
        el("div", {}, el("strong", { text: listing.name }), el("small", { text: listing.item_id })),
        state, icon("down"));
      const body = el("div", { class: "lot-settings-body" }, loading());
      const details = el("details", { class: "lot-settings", open: index === 0 }, summary, body);
      let loaded = false;
      async function loadLot() {
        if (loaded || !current()) return;
        loaded = true;
        try {
          const control = await renderListing(body, ctx, listing.id, {
            embedded: true,
            onChanged: notify,
            onUpdated: refreshLot,
          });
          if (!current()) return;
          if (control) {
            listingControllers.set(listing.id, control);
            state.textContent = control.row.enabled
              ? (control.row.bump_enabled ? "Автоподнятие" : "Привязан") : "Отключён";
            state.className = "badge " + (control.row.enabled ? "good" : "");
          }
          notify();
        } catch (error) {
          if (current()) body.replaceChildren(el("p", { class: "form-error", text: error.message }),
            button("Повторить", () => { loaded = false; body.replaceChildren(loading()); loadLot(); }, "secondary", "refresh"));
        }
      }
      async function refreshLot() {
        listingControllers.delete(listing.id);
        loaded = false;
        body.replaceChildren(loading());
        notify();
        await loadLot();
      }
      details.addEventListener("toggle", () => { if (details.open) loadLot(); });
      listings.append(details);
      if (index === 0) loadLot();
    }
    listings.append(button("Привязать лот Playerok", () => {
      if (listingDirty()) { toast("Сначала сохраните настройки привязанных лотов.", "error"); return; }
      bindDialog(ctx, productId, async () => {
        const fresh = await ctx.api("/products/" + productId);
        if (current()) { base.listings = fresh.listings; listingControllers.clear(); content.replaceChildren(); renderSettings(current); notify(); }
      });
    }, "secondary", "link"));
    content.append(settings, listings);
  }
  function renderDelivery(current) {
    const text = el("textarea", { class: "mono template", value: draft.template, spellcheck: false,
      "aria-label": "Текст сообщения покупателю" });
    const counter = el("p", { class: "text-counter" });
    const tokens = el("div", { class: "token-row" });
    const bubble = el("div", { class: "preview-bubble", text: "Готовим пример…" });
    const note = el("p", { class: "preview-note" });
    const names = el("input", { type: "text", value: (draft.schema.fields || []).join(","), placeholder: "login,password" });
    const format = el("select", { "aria-label": "Формат данных" });
    for (const [value, label] of [["|", "Черта |"], [":", "Двоеточие :"], [";", "Точка с запятой ;"],
      [",", "Запятая ,"], ["\t", "Табуляция"], ["json", "JSON"]]) format.append(el("option", { value, text: label }));
    if (draft.schema.delimiter === "auto") format.append(el("option", { value: "auto", text: "Старый формат: : или |" }));
    format.value = draft.schema.format === "json" ? "json" : draft.schema.delimiter || "|";
    function chips() {
      tokens.replaceChildren();
      for (const name of ["payload", "product", "title", "buyer", "order_id", ...(draft.schema.fields || [])]) {
        const token = "{" + name + "}";
        tokens.append(button(token, () => {
          const start = text.selectionStart, end = text.selectionEnd;
          text.setRangeText(token, start, end, "end"); text.focus(); editText();
        }, "token"));
      }
    }
    function editText() {
      draft.template = text.value; counter.textContent = Array.from(text.value).length + " / 3500 символов";
      notify(); schedule();
    }
    function schemaChanged() {
      const fields = names.value.trim() ? names.value.split(",").map(value => value.trim()) : [];
      draft.schema = fields.length ? { fields, format: format.value === "json" ? "json" : "delimited" } : {};
      if (fields.length && format.value !== "json") draft.schema.delimiter = format.value;
      chips(); notify(); schedule();
    }
    function schedule() {
      clearTimeout(timer); pendingPreview?.abort();
      const version = ++previewVersion;
      timer = setTimeout(async () => {
        if (!current()) return;
        pendingPreview = new AbortController();
        try {
          const result = await ctx.api("/products/" + productId + "/preview",
            { method: "POST", body: { template: draft.template, schema: draft.schema }, signal: pendingPreview.signal });
          if (!current() || version !== previewVersion) return;
          bubble.className = "preview-bubble"; bubble.textContent = result.text;
          note.textContent = result.real ? "Подставлены реальные свободные данные этого товара. Просмотр не списывает их со склада."
            : "На складе ещё нет данных — показан пример. После загрузки здесь появятся данные вашего товара.";
        } catch (error) {
          if (!current() || version !== previewVersion || error.name === "AbortError") return;
          bubble.className = "preview-bubble error"; bubble.textContent = error.message;
          note.textContent = "Проверьте текст и поля выдачи.";
        }
      }, 350);
    }
    names.addEventListener("input", schemaChanged); format.addEventListener("change", schemaChanged);
    text.addEventListener("input", editText);
    const form = el("section", { class: "panel" },
      field("Сообщение покупателю", text, "Напишите благодарность и инструкцию. В нужные места вставьте поля кнопками ниже: бот заменит их данными товара."),
      counter, tokens,
      el("p", { class: "hint", text: "Для одного ключа достаточно {payload}. Для аккаунтов можно задать отдельные поля ниже. Добавьте {payload} или хотя бы одно своё поле. Обычные скобки: {{ и }}. Итоговое сообщение — до 3500 символов." }),
      el("hr"), el("h2", { text: "Свои поля данных" }),
      field("Имена через запятую", names, "Например: email,password,email_password. Пустое поле — вся строка через {payload}."),
      field("Как разделены значения в одной строке", format, "Для login:password выберите двоеточие. Для одного поля разделитель не нужен в файле."),
      el("p", { class: "callout", text: "Поля можно менять только при пустом складе или после очистки ссылки. Сначала сохраните поля и текст выдачи, затем загрузите данные в новом формате." }));
    content.append(el("div", { class: "editor-grid" }, form,
      el("aside", { class: "preview-panel" }, el("div", { class: "preview-label", text: "Так увидит покупатель" }), bubble, note)));
    counter.textContent = Array.from(text.value).length + " / 3500 символов";
    chips(); schedule();
  }
  main.replaceChildren(el("div", { class: "breadcrumb" }, button("Товары", ctx.catalog, "quiet", "back"), icon("right"), "Карточка товара"),
    el("div", { class: "page-head product-head" }, el("div", {}, title, subtitle),
      el("div", { class: "head-actions" }, button("Обновить", () => ctx.open(productId), "secondary", "refresh"), archive)), tabs, content, errors, saveBar);
  header(); await showTab("settings"); notify();
  return { isDirty, dispose() { clearTimeout(timer); pendingPreview?.abort(); } };
}
