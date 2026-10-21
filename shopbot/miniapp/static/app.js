import { api, configureAuth } from "./api.js";
import { el, icon, button, badge, confirm, dialog, empty, loading, busy, toast, number } from "./ui.js";
import { renderCatalog, createProductDialog, productRow } from "./catalog.js";
import { renderEditor } from "./editor.js";
import { renderOrders, renderOrder } from "./orders.js";
import { renderMessages, renderChat } from "./messages.js";
import { ChatListCache } from "./chat-list-cache.js";
import { renderAutomation } from "./autoreplies.js";
import { renderAccounting } from "./accounting.js";
import { renderListing } from "./promotions.js";
import { renderShops, renderShopSettings, renderShopFinances, renderShopProfile, renderMembers, connectDialog, shopShortcuts } from "./shops.js";

// Signal successful JavaScript module loading before any Telegram API / database requests.
window.dispatchEvent(new Event("vendora:module-ready"));
const telegram = window.Telegram?.WebApp;
const root = document.querySelector("#app");
// Invitation stays in memory and is accepted only by an explicit action in Mini App.
// Remove it from the fragment without changing Telegram's other launch parameters.
const launchUrl = new URL(window.location.href);
const launchHash = new URLSearchParams(launchUrl.hash.slice(1));
const invitation = launchHash.get("invite") || "";
const linkedShop = launchHash.get("shop") || "";
const linkedChat = launchHash.get("chat") || "";
const linkedMessages = launchHash.get("view") === "messages" && !linkedChat;
const chatLink = /^[1-9]\d{0,15}$/.test(linkedShop) && Number.isSafeInteger(Number(linkedShop))
  && (linkedMessages || /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/i.test(linkedChat))
  ? {shop:Number(linkedShop),chat:linkedMessages ? null : linkedChat.toLowerCase()} : null;
if (["invite","shop","chat","view"].some(key => launchHash.has(key))) {
  ["invite","shop","chat","view"].forEach(key => launchHash.delete(key));
  launchUrl.hash = launchHash.toString();
  window.history.replaceState(null, "", launchUrl.pathname + launchUrl.search + launchUrl.hash);
}
const state = { session: null, shop: null, view: "overview", product: null, version: 0, controller: null, navigating: false, switchingShop: false, shopsReturn: null,
  chatList: new ChatListCache(), invitation: /^[A-Za-z0-9_-]{43}$/.test(invitation) ? invitation : "" };
function syncSafeArea() {
  const insets = telegram?.contentSafeAreaInset;
  if (insets) {
    document.documentElement.style.setProperty("--content-top", (insets.top || 0) + "px");
    document.documentElement.style.setProperty("--content-bottom", (insets.bottom || 0) + "px");
  }
}
syncSafeArea();
telegram?.onEvent?.("contentSafeAreaChanged", syncSafeArea);
telegram?.ready?.(); telegram?.expand?.();

function brand() {
  return el("div", { class: "brand" }, el("img", { src: "/assets/icon.svg", alt: "" }),
    el("div", {}, "Vendora", el("small", { text: "Автоматизация продаж" })));
}
function authScreen(message = "Управляйте магазином внутри Telegram: товары, склад и выдача в одном месте.") {
  state.chatList.clear();
  state.version++; state.session = null; state.controller?.dispose?.(); state.controller = null;
  document.querySelectorAll("dialog").forEach(node => node.close());
  root.replaceChildren(el("div", { class: "auth-screen" }, brand(),
    el("img", { class: "auth-art", src: "/assets/vendora-robot.png", alt: "", width: 150, height: 150, decoding: "async" }),
    empty("Откройте панель в Telegram", message, null, "chat")));
  telegram?.BackButton?.hide?.(); telegram?.disableClosingConfirmation?.();
}
window.addEventListener("vendora:authlost", () => authScreen("Сессия истекла. Закройте панель и откройте её снова через меню бота."));
async function mayLeave() {
  if (state.controller?.isBusy?.()) { toast("Дождитесь отправки сообщения."); return false; }
  if (!state.controller?.isDirty?.()) return true;
  return confirm("Выйти без сохранения?", "Изменения ещё не сохранены.", "Выйти");
}
async function navigate(view, product = null, force = false) {
  if (state.navigating || (state.switchingShop && !force) || !state.session) return;
  if (view === "promotions") view = "finances";
  state.navigating = true;
  try {
    if (!force && !(await mayLeave())) return;
    if (view === "shops" && state.view !== "shops") {
      state.shopsReturn = state.shop ? { view: state.view, product: state.product, shopId: state.shop.id } : null;
    }
    document.querySelectorAll("dialog").forEach(node => node.close());
    state.controller?.dispose?.();
    if (!state.shop && view !== "shops") view = "shops";
    state.view = view; state.product = product; state.version++; state.controller = null;
    telegram?.disableClosingConfirmation?.();
    const ctx = context(state.version);
    const main = shell(ctx);
    main.replaceChildren(loading());
    try {
      if (view === "catalog") await renderCatalog(main, ctx);
      else if (view === "product") {
        const controller = await renderEditor(main, ctx, product);
        if (ctx.current()) state.controller = controller; else controller?.dispose?.();
      }
      else if (["shops", "settings", "profile", "finances", "accounting", "members", "orders", "order", "listing", "messages", "chat", "autoreplies", "templates"].includes(view)) {
        const renderers = { shops: renderShops, settings: renderShopSettings, profile: renderShopProfile,
          finances: renderShopFinances, accounting: renderAccounting, members: renderMembers,
          orders: renderOrders, order: renderOrder, listing: renderListing,
          messages: renderMessages, chat: renderChat,
          autoreplies: (node, context, product) => renderAutomation(node, context, "rules", product),
          templates: (node, context) => renderAutomation(node, context, "templates") };
        const controller = await renderers[view](main, ctx, product);
        if (ctx.current()) state.controller = controller; else controller?.dispose?.();
      }
      else await overview(main, ctx);
    } catch (error) {
      if (ctx.current()) main.replaceChildren(empty("Не удалось открыть раздел", error.message,
        button("Повторить", () => navigate(view, product, true), "secondary", "refresh"), "alert"));
    }
  } finally { state.navigating = false; }
}
async function refreshSession() {
  const session = await api("/session");
  state.session = session;
  if (state.shop) state.shop = session.shops.find(row => row.id === state.shop.id) || null;
  if (!state.shop?.enabled) state.chatList.clear();
  return session;
}
async function selectShop(shop, view = "overview") {
  if (state.switchingShop || state.navigating || !state.session) return;
  state.switchingShop = true;
  try {
    if (!(await mayLeave())) return;
    if (shop.enabled) await api("/shops/" + shop.id + "/select", { method: "POST" });
    state.chatList.clear();
    state.shop = shop;
    await navigate(view, null, true);
  } finally { state.switchingShop = false; }
}
function context(version) {
  const shop = state.shop;
  return {
    shop, chatList: state.chatList, get session() { return state.session; },
    current: () => state.version === version && Boolean(state.session),
    api: (path, options) => {
      if (!shop) throw new Error("Сначала выберите магазин.");
      return api("/shops/" + shop.id + path, options);
    },
    refreshSession, selectShop,
    get invitation() { return state.invitation; },
    invitationConsumed: () => { state.invitation = ""; },
    async connected(id) {
      const session = await refreshSession();
      const row = session.shops.find(item => item.id === id);
      if (row) await selectShop(row, "settings"); else await navigate("shops", null, true);
    },
    async shopsChanged() { await refreshSession(); await navigate("shops", null, true); },
    reload: () => navigate(state.view, state.product, true),
    shops: () => navigate("shops"), settings: () => navigate("settings"),
    profile: () => navigate("profile"), finances: () => navigate("finances"), accounting: () => navigate("accounting"), members: () => navigate("members"),
    orders: () => navigate("orders"), order: id => navigate("order", id),
    messages: () => navigate("messages"), chat: id => navigate("chat", id),
    autoreplies: (id = null) => navigate("autoreplies", typeof id === "number" ? id : null),
    templates: () => navigate("templates"),
    lot: id => navigate("listing", id),
    catalog: () => navigate("catalog"), open: id => navigate("product", id),
    overview: () => navigate("overview"), archiveDone: () => navigate("catalog", null, true),
    create: () => createProductDialog(context(state.version)),
    connect: () => connectDialog(context(state.version)),
    changed(dirty) {
      if (dirty) telegram?.enableClosingConfirmation?.(); else telegram?.disableClosingConfirmation?.();
    },
  };
}
function nav(view, label, glyph, mobile = false) {
  const parent = {product:"catalog",listing:"catalog",order:"orders",members:"settings",chat:"messages",autoreplies:"messages",templates:"messages"}[state.view]
    || (mobile && ["profile","finances","accounting"].includes(state.view) ? "overview" : null);
  const active = state.view === view || parent === view;
  return el("button", { type: "button", disabled: !state.shop?.enabled && view !== "shops" && !(view === "settings" && state.shop), class: "nav-item " + (active ? "active" : ""), "aria-current": active ? "page" : null,
    onclick: () => navigate(view) }, icon(glyph), label);
}
function syncBackButton() {
  const canReturnFromShops = state.view === "shops" && state.shop && state.shopsReturn?.shopId === state.shop.id;
  const canGoBack = ["product", "listing", "order", "members", "profile", "finances", "accounting"].includes(state.view)
    || state.view === "chat" || canReturnFromShops || document.querySelector("dialog[open]");
  if (state.session && canGoBack) telegram?.BackButton?.show?.(); else telegram?.BackButton?.hide?.();
}
function shell(ctx) {
  const name = state.session.user.name;
  const top = el("header", { class: "topbar" },
    el("button", { type: "button", class: "shop-picker", onclick: pickShop, "aria-label": "Выбрать магазин", "aria-haspopup": "dialog", "aria-expanded": "false" },
      el("span", { class: "shop-icon" }, icon("shop")),
      el("span", {}, el("span", { class: "topbar-label", text: "Ваш магазин" }),
        el("strong", { text: ctx.shop?.name || "Магазин не подключён" })), icon("down")));
  const main = el("main", { id: "main" });
  const sidebar = el("aside", { class: "sidebar" }, brand(),
    el("p", { class: "sidebar-caption", text: "УПРАВЛЕНИЕ МАГАЗИНОМ" }),
    el("nav", { class: "nav-list", "aria-label": "Основное меню" },
      nav("overview", "Обзор магазина", "grid"), nav("catalog", "Товары и склад", "box"),
      nav("orders", "Сделки", "file"), nav("messages", "Сообщения", "chat"),
      nav("finances", "Продвижение", "trend"),
      state.shop?.role === "owner" ? nav("accounting", "Финансовый учёт", "wallet") : null,
      state.shop?.role === "owner" ? nav("profile", "Баланс и отзывы", "star") : null,
      nav("settings", "Настройки магазина", "settings"), nav("shops", "Магазины", "shop")),
    el("div", { class: "sidebar-foot" }, el("span", { class: "avatar", text: name.slice(0, 1).toUpperCase() }),
      el("div", {}, el("div", { class: "user-name", text: name }), "Личный кабинет")));
  root.replaceChildren(el("div", { class: "app-shell" }, sidebar, el("div", { class: "workspace" }, top, main),
    el("nav", { class: "bottom-nav", "aria-label": "Основное меню" }, nav("overview", "Обзор", "grid", true), nav("catalog", "Товары", "box", true), nav("orders", "Сделки", "file", true), nav("messages", "Сообщения", "chat", true), nav("settings", "Настройки", "settings", true))));
  syncBackButton();
  window.scrollTo({ top: 0, behavior: "instant" });
  return main;
}
telegram?.BackButton?.onClick?.(() => {
  const popup = document.querySelector("dialog[open]");
  if (popup?.dataset.pending === "true") { toast("Дождитесь завершения запроса."); return; }
  if (popup) { popup.close(); syncBackButton(); }
  else if (state.controller?.back?.()) return;
  else if (state.view === "shops" && state.shop && state.shopsReturn?.shopId === state.shop.id) {
    navigate(state.shopsReturn.view, state.shopsReturn.product);
  } else navigate(({product:"catalog",listing:"catalog",order:"orders",members:"settings",profile:"overview",finances:"overview",accounting:"overview",chat:"messages"})[state.view] || "overview");
});
async function pickShop(event) {
  if (state.navigating || state.switchingShop || !state.session) return;
  const trigger = event.currentTarget;
  const version = state.version;
  await busy(trigger, async () => {
    const session = await refreshSession();
    if (state.version !== version || !state.session) return;
    const list = el("div", { class: "shop-options" });
    const popup = dialog("Выберите магазин", list,
      [button("Все магазины", () => { popup.close(); navigate("shops"); }, "secondary", "shop")]);
    popup.node.setAttribute("aria-label", "Выберите магазин");
    syncBackButton();
    trigger.setAttribute("aria-expanded", "true");
    popup.node.addEventListener("close", () => {
      trigger.setAttribute("aria-expanded", "false"); syncBackButton();
    }, { once: true });
    for (const shop of session.shops) {
      const selected = shop.id === state.shop?.id;
      const option = el("button", {
        type: "button", class: "shop-option" + (selected ? " active" : ""),
        "aria-pressed": selected,
        onclick: async () => {
          popup.close();
          if (selected && shop.enabled) return;
          const view = shop.enabled && (["overview", "catalog", "orders", "settings", "messages", "finances"].includes(state.view)
            || (shop.role === "owner" && ["profile", "accounting"].includes(state.view)))
            ? state.view : shop.enabled ? (state.view === "chat" ? "messages" : "overview") : "settings";
          await busy(trigger, () => selectShop(shop, view));
        },
      }, icon("shop"), el("span", {}, el("strong", { text: shop.name }),
        el("small", { text: (shop.role === "owner" ? "Владелец" : "Управляющий") + " · " +
          (shop.enabled ? (selected ? "Выбран" : "Подключён") : "Отключён · Настройки") })),
        icon(selected ? "check" : "right"));
      list.append(option);
    }
    if (!session.shops.length) list.append(empty("Нет доступных магазинов",
      "Подключите магазин или примите приглашение в разделе «Магазины».", null, "shop"));
  });
}
async function overview(main, ctx) {
  const [data, catalog] = await Promise.all([ctx.api("/overview"), ctx.api("/products")]);
  if (!ctx.current()) return;
  const stats = el("div", { class: "stats" });
  for (const [title, value, hint, glyph] of [
    ["Товаров", data.products, "в вашем каталоге", "box"],
    ["На складе", data.available, "свободных единиц", "key"],
    ["Ожидают выдачи", data.waiting, "среди обнаруженных сделок", "bell"],
  ]) stats.append(el("div", { class: "stat" }, el("div", { class: "stat-top" }, title, icon(glyph)),
    el("strong", { text: number(value) }), el("small", { text: hint })));
  const pauseButton = button(data.paused ? "Возобновить выдачу" : "Приостановить", () => busy(pauseButton, async () => {
    const accepted = await confirm(data.paused ? "Возобновить выдачу?" : "Приостановить выдачу?",
      data.paused ? "Бот продолжит обрабатывать оплаченные покупки магазина «" + ctx.shop.name + "»." : "Новые выдачи магазина «" + ctx.shop.name + "» будут ожидать возобновления. Уже отправленные данные сохранятся.",
      data.paused ? "Возобновить" : "Приостановить");
    if (!accepted) return;
    await ctx.api("/pause", { method: "POST", body: { paused: !data.paused } });
    if (ctx.current()) await navigate("overview", null, true);
  }), "secondary", data.paused ? "play" : "pause");
  const automation = el("section", { class: "panel status-panel" + (data.paused ? " paused" : "") }, el("span", { class: "status-orb" }, icon(data.paused ? "pause" : "check")),
    el("div", { class: "status-copy" }, el("h2", { text: data.paused ? "Автовыдача на паузе" : "Автовыдача включена" }),
      el("p", { text: data.paused ? "Вы можете продолжать управлять товарами и складом." : "Настроенные товары выдаются после оплаченной покупки." })), pauseButton);
  const low = catalog.products.filter(item => item.kind === "account" && item.available <= item.low_stock);
  const notice = el("section", { class: "panel" }, el("div", { class: "panel-title" },
    el("div", {}, el("h2", { text: "Требуют внимания" }), el("p", { text: "Товары, которые пора пополнить" })), badge(String(low.length), low.length ? "warn" : "good")));
  if (low.length) {
    const list = el("div", { class: "product-list" });
    low.slice(0, 5).forEach(item => list.append(productRow(item, ctx)));
    notice.append(list);
  } else notice.append(el("p", { class: "hint", text: catalog.products.length ? "Остатки товаров выше настроенных порогов." : "Создайте товар и загрузите данные, чтобы начать работу." }));
  const connection = el("section", { class: "panel" }, el("div", { class: "panel-title" },
    el("h2", { text: "Подключение Playerok" }), badge(data.last_error ? "Требует проверки" : data.last_poll === "Ещё не было" ? "Ожидаем проверку" : "Проверка выполнена", data.last_error ? "warn" : "")),
    el("p", { class: "hint", text: "Последний успешный опрос: " + data.last_poll }),
    data.last_error ? el("p", { class: "callout warn", text: "Ошибка подключения: " + data.last_error + ". Откройте настройки магазина, чтобы проверить или обновить сессию." }):null, button("Настройки подключения", ctx.settings, "secondary", "settings"));
  const hero = el("section", { class: "overview-hero" },
    el("div", { class: "hero-copy" },
      el("div", { class: "eyebrow" }, el("span", { class: "dot" }), "ОБЗОР МАГАЗИНА"),
      el("h1", {}, "Ваш магазин.", el("span", { text: "Под контролем." })),
      el("p", { text: "Товары, остатки и выдача — в одном месте." }),
      el("div", { class: "hero-actions" }, button("Новый товар", ctx.create, "primary", "plus"),
        button("Каталог", ctx.catalog, "secondary", "box"))),
    el("div", { class: "hero-art", "aria-hidden": "true" },
      el("img", { src: "/assets/vendora-robot.png", alt: "", width: 208, height: 208, decoding: "async" })));
  main.replaceChildren(hero, shopShortcuts(ctx), stats, automation, notice, connection);
}
async function start() {
  const initData = telegram?.initData || "";
  if (!initData) { authScreen(); return; }
  configureAuth(initData);
  try {
    state.session = await api("/session");
    state.shop = state.session.shops.find(shop => shop.id === state.session.selected_shop && shop.enabled)
      || state.session.shops.find(shop => shop.enabled) || null;
    if (chatLink && !state.invitation) {
      // A notification link chooses a destination, never grants access to a shop.
      const shop = state.session.shops.find(row => row.id === chatLink.shop && row.enabled);
      if (!shop) {
        await navigate("shops", null, true);
        toast("Магазин из уведомления недоступен или доступ отозван.", "error");
        return;
      }
      try {
        await api("/shops/" + shop.id + "/select", {method:"POST"});
      } catch (error) {
        await navigate("shops", null, true);
        toast(error.message, "error");
        return;
      }
      state.shop = shop;
      await navigate(chatLink.chat ? "chat" : "messages", chatLink.chat, true);
      return;
    }
    await navigate(state.invitation ? "shops" : "overview", null, true);
  } catch (error) {
    if (state.session) return;
    authScreen(error.message);
  }
}
start();
