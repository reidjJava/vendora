import { el, icon, button, field, badge, confirm, loading, busy, toast, number } from "./ui.js";
import { renderStock, renderLink } from "./stock.js";
import { bindDialog, renderListing } from "./promotions.js";
import { renderBonuses } from "./bonuses.js";
import { renderProductCosts } from "./product-costs.js";

function config(product) {
  return { name: product.name, enabled: product.enabled, low_stock: product.low_stock,
    template: product.template, schema: structuredClone(product.schema),
    republication_mode: product.republication_mode || "free" };
}
export async function renderEditor(main, ctx, productId) {
  let base = await ctx.api("/products/" + productId);
  if (!ctx.current()) return null;
  let draft = config(base), tab = "home", tabVersion = 0, sub = null, saving = false;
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
  const sectionNav = el("div", { class: "product-section-nav", hidden: true });
  const saveBar = el("div", { class: "save-bar" }, saveState, save);
  const archive = button("Удалить товар", () => busy(archive, async () => {
    if (saving || sub?.isBusy?.()) {toast("Дождитесь завершения сохранения");return;}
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
    saveState.textContent = saving ? "Сохраняем…" : "Есть несохранённые изменения";
    saveBar.hidden = !configDirty() && !saving;
  }
  function header() {
    title.textContent = base.name;
    subtitle.replaceChildren(badge(base.kind === "link" ? "Программа / ссылка" : "Аккаунты и ключи"),
      badge(base.enabled ? "Автовыдача включена" : "Выдача на паузе", base.enabled ? "good" : ""));
    if (tab === "home") renderHome();
  }
  const sectionTitles = {
    home: "Обзор товара", automation: "Автовыдача", stock: "Данные для выдачи",
    delivery: "Сообщение покупателю", promotion: "Продвижение",
    bonus: "Подарки покупателям", costs: "Себестоимость", settings: "Дополнительно"
  };
  function actionCard(key, glyph, titleText, detail, stateText = "", kind = "") {
    return el("button", {type:"button",class:"product-action",onclick:()=>void showTab(key)},
      el("span",{class:"product-action-icon " + kind},icon(glyph)),
      el("span",{class:"product-action-copy"},
        el("strong",{text:titleText}),el("small",{text:detail})),
      stateText ? badge(stateText,kind === "success" ? "good" : "") : null,
      icon("right"));
  }
  function renderHome() {
    const hasData = base.kind === "link" ? Boolean(base.download_payload) : base.available > 0;
    const linked = (base.listings || []).filter(row=>row.enabled).length;
    const working = base.enabled && hasData && linked > 0;
    const summary = el("section",{class:"product-health"},
      el("div",{class:"product-health-title"},
        el("div",{},el("small",{text:"ГОТОВНОСТЬ К ПРОДАЖАМ"}),
          el("h2",{text:working ? "Товар готов к продажам" : "Проверьте настройки товара"})),
        badge(working ? "Готов" : "Внимание", working ? "good" : "warn")),
      el("div",{class:"product-checks"},
        statusLine(base.enabled, "Автовыдача включена", "Автовыдача выключена"),
        statusLine(hasData, base.kind === "link" ? "Ссылка для выдачи добавлена" : "Есть свободные товары",
          base.kind === "link" ? "Добавьте ссылку для покупателей" : "Пополните основной склад"),
        statusLine(linked > 0, "Лот Playerok привязан", "Привяжите лот Playerok")));
    const actions=el("div",{class:"product-actions"},
      actionCard("stock",base.kind==="link"?"link":"key",
        base.kind==="link"?"Ссылка для выдачи":"Основной склад",
        base.kind==="link"
          ? (hasData?"Ссылка сохранена · Открыть и изменить":"Ссылка отсутствует · Добавить для покупателей")
          : (hasData ? "Свободных единиц: "+number(base.available)+" · Пополнить или проверить"
            : "Склад пуст · Пополнить для запуска автовыдачи"),
        hasData?"":"Нужно заполнить"),
      actionCard("automation", "box", "Автовыдача",
        base.kind==="link" ? (hasData ? "Ссылка настроена · Текст покупателю" : "Добавьте ссылку для покупателей")
          : (number(base.available)+" шт. на складе · Текст покупателю"),
        base.enabled ? "Включена" : "Пауза",base.enabled?"success":""),
      actionCard("promotion","trend","Продвижение","Перевыставление, Premium и автоподнятие",
        (base.listings||[]).some(row=>row.enabled&&row.bump_enabled)?"Активно":""),
      actionCard("bonus","gift","Подарки покупателям",
        "Настройки бонусов и отдельный склад",number(base.bonus_available||0)+" шт."),
      el("button", {type:"button", class:"product-action", onclick:() => ctx.autoreplies(productId)},
        el("span", {class:"product-action-icon"}, icon("chat")),
        el("span", {class:"product-action-copy"}, el("strong", {text:"Автоматизация сообщений"}),
          el("small", {text:"Автоответы для этого товара и общие правила"})), icon("right")),
      ctx.shop?.role==="owner" ? actionCard("costs","wallet","Себестоимость",
        "Цена за единицу и закупочные партии") : null,
      actionCard("settings","settings","Дополнительно",
        "Название, уведомления и управление товаром"));
    content.replaceChildren(summary,
      el("p",{class:"product-section-label",text:"УПРАВЛЕНИЕ ТОВАРОМ"}),actions);
  }
  function statusLine(ok,yes,no){
    return el("div",{class:"product-check " + (ok?"ready":"needs-action")},
      icon(ok?"check":"alert"),el("span",{text:ok?yes:no}));
  }
  function renderAutomation(current){
    const enabled=el("input",{type:"checkbox",class:"switch",checked:draft.enabled,
      "aria-label":"Включить автовыдачу товара"});
    enabled.addEventListener("change",()=>{draft.enabled=enabled.checked;notify();});
    content.append(
      el("section",{class:"panel product-compact-panel"},
        el("div",{class:"switch-row"},el("div",{},
          el("h2",{text:"Автоматическая выдача"}),
          el("p",{text:"После оплаты бот отправит покупателю подготовленные данные."})),enabled),
        el("p",{class:"hint",text:"Если автовыдача приостановлена для всего магазина, эта настройка её не возобновит."})),
      el("div",{class:"product-actions"},
        actionCard("stock",base.kind==="link"?"link":"key",
          base.kind==="link"?"Ссылка и данные":"Основной склад",
          base.kind==="link" ? (base.download_payload?"Ссылка добавлена":"Ссылка пока не добавлена")
            : number(base.available)+" шт. доступно для выдачи"),
        actionCard("delivery","file","Сообщение покупателю",
          "Настройте шаблон и проверьте, что получит клиент")));
  }
  async function showTab(key) {
    if (key === tab && content.childNodes.length) return;
    if (saving || sub?.isBusy?.()) {toast("Дождитесь завершения сохранения");return;}
    if ((sub?.isDirty?.() || listingDirty()) &&
      !(await confirm("Перейти без сохранения?",
        "Несохранённые настройки товара будут потеряны.", "Перейти"))) return;
    sub?.dispose?.();sub=null;listingControllers.clear();clearTimeout(timer);pendingPreview?.abort();previewVersion++;
    tab=key;const version=++tabVersion;
    const current=()=>ctx.current()&&tabVersion===version;
    errors.textContent="";content.replaceChildren();notify();
    sectionNav.hidden=key==="home";
    sectionNav.replaceChildren();
    if(key!=="home"){
      const parent=key==="stock"||key==="delivery"?"automation":"home";
      sectionNav.append(button(parent==="home"?"К товару":"К автовыдаче",()=>void showTab(parent),"quiet","back"),
        el("h2",{text:sectionTitles[key]||"Настройки"}));
    }
    if(key==="home")renderHome();
    else if(key==="automation")renderAutomation(current);
    else if(key==="settings")renderSettings(current);
    else if(key==="promotion")renderPromotions(current);
    else if(key==="delivery")renderDelivery(current);
    else if(key==="costs" && ctx.shop?.role==="owner"){
      content.replaceChildren(loading());
      const control=await renderProductCosts(content,ctx,base,current,notify);
      if(current()){sub=control;notify();}else control?.dispose?.();
    }
    else if(key==="bonus"){
      content.replaceChildren(loading());
      sub=await renderBonuses(content,ctx,productId,current,notify,available=>{
        base.bonus_available=available;header();
      });notify();
    } else if(base.kind==="link"){
      sub=renderLink(content,ctx,productId,()=>base,result=>{
        base=result;header();
      },configDirty,notify);
    } else{
      content.replaceChildren(loading());
      const control=await renderStock(content,ctx,productId,()=>base,count=>{
        base.available=count;header();
      },current,()=>showTab("bonus"),notify);
      if(current()){sub=control;notify();}else control?.dispose?.();
    }
  }
  function renderSettings(current) {
    const name = el("input", { type: "text", value: draft.name, maxLength: 100, required: true });
    name.addEventListener("input", () => { draft.name = name.value; notify(); });
    const threshold = el("input", { type: "number", value: draft.low_stock, min: 0, max: 1000, step: 1 });
    threshold.addEventListener("input", () => { draft.low_stock = threshold.value === "" ? null : Number(threshold.value); notify(); });
    const settings = el("section", { class: "panel" },
      field("Название товара", name, "Название в вашем каталоге. На Playerok оно не изменится."));
    if (base.kind === "account") settings.append(field("Предупредить о низком остатке", threshold,
      "Уведомление придёт в Telegram, когда доступный остаток достигнет этого количества. От 0 до 1000."));
    content.append(settings,
      el("section",{class:"panel product-danger-panel"},
        el("h2",{text:"Удаление товара"}),
        el("p",{class:"hint",text:"Удаление необратимо. История сделок останется доступна."}),archive));
  }
  function renderPromotions(current) {
    const canPromote = ctx.shop?.role === "owner" || !Array.isArray(ctx.shop?.permissions)
      || ctx.shop.permissions.includes("promotions");
    const mode = el("select", { "aria-label": "Как перевыставлять товар после продажи", disabled: !canPromote },
      el("option", { value: "free", text: "Бесплатно" }),
      el("option", { value: "premium", text: "С Premium" }));
    mode.value = draft.republication_mode;
    const note = el("p", { class: "hint" });
    function updateRepublication() {
      note.textContent = mode.value === "premium"
        ? "После продажи и успешной выдачи бот заново опубликует лот с Premium по текущему тарифу Playerok. Стоимость списывается с баланса Playerok. Перевыставление не ограничено дневным бюджетом поднятий."
        : "После продажи и успешной выдачи бот опубликует лот с обычным бесплатным тарифом. Если Playerok не предлагает бесплатную публикацию, бот сообщит об этом.";
    }
    mode.addEventListener("change", () => {
      draft.republication_mode = mode.value;
      updateRepublication(); notify();
    });
    updateRepublication();
    content.append(el("section", { class: "panel" },
      el("h2", { text: "Перевыставление после продажи" }),
      field("Как перевыставлять этот товар", mode,
        "Настройка действует на все лоты Playerok, привязанные к этому товару, пока есть данные для выдачи."),
      note,
      !canPromote ? el("p", { class: "hint", text: "Для изменения перевыставления нужно право «Продвижение»." }):null,
      el("p", { class: "hint", text: "Автоподнятие ниже работает отдельно: оно может оплачивать продвижение даже при бесплатном перевыставлении." })));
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
        if (current()) { base.listings = fresh.listings; listingControllers.clear(); content.replaceChildren(); renderPromotions(current); notify(); }
      });
    }, "secondary", "link"));
    content.append(listings);
  }
  function renderDelivery(current) {
    const text = el("textarea", { class: "mono template", value: draft.template, spellcheck: false,
      "aria-label": "Текст сообщения покупателю" });
    const counter = el("p", { class: "text-counter" });
    const previewState = el("span", { class: "hint delivery-preview-state", role: "status",
      "aria-live": "polite", text: "Проверяем…" });
    const tokens = el("div", { class: "token-row" });
    const bubble = el("div", { class: "preview-bubble", text: "Готовим пример…" });
    const note = el("p", { class: "preview-note" });
    const names = el("input", { type: "text", value: (draft.schema.fields || []).join(","), placeholder: "login,password" });
    const format = el("select", { "aria-label": "Формат данных" });
    for (const [value, label] of [["|", "Черта |"], [":", "Двоеточие :"], [";", "Точка с запятой ;"],
      [",", "Запятая ,"], ["\t", "Табуляция"], ["json", "JSON"]]) format.append(el("option", { value, text: label }));
    if (draft.schema.delimiter === "auto") format.append(el("option", { value: "auto", text: "Старый формат: : или |" }));
    format.value = draft.schema.format === "json" ? "json" : draft.schema.delimiter || "|";
    // Delivery schema changes are rejected by the backend while inventory exists.
    // Disable only the schema inputs; editing the buyer message stays available.
    const schemaLocked = base.kind === "account" ? base.available > 0 : Boolean(base.download_payload);
    names.disabled = schemaLocked;
    format.disabled = schemaLocked;
    const schemaHint = schemaLocked
      ? "Формат уже используемых данных менять нельзя. " +
        (base.kind === "account"
          ? "Для изменения полей сначала освободите или очистите основной склад."
          : "Для изменения полей сначала удалите сохранённую ссылку.")
      : "Изменить формат можно только при пустом основном складе или после удаления ссылки.";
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
      previewState.textContent = "Проверяем…";
      previewState.classList.remove("form-error");
      bubble.className = "preview-bubble";
      bubble.textContent = "Готовим пример…";
      note.hidden = true;
      timer = setTimeout(async () => {
        if (!current()) return;
        pendingPreview = new AbortController();
        try {
          const result = await ctx.api("/products/" + productId + "/preview",
            { method: "POST", body: { template: draft.template, schema: draft.schema }, signal: pendingPreview.signal });
          if (!current() || version !== previewVersion) return;
          bubble.className = "preview-bubble"; bubble.textContent = result.text;
          previewState.textContent = "Пример готов";
          note.hidden = Boolean(result.real);
          note.textContent = result.real ? ""
            : "На складе ещё нет данных — показан пример. После загрузки здесь появятся данные вашего товара.";
        } catch (error) {
          if (!current() || version !== previewVersion || error.name === "AbortError") return;
          bubble.className = "preview-bubble error"; bubble.textContent = error.message;
          previewState.textContent = "Ошибка в настройках";
          previewState.classList.add("form-error");
          previewDetails.open = true;
          note.hidden = false;
          note.textContent = "Проверьте текст и поля выдачи.";
        }
      }, 350);
    }
    names.addEventListener("input", schemaChanged); format.addEventListener("change", schemaChanged);
    text.addEventListener("input", editText);
    const advanced = el("details", { class: "product-accordion product-form-advanced",
        open: Boolean((draft.schema.fields || []).length) },
      el("summary", {}, el("strong", { text: "Поля аккаунта и формат данных" }),
        el("span", { class: "hint", text: "Необязательно · для сложных выдач" })),
      el("div", { class: "product-accordion-body" },
        field("Имена полей через запятую", names, "Например: email,password. Если поля не заданы, используйте {payload}."),
        field("Разделитель значений", format, "Для login:password выберите двоеточие."),
        el("p", { class: schemaLocked ? "callout" : "hint", text: schemaHint })));
    const form = el("section", { class: "panel" },
      field("Текст сообщения", text, "Этот текст покупатель получит вместе с товаром. Длинная выдача автоматически отправляется несколькими сообщениями."),
      counter, tokens,
      el("p", { class: "hint", text: "Для обычной ссылки или ключа достаточно {payload}." }),
      advanced);
    const previewDetails = el("details", { class: "product-accordion preview-accordion" },
      el("summary", {}, el("strong", { text: "Посмотреть сообщение покупателя" }),
        previewState),
      el("div", { class: "preview-panel" }, bubble, note));
    content.append(el("div", { class: "editor-grid" }, form, previewDetails));
    counter.textContent = Array.from(text.value).length + " / 3500 символов";
    chips(); schedule();
  }
  main.replaceChildren(el("div", { class: "breadcrumb" }, button("Товары", ctx.catalog, "quiet", "back"), icon("right"), "Карточка товара"),
    el("div", { class: "page-head product-head" }, el("div", {}, title, subtitle)),
    sectionNav, content, errors, saveBar);
  header(); await showTab("home"); notify();
  return {
    isDirty,
    isBusy:()=>saving||Boolean(sub?.isBusy?.()),
    back() {
      if (tab === "home") return false;
      void showTab(tab === "stock" || tab === "delivery" ? "automation" : "home");
      return true;
    },
    dispose() { sub?.dispose?.(); clearTimeout(timer); pendingPreview?.abort(); }
  };
}
