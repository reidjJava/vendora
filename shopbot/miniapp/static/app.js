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
  chatList: new ChatListCache(), orderOriginChat: null,
  invitation: /^[A-Za-z0-9_-]{43}$/.test(invitation) ? invitation : "" };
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
  // A modal can own an in-flight mutation even when its parent view has no controller.
  // Do not close that modal and make a successfully created product invisible.
  if (document.querySelector('dialog[open][data-pending="true"]')) {
    toast("Дождитесь завершения операции.");
    return false;
  }
  if (state.controller?.isBusy?.()) { toast("Дождитесь завершения операции."); return false; }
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
    if (view === "order") {
      if (state.view === "chat" && state.product && state.shop) {
        state.orderOriginChat = { chatId: state.product, shopId: state.shop.id };
      } else if (!(state.view === "order" && state.product === product)) {
        state.orderOriginChat = null;
      }
    } else {
      state.orderOriginChat = null;
    }
    state.view = view; state.product = product; state.version++; state.controller = null;
    telegram?.disableClosingConfirmation?.();
    const ctx = context(state.version);
    const main = shell(ctx);
    main.replaceChildren(loading());
    try {
      if (view === "catalog") {
        const controller = await renderCatalog(main, ctx);
        if (ctx.current()) state.controller = controller; else controller?.dispose?.();
      }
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
    get orderBackLabel() {
      return state.view === "order" && state.orderOriginChat?.shopId === shop?.id
        ? "К переписке" : "Сделки";
    },
    orderBack: () => {
      const origin = state.orderOriginChat;
      return state.view === "order" && origin?.shopId === shop?.id
        ? navigate("chat", origin.chatId) : navigate("orders");
    },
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
  } else if (state.view === "order" && state.orderOriginChat?.shopId === state.shop?.id) {
    navigate("chat", state.orderOriginChat.chatId);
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

  const low = catalog.products.filter(item => item.kind === "account" && item.available <= item.low_stock);
  const hasConnectionError = Boolean(data.last_error);
  const needsCheck = !data.last_poll || data.last_poll === "Ещё не было";
  const paused = Boolean(data.paused);
  const healthText = hasConnectionError ? "Playerok требует проверки"
    : paused ? "Автовыдача на паузе"
    : needsCheck ? "Ожидаем проверку Playerok" : "Автовыдача включена";
  const healthDescription = hasConnectionError
    ? "Проверьте подключение магазина, чтобы не пропустить новые заказы."
    : paused ? "Автоматическая выдача приостановлена. Оплаченные заказы ожидают обработки."
    : needsCheck ? "Данные подключения ещё не проверены."
    : "Настроенные товары выдаются после оплаченной покупки.";

  const pauseButton = button(paused ? "Возобновить выдачу" : "Приостановить выдачу",
    () => busy(pauseButton, async () => {
      const accepted = await confirm(paused ? "Возобновить выдачу?" : "Приостановить выдачу?",
        paused ? "Бот продолжит обрабатывать оплаченные покупки магазина «" + ctx.shop.name + "»."
          : "Новые выдачи магазина «" + ctx.shop.name + "» будут ожидать возобновления. Уже отправленные данные сохранятся.",
        paused ? "Возобновить" : "Приостановить");
      if (!accepted) return;
      await ctx.api("/pause", { method: "POST", body: { paused: !paused } });
      if (ctx.current()) await navigate("overview", null, true);
    }), paused ? "primary" : "secondary small", paused ? "play" : "pause");

  const health = el("section", {
      class: "panel overview-health" + (hasConnectionError ? " has-error" : paused ? " paused" : ""),
      "aria-label": "Состояние магазина",
    },
    el("div", { class: "overview-health-heading" },
      el("span", { class: "status-orb" }, icon(hasConnectionError ? "alert" : paused ? "pause" : needsCheck ? "refresh" : "check")),
      el("div", { class: "status-copy" }, el("h2", { text: healthText }),
        el("p", { text: healthDescription })),
      button("Настройки", ctx.settings, "quiet small", "settings")),
    el("div", { class: "overview-connection" },
      el("span", { class: "overview-connection-indicator" + (hasConnectionError ? " offline" : needsCheck ? " pending" : "") }),
      el("span", { text: hasConnectionError ? "Есть ошибка подключения Playerok"
        : needsCheck ? "Playerok: ожидается проверка"
        : "Playerok: последняя проверка " + data.last_poll })),
    hasConnectionError ? el("p", { class: "callout warn", text: "Не удалось проверить подключение Playerok. Откройте настройки магазина и проверьте сессию." }) : null,
    paused ? pauseButton
      : el("details", { class: "overview-automation-control" },
        el("summary", {}, icon("settings"), "Управление автовыдачей"),
        el("div", { class: "overview-automation-action" },
          el("p", { class: "hint", text: "Приостановка остановит новые выдачи. Чтобы продолжить, потребуется включить их вручную." }),
          pauseButton)));

  const stats = el("section", { class: "overview-today", "aria-label": "Показатели за сегодня" },
    el("div", { class: "overview-section-heading" },
      el("h2", { text: "Сегодня" }),
      el("small", { text: "По UTC · данные обнаруженных сделок" })));
  const statsGrid = el("div", { class: "overview-stats-grid" });
  const money = cents => Number.isSafeInteger(cents)
    ? new Intl.NumberFormat("ru-RU", { style: "currency", currency: "RUB", maximumFractionDigits: 2 }).format(cents / 100)
    : "—";
  const metrics = [
    ["Новых заказов", Number.isSafeInteger(data.today_orders) ? data.today_orders : "—", "Заказы, созданные сегодня", "box", ctx.orders],
    ...(ctx.shop.role === "owner"
      ? [["Продажи после комиссии", "…",
        "По подтверждённым сделкам · предварительно", "wallet", ctx.accounting]]
      : []),
    ["Ожидают выдачи", data.waiting, "Нужна обработка заказов", "bell", ctx.orders],
    ["Требуют внимания", low.length, "Товары с низким остатком", "alert", ctx.catalog],
  ];
  let revenueValue = null;
  let revenueHint = null;
  for (const [title, value, hint, glyph, action] of metrics) {
    const metricValue = el("strong", { text: typeof value === "number" ? number(value) : value });
    const metricHint = el("small", { text: hint });
    if (title === "Продажи после комиссии") {
      revenueValue = metricValue;
      revenueHint = metricHint;
    }
    statsGrid.append(el("button", { type: "button", class: "overview-stat", onclick: action },
      el("div", { class: "overview-stat-top" }, el("span", { text: title }), icon(glyph)),
      metricValue, metricHint));
  }
  stats.append(statsGrid);

  let notice = null;
  if (low.length || !catalog.products.length) {
    notice = el("section", { class: "panel overview-alert" + (!low.length ? " is-empty" : "") },
      el("div", { class: "panel-title" },
        el("div", {},
          el("h2", { text: low.length ? "Пополните остатки" : "Добавьте первый товар" }),
          el("p", { text: low.length ? "Товары достигли настроенного порога остатка."
            : "Создайте товар, чтобы начать автоматическую выдачу." })),
        low.length ? badge(String(low.length), "warn") : null));
    if (low.length) {
      const list = el("div", { class: "product-list" });
      low.slice(0, 5).forEach(item => list.append(productRow(item, ctx)));
      notice.append(list);
      if (low.length > 5) notice.append(button("Все товары", ctx.catalog, "secondary small", "right"));
    } else notice.append(button("Добавить товар", ctx.create, "primary", "plus"));
  }

  const stock = el("section", { class: "panel overview-stock" },
    el("div", { class: "overview-section-heading" },
      el("h2", { text: "Товары и склад" }),
      el("span", { class: "overview-stock-icon" }, icon("box"))),
    el("div", { class: "overview-stock-metrics" },
      el("div", {}, el("strong", { text: number(data.products) }), el("span", { text: "товаров в каталоге" })),
      el("div", {}, el("strong", { text: number(data.available) }), el("span", { text: "свободных единиц" }))),
    el("div", { class: "overview-stock-actions" },
      button("Новый товар", ctx.create, "primary", "plus"),
      button("Каталог", ctx.catalog, "secondary", "box")));

  main.replaceChildren(...[health, stats, notice, stock, shopShortcuts(ctx)].filter(Boolean));
  if (revenueValue && Number.isSafeInteger(data.today_orders)) {
    // Finance reconciliation can be slow; keep the operational overview usable.
    void ctx.api("/overview/revenue").then(result => {
      if (ctx.current()) revenueValue.textContent = money(result.today_revenue_cents);
    }).catch(() => {
      if (ctx.current()) {
        revenueValue.textContent = "—";
        revenueHint.textContent = "Сумма временно недоступна";
      }
    });
  }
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
