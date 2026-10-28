import { el, icon, button, badge, field, dialog, confirm, empty, busy, toast, number } from "./ui.js";

function productState(item) {
  const account = item.kind === "account";
  const available = Number(item.available) || 0;
  const low = account && available <= item.low_stock;
  const supplied = account ? available > 0 : Boolean(item.has_link);
  const linked = item.active_listings === undefined || Number(item.active_listings) > 0;
  if (!item.enabled) return {kind:"muted", title:account ? number(available)+" шт." : "На паузе",
    detail:"Выдача отключена", priority:2};
  if (!supplied) return {kind:"warn", title:account ? "0 шт." : "Нет ссылки",
    detail:account ? "Нет в наличии" : "Настройте ссылку", priority:0};
  if (!linked) return {kind:"warn", title:account ? number(available)+" шт." : "Не привязан",
    detail:"Нет лота Playerok", priority:0};
  if (low) return {kind:"warn", title:number(available)+" шт.", detail:"Мало товара", priority:0};
  return {kind:"good", title:account ? number(available)+" шт." : "Готов к продаже",
    detail:account ? "В наличии" : "Ссылка настроена", priority:3};
}

export function productRow(item, ctx) {
  const unique = item.kind === "account", status = productState(item);
  return el("button", { type:"button", class:"product-row", onclick:()=>ctx.open(item.id) },
    el("span", {class:"product-icon "+(unique?"":"program")},icon(unique?"key":"link")),
    el("span", {class:"product-description"},
      el("span", {class:"product-name",text:item.name}),
      el("span", {class:"product-kind",text:unique?"Аккаунты и ключи":"Программа · ссылка"}),
      item.bonus_available > 0 ? el("span",{class:"product-kind",text:"Бонусный склад: "+number(item.bonus_available)}):null),
    el("span", {class:"product-stock product-status-"+status.kind},
      el("strong", {text:status.title}),el("span", {text:status.detail})), icon("right"));
}

const sorters = [
  ["attention","Сначала проблемные"],
  ["new","Сначала новые"],
  ["old","Сначала старые"],
  ["name","Название А–Я"],
  ["name-desc","Название Я–А"],
  ["stock-asc","Меньше остатков"],
  ["stock-desc","Больше остатков"],
];
const categories = [["all","Все"],["active","Активные"],["paused","На паузе"],["low","Мало товара"]];
const productLow = item => item.kind === "account" && item.available <= item.low_stock;
const sortName = new Intl.Collator("ru", {sensitivity:"base",numeric:true});
function sortProducts(rows, mode) {
  const sorted = rows.slice();
  const byNewest = (a,b) => (b.created_at || "").localeCompare(a.created_at || "") || b.id-a.id;
  const stock = item => item.kind === "account" ? Number(item.available)||0
    : item.has_link ? Number.MAX_SAFE_INTEGER : 0;
  sorted.sort((a,b) => {
    if(mode==="name")return sortName.compare(a.name,b.name) || byNewest(a,b);
    if(mode==="name-desc")return sortName.compare(b.name,a.name) || byNewest(a,b);
    if(mode==="old")return -byNewest(a,b);
    if(mode==="stock-asc")return stock(a)-stock(b) || byNewest(a,b);
    if(mode==="stock-desc")return stock(b)-stock(a) || byNewest(a,b);
    if(mode==="attention")return productState(a).priority-productState(b).priority || byNewest(a,b);
    return byNewest(a,b);
  });
  return sorted;
}

export async function renderCatalog(main, ctx) {
  let data = await ctx.api("/products");
  if (!ctx.current()) return;
  let filter = "all", selecting = false, sort = "attention", bulkRunning = false;
  const selected = new Set();
  const search = el("input",{type:"search",placeholder:"Найти товар…","aria-label":"Найти товар"});
  const count = el("span",{class:"catalog-count"});
  const filters = el("div",{class:"catalog-filters",role:"group","aria-label":"Фильтр товаров"});
  const list = el("div",{class:"catalog-results"});
  const selectButton = button("Выбрать",()=>{selecting=!selecting;selected.clear();refresh();},"secondary small","check");
  const sortInput = el("select",{class:"catalog-sort","aria-label":"Сортировка товаров"},
    sorters.map(([value,label])=>el("option",{value,text:label})));
  sortInput.value=sort;
  const bar=el("section",{class:"catalog-bulk",hidden:true,"aria-label":"Массовые действия"});
  const status=el("strong",{class:"catalog-selected",role:"status"});
  const selectionTools=el("div",{class:"catalog-selection-tools",hidden:true});
  const selectVisible=button("Выбрать все найденные",()=>{
    const matches=visible();
    if(matches.length>100)toast("Можно выбрать не более 100 товаров за раз.");
    for(const item of matches) {
      if(selected.size>=100)break;
      selected.add(item.id);
    }
    refresh();
  },"quiet small","check");
  const reset=button("Снять выбор",()=>{selected.clear();refresh();},"quiet small","close");
  const enable=button("Включить",()=>void batch("enable"),"secondary small","play");
  const pause=button("На паузу",()=>void batch("pause"),"secondary small","pause");
  const archive=button("Архивировать",()=>void batch("archive"),"danger small","trash");
  // Keep full accessible action names, but use short visual labels on phones.
  for(const [control,label,glyph,compact] of [
    [selectVisible,"Выбрать все найденные","check","Все"],
    [reset,"Снять выбор","close","Снять"],
    [enable,"Включить","play","Вкл"],
    [pause,"На паузу","pause","Пауза"],
    [archive,"Архивировать","trash","Архив"]
  ]){
    control.setAttribute("aria-label",label);
    control.replaceChildren(icon(glyph),
      el("span",{class:"catalog-full-label",text:label}),
      el("span",{class:"catalog-short-label",text:compact}));
  }
  selectionTools.append(selectVisible,reset);
  bar.append(status,el("div",{class:"catalog-bulk-actions"},enable,pause,archive));
  const page=el("div",{class:"catalog-page"},
    el("div",{class:"catalog-heading"},
      el("div",{},el("h1",{text:"Товары и склад"}),
        el("p",{text:"Каталог, данные и настройки выдачи."})),
      button("Новый товар",ctx.create,"primary","plus")),
    el("div",{class:"catalog-tools"},
      el("label",{class:"catalog-search"},icon("search"),search),
      el("div",{class:"catalog-controls"},
        filters,el("div",{class:"catalog-sort-actions"},sortInput,selectButton))),
    el("div",{class:"catalog-summary"},count,selectionTools),list,bar);
  function matchesFilter(item, mode) {
    if(mode==="active")return Boolean(item.enabled);
    if(mode==="paused")return !item.enabled;
    if(mode==="low")return productLow(item);
    return true;
  }
  function searched() {
    const query=search.value.trim().toLocaleLowerCase("ru");
    return data.products.filter(item=>item.name.toLocaleLowerCase("ru").includes(query));
  }
  function visible() {
    return sortProducts(searched().filter(item=>matchesFilter(item,filter)),sort);
  }
  async function batch(action) {
    const targets=data.products.filter(item=>selected.has(item.id));
    if(!targets.length || bulkRunning)return;
    const label=action==="enable"?"Включить":action==="pause"?"Приостановить":"Архивировать";
    const destructive=action==="archive";
    const explanation=destructive
      ? "Свободные данные основного склада этих товаров будут безвозвратно удалены, ссылки очищены, а связанные объявления отключены. История сделок сохранится."
      : action==="pause"
        ? "Автоматическая выдача выбранных товаров будет остановлена. Включить её можно позднее."
        : "Автоматическая выдача для выбранных товаров будет включена. Проверьте наличие данных и привязку объявлений.";
    if(!await confirm(label+" "+targets.length+" товаров?",explanation,label,destructive))return;
    const command=action==="enable"?enable:action==="pause"?pause:archive;
    await busy(command,async()=>{
      bulkRunning=true;
      refresh();
      try {
        const result=await ctx.api("/products/bulk",{
          method:"POST",body:{action,items:targets.map(item=>({id:item.id,revision:item.revision}))}
        });
        if(!ctx.current())return;
        // The mutation is already committed. Never leave its stale selection
        // available for another write if the following GET fails.
        selected.clear();selecting=false;
        try {
          data=await ctx.api("/products");
        } catch (error) {
          if(!ctx.current())return;
          main.replaceChildren(empty("Изменения применены, но каталог не обновился",
            "Обновлено товаров: "+result.updated+". Не повторяйте действие — обновите каталог, чтобы увидеть актуальные остатки и статусы.",
            button("Обновить каталог",()=>ctx.reload(),"primary","refresh"),"alert"));
          return;
        }
        if(!ctx.current())return;
        refresh();
        toast("Обновлено товаров: "+result.updated);
      } finally {
        bulkRunning=false;
      }
    });
    // busy() re-enables its own button; restore the selection-based disabled state.
    if(ctx.current() && page.isConnected) refresh();
  }
  function refresh() {
    if(!ctx.current())return;
    const found=searched(),products=visible();
    filters.replaceChildren(...categories.map(([value,label])=>{
      const qty=found.filter(item=>matchesFilter(item,value)).length;
      const control=el("button",{type:"button",class:"filter"+(value===filter?" active":""),
        "aria-pressed":String(value===filter),disabled:bulkRunning,onclick:()=>{filter=value;refresh();
          filters.querySelector(".filter.active")?.focus({preventScroll:true});},
        text:label+" · "+qty});
      return control;
    }));
    count.textContent="Показано "+products.length+" из "+data.products.length;
    search.disabled=bulkRunning;
    sortInput.disabled=bulkRunning;
    selectButton.disabled=bulkRunning;
    bar.setAttribute("aria-busy",String(bulkRunning));
    selectButton.replaceChildren(icon(selecting?"close":"check"),selecting?"Готово":"Выбрать");
    selectButton.setAttribute("aria-pressed",String(selecting));
    bar.hidden=!selecting;
    selectionTools.hidden=!selecting;
    page.classList.toggle("is-selecting",selecting);
    status.textContent=bulkRunning ? "Выполняется…" : "Выбрано: "+selected.size;
    for(const control of [enable,pause,archive,reset])control.disabled=bulkRunning||!selected.size;
    selectVisible.disabled=bulkRunning||!products.length||selected.size>=100;
    const rows=el("div",{class:"product-list"});
    for(const item of products) {
      const checked=selected.has(item.id);
      const toggle=()=>{
        const hadFocus=rows.contains(document.activeElement);
        const checkboxFocused=document.activeElement?.matches?.(".catalog-checkbox input");
        if(checked)selected.delete(item.id);
        else if(selected.size>=100){toast("Можно выбрать не более 100 товаров.");return;}
        else selected.add(item.id);
        refresh();
        if(hadFocus){
          const replacement=[...list.querySelectorAll(".catalog-select-row")]
            .find(node=>node.dataset.productId===String(item.id));
          replacement?.querySelector(checkboxFocused?".catalog-checkbox input":".product-row")
            ?.focus({preventScroll:true});
        }
      };
      const row=productRow(item,selecting?{open:toggle}:ctx);
      row.disabled=bulkRunning;
      if(selecting) {
        row.setAttribute("aria-pressed",String(checked));
        rows.append(el("div",{class:"catalog-select-row"+(checked?" selected":""),"data-product-id":item.id},
          el("label",{class:"catalog-checkbox","aria-label":"Выбрать "+item.name},
            el("input",{type:"checkbox",checked,disabled:bulkRunning,onchange:toggle,"aria-label":"Выбрать "+item.name})),
          row));
      } else rows.append(row);
    }
    list.replaceChildren(products.length?rows:empty(data.products.length
      ?"Ничего не найдено":"Здесь будут ваши товары",
      data.products.length?"Измените поиск или фильтр, чтобы увидеть другие товары."
        :"Добавьте аккаунты, ключи или программу со ссылкой скачивания.",
      data.products.length?button("Сбросить фильтры",()=>{
        search.value="";filter="all";refresh();
      },"secondary","refresh"):button("Создать первый товар",ctx.create,"primary","plus")));
  }
  sortInput.addEventListener("change",()=>{sort=sortInput.value;refresh();});
  search.addEventListener("input",refresh);
  main.replaceChildren(page);
  // Fixed mobile action dock must sit above the *actual* Telegram tab bar,
  // including safe-area and WebApp inset sizes which differ by device.
  const nav=document.querySelector(".bottom-nav");
  let navObserver;
  if(nav&&typeof ResizeObserver!=="undefined"){
    const measure=()=>{
      if(!ctx.current()||!page.isConnected){navObserver?.disconnect();return;}
      const visible=nav.getBoundingClientRect();
      bar.style.setProperty("--catalog-nav-height",
        Math.ceil(Math.max(0,window.innerHeight-visible.top))+"px");
    };
    navObserver=new ResizeObserver(measure);
    navObserver.observe(nav);
    // Observe the page too so leaving the catalog releases this observer.
    navObserver.observe(page);
    measure();
  }
  refresh();
  return {isBusy:()=>bulkRunning,dispose(){navObserver?.disconnect();}};
}

export function createProductDialog(ctx) {
  const name = el("input", { type: "text", placeholder: "Например, ключ активации", maxLength: 100, required: true, autocomplete: "off" });
  const options = el("div", { class: "kind-options" });
  for (const [value, title, text, glyph] of [
    ["account", "Аккаунты и ключи", "Одна единица — одна покупка", "key"],
    ["link", "Программы и ссылки", "Одни данные для всех покупок", "link"],
  ]) options.append(el("label", { class: "kind-option" },
    el("input", { type: "radio", name: "product-kind", value, checked: value === "account" }), icon(glyph),
    el("strong", { text: title }), el("span", { text })));
  const error = el("p", { class: "form-error", role: "alert" });
  const content = el("form", {}, field("Название товара", name), el("fieldset", { class: "kind-fieldset" }, el("legend", { class: "field-label", text: "Как выдавать товар" }), options), error);
  const cancel = button("Отмена", () => popup.close());
  const submit = button("Создать товар", () => content.requestSubmit(), "primary", "plus");
  const popup = dialog("Новый товар", content, [cancel, submit]);
  const closeButton = popup.node.querySelector(".modal-head .icon-button");
  const inputs = [...content.querySelectorAll("input")];
  let creating = false;
  // A pending create can succeed even if the browser loses its response.
  // Keep its dialog visible rather than silently creating a hidden product.
  popup.node.addEventListener("cancel", event => {
    if (creating) event.preventDefault();
  });
  popup.node.addEventListener("click", event => {
    if (creating && event.target === popup.node) event.stopImmediatePropagation();
  }, {capture:true});
  content.addEventListener("submit", async event => {
    event.preventDefault();
    await busy(submit, async () => {
      error.textContent = "";
      const title = name.value.trim();
      if (!title) { error.textContent = "Укажите название товара."; name.focus(); return; }
      const kind = content.querySelector('input[name="product-kind"]:checked').value;
      creating = true;
      popup.node.dataset.pending="true";
      cancel.disabled = true;
      if (closeButton) closeButton.disabled = true;
      for (const input of inputs) input.disabled = true;
      try {
        const product = await ctx.api("/products", { method: "POST", body: { name: title, kind } });
        popup.close(); toast("Товар создан");
        if (ctx.current()) await ctx.open(product.id);
      } catch (problem) { error.textContent = problem.message; }
      finally {
        creating = false;
        popup.node.dataset.pending="false";
        cancel.disabled = false;
        if (closeButton) closeButton.disabled = false;
        for (const input of inputs) input.disabled = false;
      }
    });
  });
  name.focus();
}
