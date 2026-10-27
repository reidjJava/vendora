import { el, icon, button, field, badge, empty, busy, toast, dialog, confirm, dateTime, loading } from "./ui.js";

const base = "/automation";
function shopLocalTime(timezone) {
  try {
    const values = Object.fromEntries(new Intl.DateTimeFormat("en-GB", {
      timeZone:timezone, year:"numeric", month:"2-digit", day:"2-digit",
      hour:"2-digit", minute:"2-digit", hourCycle:"h23",
    }).formatToParts(new Date()).map(part => [part.type, part.value]));
    return values.year + "-" + values.month + "-" + values.day + "T" + values.hour + ":" + values.minute;
  } catch { return ""; }
}
const ruleKeys = ["name", "event", "scope", "product_ids", "category_ids", "keywords", "text", "template_id", "enabled", "delay", "priority", "cooldown", "max_replies", "once", "schedule", "deal_states", "pause_on_manual", "attention"];
const config = rule => Object.fromEntries(ruleKeys.filter(key => key in rule).map(key => [key, rule[key]]));
const normalized = value => value.normalize("NFKC").toLocaleLowerCase("ru").replaceAll("ё", "е").replace(/[^\p{L}\p{N}_]+/gu, " ").trim();

function select(options, value) {
  return el("select", {}, Object.entries(options).map(([key, label]) => el("option", { value:key, text:label, selected:String(value) === key })));
}
function check(label, value = false) {
  const input = el("input", {type:"checkbox", checked:Boolean(value)});
  return { input, node:el("label", {class:"reply-check"}, input, el("span", {text:label})) };
}
function toggle(label, value) {
  const control = check(label, value);
  control.node.classList.add("reply-switch");
  control.node.insertBefore(el("span", {class:"reply-toggle-track", "aria-hidden":"true"}), control.node.lastChild);
  return control;
}
function formSection(number, title, description, ...children) {
  return el("section", {class:"reply-form-section"},
    el("div", {class:"reply-section-heading"}, el("span", {class:"reply-step", text:number}),
      el("div", {}, el("h3", {text:title}), description ? el("p", {class:"hint", text:description}) : null)), ...children);
}
function optionsMenu(label, actions) {
  return el("details", {class:"reply-actions-menu", ontoggle:event => {
    if (event.target.open) document.querySelectorAll(".reply-actions-menu[open]").forEach(menu => { if (menu !== event.target) menu.open = false; });
  }, onkeydown:event => { if (event.key === "Escape") { event.currentTarget.open = false; event.currentTarget.querySelector("summary").focus(); event.stopPropagation(); } }}, el("summary", {"aria-label":label, title:label}, icon("more")),
    el("div", {class:"reply-menu-content"}, actions));
}
function messagePreview(text, ctx) {
  const values = {buyer_name:"Алексей", shop_name:ctx.shop.name, product_name:"Ваш товар", order_id:"Пример заказа"};
  return text.replace(/\{([^{}]+)\}/g, (token, key) => values[key] || token);
}
function readableTemplate(text, variables) {
  return (text || "").replace(/\{([^{}]+)\}/g, (token, key) => variables[key] ? "«" + variables[key].toLocaleLowerCase("ru") + "»" : token);
}
function numberInput(value, min = 0, max = 86400) { return el("input", {type:"number", value, min, max, step:1}); }
function variableButtons(textarea, variables) {
  return el("div", {class:"reply-variables"}, Object.entries(variables).map(([name, label]) => button(label, () => {
    if (textarea.disabled) return;
    textarea.setRangeText("{" + name + "}", textarea.selectionStart, textarea.selectionEnd, "end");
    textarea.dispatchEvent(new Event("input", {bubbles:true})); textarea.focus();
  }, "quiet small")));
}
function choices(rows, selected = []) {
  const inputs = rows.map(row => ({row, ...check(row.name, selected.includes(row.id))}));
  const list = el("div", {class:"reply-choices"}, inputs.map(entry => entry.node));
  const count = el("small", {class:"hint", "aria-live":"polite"});
  const noResults = el("p", {class:"hint", hidden:true, text:"Ничего не найдено. Попробуйте другое название."});
  function update() {
    count.textContent = "Выбрано: " + inputs.filter(entry => entry.input.checked).length;
    noResults.hidden = inputs.some(entry => !entry.node.hidden);
  }
  inputs.forEach(entry => entry.input.addEventListener("change", update));
  const search = el("input", {type:"search", placeholder:"Найти по названию…", "aria-label":"Поиск товаров", oninput:() => {
    inputs.forEach(entry => { entry.node.hidden = !normalized(entry.row.name).includes(normalized(search.value)); });
    update();
  }});
  update();
  return {node:el("div", {class:"reply-select-list"}, rows.length ? [search, count, list, noResults]
    : el("p", {class:"hint", text:"Здесь пока нет доступных вариантов. Можно выбрать весь магазин."})), values:() => inputs.filter(entry => entry.input.checked).map(entry => entry.row.id)};
}

export function messageTabs(ctx, active) {
  return el("nav", {class:"reply-tabs", "aria-label":"Разделы сообщений"},
    [["chats", "Чаты", "chat", ctx.messages], ["rules", "Автоответы", "bolt", ctx.autoreplies], ["templates", "Шаблоны", "file", ctx.templates]].map(([key, label, glyph, action]) =>
      el("button", {type:"button", class:"reply-tab" + (key === active ? " active" : ""), "aria-current":key === active ? "page" : null, onclick:() => action()}, icon(glyph), label)));
}

export function templateEditor(ctx, data, initial = {}, saved = () => {}) {
  const name = el("input", {value:initial.name || "", maxLength:100, required:true, placeholder:"Например, инструкция по входу"});
  const text = el("textarea", {value:initial.text || "", rows:5, maxLength:4000, required:true, placeholder:"Напишите ответ на частый вопрос…"});
  const category = select(Object.fromEntries([...new Set([...data.template_categories, initial.category].filter(Boolean))].map(c => [c,c])), initial.category || "Прочее");
  const keywords = el("input", {value:(initial.keywords || []).join(", "), placeholder:"войти, пароль, ошибка входа"});
  const products = choices(data.products, initial.product_ids);
  const error = el("p", {class:"form-error", role:"alert"});
  const preview = el("pre", {class:"reply-preview", hidden:true});
  const test = button("Предпросмотр", () => {
    const values = {buyer_name:"Алексей", shop_name:ctx.shop.name, product_name:"Пример товара", order_id:"Пример заказа"};
    preview.hidden = false;
    preview.textContent = text.value.replace(/\{([^{}]+)\}/g, (token, key) => values[key] || "[Неизвестная переменная]");
  }, "secondary small", "eye");
  const save = button("Сохранить шаблон", () => busy(save, async () => {
    if (!name.reportValidity() || !text.reportValidity()) return;
    if (initial.rules?.length && text.value !== initial.text && !(await confirm("Изменить общий шаблон?", "Новый текст будут использовать правила: " + initial.rules.map(r => r.name).join(", ") + ". Ожидающие ответы с прежним текстом будут отменены.", "Сохранить"))) return;
    error.textContent = "";
    try {
      await ctx.api(base + "/templates" + (initial.id ? "/" + initial.id : ""), {method:initial.id ? "PATCH" : "POST", body:{
        name:name.value, text:text.value, category:category.value,
        keywords:keywords.value.split(",").map(s => s.trim()).filter(Boolean), product_ids:products.values(),
        ...(initial.id ? {revision:initial.revision} : {}),
      }});
      if (!ctx.current()) return;
      popup.close(); toast("Шаблон сохранён"); await saved();
    } catch (failure) { error.textContent = failure.message; }
  }), "primary", "check");
  const popup = dialog(initial.id ? "Изменить шаблон" : "Новый шаблон", el("div", {class:"reply-form"},
    el("p", {class:"hint", text:"Сохраните готовый ответ и используйте его в любом подходящем чате."}),
    field("Название", name), field("Сообщение", text), variableButtons(text, data.variables), field("Категория", category),
    initial.rules?.length ? el("p", {class:"callout", text:"Используется в правилах: " + initial.rules.map(r => r.name).join(", ")}) : null,
    el("details", {}, el("summary", {text:"Подсказки в переписке"}), field("Ключевые слова через запятую", keywords),
      field("Рекомендовать для товаров", products.node, "Без выбора товаров шаблон доступен во всех переписках.")),
    test, preview, error), [save]);
  popup.node.classList.add("reply-editor-modal");
  return popup;
}

function ruleEditor(ctx, data, initial = {}, saved) {
  const name = el("input", {value:initial.name || "", maxLength:100, required:true, placeholder:"Название автоответа", "aria-label":"Название"});
  const event = select(data.events, initial.event || "first_message");
  const scope = select({shop:"Все товары магазина", categories:"Категории товаров", products:"Выбранные товары"}, initial.scope || "shop");
  const products = choices(data.products, initial.product_ids);
  const categories = choices(data.categories, initial.category_ids);
  const productField = field("Товары", products.node), categoryField = field("Категории", categories.node);
  const updateScope = () => { productField.hidden = scope.value !== "products"; categoryField.hidden = scope.value !== "categories"; };
  scope.onchange = updateScope; updateScope();
  const keywords = el("input", {value:(initial.keywords || []).join(", "), placeholder:"пароль, войти, ошибка входа"});
  const keywordField = field("Слова и фразы через запятую", keywords);
  const source = select({"":"Свой текст", ...Object.fromEntries(data.templates.map(t => [t.id, t.name]))}, initial.template_id || "");
  source.setAttribute("aria-label", "Содержание ответа");
  const text = el("textarea", {rows:5, maxLength:4000, value:initial.text || "", "aria-label":"Текст ответа", placeholder:"Напишите так, как ответили бы покупателю сами…"});
  const livePreview = el("p", {class:"reply-buyer-bubble"});
  const counter = el("small", {class:"reply-character-count"});
  function updatePreview() {
    livePreview.textContent = messagePreview(text.value, ctx) || "Здесь появится ваше сообщение";
    livePreview.classList.toggle("placeholder", !text.value.trim());
    counter.textContent = text.value.length + " / 4000";
  }
  text.addEventListener("input", updatePreview);
  function changeSource() {
    const template = data.templates.find(t => String(t.id) === source.value);
    if (template) text.value = template.text;
    text.disabled = Boolean(template);
    ownCopy.hidden = !template;
    updatePreview();
  }
  source.onchange = changeSource;
  const ownCopy = button("Изменить только для этого правила", () => { source.value = ""; changeSource(); text.focus(); }, "quiet small");
  changeSource();
  const enabled = toggle("Включить после сохранения", initial.enabled);
  const pause = check("Приостанавливать после ответа сотрудника", initial.pause_on_manual ?? true);
  const attention = check("Помечать чат как требующий помощи", initial.attention);
  const delay = numberInput(initial.delay ?? 0), priority = numberInput(initial.priority ?? 0, -1000, 1000);
  const cooldown = numberInput(initial.cooldown ?? 3600, 10, 2592000), maxReplies = numberInput(initial.max_replies ?? (["keywords","outside_hours"].includes(event.value) ? (event.value === "outside_hours" ? 1 : 3) : 1), 1, 1000);
  const once = select({chat:"Один раз в переписке", buyer:"Один раз на покупателя", order:"Один раз на заказ", day:"До указанного количества раз за 24 часа", none:"До указанного количества раз за всё время"}, initial.once || (["paid", "delivered", "completed", "problem", "refund"].includes(event.value) ? "order" : ["keywords","outside_hours"].includes(event.value) ? "day" : "chat"));
  const schedule = select({always:"В любое время", working:"В рабочее время", outside:"Вне рабочего времени"}, initial.schedule || "always");
  const dealStates = [["PAID", "Оплачен"], ["SENT", "Передан"], ["CONFIRMED", "Завершён"], ["ROLLED_BACK", "Возврат"], ["FAILED", "Отменён"]].map(([value, label]) => ({value, ...check(label, initial.deal_states?.includes(value))}));
  const updateEvent = () => {
    keywordField.hidden = !["keywords", "message"].includes(event.value);
    if (["paid", "delivered", "completed", "problem", "refund"].includes(event.value) && once.value === "chat") once.value = "order";
    if (["message", "first_message", "keywords", "outside_hours"].includes(event.value) && once.value === "order") once.value = "chat";
    if (["keywords", "outside_hours"].includes(event.value) && once.value === "chat" && !initial.id) {
      once.value = "day";
      maxReplies.value = event.value === "outside_hours" ? 1 : 3;
    }
  };
  event.onchange = updateEvent; updateEvent();
  function draft() { return {
    name:name.value, event:event.value, scope:scope.value, product_ids:products.values(), category_ids:categories.values(),
    keywords:keywords.value.split(",").map(s => s.trim()).filter(Boolean), template_id:source.value ? Number(source.value) : null,
    text:source.value ? "" : text.value, enabled:enabled.input.checked, pause_on_manual:pause.input.checked, attention:attention.input.checked,
    delay:Number(delay.value), priority:Number(priority.value), cooldown:Number(cooldown.value), max_replies:Number(maxReplies.value),
    once:once.value, schedule:schedule.value, deal_states:dealStates.filter(s => s.input.checked).map(s => s.value),
  }; }
  const sample = el("textarea", {rows:2, maxLength:4000, value:"Здравствуйте, как получить товар?", "aria-label":"Пример сообщения покупателя"});
  const sampleAt = el("input", {type:"datetime-local", value:shopLocalTime(data.settings.timezone),
    "aria-label":"Время события в часовом поясе магазина"});
  const sampleEvent = select({message:"Сообщение покупателя", paid:"Оплата", delivered:"Автовыдача", completed:"Завершение", problem:"Проблема", refund:"Возврат"}, ["keywords", "first_message", "outside_hours"].includes(event.value) ? "message" : event.value);
  const sampleProduct = select({"":"Товар не определён", ...Object.fromEntries(data.products.map(p => [p.id,p.name]))}, initial.product_ids?.[0] || "");
  const sampleStatus = select({PAID:"Оплачен", SENT:"Передан", CONFIRMED:"Завершён", ROLLED_BACK:"Возврат", FAILED:"Отменён", "":"Без сделки"}, "PAID");
  const sampleFirst = check("Это первое сообщение покупателя", true), sampleDelivery = check("У заказа настроена автовыдача", false);
  const results = el("div", {class:"reply-test-results", role:"status"});
  let testVersion = 0, verified = false;
  const testState = el("p", {class:"hint reply-editor-test-state",
    text:"Перед включением проверьте правило на примере. Сообщение не отправится покупателю."});
  const footerTitle = el("strong", {text:"Не проверено"});
  const footerDescription = el("span", {text:"Проверьте условия перед включением."});
  const footerDetails = button("Детали", () => {
    testDetails.open = true;
    testDetails.scrollIntoView({block:"start", behavior:"smooth"});
  }, "quiet small reply-editor-footer-details");
  footerDetails.append(icon("right"));
  footerDetails.setAttribute("aria-label", "Подробности проверки автоответа");
  const footerSummary = el("div", {class:"reply-editor-footer-summary", "data-state":"idle"},
    el("span", {class:"reply-editor-footer-indicator", "aria-hidden":"true"}),
    el("div", {class:"reply-editor-footer-copy", role:"status", "aria-live":"polite"}, footerTitle, footerDescription),
    footerDetails);
  function showCheckSummary(state, title, description) {
    footerSummary.dataset.state = state;
    footerTitle.textContent = title;
    footerDescription.textContent = description;
  }
  const test = button("Проверить правило", () => busy(test, async () => {
    testState.textContent = "Проверяем условия…";
    showCheckSummary("running", "Проверяем правило…", "Оцениваем условия и приоритет.");
    const version = testVersion;
    results.replaceChildren(loading());
    try {
      const response = await ctx.api(base + "/test", {method:"POST", body:{rule:draft(), message:sample.value,
        ...(initial.id ? {rule_id:initial.id} : {}),
        event:sampleEvent.value, product_id:sampleProduct.value ? Number(sampleProduct.value) : null,
        first:sampleFirst.input.checked, has_delivery:sampleDelivery.input.checked, deal_status:sampleStatus.value,
        ...(sampleAt.value ? {at:sampleAt.value} : {})}});
      if (!ctx.current() || !popup.node.open || version !== testVersion) return;
      verified = true;
      const winner = response.decisions.find(row => row.matched);
      const edited = response.decisions.find(row => row.is_draft || row.rule_id === 0);
      testState.textContent = edited?.matched
        ? "Проверено: правило подходит для примера."
        : "Проверено: для примера правило не сработало. Посмотрите причину ниже.";
      if (edited?.matched) {
        showCheckSummary("success", "Правило подходит",
          "Сработает для выбранного примера.");
      } else if (winner) {
        showCheckSummary("warning", "Выбрано другое правило",
          "Сначала сработает «" + winner.rule_name + "».");
      } else {
        showCheckSummary("warning", "Нет совпадений",
          "Проверьте пример и условия.");
      }
      if (error.textContent.startsWith("Перед включением")) error.textContent = "";
      results.replaceChildren(el("p", {class:"hint", text:"Проверка завершена. Сообщения покупателям не отправлялись."}),
        el("p", {class:"reply-test-summary", text:winner
          ? "Для этого примера первым сработает: «" + winner.rule_name + "»."
          : "Ни одно правило не сработает для выбранных условий."}),
        el("p", {class:"hint", text:"Порядок проверки: конкретный товар → категория → магазин; внутри уровня — больший приоритет, затем более раннее правило. Если первое правило не подходит, проверяется следующее."}),
        ...response.decisions.map(row => el("section", {class:"reply-test-item"},
          el("strong", {text:row.is_draft || row.rule_id === 0 ? "Текущее правило" : row.rule_name}),
          badge(row.matched ? "Будет выбрано" : "Пропущено", row.matched ? "good" : ""),
          row.position ? el("small", {class:"reply-test-order", text:"В очереди: " + row.position + " · " +
            ({products:"Для товара", categories:"Для категории", shop:"Для магазина"}[row.scope] || "Правило") +
            " · Приоритет " + row.priority}) : null,
          el("p", {text:row.reason}), row.text ? el("pre", {class:"reply-preview", text:row.text}) : null,
          Object.entries(row.variables || {}).length ? el("small", {text:Object.entries(row.variables).map(([key,value]) => "{" + key + "}: " + value).join(" · ")}) : null)));
    } catch (failure) {
      if (ctx.current() && popup.node.open && version === testVersion) {
        verified = false;
        testState.textContent = "Не удалось проверить правило. Исправьте ошибку и повторите.";
        showCheckSummary("error", "Ошибка проверки",
          "Проверьте данные и повторите.");
        results.replaceChildren(el("p", {class:"form-error", text:failure.message}));
      }
    }
  }), "secondary", "eye");
  const error = el("p", {class:"form-error", role:"alert"});
  const save = button("Сохранить автоответ", () => busy(save, async () => {
    error.textContent = "";
    if (!name.reportValidity()) return;
    if (!name.value.trim()) { error.textContent = "Укажите название автоответа."; name.focus(); return; }
    if (event.value === "keywords" && !keywords.value.trim()) {
      error.textContent = "Добавьте слова или фразы, на которые должен реагировать автоответ.";
      keywords.focus(); return;
    }
    if (scope.value === "products" && !products.values().length) {
      error.textContent = "Выберите хотя бы один товар или измените область действия.";
      scope.focus(); return;
    }
    if (scope.value === "categories" && !categories.values().length) {
      error.textContent = "Выберите хотя бы одну категорию или измените область действия.";
      scope.focus(); return;
    }
    if (!source.value && !text.value.trim()) {
      error.textContent = "Напишите сообщение покупателю или выберите готовый шаблон.";
      text.focus(); return;
    }
    if (enabled.input.checked && !initial.enabled && !verified) {
      error.textContent = "Перед включением проверьте правило на примере. Вы можете сохранить его выключенным без проверки.";
      showCheckSummary("warning", "Нужна проверка",
        "Проверьте пример перед включением.");
      testDetails.open = true;
      testDetails.scrollIntoView({block:"nearest"});
      return;
    }
    try {
      await ctx.api(base + "/rules" + (initial.id ? "/" + initial.id : ""), {method:initial.id ? "PATCH" : "POST", body:{...draft(), ...(initial.id ? {revision:initial.revision} : {})}});
      if (!ctx.current()) return;
      popup.close(); toast("Автоответ сохранён"); await saved();
    } catch (failure) { error.textContent = failure.message; }
  }), "primary", "check");
  event.addEventListener("change", () => {
    sampleEvent.value = ["keywords", "first_message", "outside_hours"].includes(event.value) ? "message" : event.value;
  });
  const conditionsSection = formSection("1", "Когда нужен ответ", "Выберите событие и область действия.",
    field("Когда отвечать", event), keywordField, field("Для каких товаров", scope), productField, categoryField);
  const messageSection = formSection("2", "Что написать покупателю", "Свой текст или сообщение из библиотеки.",
    data.templates.length ? field("Содержание ответа", source) : null, text,
    el("div", {class:"reply-editor-tools"}, variableButtons(text, data.variables), counter), ownCopy,
    el("details", {class:"reply-live-preview"}, el("summary", {}, icon("eye"), "Как увидит покупатель"),
      el("div", {class:"reply-buyer-preview"}, livePreview, el("small", {text:"Пример с тестовыми данными"}))));
  const testDetails = el("details", {class:"reply-editor-check"}, el("summary", {text:"Предпросмотр и проверка"}),
    el("p", {class:"hint", text:"Посмотрите, сработает ли ответ на примере. Покупателю ничего не отправится."}),
    field("Пример сообщения", sample),
    el("details", {class:"reply-test-context"}, el("summary", {text:"Изменить условия примера"}),
      field("Тестовое событие", sampleEvent), field("Тестовый товар", sampleProduct),
      field("Состояние заказа", sampleStatus),
      field("Время события (" + data.settings.timezone + ")", sampleAt,
        "Выберите время сообщения, чтобы проверить рабочие и нерабочие часы. Действует только в симуляции."),
      sampleFirst.node, sampleDelivery.node), test, results);
  const goto = (label, section, expand = false) =>
    button(label, () => {
      if (expand) section.open = true;
      section.scrollIntoView({block:"start", behavior:"smooth"});
    }, "quiet small");
  const steps = el("nav", {class:"reply-editor-steps", "aria-label":"Шаги настройки автоответа"},
    goto("1 · Условия", conditionsSection), goto("2 · Сообщение", messageSection),
    goto("3 · Проверка", testDetails, true));
  const quickTest = button("Проверить", () => {
    testDetails.open = true;
    testDetails.scrollIntoView({block:"start", behavior:"smooth"});
    test.click();
  }, "secondary", "eye");
  quickTest.setAttribute("aria-label", "Проверить условия автоответа");
  const popup = dialog(initial.id ? "Изменить автоответ" : "Создать автоответ", el("div", {class:"reply-form reply-rule-form"},
    steps, field("Название", name, "Короткое название для вас. Покупатель его не увидит."),
    conditionsSection, messageSection,
    el("details", {}, el("summary", {text:"Дополнительные настройки"}),
      el("div", {class:"reply-form-grid"}, field("Задержка перед ответом, секунд", delay), field("Приоритет", priority, "Большее число выше только среди правил одного уровня: товар, категория или магазин."),
        field("Интервал между ответами, секунд", cooldown), field("Максимум ответов в переписке", maxReplies)),
      field("Как часто отвечать", once), field("Расписание", schedule),
      el("p", {class:"hint", text:"Расписание и пауза сотрудника задаются в настройках автоответов магазина."}),
      el("div", {}, el("span", {class:"field-label", text:"Состояние сделки (без выбора — любое)"}), dealStates.map(s => s.node)), pause.node, attention.node),
    testDetails,
    el("div", {class:"reply-activation"}, enabled.node, testState,
      el("p", {class:"hint", text:"Можно сохранить выключенным и включить позже в списке."})), error), [quickTest, save]);
  popup.node.classList.add("reply-editor-modal");
  popup.node.querySelector(".modal-actions").prepend(footerSummary);
  const invalidatePreview=event=>{
    // Enabling the draft does not change its matching conditions.
    if (event.target === enabled.input) return;
    testVersion++;
    if (verified || results.childNodes.length) {
      verified = false;
      testState.textContent = "Условия изменены. Проверьте правило перед включением.";
      showCheckSummary("stale", "Проверка устарела",
        "Условия изменены — повторите проверку.");
      results.replaceChildren(el("p",{class:"hint",text:"Условия изменены. Проверьте правило ещё раз."}));
    }
  };
  const form=popup.node.querySelector(".reply-rule-form");
  form.addEventListener("input",invalidatePreview);
  form.addEventListener("change",invalidatePreview);
}

function scenarioPicker(ctx, data, saved, productId) {
  const glyphs = {first_message:"chat", paid:"wallet", delivered:"box", keywords:"key", outside_hours:"pause", problem:"alert", completed:"check", refund:"refresh"};
  const popup = dialog("С чего начнём?", el("div", {class:"reply-scenarios"},
    el("p", {class:"hint", text:"Выберите готовую основу. Текст и условия можно изменить на следующем шаге."}),
    el("div", {class:"reply-scenario-grid"}, data.scenarios.map(row => {
      const card = button("", () => { popup.close(); ruleEditor(ctx, data, {...row, ...(productId ? {scope:"products", product_ids:[productId]} : {}), enabled:false}, saved); }, "reply-scenario-card");
      card.setAttribute("aria-label", row.name);
      card.append(el("span", {class:"reply-scenario-icon"}, icon(glyphs[row.event] || "chat")),
        el("span", {}, el("strong", {text:row.name}), el("small", {text:data.events[row.event]})), icon("right"));
      return card;
    })),
    button("Написать с нуля", () => { popup.close(); ruleEditor(ctx, data, productId ? {scope:"products", product_ids:[productId]} : {}, saved); }, "secondary reply-start-blank", "plus")));
  popup.node.classList.add("reply-scenarios-modal");
}

function settingsEditor(ctx, data, saved) {
  const settings = data.settings;
  const timezone = el("input", {value:settings.timezone, placeholder:"Europe/Moscow"});
  const start = el("input", {type:"time", value:settings.start}), end = el("input", {type:"time", value:settings.end});
  const days = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"].map((name, index) => ({index, ...check(name, settings.days.includes(index))}));
  const pause = numberInput(settings.manual_pause_minutes, 0, 10080), interval = numberInput(settings.chat_interval, 10);
  const save = button("Сохранить настройки", () => busy(save, async () => {
    await ctx.api(base + "/settings", {method:"PATCH", body:{...settings, timezone:timezone.value, start:start.value, end:end.value,
      days:days.filter(d => d.input.checked).map(d => d.index), manual_pause_minutes:Number(pause.value), chat_interval:Number(interval.value)}});
    if (ctx.current()) { popup.close(); toast("Настройки сохранены"); await saved(); }
  }), "primary", "check");
  const popup = dialog("Расписание и частота ответов", el("div", {class:"reply-form"},
    field("Часовой пояс", timezone, "Название часового пояса, например Europe/Moscow или Asia/Almaty."),
    el("div", {class:"reply-days"}, days.map(d => d.node)),
    el("div", {class:"reply-form-grid"}, field("Начало рабочего дня", start), field("Конец рабочего дня", end)),
    field("Пауза после ответа сотрудника, минут", pause), field("Минимум между ответами в чате, секунд", interval)), [save]);
}

async function deleteCategory(ctx, category, saved) {
  const accepted = await confirm("Удалить категорию «" + category.name + "»?",
    "Категория и её связи с товарами будут удалены. Сами товары останутся. Если категория используется в автоответах, сначала нужно изменить эти правила.",
    "Удалить категорию", true);
  if (!accepted || !ctx.current()) return false;
  await ctx.api(base + "/categories/" + category.id, {method:"DELETE"});
  if (ctx.current()) { toast("Категория удалена"); await saved(); }
  return true;
}

function categoryEditor(ctx, data, initial = {}, saved) {
  const name = el("input", {value:initial.name || "", maxLength:100});
  const products = choices(data.products, initial.product_ids);
  const save = button("Сохранить категорию", () => busy(save, async () => {
    await ctx.api(base + "/categories" + (initial.id ? "/" + initial.id : ""), {method:initial.id ? "PATCH" : "POST", body:{name:name.value, product_ids:products.values()}});
    if (ctx.current()) { popup.close(); await saved(); }
  }), "primary", "check");
  const remove = initial.id ? button("Удалить категорию", () => busy(remove, async () => {
    if (await deleteCategory(ctx, initial, saved)) popup.close();
  }), "danger", "trash") : null;
  const popup = dialog(initial.id ? "Изменить категорию товаров" : "Категория товаров",
    el("div", {class:"reply-form"}, field("Название", name), products.node), [remove, save].filter(Boolean));
}

async function showHistory(ctx, data) {
  const rows = el("div", {class:"reply-history"}), status = el("p", {class:"hint"});
  let before = null;
  const more = button("Загрузить ещё", () => busy(more, fetchRows), "secondary");
  const popup = dialog("Журнал автоответов", el("div", {}, status, rows), [more]);
  async function fetchRows() {
    const response = await ctx.api(base + "/history" + (before ? "?before=" + before : ""));
    if (!ctx.current() || !popup.node.open) return;
    rows.append(...response.history.map(row => el("article", {class:"reply-history-row"},
      el("div", {class:"reply-card-head"}, el("strong", {text:row.rule_name}), badge(data.statuses[row.status] || row.status, row.status === "sent" ? "good" : "")),
      el("small", {text:ctx.shop.name + " · " + dateTime(row.created_at) + " · " + (data.events[row.kind] || row.kind)}),
      el("p", {text:row.reason}), button("Открыть переписку", () => { popup.close(); ctx.chat(row.chat_id); }, "quiet small", "chat"),
      row.status === "review" ? button("Проверено — не повторять", async event => {
        const action = event.currentTarget;
        await busy(action, async () => {
          if (!(await confirm("Завершить проверку?", "Убедитесь в результате в переписке Playerok. Этот ответ повторно отправляться не будет. Новые события снова смогут обрабатываться.", "Проверено"))) return;
          await ctx.api(base + "/history/" + row.id + "/resolve", {method:"POST", body:{}});
          popup.close(); toast("Повтор ответа отменён");
        });
      }, "secondary small") : null)));
    if (response.history.length) before = response.history.at(-1).id;
    more.hidden = response.history.length < 100;
    status.textContent = rows.children.length ? "" : "Пока нет событий. Здесь появятся отправленные ответы и причины пропусков.";
  }
  try { await fetchRows(); } catch (failure) { status.textContent = failure.message; }
}

export async function renderAutomation(main, ctx, tab = "rules", productId = null) {
  let data = await ctx.api(base);
  if (!ctx.current()) return;
  const contents = el("div", {class:"reply-content"});
  let disposed = false, templateMode = "all", ruleMode = "all", categoriesExpanded = false;
  const alive = () => !disposed && ctx.current();
  async function reload() { data = await ctx.api(base); if (alive()) draw(); }
  function mutation(label, callback, glyph = "", kind = "quiet small") {
    const node = button(label, () => busy(node, callback), kind, glyph); return node;
  }
  function filters(options, current, change) {
    return el("div", {class:"reply-filter-chips", "aria-label":"Фильтр списка"}, options.map(([key, label]) =>
      el("button", {type:"button", class:"reply-filter-chip", "aria-pressed":String(current === key), onclick:() => change(key), text:label})));
  }
  const search = el("input", {type:"search", placeholder:"Найти по названию или тексту", "aria-label":"Поиск шаблонов", oninput:drawTemplates});
  const categoryFilter = select({"":"Все категории"}, ""); categoryFilter.setAttribute("aria-label", "Категория шаблонов");
  categoryFilter.onchange = drawTemplates;
  const cards = el("div", {class:"reply-cards reply-template-grid"});
  const ruleCards = el("div", {class:"reply-cards"});
  const ruleSearch = el("input", {type:"search", placeholder:"Найти автоответ", "aria-label":"Поиск автоответов", oninput:drawRules});
  const templateModes = el("div", {}), ruleModes = el("div", {});
  function clearTemplates() { search.value = ""; categoryFilter.value = ""; templateMode = "all"; drawTemplates(); }
  function templateActions(template) {
    return optionsMenu("Другие действия с шаблоном «" + template.name + "»", [
      mutation("Дублировать", async () => { await ctx.api(base + "/templates/" + template.id + "/duplicate", {method:"POST", body:{}}); await reload(); }, "copy"),
      mutation("Удалить шаблон", async () => {
        if (!(await confirm("Удалить шаблон?", template.rules.length ? "Сначала замените его в связанных правилах: " + template.rules.map(r => r.name).join(", ") : "Шаблон будет удалён из библиотеки.", "Удалить", true))) return;
        await ctx.api(base + "/templates/" + template.id, {method:"DELETE"}); await reload();
      }, "trash", "quiet small reply-danger-action"),
    ]);
  }
  function drawTemplates() {
    templateModes.replaceChildren(filters([["all","Все шаблоны"],["favorite","Избранные"]], templateMode, mode => { templateMode = mode; drawTemplates(); }));
    const visible = data.templates.filter(t => (templateMode !== "favorite" || t.favorite) && (!categoryFilter.value || t.category === categoryFilter.value) && normalized(t.name + " " + t.text).includes(normalized(search.value)));
    cards.replaceChildren(...visible.map(template => {
      const favorite = mutation("", async () => {
        await ctx.api(base + "/templates/" + template.id + "/usage", {method:"POST", body:{favorite:!template.favorite}}); await reload();
      }, "star", "icon-button reply-favorite" + (template.favorite ? " selected" : ""));
      favorite.setAttribute("aria-label", (template.favorite ? "Убрать из избранного: " : "В избранное: ") + template.name);
      favorite.setAttribute("aria-pressed", String(Boolean(template.favorite)));
      return el("article", {class:"panel reply-card reply-template-card"},
        el("div", {class:"reply-card-head"}, el("div", {}, el("small", {class:"reply-eyebrow", text:template.category}), el("h2", {text:template.name})), favorite),
        el("p", {class:"reply-snippet reply-template-message", text:readableTemplate(template.text, data.variables)}),
        el("div", {class:"reply-card-footer"}, el("small", {class:"hint", text:template.rules.length ? "В правилах: " + template.rules.length : "Для быстрых ответов"}),
          data.can_edit ? el("div", {class:"reply-card-actions"}, button("Изменить", () => templateEditor(ctx, data, template, reload), "secondary small", "settings"), templateActions(template)) : null),
        template.uses ? el("small", {class:"reply-usage", text:"Вставок в черновик: " + template.uses}) : null);
    }));
    if (!visible.length) cards.append(empty(data.templates.length ? "Ничего не найдено" : "Сохраните ответ, который пригодится снова",
      data.templates.length ? "Попробуйте другое слово или сбросьте фильтры." : "Инструкция, приветствие или ответ на частый вопрос — всё будет под рукой в переписке.",
      data.templates.length ? button("Сбросить фильтры", clearTemplates, "secondary") : data.can_edit ? button("Создать шаблон", () => templateEditor(ctx, data, {}, reload), "primary", "plus") : null, "file"));
  }
  function scopedRules() {
    return data.rules.filter(rule => !productId || rule.scope === "shop"
      || (rule.scope === "products" && rule.product_ids.includes(productId))
      || (rule.scope === "categories" && data.categories.some(category => rule.category_ids.includes(category.id) && category.product_ids.includes(productId))));
  }
  function drawRules() {
    ruleModes.replaceChildren(filters([["all","Все"],["active","Включённые"],["disabled","Выключенные"]], ruleMode, mode => { ruleMode = mode; drawRules(); }));
    const visible = scopedRules().filter(rule => (ruleMode === "all" || Boolean(rule.enabled) === (ruleMode === "active"))
      && normalized(rule.name + " " + (data.events[rule.event] || "") + " " + (rule.text || "")).includes(normalized(ruleSearch.value)));
    ruleCards.replaceChildren(...visible.map(rule => {
      const control = toggle(rule.enabled ? "Включено" : "Отключено", rule.enabled); control.input.disabled = !data.can_edit;
      const saveError = el("p", {class:"reply-save-error", role:"alert", hidden:true});
      control.input.setAttribute("aria-label", "Автоответ «" + rule.name + "»");
      control.input.onchange = async () => {
        const wanted = control.input.checked; control.input.checked = rule.enabled; control.input.disabled = true;
        try { await ctx.api(base + "/rules/" + rule.id, {method:"PATCH", body:{...config(rule), enabled:wanted, revision:rule.revision}}); await reload(); }
        catch (failure) { if (alive()) { saveError.textContent = failure.message; saveError.hidden = false; } }
        finally { control.input.disabled = !data.can_edit; }
      };
      const scopeLabel = rule.scope === "shop" ? "Весь магазин" : rule.scope === "products"
        ? rule.product_ids.map(id => data.products.find(p => p.id === id)?.name || "Товар недоступен").join(", ")
        : rule.category_ids.map(id => data.categories.find(c => c.id === id)?.name || "Категория недоступна").join(", ");
      const response = rule.template_id ? data.templates.find(t => t.id === rule.template_id)?.text : rule.text;
      return el("article", {class:"panel reply-card reply-rule-card" + (!rule.enabled ? " disabled" : "")},
        el("div", {class:"reply-card-head"}, el("h2", {text:rule.name}), control.node),
        el("div", {class:"reply-rule-context"}, el("span", {}, icon("bolt"), data.events[rule.event]), el("span", {}, icon("box"), scopeLabel),
          el("span", {class:"reply-rule-priority"}, icon("check"), "Приоритет: " + rule.priority)),
        response ? el("p", {class:"reply-snippet reply-rule-message", text:readableTemplate(response, data.variables)}) : null,
        rule.last_result?.status === "review" ? el("p", {class:"reply-rule-notice", text:"Нужно проверить последнюю отправку в журнале."}) : null,
        el("div", {class:"reply-card-footer"}, el("small", {class:"hint", text:!data.settings.enabled && rule.enabled ? "Ожидает включения магазина" : "Отправлено ответов: " + rule.sent}),
          data.can_edit ? el("div", {class:"reply-card-actions"}, button("Изменить", () => ruleEditor(ctx, data, rule, reload), "secondary small", "settings"),
            optionsMenu("Другие действия с автоответом «" + rule.name + "»", [
              mutation("Дублировать", async () => { await ctx.api(base + "/rules/" + rule.id + "/duplicate", {method:"POST", body:{}}); await reload(); }, "copy"),
              mutation("Удалить автоответ", async () => { if (!(await confirm("Удалить автоответ?", "Правило перестанет работать. Записи журнала сохранятся.", "Удалить", true))) return;
                await ctx.api(base + "/rules/" + rule.id, {method:"DELETE"}); await reload(); }, "trash", "quiet small reply-danger-action"),
            ])) : null), saveError);
    }));
    if (!visible.length && scopedRules().length) ruleCards.append(empty("Таких автоответов нет", "Измените поиск или выберите другой фильтр.", button("Сбросить фильтры", () => { ruleSearch.value = ""; ruleMode = "all"; drawRules(); }, "secondary"), "search"));
  }
  function draw() {
    main.replaceChildren(contents);
    if (tab === "templates") {
      const selectedCategory = categoryFilter.value;
      categoryFilter.replaceChildren(el("option", {value:"", text:"Все категории"}), ...[...new Set(data.templates.map(t => t.category))].map(value => el("option", {value, text:value})));
      categoryFilter.value = selectedCategory;
      contents.replaceChildren(...[
        el("div", {class:"page-head reply-page-head"}, el("div", {}, el("h1", {text:"Шаблоны"}), el("p", {text:"Отвечайте быстрее. Выберите готовое сообщение и добавьте детали."})),
          data.can_edit && data.templates.length ? button("Создать шаблон", () => templateEditor(ctx, data, {}, reload), "primary", "plus") : null),
        messageTabs(ctx, tab),
        data.templates.length ? el("div", {class:"reply-library-toolbar"}, templateModes, el("div", {class:"reply-filters"}, search, categoryFilter)) : null, cards,
      ].filter(Boolean));
      drawTemplates(); return;
    }
    const enabled = toggle("Автоответы магазина", data.settings.enabled);
    const saveError = el("p", {class:"reply-save-error", role:"alert", hidden:true});
    enabled.node.classList.add("reply-global-toggle");
    enabled.input.disabled = !data.can_edit;
    enabled.input.onchange = async () => {
      const wanted = enabled.input.checked; enabled.input.checked = data.settings.enabled; enabled.input.disabled = true;
      try { await ctx.api(base + "/settings", {method:"PATCH", body:{...data.settings, enabled:wanted}}); await reload(); }
      catch (failure) { if (alive()) { saveError.textContent = failure.message; saveError.hidden = false; } }
      finally { enabled.input.disabled = !data.can_edit; }
    };
    const visible = scopedRules(), review = (data.stats.review || 0) + (data.stats.sending || 0) + (data.stats.error || 0);
    const refresh = mutation("", reload, "refresh", "icon-button"); refresh.setAttribute("aria-label", "Обновить автоответы"); refresh.title = "Обновить";
    const create = () => scenarioPicker(ctx, data, reload, productId);
    contents.replaceChildren(...[
      el("div", {class:"page-head reply-page-head"}, el("div", {}, el("h1", {text:"Автоответы"}), el("p", {text:"Помогайте покупателям, даже когда вы не в сети."})),
        data.can_edit && visible.length ? button("Создать автоответ", create, "primary", "plus") : null),
      messageTabs(ctx, tab),
      el("section", {class:"reply-overview" + (data.settings.enabled ? " enabled" : "")},
        el("div", {class:"reply-status-row"}, el("span", {class:"reply-status-icon"}, icon(data.settings.enabled ? "bolt" : "pause")),
          el("div", {class:"reply-status-copy"}, el("strong", {text:data.settings.enabled ? "Автоответы включены" : "Автоответы на паузе"}),
            el("small", {text:data.settings.enabled ? "Отвечаем по включённым правилам" : "Включите, когда настроите правила"})), enabled.node),
        el("div", {class:"reply-status-footer"}, el("span", {class:"reply-status-summary", text:data.stats.sent ? "Ответов отправлено: " + data.stats.sent : "Пока нет отправленных ответов"}),
          data.stats.pending ? badge("Ожидают: " + data.stats.pending) : null,
          review ? button("Проверить отправки: " + review, () => showHistory(ctx, data), "quiet small reply-attention-action", "alert") : null),
        saveError, el("div", {class:"reply-overview-actions"}, button("Журнал", () => showHistory(ctx, data), "quiet small", "file"),
          data.can_edit ? button("Расписание и частота", () => settingsEditor(ctx, data, reload), "quiet small", "settings") : null, refresh)),
      data.health === "failed" ? el("p", {class:"callout warn", text:"Нет связи с Playerok. Ответы продолжат работать после восстановления подключения."}) : null,
      productId ? el("p", {class:"callout", text:"Правила для выбранного товара и всего магазина. Новые автоответы будут привязаны к этому товару."}) : null,
      visible.length ? el("div", {class:"reply-rules-toolbar"}, el("div", {class:"reply-list-heading"}, el("h2", {text:"Ваши автоответы"}), el("small", {class:"hint", text:visible.length})), ruleModes, visible.length > 4 ? ruleSearch : null) : null,
      ruleCards,
      !visible.length ? el("section", {class:"reply-onboarding"}, el("span", {class:"reply-onboarding-icon"}, icon("chat")),
        el("h2", {text:"Создайте первый автоответ"}), el("p", {text:"Начните с приветствия или ответа на частый вопрос. Готовый сценарий поможет настроить всё за пару минут."}),
        data.can_edit ? button("Создать автоответ", create, "primary", "plus") : null,
        el("div", {class:"reply-onboarding-steps"}, ["Выберите событие", "Напишите ответ", "Проверьте и включите"].map((label, index) => el("span", {}, el("b", {text:index + 1}), label)))) : null,
      data.can_edit ? el("details", {class:"reply-categories", open:categoriesExpanded,
        ontoggle:event => { if (event.currentTarget.isConnected) categoriesExpanded = event.currentTarget.open; }},
        el("summary", {class:"reply-categories-trigger"},
          el("span", {class:"reply-categories-symbol"}, icon("box")),
          el("span", {class:"reply-categories-copy"},
            el("strong", {text:"Категории товаров"}),
            el("small", {text:data.categories.length
              ? "Создано: " + data.categories.length + " · Управляйте группами товаров"
              : "Создавайте группы товаров для общих автоответов"})),
          el("span", {class:"reply-categories-action"}, "Настроить", icon("down"))),
        el("div", {class:"reply-categories-body"},
          el("p", {class:"hint", text:"Откройте категорию, чтобы изменить её состав. Товары из магазина не удаляются."}),
          el("div", {class:"reply-category-list"}, data.categories.map(category => {
          const remove = button("", () => busy(remove, () => deleteCategory(ctx, category, reload)), "quiet small reply-danger-action", "trash");
          remove.setAttribute("aria-label", "Удалить категорию «" + category.name + "»");
          remove.title = "Удалить категорию";
          return el("div", {class:"reply-category-row"},
            button(category.name + " · " + category.product_ids.length, () => categoryEditor(ctx, data, category, reload), "secondary small"),
            remove);
          })),
          button("Создать категорию", () => categoryEditor(ctx, data, {}, reload), "secondary small", "plus"))) : null,
    ].filter(Boolean));
    drawRules();
  }
  draw();
  return {dispose() { disposed = true; }};
}

export async function quickReplies(ctx, target, input, lastIncoming, current, chatDetails = () => null) {
  const data = await ctx.api(base);
  if (!current()) return;
  const search = el("input", {type:"search", placeholder:"Найти быстрый ответ…", "aria-label":"Поиск быстрых ответов", oninput:draw});
  const category = select({"":"Все категории", ...Object.fromEntries([...new Set(data.templates.map(t => t.category))].map(c => [c,c]))}, "");
  const favorite = check("Избранные"); favorite.node.classList.add("reply-quick-favorite");
  favorite.node.insertBefore(icon("star"), favorite.node.lastChild);
  favorite.input.onchange = draw; category.onchange = draw;
  const list = el("div", {class:"reply-quick-list"}), error = el("p", {class:"form-error", role:"alert"});
  const resultCount = el("p", {class:"reply-quick-count", role:"status", "aria-live":"polite"});
  const last = lastIncoming() || {};
  const words = normalized(last.text || "");
  const deals = chatDetails()?.deals || [];
  const dealOptions = {"":"Без выбора заказа",
    ...Object.fromEntries(deals.map(d => [d.id, d.name + " · " + d.id.slice(0, 8)]))};
  const dealSelect = select(dealOptions, deals.length === 1 ? deals[0].id : "");
  dealSelect.setAttribute("aria-label", "Заказ для подстановки данных");
  dealSelect.onchange = () => { error.textContent = ""; draw(); };
  function rankTemplates() {
    const selectedDeal = deals.find(d => d.id === dealSelect.value);
    const contextName = selectedDeal?.name || (deals.length ? "" : (last.item || last.deal || {}).name || "");
    const matching = data.products.filter(product => product.name === contextName);
    return [...data.templates].map(template => ({...template,
      suggested:(!template.product_ids.length || (matching.length === 1 && template.product_ids.includes(matching[0].id)))
        && template.keywords.some(k => normalized(k) && (" " + words + " ").includes(" " + normalized(k) + " "))}))
      .sort((a,b) => Number(b.suggested) - Number(a.suggested) || b.favorite - a.favorite || b.uses - a.uses || a.name.localeCompare(b.name, "ru"));
  }
  let inserting = false;
  async function insert(template) {
    if (inserting || !current() || input.disabled) return;
    // The server can fall back to the last incoming message's deal.
    // Never imply "no order selected" is safe for contextual templates.
    if (deals.length > 1 && !dealSelect.value && /\{(?:order_id|product_name)\}/.test(template.text)) {
      error.textContent = "В переписке несколько заказов. Выберите нужный заказ, чтобы не подставить данные другой покупки.";
      dealSelect.focus();
      return;
    }
    error.textContent = "";
    inserting = true; const previous = input.value;
    try {
      if (previous.trim() && !(await confirm("Заменить черновик?", "В поле ввода уже есть текст. Заменить его выбранным шаблоном?", "Заменить"))) return;
      const result = await ctx.api(base + "/templates/" + template.id + "/render", {method:"POST", body:{chat:target, ...(dealSelect.value ? {deal_id:dealSelect.value} : {})}});
      if (!current() || input.disabled || !popup.node.open) return;
      if (input.value !== previous) { error.textContent = "Черновик изменился. Выберите шаблон ещё раз."; return; }
      input.value = result.text; input.dispatchEvent(new Event("input", {bubbles:true}));
      popup.close(); input.focus();
      ctx.api(base + "/templates/" + template.id + "/usage", {method:"POST", body:{}}).catch(failure => { if (current()) toast(failure.message, "error"); });
    } catch (failure) { if (current()) error.textContent = failure.message; }
    finally { inserting = false; }
  }
  function draw() {
    const visible = rankTemplates().filter(t => (!category.value || t.category === category.value) && (!favorite.input.checked || t.favorite) && normalized(t.name + " " + t.text).includes(normalized(search.value)));
    resultCount.textContent = "Найдено ответов: " + visible.length + " из " + data.templates.length;
    const entries = [];
    let group = "";
    visible.forEach(template => {
      const nextGroup = template.suggested ? "Подходят к вопросу" : "Все ответы";
      if (nextGroup !== group) { entries.push(el("p", {class:"reply-quick-group", text:nextGroup})); group = nextGroup; }
      const choose = button("", () => insert(template), "reply-quick-item");
      choose.append(el("span", {class:"reply-quick-title"}, el("strong", {text:template.name}), icon("plus")),
        el("small", {class:"reply-snippet", text:readableTemplate(template.text, data.variables)}),
        el("span", {class:"reply-quick-meta"}, template.suggested ? badge("Подходит к вопросу", "good") : el("small", {text:template.category}),
          template.product_ids.length ? el("small", {class:"reply-quick-scope", text:"Для: " + template.product_ids
            .map(id => data.products.find(p => p.id === id)?.name || "товар недоступен").join(", ")}) : null,
          template.favorite ? icon("star") : null));
      entries.push(choose);
    });
    list.replaceChildren(...entries);
    if (!visible.length) list.append(empty(data.templates.length ? "Ничего не найдено" : "Ваши ответы будут здесь",
      data.templates.length ? "Измените поиск или фильтры." : "Добавьте шаблон, чтобы вставлять готовый ответ одним нажатием.",
      data.templates.length ? button("Сбросить фильтры", () => {
        search.value = ""; category.value = ""; favorite.input.checked = false; error.textContent = ""; draw();
      }, "secondary", "refresh") : null, "chat"));
  }
  const popup = dialog("Быстрые ответы", el("div", {class:"reply-form reply-quick-form"},
    el("p", {class:"reply-quick-hint"}, icon("check"), "Вставим в черновик. Отправите сами."),
    deals.length > 1 ? field("Заказ для подстановки данных", dealSelect,
      "Для шаблонов с {order_id} или {product_name} нужно выбрать заказ. Обычные ответы доступны без выбора.") : null,
    el("div", {class:"reply-quick-tools"}, el("div", {class:"reply-search"}, icon("search"), search),
      el("div", {class:"reply-quick-filters"}, category, favorite.node)), resultCount, error, list), data.can_edit ? [button("Создать шаблон", () => {
      popup.close(); templateEditor(ctx, data, {}, () => quickReplies(ctx, target, input, lastIncoming, current, chatDetails));
    }, "secondary", "plus")] : []);
  popup.node.classList.add("reply-quick-modal");
  draw();
  if (window.matchMedia("(min-width: 701px)").matches && data.templates.length > 5) search.focus();
}
