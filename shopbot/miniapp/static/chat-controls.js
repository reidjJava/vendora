import { el, button, dialog, confirm, loading, number, toast } from "./ui.js";
import { dealStatus, externalLink } from "./chat-content.js";

export function chatControls(ctx, endpoint, current, mutate, checkAccess) {
  async function openDeal(id) {
    const content = el("div", { class:"chat-deal-content" }, loading());
    const popup = dialog("Сделка", content);
    let deal;
    try { deal = await ctx.api(endpoint + "/deals/" + encodeURIComponent(id)); }
    catch (error) {
      if (current()) {
        checkAccess(error);
        if (popup.node.open) content.replaceChildren(el("p", { text:error.message }),
          externalLink("Открыть сделку в Playerok", "https://playerok.com/deal/" + encodeURIComponent(id)));
      }
      return;
    }
    if (!current() || !popup.node.open) return;
    const actions = el("div", { class:"stock-actions chat-deal-actions" });
    const navigation = el("div", { class:"chat-deal-navigation" });
    const navigationStatus = el("p", { class:"hint", role:"status", hidden:true });
    const status = el("p", { class:"callout warn", role:"status", hidden:true });
    let pending = false;
    const openLocal = button("Проверить автовыдачу в Vendora", async () => {
      if (pending || !current() || !popup.node.open) return;
      openLocal.disabled = true;
      openLocal.setAttribute("aria-busy", "true");
      navigationStatus.hidden = false;
      navigationStatus.textContent = "Проверяем заказ в Vendora…";
      try {
        // Chat deals may exist on Playerok without a locally observed order.
        // Verify tenant-scoped existence before leaving the conversation.
        const order = await ctx.api("/orders/" + encodeURIComponent(id));
        if (!current() || !popup.node.open) return;
        if (order?.id !== id) throw new Error("Vendora вернула несоответствующий заказ. Повторите проверку.");
        navigationStatus.hidden = true;
        await ctx.order(id);
      } catch (error) {
        if (current() && popup.node.open) {
          checkAccess(error);
          navigationStatus.hidden = false;
          navigationStatus.textContent = [400, 404].includes(error.status)
            ? "Эта сделка пока отсутствует в заказах Vendora. Проверьте её в Playerok."
            : error.message || "Не удалось проверить заказ. Повторите попытку.";
        }
      } finally {
        openLocal.disabled = false;
        openLocal.removeAttribute("aria-busy");
      }
    }, "secondary", "file");
    navigation.append(openLocal, navigationStatus);
    const endpointAction = endpoint + "/deals/" + encodeURIComponent(id) + "/actions";
    async function act(action, prompt, label) {
      if (pending || !current() || !popup.node.open) return;
      pending = true;
      const buttons = [...actions.querySelectorAll("button"), ...navigation.querySelectorAll("button")];
      buttons.forEach(node => { node.disabled = true; });
      try {
        if (!(await confirm(label + "?", prompt, label, action === "refund")) || !current() || !popup.node.open) return;
        status.hidden = false;
        status.textContent = action === "refund" ? "Возвращаем оплату…" : "Подтверждаем передачу…";
        popup.node.dataset.pending = "true";
        actions.setAttribute("aria-busy", "true");
        const result = await mutate(endpointAction, {method:"POST",body:{action}});
        if (result) {
          popup.close();
          toast(action === "refund" ? "Оплата возвращена покупателю." : "Передача товара подтверждена.");
        }
      } catch (error) {
        if (current() && popup.node.open) {
          status.hidden = false;
          status.textContent = error.message || "Не удалось выполнить действие со сделкой.";
        }
      } finally {
        pending = false;
        popup.node.dataset.pending = "false";
        actions.removeAttribute("aria-busy");
        buttons.forEach(node => { node.disabled = false; });
      }
    }
    if (deal.actions?.includes("sent")) actions.append(button("Товар передан", () => act("sent",
      "Подтвердите, что вы уже передали товар покупателю. Статус сделки изменится на «Товар передан».", "Подтвердить передачу"), "primary"));
    if (deal.actions?.includes("refund")) actions.append(button("Вернуть оплату", () => act("refund",
      "Playerok вернёт покупателю " + number(deal.amount) + " ₽ по сделке «" + (deal.name || id) + "». Это действие нельзя отменить в панели.", "Вернуть оплату"), "danger"));
    content.replaceChildren(el("div", { class:"chat-deal-details" }, el("h3", { text:deal.name || "Сделка" }),
      el("p", { text:number(deal.amount) + " ₽ · " + dealStatus(deal.status) }),
      deal.description ? el("p", { text:deal.description }) : null,
      deal.comment ? el("p", { text:"Комментарий покупателя: " + deal.comment }) : null,
      deal.has_problem ? el("p", { class:"callout warn", text:"По сделке открыта проблема." }) : null,
      deal.notice ? el("p", { class:"callout warn", text:deal.notice }) : null,
      externalLink("Сделка в Playerok", "https://playerok.com/deal/" + encodeURIComponent(id))),
      navigation, status, actions);

  }
  return { openDeal };
}
