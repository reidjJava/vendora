const currency=new Intl.NumberFormat("ru-RU",{style:"currency",currency:"RUB",maximumFractionDigits:2});
const date=new Intl.DateTimeFormat("ru-RU",{day:"numeric",month:"short",timeZone:"UTC"});

export const money=value=>Number.isSafeInteger(value)?currency.format(value/100):"—";
export const dayLabel=day=>date.format(new Date(day+"T12:00:00Z"));
// Missing legacy fields can fall back; an explicitly unknown amount stays unknown.
export function amount(source,...keys){
  for(const key of keys)if(source[key]!==undefined)return source[key];
  return 0;
}
