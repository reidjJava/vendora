import { confirm } from "./ui.js";
export const remote = (ctx, path, body = {}) => ctx.api(path, { method: "POST", body, timeout: 270000 });
export async function perform(ctx, action, target = null, parameters = {}) {
  const quoted = await remote(ctx, "/confirmations", { action, target, parameters });
  if (!ctx.current() || !(await confirm("Подтвердите действие", quoted.summary, "Подтвердить",
    ["delete", "discontinue", "member_revoke", "revoke_invites"].includes(action)))) return null;
  if (!ctx.current()) return null;
  return remote(ctx, "/actions", { action, target, parameters, confirmation: quoted.confirmation });
}
export function money(value, maximum) {
  const match = String(value).trim().match(/^(\d+)(?:[.,](\d{1,2}))?$/);
  if (!match) throw new Error("Введите сумму в рублях, до двух знаков после запятой.");
  const amount = Number(match[1]) * 100 + Number((match[2] || "").padEnd(2, "0"));
  if (!Number.isSafeInteger(amount) || amount > maximum) throw new Error("Сумма превышает допустимый лимит.");
  return amount;
}
export const rubles = value => new Intl.NumberFormat("ru-RU", {style:"currency",currency:"RUB",maximumFractionDigits:2}).format(value / 100);
