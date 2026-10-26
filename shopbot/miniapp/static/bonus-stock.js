import {el,button,field,badge,dialog,confirm,copy,busy,toast,loading,empty,icon} from "./ui.js";

// Bonus credentials belong to their own warehouse. Nothing here reads or changes
// the regular product inventory, even if an account string is the same.
export async function renderBonusStock(container,ctx,productId,current,onChanged=()=>{},onBusyChange=()=>{}){
  const path="/products/"+productId+"/bonus/stock";
  let offset=0,generation=0,lastImport=null,uploading=false;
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
    const summary=el("p",{class:"hint",role:"status"});
    const readHint=el("p",{class:"hint"});
    let reading=false,readVersion=0,invalidFile=false;
    const lines=()=>input.value.split(/\r?\n/).filter(value=>value.trim());
    function updateState(){
      const count=lines().length;
      summary.textContent="Подготовлено бонусов: "+count+" из 1000.";
      submit.disabled=uploading||reading||invalidFile||!count;
    }
    const cancel=button("Закрыть",()=>popup.close());
    const submit=button("Добавить на склад",()=>busy(submit,async()=>{
      error.textContent="";
      if(reading||invalidFile||uploading||!current())return;
      const rows=lines();
      if(!rows.length||rows.length>1000){error.textContent="Добавьте от 1 до 1000 строк.";return;}
      if(new TextEncoder().encode(input.value).length>1000000){
        error.textContent="Данные должны быть не больше 1 МБ.";return;
      }
      uploading=true;
      onBusyChange(true);
      cancel.disabled=true;
      closeButton.disabled=true;
      input.disabled=true;
      file.disabled=true;
      const payload=input.value;
      try{
        const report=await ctx.api(path,{method:"POST",body:{text:payload}});
        // A successful POST has already committed. Clear the form so the same
        // credentials are never ready for an accidental second submission.
        input.value="";file.value="";invalidFile=false;readHint.textContent="";
        lastImport=report;
        updateState();
        if(current()){
          offset=0;
          await refresh();
          if(report.duplicates===0){popup.close();toast("Добавлено бонусов: "+report.added);}
          else result.replaceChildren(resultView(report));
        }else popup.close();
      }catch(failure){
        error.textContent=failure.message||"Не удалось добавить бонусы.";
      }finally{
        uploading=false;
        onBusyChange(false);
        cancel.disabled=false;
        closeButton.disabled=false;
        input.disabled=false;
        file.disabled=false;
        updateState();
      }
    }).finally(updateState),"primary","upload");
    file.addEventListener("change",async()=>{
      const version=++readVersion;
      const picked=file.files?.[0];
      // Never submit the old pasted list if a replacement file is invalid.
      input.value="";invalidFile=false;reading=false;
      error.textContent="";readHint.textContent="";
      result.replaceChildren();
      updateState();
      if(!picked)return;
      if(picked.size>1000000){
        invalidFile=true;error.textContent="Файл должен быть не больше 1 МБ.";
        updateState();return;
      }
      reading=true;readHint.textContent="Читаем TXT-файл…";updateState();
      try{
        const value=new TextDecoder("utf-8",{fatal:true}).decode(await picked.arrayBuffer());
        if(version!==readVersion||!popup.node.open)return;
        input.value=value;
        readHint.textContent="Файл прочитан. Проверьте данные перед загрузкой.";
      }catch{
        if(version===readVersion){
          invalidFile=true;
          readHint.textContent="";
          error.textContent="Нужен TXT-файл UTF-8.";
        }
      }finally{
        if(version===readVersion){
          reading=false;updateState();
        }
      }
    });
    input.addEventListener("input",()=>{
      // Typing takes precedence over an unfinished file read.
      ++readVersion;reading=false;invalidFile=false;file.value="";
      error.textContent="";readHint.textContent="";
      result.replaceChildren();
      updateState();
    });
    const popup=dialog("Пополнить бонусный склад",el("div",{},
      el("p",{class:"body-copy",text:"Один бонус — одна строка. До 1000 строк за раз. Дубликаты проверяются только внутри бонусного склада."}),
      el("label",{class:"upload-zone"},icon("file"),
        el("span",{text:"Выберите TXT-файл"}),el("small",{text:"UTF-8 · до 1 МБ"}),file),
      field("Или вставьте данные",input),summary,readHint,error,result),[cancel,submit]);
    const closeButton=popup.node.querySelector(".modal-head .icon-button");
    popup.node.addEventListener("cancel",event=>{
      if(uploading)event.preventDefault();
    });
    popup.node.addEventListener("click",event=>{
      if(uploading&&event.target===popup.node)event.stopImmediatePropagation();
    },{capture:true});
    popup.node.addEventListener("close",()=>{++readVersion;});
    updateState();
  }
  await refresh();
  return {isBusy:()=>uploading};
}
