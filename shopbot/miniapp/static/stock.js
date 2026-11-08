import { el, icon, button, field, dialog, confirm, copy, empty, loading, busy, toast, number } from "./ui.js";

export async function renderStock(container, ctx, productId, getProduct, changed, current, openBonuses, notify = () => {}) {
  let offset = 0, inventory = null, generation = 0, uploading = false;
  const path = "/products/" + productId;
  async function refresh() {
    const version = ++generation;
    container.replaceChildren(loading());
    try {
      const data = await ctx.api(path + "/stock?offset=" + offset);
      if (!current() || generation !== version) return;
      if (!data.units.length && offset > 0) {
        // A deleted or reserved last unit can empty the current page.
        // Return to the nearest existing page, not the beginning of the stock.
        const last = Math.max(0, Math.ceil(Number(data.total || 0) / 20) - 1) * 20;
        if (last < offset) { offset = last; return refresh(); }
      }
      inventory = data; changed(data.total);
      paint();
    } catch (error) {
      if (current() && generation === version) container.replaceChildren(empty("Не удалось открыть склад", error.message,
        button("Повторить", refresh, "secondary", "refresh"), "alert"));
    }
  }
  function paint() {
    const add = button("Пополнить склад", () => importDialog(), "primary", "upload");
    const clear = button("Очистить", () => busy(clear, async () => {
      const revision = inventory.revision;
      if (!(await confirm("Очистить склад?", "Свободные данные этого товара будут удалены без возможности восстановления. Данные оплаченных сделок и зарезервированные единицы сохранятся.", "Очистить склад", true))) return;
      if (!current()) return;
      await ctx.api(path + "/stock/clear", { method: "POST", body: { revision } });
      if (current()) { toast("Склад очищен"); offset = 0; await refresh(); }
    }), "danger", "trash");
    clear.disabled = !inventory.clearable;
    const header = el("div", { class: "stock-head" },
      el("div", {}, el("h2", { text: "Свободные единицы" }), el("p", { text: "Готово к выдаче: " + number(inventory.total) })),
      el("div", { class: "stock-actions" }, add, clear));
    const list = el("div", { class: "stock-list" });
    if (!inventory.units.length) {
      const gifts = getProduct().bonus_available || 0;
      list.append(empty("Основной склад пуст", gifts
        ? "В бонусном складе сохранено: " + number(gifts) + ". Откройте вкладку «Бонусы», чтобы посмотреть подарки за отзыв или покупку."
        : "Добавьте ключи или аккаунты. Одна строка — одна покупка.",
        gifts && openBonuses ? button("Открыть бонусный склад", openBonuses) : null, "key"));
    }
    for (const unit of inventory.units) {
      const copying = button("", () => copy(unit.payload), "icon-button", "copy");
      copying.setAttribute("aria-label", "Копировать данные единицы " + unit.id);
      const remove = button("", () => busy(remove, async () => {
        if (!(await confirm("Убрать единицу со склада?", "Она перестанет выдаваться покупателям. Повторная загрузка тех же данных вернёт её на склад.", "Убрать", true))) return;
        if (!current()) return;
        await ctx.api(path + "/stock/" + unit.id, { method: "DELETE" });
        if (current()) { toast("Единица убрана"); await refresh(); }
      }), "icon-button", "trash");
      remove.setAttribute("aria-label", "Убрать единицу " + unit.id);
      list.append(el("article", { class: "stock-unit" },
        el("div", { class: "unit-head" }, el("span", { class: "unit-id", text: "Единица #" + unit.id }),
          el("div", { class: "unit-actions" }, copying, remove)), el("pre", { text: unit.payload })));
    }
    const previous = button("Предыдущая", () => { offset = Math.max(0, offset - 20); refresh(); });
    const next = button("Следующая", () => { offset = inventory.next_offset; refresh(); });
    previous.disabled = offset === 0; next.disabled = inventory.next_offset === null;
    container.replaceChildren(header, el("p", { class: "callout", text: "Здесь показаны только свободные данные. Каждая единица выдаётся одному покупателю." }), list);
    if (inventory.total > 20) container.append(el("div", { class: "pagination" }, previous,
      el("span", { class: "hint", text: (offset + 1) + "–" + (offset + inventory.units.length) + " из " + number(inventory.total) }), next));
  }
  function importDialog() {
    const text = el("textarea", { class: "mono upload-text", placeholder: "key1\nkey2\nkey3", spellcheck: false,
      "aria-label": "Данные для загрузки" });
    const file = el("input", { type: "file", accept: ".txt,text/plain", "aria-label": "Выбрать TXT-файл" });
    const status = el("p", { class: "hint" }), error = el("p", { class: "form-error", role: "alert" });
    const summary = el("p", { class: "hint stock-import-summary", role: "status" });
    const diagnostics = el("div", { class: "stock-import-diagnostics" });
    const transferFree = el("input", { type: "checkbox" });
    const schema = getProduct().schema;
    const description = schema.fields?.length
      ? "Порядок полей: " + schema.fields.join(", ") + ". " + (schema.format === "json" ? "Каждая строка — объект JSON." : "Разделитель: " + (schema.delimiter === "\t" ? "табуляция" : schema.delimiter) + ".")
      : "Вся строка попадёт в сообщение вместо {payload}.";
    let reading = false, readVersion = 0, fileProblem = false;
    const lines = () => text.value.split(/\r?\n/).filter(row => row.trim());
    function updateSummary() {
      const count = lines().length, bytes = new TextEncoder().encode(text.value).length;
      const size = bytes >= 1024 ? Math.ceil(bytes / 1024) + " КБ" : bytes + " байт";
      summary.textContent = "Непустых строк: " + count + " из 1000 · Размер TXT: " + size + " из 1 МБ.";
      summary.classList.toggle("over-limit", count > 1000 || bytes > 1_000_000);
    }
    const cancel = button("Закрыть", () => popup.close());
    const submit = button("Загрузить", () => busy(submit, async () => {
      error.textContent = "";
      if (reading || fileProblem || !current()) return;
      const rows = lines();
      if (!rows.length || rows.length > 1000) { error.textContent = "Добавьте от 1 до 1000 непустых строк."; return; }
      if (new TextEncoder().encode(text.value).length > 1_000_000) { error.textContent = "Данные должны быть не больше 1 МБ."; return; }
      uploading = true;
      notify();
      cancel.disabled = true;
      text.disabled = true;
      file.disabled = true;
      closeButton.disabled = true;
      transferFree.disabled = true;
      try {
        const result = await ctx.api(path + "/stock", { method: "POST",
          body: { text: text.value, transfer_free: transferFree.checked } });
        if (!current()) { popup.close(); return; }
        text.value = ""; file.value = ""; updateSummary();
        status.className = "callout import-result";
        status.textContent = "Импорт завершён.\nДобавлено: " + result.added + " (новые единицы)." +
          "\nВернулись на склад: " + result.restored +
          ".\nПеренесено из других лотов: " + (result.transferred || 0) +
          ".\nПропущено (совпадения в основном складе): " + result.duplicates +
          (result.already_available ? "\nУже в этом товаре: " + result.already_available + "." : "") +
          (result.other_product ? "\nВ основном складе другого товара: " + result.other_product + "." : "") +
          (result.unavailable ? "\nНе могут быть перенесены: " + result.unavailable + "." : "") +
          (result.linked_to_order ? "\nИмеют связанные заказы: " + result.linked_to_order + "." : "") +
          (result.blocked_state ? "\nБлокирующий статус без связанного заказа: " + result.blocked_state + "." : "");
        diagnostics.replaceChildren();
        const skipped = result.diagnostics || [];
        if (skipped.length) {
          const states = { available: "свободен", removed: "убран", reserved: "зарезервирован", sold: "продан" };
          const orderStates = { received: "получен", queued: "ожидает отправки",
            sending: "отправляется", uncertain: "результат отправки неизвестен",
            sent: "отправлен", delivered: "выдан", cancelled: "отменён",
            paused: "приостановлен", held: "требует проверки", waiting_stock: "ожидает склад" };
          const rows = skipped.slice(0, 100).map(item => el("p", { class: "hint", text:
            "Строка " + item.line + " · " + item.source_product_name + " (#" +
            item.source_product_id + ") · " + (states[item.state] || item.state) +
            (item.has_order
              ? " · заказ " + item.order_id + " (" +
                (orderStates[item.order_state] || item.order_state || "статус неизвестен") +
                ", Playerok: " + (item.order_market_status || "неизвестен") + ")" +
                " · попытка отправки: " + (item.delivery_attempted ? "да" : "нет") +
                " · ID финального сообщения: " + (item.has_message_receipt ? "сохранён" : "не сохранён")
              : item.reason === "unavailable" ? " · нет связанного заказа, требуется проверка" : "") +
            (item.can_transfer ? " · доступен для переноса" : "") }));
          diagnostics.append(el("p", { class: "hint", text:
            "Отсутствие сохранённого ID сообщения не доказывает, что данные не отправлялись. " +
            "Перед повторной продажей сверьте переписку и историю заказа." }));
          diagnostics.append(el("details", {},
            el("summary", { text: "Причины пропуска по строкам (" + skipped.length + ")" }),
            el("div", {}, ...rows,
              skipped.length > 100 ? el("p", { class: "hint", text: "Показаны первые 100 строк." }) : null)));
        }
        offset = 0; await refresh();
      } catch (failure) { error.textContent = failure.message; }
      finally {
        uploading = false;
        cancel.disabled = false;
        text.disabled = false;
        file.disabled = false;
        closeButton.disabled = false;
        transferFree.disabled = false;
        notify();
      }
    }), "primary", "upload");
    file.addEventListener("change", async () => {
      const version = ++readVersion;
      error.textContent = "";
      status.className = "hint";
      status.textContent = "";
      diagnostics.replaceChildren();
      // Never leave data from a previous file ready for an accidental upload.
      text.value = "";
      updateSummary();
      const selected = file.files[0];
      if (!selected) { reading = false; fileProblem = false; submit.disabled = false; return; }
      if (selected.size > 1_000_000) {
        reading = false; fileProblem = true; submit.disabled = true;
        error.textContent = "Файл должен быть не больше 1 МБ.";
        return;
      }
      reading = true; fileProblem = false; submit.disabled = true;
      try {
        const contents = new TextDecoder("utf-8", { fatal: true }).decode(await selected.arrayBuffer());
        if (version !== readVersion) return;
        text.value = contents;
        updateSummary();
        status.textContent = "Файл прочитан. Проверьте данные перед загрузкой.";
      } catch {
        if (version === readVersion) {
          fileProblem = true;
          error.textContent = "Не удалось прочитать файл. Сохраните его в UTF-8.";
        }
      } finally {
        if (version === readVersion) {
          reading = false;
          submit.disabled = fileProblem;
        }
      }
    });
    text.addEventListener("input", () => {
      // Manual edits replace the selected TXT (including an in-flight read).
      ++readVersion; reading = false; fileProblem = false; file.value = "";
      submit.disabled = uploading;
      error.textContent = ""; status.className = "hint"; status.textContent = "";
      diagnostics.replaceChildren();
      updateSummary();
    });
    const popup = dialog("Пополнить склад", el("div", {},
      el("p", { class: "body-copy", text: "Одна непустая строка — одна единица товара. До 1000 строк за раз. " + description }),
      el("p", { class: "hint", text: "Дубликаты и уже выданные данные не попадут в свободный склад. Перед загрузкой проверьте поля и число строк." }),
      el("label", { class: "upload-zone" }, icon("file"), el("span", { text: "Выберите TXT-файл" }),
        el("small", { text: "UTF-8 · до 1 МБ" }), file),
      field("Или вставьте данные", text),
      el("label", { class: "hint" }, transferFree,
        " Переносить свободные единицы из основного склада других лотов (только без истории заказов)"),
      el("p", { class: "hint", text: "Опция переноса выключена по умолчанию. Выданные и зарезервированные аккаунты никогда не переносятся. Бонусный склад при импорте не изменяется." }),
      summary, status, diagnostics, error), [cancel, submit]);
    const closeButton = popup.node.querySelector(".modal-head .icon-button");
    popup.node.addEventListener("cancel", event => {
      if (uploading) event.preventDefault();
    });
    popup.node.addEventListener("click", event => {
      if (uploading && event.target === popup.node) event.stopImmediatePropagation();
    }, { capture: true });
    updateSummary();
  }
  await refresh();
  return { isBusy: () => uploading, isDirty: () => uploading };
}

export function renderLink(container, ctx, productId, getProduct, updateProduct, configDirty, onDirty) {
  let original = getProduct().download_payload, saving = false;
  const text = el("textarea", { class: "mono", rows: 5, value: original, spellcheck: false,
    "aria-label": "Ссылка и данные для выдачи" });
  const error = el("p", { class: "form-error", role: "alert" });
  function dirty() { return original !== text.value; }
  const save = button("Сохранить ссылку", () => busy(save, async () => {
    error.textContent = "";
    if (configDirty()) { error.textContent = "Сначала сохраните изменения в настройках и тексте выдачи."; return; }
    const product = getProduct(); saving = true; onDirty();
    try {
      const result = await ctx.api("/products/" + productId + "/link",
        { method: "PUT", body: { payload: text.value, revision: product.revision } });
      if (!ctx.current()) return;
      original = result.download_payload; text.value = original; updateProduct(result); toast("Данные сохранены");
    } catch (failure) { error.textContent = failure.message; }
    finally { saving = false; onDirty(); }
  }), "primary", "check");
  const clear = button("Очистить ссылку", () => {
    text.value = ""; onDirty(); error.textContent = "Ссылка будет удалена после нажатия «Сохранить ссылку».";
  }, "danger", "trash");
  text.addEventListener("input", onDirty);
  container.replaceChildren(el("section", { class: "panel" }, el("h2", { text: "Данные для многократной выдачи" }),
    el("p", { class: "callout", text: "Эти данные получают все покупатели. Для ссылки на программу используйте HTTPS. Если заданы свои поля, первым идёт адрес скачивания, затем остальные значения в выбранном формате." }),
    field("Ссылка и данные", text, "До 1500 символов. Пустое значение удалит сохранённую ссылку."),
    error, el("div", { class: "stock-actions" }, save, clear)));
  return { isDirty: () => dirty() || saving, isBusy: () => saving };
}
