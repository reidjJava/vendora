import { el, button, dialog, confirm, field, loading, number, toast } from "./ui.js";
import { dealStatus, externalLink } from "./chat-content.js";

export function chatControls(ctx, endpoint, current, mutate, checkAccess) {
  async function edit(message) {
    const input = el("textarea", { rows:5, maxLength:4000, value:message.text,
      "aria-label":"Новый текст сообщения" });
    const save = button("Сохранить", async () => {
      if (!input.value.trim() || !current()) return;
      save.disabled = true; input.disabled = true;
      popup.node.dataset.pending = "true";
      const result = await mutate(endpoint + "/messages/" + encodeURIComponent(message.id),
        { method:"PATCH", body:{text:input.value.trim()} });
      popup.node.dataset.pending = "false";
      if (result) popup.close();
      else { save.disabled = false; input.disabled = false; }
    }, "primary");
    const popup = dialog("Изменить сообщение", input, [save]);
    input.focus();
  }
  async function remove(message) {
    if (!(await confirm("Удалить сообщение?", "Сообщение будет удалено из переписки в Playerok.", "Удалить", true)) || !current()) return;
    await mutate(endpoint + "/messages/" + encodeURIComponent(message.id), { method:"DELETE", body:{} });
  }
  async function openDeal(id) {
    const content = el("div", { class:"chat-deal-content" }, loading());
    const popup = dialog("Сделка", content);
    let deal;
    try { deal = await ctx.api(endpoint + "/deals/" + encodeURIComponent(id)); }
    catch (error) {
      if (current()) {
        checkAccess(error);
        if (popup.node.open) content.replaceChildren(el("p", { text:error.message }));
      }
      return;
    }
    if (!current() || !popup.node.open) return;
    const actions = el("div", { class:"stock-actions" });
    const endpointAction = endpoint + "/deals/" + encodeURIComponent(id) + "/actions";
    async function act(action, prompt, label) {
      if (!(await confirm(label + "?", prompt, label, action === "refund")) || !current()) return;
      popup.node.dataset.pending = "true";
      const result = await mutate(endpointAction, {method:"POST",body:{action}}, true);
      popup.node.dataset.pending = "false";
      if (result) { popup.close(); toast("Состояние сделки обновлено."); }
    }
    if (deal.actions?.includes("sent")) actions.append(button("Товар передан", () => act("sent",
      "Подтвердите, что вы уже передали товар покупателю. Статус сделки изменится на «Товар передан».", "Подтвердить передачу"), "primary"));
    if (deal.actions?.includes("refund")) actions.append(button("Вернуть оплату", () => act("refund",
      "Playerok вернёт покупателю " + number(deal.amount) + " ₽ по сделке «" + (deal.name || id) + "». Это действие нельзя отменить в панели.", "Вернуть оплату"), "danger"));
    content.replaceChildren(el("div", {}, el("h3", { text:deal.name || "Сделка" }),
      el("p", { text:number(deal.amount) + " ₽ · " + dealStatus(deal.status) }),
      deal.description ? el("p", { text:deal.description }) : null,
      deal.comment ? el("p", { text:"Комментарий покупателя: " + deal.comment }) : null,
      deal.has_problem ? el("p", { class:"callout warn", text:"По сделке открыта проблема." }) : null,
      externalLink("Сделка в Playerok", "https://playerok.com/deal/" + encodeURIComponent(id)), actions));
    if (deal.actions?.includes("problem") && deal.problem_types?.length) {
      const reason = el("select", { "aria-label":"Причина проблемы" },
        deal.problem_types.map(row => el("option", { value:row.id, text:row.title })));
      const text = el("textarea", { rows:4, maxLength:4000, "aria-label":"Описание проблемы",
        placeholder:"Опишите проблему по сделке" });
      const submit = button("Сообщить о проблеме", async () => {
        if (!text.value.trim() || !current()) return;
        submit.disabled = true; popup.node.dataset.pending = "true";
        const result = await mutate(endpointAction, {method:"POST",body:{action:"problem",
          problem_type:reason.value,text:text.value.trim()}}, true);
        popup.node.dataset.pending = "false";
        if (result) { popup.close(); toast("Обращение передано в Playerok."); }
        else submit.disabled = false;
      });
      content.append(field("Причина проблемы", reason), field("Описание", text), submit);
    }
  }
  return { edit, remove, openDeal };
}
