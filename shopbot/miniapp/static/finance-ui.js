import { el } from "./ui.js";

export const CATEGORY = {advertising:"Реклама",subscriptions:"Подписки",services:"Сервисы",other:"Другое"};
export const KIND = {main:"Основной склад",bonus:"Склад бонусов"};

export const money = value => Number.isSafeInteger(value)
  ? new Intl.NumberFormat("ru-RU", {style:"currency",currency:"RUB"}).format(value/100)
  : "Не определено";

export function parseRubles(text) {
  const value = String(text).trim().replace(",", ".");
  if (!/^(0|[1-9]\d{0,11})(?:\.\d{1,2})?$/.test(value)) {
    throw new Error("Введите сумму в рублях с точностью до копеек.");
  }
  const parts = value.split(".");
  const cents = BigInt(parts[0]) * 100n + BigInt((parts[1] || "").padEnd(2, "0"));
  if (cents > BigInt(Number.MAX_SAFE_INTEGER)) {
    throw new Error("Слишком большая сумма.");
  }
  return Number(cents);
}
export function textInput(type, placeholder, value = "") {
  return el("input", {type, placeholder, value:String(value), autocomplete:"off"});
}
export function select(rows, value) {
  return el("select", {}, rows.map(([id,label]) => el("option", {value:id, selected:id===value}, label)));
}
export function stamp() {
  const now = new Date();
  return [now.getFullYear(), String(now.getMonth()+1).padStart(2,"0"),
    String(now.getDate()).padStart(2,"0")].join("-");
}
export function formLayout(...rows) { return el("div",{class:"finance-form"},rows); }
export function infoLine(title, value, hint="") {
  return el("div",{class:"finance-info-line"},el("div",{},
    el("strong",{text:title}),hint?el("p",{class:"hint",text:hint}):null),
    el("strong",{text:value}));
}

