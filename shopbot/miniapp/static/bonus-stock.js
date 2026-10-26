import {el,button,field,badge,dialog,confirm,copy,busy,toast,loading,empty} from "./ui.js";

// Bonus credentials belong to their own warehouse. Nothing here reads or changes
// the regular product inventory, even if an account string is the same.
export async function renderBonusStock(container,ctx,productId,current,onChanged=()=>{}){
  const path="/products/"+productId+"/bonus/stock";
  let offset=0,generation=0,lastImport=null;
  function resultView(result){
    return el("div",{class:"bonus-import-result",role:"status"},
      el("strong",{text:"Результат загрузки"}),
      el("p",{text:"Добавлено: "+result.added}),
      result.already_bonus?el("p",{text:"Уже в бонусном складе: "+result.already_bonus}):null,
      result.repeated_lines?el("p",{text:"Повторы в загруженном списке: "+result.repeated_lines}):null);
  }
  async function refresh(){
    const version=++generation;
    container.replaceChildren(loading());
    try{
      const data=await ctx.api(path+"?offset="+offset);
      if(!current()||version!==generation)return;
      onChanged(data.total);
      if(!data.units.length&&offset>0){offset=0;return refresh();}
      const add=button("Пополнить бонусный склад",uploadDialog,"primary","upload");
      const clear=button("Очистить свободные",()=>busy(clear,async()=>{
        if(!await confirm("Очистить бонусный склад?",
          "Будут удалены только свободные подарки. Выданные и зарезервированные бонусы останутся.",
          "Очистить",true))return;
        try{
          await ctx.api(path+"/clear",{method:"POST",body:{}});
          if(current()){offset=0;lastImport=null;await refresh();toast("Бонусный склад очищен");}
        }catch(error){toast(error.message||"Не удалось очистить склад","error");}
      }),"secondary","trash");
      clear.disabled=!data.total;
      const list=el("div",{class:"stock-list"});
      if(!data.units.length)list.append(empty("Бонусный склад пуст",
        "Загрузите аккаунты, ключи или промокоды — по одному на строку.",null,"key"));
      for(const unit of data.units){
        const copying=button("",()=>copy(unit.payload),"icon-button","copy");
        copying.setAttribute("aria-label","Копировать бонус "+unit.id);
        const remove=button("",()=>busy(remove,async()=>{
          if(!await confirm("Удалить бонус?",
            "Этот свободный бонус больше не будет выдаваться покупателям.",
            "Удалить",true))return;
          try{
            await ctx.api(path+"/"+unit.id,{method:"DELETE"});
            if(current()){lastImport=null;await refresh();toast("Бонус удалён");}
          }catch(error){toast(error.message||"Не удалось удалить бонус","error");}
        }),"icon-button","trash");
        remove.setAttribute("aria-label","Удалить бонус "+unit.id);
        list.append(el("article",{class:"stock-unit"},
          el("div",{class:"unit-head"},
            el("span",{class:"unit-id",text:"Бонус #"+unit.id}),
            el("div",{class:"unit-actions"},copying,remove)),
          el("pre",{text:unit.payload})));
      }
      const previous=button("Предыдущая",()=>{offset=Math.max(0,offset-20);void refresh();});
      const next=button("Следующая",()=>{offset=data.next_offset;void refresh();});
      previous.disabled=offset===0;
      next.disabled=data.next_offset===null;
      container.replaceChildren(
        el("div",{class:"bonus-stock-heading"},
          el("p",{class:"hint",text:"Отдельные подарки для покупателей."}),
          badge(data.total+" свободно",data.total?"good":"warn")),
        el("p",{class:"hint",text:"Этот склад независим от обычных товаров: загрузка и удаление здесь не меняют основной склад. Повторы проверяются только среди бонусов."}),
        el("p",{class:"hint",text:"Не загружайте один действующий аккаунт одновременно в оба склада, если его нельзя безопасно передать двум людям."}),
        el("div",{class:"stock-actions"},add,clear),
        ... (lastImport ? [resultView(lastImport),list] : [list]));
      if(data.total>20)container.append(el("div",{class:"pagination"},previous,
        el("span",{class:"hint",text:(offset+1)+"–"+(offset+data.units.length)+" из "+data.total}),next));
    }catch(error){
      if(current()&&version===generation)container.replaceChildren(empty(
        "Не удалось открыть бонусный склад",error.message||"Повторите попытку позже.",
        button("Повторить",()=>void refresh(),"secondary","refresh"),"alert"));
    }
  }
  function uploadDialog(){
    const input=el("textarea",{class:"mono upload-text",rows:7,spellcheck:false,
      placeholder:"account1@example.com:password1\naccount2@example.com:password2",
      "aria-label":"Список уникальных бонусов"});
    const file=el("input",{type:"file",accept:".txt,text/plain",
      "aria-label":"Выбрать файл с бонусами"});
    const error=el("p",{class:"form-error",role:"alert"});
    const result=el("div",{class:"bonus-import-feedback"});
    let reading=false,readVersion=0;
    file.addEventListener("change",async()=>{
      const version=++readVersion;
      const picked=file.files?.[0];
      if(!picked){reading=false;submit.disabled=false;return;}
      if(picked.size>1000000){
        reading=false;submit.disabled=false;
        error.textContent="Файл должен быть не больше 1 МБ.";return;
      }
      reading=true;submit.disabled=true;
      try{
        const value=new TextDecoder("utf-8",{fatal:true}).decode(await picked.arrayBuffer());
        if(version!==readVersion)return;
        input.value=value;
        error.textContent="";result.replaceChildren();
      }catch{
        if(version===readVersion)error.textContent="Нужен TXT-файл UTF-8.";
      }finally{
        if(version===readVersion){reading=false;submit.disabled=false;}
      }
    });
    const submit=button("Добавить на склад",()=>busy(submit,async()=>{
      error.textContent="";
      if(reading){error.textContent="Дождитесь чтения файла.";return;}
      const rows=input.value.split(/\r?\n/).filter(x=>x.trim());
      if(!rows.length||rows.length>1000){error.textContent="Добавьте от 1 до 1000 строк.";return;}
      if(new TextEncoder().encode(input.value).length>1000000){
        error.textContent="Данные должны быть не больше 1 МБ.";return;
      }
      try{
        const report=await ctx.api(path,{method:"POST",body:{text:input.value}});
        if(!current())return;
        lastImport=report;offset=0;await refresh();
        if(report.duplicates===0){popup.close();toast("Добавлено бонусов: "+report.added);}
        else result.replaceChildren(resultView(report));
      }catch(failure){error.textContent=failure.message||"Не удалось добавить бонусы.";}
    }),"primary","upload");
    const popup=dialog("Пополнить бонусный склад",el("div",{},
      el("p",{class:"hint",text:"Один бонус — одна строка. Принимаем до 1000 строк или 1 МБ. Проверяются только дубликаты внутри бонусного склада."}),
      field("Вставьте бонусы",input),field("Или загрузите TXT",file),error,result),
    [button("Закрыть",()=>popup.close(),"quiet"),submit]);
  }
  await refresh();
}
