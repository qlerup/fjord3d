/* Slicer file picker. It has its own folder cursor so opening a model never
   navigates the user's library behind the slicer. */
(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  const el = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  };
  const tr = text => window.Fjord3DI18n?.translateText(text) || text;
  const button = (label, cls, click, icon) => {
    const node = el("button", cls);
    node.type = "button";
    if (icon) node.innerHTML = icon;
    if (label) node.append(el("span","",label));
    node.onclick = click;
    return node;
  };

  window.bindSlicePicker = ({api, uiIcon, initialFolder, destination, children, canOpen, upload, openModels, ready}) => {
    const picker = $("slicePicker"), drop = $("pickerDrop"), submit = $("pickerOpen"), local = $("pickerInput");
    const place = $("pickerPlacement"), output = $("pickerStatus"), overlay = $("sliceDropOverlay");
    const selected = new Map(), search = $("pickerSearch"), items = $("pickerList");
    let folder = "", files = [], version = 0, pending = false;
    const message = (text="", error=false) => {
      output.classList.toggle("error",error);
      output.textContent=text;
    };
    function update() {
      submit.disabled = pending || !selected.size;
      submit.textContent = tr("Indlæs model") + (selected.size ? " ("+selected.size+")" : "");
      drop.disabled = $("pickerClose").disabled = place.disabled = pending;
      items.inert = $("pickerPath").inert = pending;
    }
    function render() {
      const match = name => name.toLowerCase().includes(search.value.trim().toLowerCase());
      const rows = document.createDocumentFragment();
      for (const child of children(folder).filter(item=>match(item.name))) {
        const row = button(child.name,"picker-row folder",()=>browse(child.path),uiIcon("folder"));
        row.insertAdjacentHTML("beforeend",uiIcon("next"));
        rows.append(row);
      }
      for (const file of files.filter(item=>match(item.filename))) {
        const row = button(file.filename,"picker-row",()=>{
          if (selected.has(file.id)) selected.delete(file.id);
          else selected.set(file.id,file);
          row.setAttribute("aria-pressed",String(selected.has(file.id)));
          update();
        },uiIcon("box"));
        if (file.thumb_url) {
          const image = el("img");
          image.src=file.thumb_url;
          image.alt="";
          image.loading="lazy";
          row.firstElementChild.replaceWith(image);
        }
        row.title=file.filename;
        row.setAttribute("aria-pressed",String(selected.has(file.id)));
        row.append(el("small","",(file.file_size/1048576).toFixed(1)+" MB"));
        rows.append(row);
      }
      if (!rows.childNodes.length) rows.append(el("p","hint",tr("Ingen modeller eller mapper fundet.")));
      items.replaceChildren(rows);
      items.scrollTop=0;
    }
    async function browse(path) {
      const token = ++version;
      folder=path;
      search.value="";
      const nav=$("pickerPath");
      nav.replaceChildren(button(tr("Mapper"),"",()=>browse(""),uiIcon("folder")));
      const parts=folder.split("/").filter(Boolean);
      parts.forEach((name,i)=>{
        nav.insertAdjacentHTML("beforeend",uiIcon("next"));
        nav.append(button(name,"",()=>browse(parts.slice(0,i+1).join("/"))));
      });
      nav.scrollLeft=nav.scrollWidth;
      files=[];
      render();
      if (!pending) message(tr("Henter modeller…"));
      try {
        const data = await api("/api/files?folder="+encodeURIComponent(folder));
        if (version!==token || !picker.open) return;
        files=(data.items||[]).filter(canOpen).sort((a,b)=>a.filename.localeCompare(b.filename,undefined,{numeric:true}));
        render();
        if (!pending) message();
      } catch (error) { if (version===token && !pending) message(error.message,true); }
    }
    function show() {
      if (!ready() || pending) return;
      selected.clear();
      $("pickerDestination").textContent=destination();
      place.value="active";
      update();
      picker.showModal();
      browse(initialFolder());
    }
    async function accept(models) {
      await openModels(models,place.value==="separate");
      picker.close();
    }
    async function localFiles(list) {
      if (!list.length || pending) return;
      if (!picker.open) show();
      if (!picker.open) return;
      if (list.some(f=>!f.size || !/\.(stl|3mf)$/i.test(f.name) || /\.gcode\.3mf$/i.test(f.name))) {
        message(tr("Vælg STL- eller 3MF-modeller uden G-kode."),true);
        return;
      }
      pending=true;
      update();
      try {
        for (const [i,file] of list.entries()) {
          const item = await upload(file,destination(),percent=>message((i+1)+"/"+list.length+" · "+file.name+" · "+percent+" %"));
          if (!canOpen(item)) throw Error(tr("Modellen kunne ikke åbnes."));
          selected.set(item.id,item);
        }
        await accept([...selected.values()]);
      } catch(error) {
        message(error.message,true);
      } finally {pending=false; update();}
    }
    submit.onclick=async()=>{
      if (!selected.size || pending) return;
      pending=true;
      update();
      try { await accept([...selected.values()]); }
      catch(error) { message(error.message,true); }
      finally { pending=false; update(); }
    };
    local.onchange=()=>{ const files=Array.from(local.files); local.value=""; localFiles(files); };
    drop.onclick=()=>local.click();
    search.oninput=render;
    $("pickerClose").onclick=()=>picker.close();
    picker.onkeydown=e=>e.stopPropagation();
    picker.oncancel=e=>{ if(pending)e.preventDefault(); };
    picker.onclose=()=>{ version++; selected.clear(); message(); };
    for (const id of ["openSlicerPicker","sliceLoadModel","emptyPlateLoad","treeAdd"]) {
      if ($(id)) $(id).onclick=show;
    }
    function resetDrag() {
      overlay.classList.add("hidden");
      drop.classList.remove("dragging");
    }
    for (const target of [$("sliceModal"),picker]) {
      for (const name of ["dragenter","dragover","dragleave","drop"]) {
        target.addEventListener(name, e=>{
          if (!e.dataTransfer?.types.includes("Files") && name!=="dragleave") return;
          e.preventDefault();
          e.stopPropagation();
          if (name==="dragleave") {
            if (!target.contains(e.relatedTarget)) resetDrag();
          } else if (name==="drop") {
            resetDrag();
            localFiles(Array.from(e.dataTransfer.files));
          } else {
            e.dataTransfer.dropEffect="copy";
            if (target===picker) drop.classList.add("dragging");
            else {
              $("sliceDropDest").textContent=destination();
              overlay.classList.remove("hidden");
            }
          }
        });
      }
    }
    return show;
  };

  window.bindPlateName = ({active,rename}) => {
    const dialog=$("plateNameDialog"), input=$("plateName");
    let plate;
    $("renameWorkPlate").onclick=()=>{
      plate=active();
      if (!plate) return;
      input.value=plate.name;
      dialog.showModal();
      input.select();
    };
    $("plateNameCancel").onclick=$("plateNameClose").onclick=()=>dialog.close();
    $("plateNameForm").onsubmit=()=>{
      if (plate===active()) rename(plate,input.value.trim());
    };
  };

  window.renderSliceTree = ({plates, active, select, choose, selection, remove, uiIcon}) => {
    const nav=$("workPlates"), tree=$("plateTree"), move=$("movePartTo");
    const open = new Set([...tree.querySelectorAll("details[open]")].map(d=>d.dataset.key));
    const known = new Set([...tree.querySelectorAll("details")].map(d=>d.dataset.key));
    const scroll = nav.scrollLeft;
    nav.replaceChildren();
    tree.replaceChildren();
    move.replaceChildren(new Option(tr("Flyt del til…"),""));
    function branch(parent,key,title,expanded,icon) {
      const details=el("details"), summary=el("summary");
      details.dataset.key=key;
      details.open=expanded || open.has(key) || !known.has(key);
      summary.innerHTML=uiIcon(icon);
      summary.append(el("span","",title));
      summary.title=title;
      details.append(summary);
      parent.append(details);
      return details;
    }
    for (const [i,plate] of plates.entries()) {
      const current=plate===active;
      const title=tr("Plade")+" "+(i+1)+(plate.name ? " · "+plate.name : "");
      const tab=button(String(i+1).padStart(2,"0"),"work-plate",()=>select(plate));
      tab.title=title+" · "+(plate.focus?.file.filename || tr("Tom plade"));
      tab.setAttribute("aria-pressed",String(current));
      tab.setAttribute("aria-label",tab.title);
      nav.append(tab);
      if (!current) move.append(new Option(title,plate.id));
      const entry=branch(tree,"p"+plate.id,title,current,"layers");
      entry.className="tree-plate";
      entry.classList.toggle("selected",current);
      const head=entry.firstElementChild;
      head.append(el("small","",plate.parts.length));
      if (plates.length>1) {
        const close=button("","icon-btn",e=>{ e.preventDefault(); e.stopPropagation(); remove(plate); },uiIcon("x"));
        close.setAttribute("aria-label",tr("Fjern plade")+" "+(i+1));
        head.append(close);
      }
      if (!plate.parts.length) {
        entry.append(button(tr("Tom plade"),"tree-part",()=>select(plate),uiIcon("plus")));
      }
      const groups=new Map();
      for (const part of plate.parts) {
        if (!groups.has(part.group)) {
          const model=branch(entry,plate.id+"m"+part.group,part.model,current && plate.focus===part,"box");
          model.firstElementChild.querySelector("span").onclick=e=>{
            e.preventDefault();
            choose(plate,part);
          };
          groups.set(part.group,model);
        }
        const item=button(part.name,"tree-part",()=>choose(plate,part),uiIcon("file"));
        item.title=part.file.filename;
        item.setAttribute("aria-pressed",String(current && plate.focus===part && !selection));
        const parent=groups.get(part.group);
        parent.append(item);
        for (const [j,object] of (part.structure || []).entries()) {
          const model=branch(parent,plate.id+"obj"+part.id+"-"+j,object.name,false,"box");
          const branchKey="object-"+j;
          const head=model.firstElementChild.querySelector("span");
          head.onclick=e=>{ e.preventDefault(); choose(plate,part,branchKey); };
          head.classList.toggle("native-selected",current && plate.focus===part && selection===branchKey);
          for (const [k,name] of object.parts.entries()) {
            const key="piece-"+object.ranges[k][0];
            const leaf=button(name,"tree-native",()=>choose(plate,part,key),uiIcon("file"));
            leaf.setAttribute("aria-pressed",String(current && plate.focus===part && selection===key));
            if (current && plate.focus===part && selection===key) model.open=true;
            model.append(leaf);
          }
        }
      }
    }
    move.append(new Option(tr("Ny plade"),"new"));
    move.disabled=$("removePart").disabled=!active.focus;
    $("arrangeParts").disabled=active.parts.length<2;
    $("allWorkPlates").hidden=plates.length<2;
    $("emptyPlateLoad").hidden=!!active.focus;
    nav.scrollLeft=scroll;
    nav.querySelector('[aria-pressed="true"]')?.scrollIntoView({block:"nearest",inline:"nearest"});
  };
})();
