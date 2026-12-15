/* The library and slicer mount the same panel. It only renders normalized
   LAN reports. Selection, camera lifetime and commands stay in printers.js. */
window.initPrinterOverview = function ({el, uiIcon, tr, inSlicer, showSetup, canUse}) {
  const box=el("lanDetail"), body=el("lanDetailBody"), setup=el("lanDetailSetup");
  let detail=null;
  const states={IDLE:"Klar", RUNNING:"Printer nu", PREPARE:"Forbereder", FINISH:"Færdig",
    FAILED:"Fejl", PAUSE:"På pause", PAUSED:"På pause"};
  const temp=n=>n==null ? "—" : Math.round(n)+"°";
  const pair=(v,t)=>temp(v)+(t==null ? "" : " / "+temp(t));
  const combine=(...values)=>values.filter(Boolean).join(" · ");
  const create=(name, cls, text)=>{
    const node=document.createElement(name);
    if (cls) node.className=cls;
    if (text!=null) node.textContent=text;
    return node;
  };
  function icon(name) {
    const span=create("span","lan-symbol");
    span.innerHTML=uiIcon(name);
    return span;
  }
  function picture(image,url) {
    if (image.getAttribute("src")===(url || null)) return;
    image.hidden=true;
    if (!url) {image.removeAttribute("src");return;}
    image.onload=()=>{image.hidden=false;};
    image.onerror=()=>{image.hidden=true;};
    image.src=url;
  }
  const keyOf=s=>s.unit+"/"+s.slot;
  const material=s=>s.material || tr(s.present===false ? "Tom" : "Ukendt");
  const toolName=t=>tr(t.label || "Dyse");
  function humidity(unit) {
    const value=z=>z.humidity!=null ? z.humidity+" %" : z.level ? tr("Niveau")+" "+z.level+"/5" : "";
    return (unit.zones || []).map(value).filter(Boolean).join(" / ") || value(unit);
  }
  function groups(report) {
    const tools=report.nozzles || [], slots=report.slots || [];
    const ext=(report.external || []).filter(s=>s.material).map(s=>({
      ...s,external:true,unit:s.id,slot:0,present:true,short:"EXT",label:tr("Ekstern")+" "+s.id
    }));
    const used=new Set();
    function routed(s) {
      const loaded=!s.conflict && tools.find(t=>t.loaded?.[0]===s.unit && t.loaded[1]===s.slot);
      const bound=loaded || tools.find(t=>t.position===s.position);
      return {...s,loaded:!!loaded,route:bound ? toolName(bound) : s.tool};
    }
    const result=[];
    for (const unit of report.units || []) {
      const direct=unit.kind===6 || unit.kind===7;
      const ams=unit.id<16 ? String.fromCharCode(65+unit.id) : String(unit.id);
      const name=({2:"AMS Lite",3:"AMS 2 Pro",4:"AMS HT",5:"AMS Lite",6:"AMS-3H",7:"AMS-3P"})[unit.kind] || "AMS";
      const title=direct || unit.kind===5 ? name : unit.id>=128 ? "AMS HT "+(unit.id-127) : name+" "+ams;
      const known=slots.filter(s=>s.unit===unit.id);
      const count=Math.max(unit.presence?.length || 0,...known.map(s=>s.slot+1));
      if (!count) continue;
      const reels=[];
      for(let i=0;i<count;i++) {
        const s=known.find(s=>s.slot===i);
        // Direct racks use physical addresses, not the current toolhead ID.
        const holder=direct && !s && !unit.presence?.[i] && ext.find(e=>e.id===255-i && !used.has(e.id));
        if (holder) used.add(holder.id);
        const short=direct ? String(i+1)+(holder ? "·EXT" : "") :
          unit.id<16 ? ams+(i+1) : String(i+1);
        reels.push(routed({unit:unit.id,slot:i,present:unit.presence?.[i],...(s || holder || {}),
          short,label:title+" · "+short}));
      }
      result.push({title, direct, humidity:humidity(unit), reels});
    }
    const free=ext.filter(e=>!used.has(e.id)).map(routed);
    if (free.length) result.push({title:tr("Ekstern spole"),reels:free.map((s,i)=>({
      ...s,short:free.length>1 ? "EXT "+(i+1) : "EXT"
    }))});
    return result;
  }

  function renderReels(card, data) {
    const target=card.field("ams");
    const signature=JSON.stringify(data);
    if (card.reels===signature) return;
    card.reels=signature;
    const focused=target.contains(document.activeElement) ? document.activeElement.dataset.slot : null;
    const block=document.createDocumentFragment();
    if (!data.length) block.append(create("p", "lan-muted", tr("Ingen filamenter registreret.")));
    for (const group of data) {
      const unit=create("section","lan-unit"), title=create("div","lan-unit-head");
      title.append(create("b","",group.title));
      if (group.humidity) {
        const h=create("span","lan-humidity");
        h.title=tr("Luftfugtighed");
        h.append(icon("droplet"),group.humidity);
        title.append(h);
      }
      unit.append(title);
      const rows=group.direct ? [group.reels.filter((_,i)=>i%2),group.reels.filter((_,i)=>!(i%2))] :
        [group.reels];
      for (const reels of rows) {
        if (!reels.length) continue;
        const row=create("div","lan-spools");
        row.style.setProperty("--count",String(Math.min(reels.length,5)));
        for (const s of reels) {
          const btn=el("lanSpool").content.firstElementChild.cloneNode(true);
          btn.dataset.slot=keyOf(s);
          btn.classList.toggle("no-roll",!s.material);
          btn.classList.toggle("is-loaded",s.loaded);
          btn.classList.toggle("no-level",s.remaining==null);
          btn.style.setProperty("--level",(s.remaining ?? 100)+"%");
          if (s.color) btn.style.setProperty("--spool",s.color);
          btn.querySelector(".lan-slot span").textContent=s.short;
          btn.querySelector("b").textContent=material(s);
          btn.querySelector("small").textContent=s.remaining!=null ? s.remaining+" %" : s.material ? "?" : "";
          if (s.loaded && s.route) {
            const route=btn.querySelector(".lan-route");
            route.querySelector("span").textContent=s.route;
            route.hidden=false;
          }
          const desc=combine(s.label,material(s),s.color,s.material && s.remaining==null ?
            tr("Ukendt restmængde") : s.remaining!=null && s.remaining+" %",
            s.route,s.loaded && tr("I brug"));
          btn.title=desc;
          btn.setAttribute("aria-label",desc);
          btn.onclick=()=>open(card,"spool",keyOf(s));
          row.append(btn);
        }
        unit.append(row);
      }
      block.append(unit);
    }
    target.replaceChildren(block);
    if (focused) [...target.querySelectorAll("button")].find(b=>b.dataset.slot===focused)?.focus({preventScroll:true});
  }

  function temperatures(r) {
    const tools=r.nozzles || [];
    const heads=tools.filter(t=>t.physical<16).sort((a,b)=>b.physical-a.physical);
    const measurements=heads.map(t=>[toolName(t),t.temperature,t.target,"hotend"]);
    if (!measurements.length && r.nozzle!=null) measurements.push([tr("Dyse"),r.nozzle,r.nozzle_target,"hotend"]);
    const bed=[tr("Plade"),r.bed,r.bed_target,"heat"];
    const chamber=[tr("Kammer"),r.chamber,r.chamber_target,"chamber"];
    return {measurements,bed,chamber};
  }
  function renderGauges(card,target,list) {
    target.hidden=!list.length;
    for (const [i,[name,current,goal,symbol]] of list.entries()) {
      let button=target.children[i];
      if (!button) {
        button=el("lanGauge").content.firstElementChild.cloneNode(true);
        button.onclick=()=>open(card,"heat");
        target.append(button);
      }
      if (button.dataset.symbol!==symbol || button.dataset.label!==name) {
        button.dataset.symbol=symbol;
        button.dataset.label=name;
        button.querySelector("span").replaceChildren(icon(symbol),name);
      }
      button.querySelector("b").textContent=temp(current);
      button.querySelector("small").textContent=goal==null ? "" : "/ "+temp(goal);
      button.setAttribute("aria-label",name+" "+pair(current,goal)+"C");
    }
    while (target.children.length>list.length) target.lastElementChild.remove();
  }
  function gauges(card,r) {
    const {measurements,bed,chamber}=temperatures(r);
    const list=[...measurements,bed,chamber].filter(([,n,t])=>n!=null || t!=null);
    // Keep the first two readings beside the printer, including on machines
    // reporting just the bed and chamber. Additional sensors go in controls.
    renderGauges(card,card.field("gauges"),list.slice(0,2));
    renderGauges(card,card.field("extraGauges"),list.slice(2));
    const tools=[...(r.nozzles || [])];
    if (tools.length===2 && tools.every(t=>t.position<2)) tools.sort((a,b)=>b.position-a.position);
    const target=card.field("tools");
    const labels=tools.map(t=>[toolName(t), t.diameter ? t.diameter+" mm" : "—",
      t.position>=16 && t.physical<16 ? tr("Monteret") : ""]);
    const key=JSON.stringify(labels);
    if (card.toolKey===key) return;
    card.toolKey=key;
    target.replaceChildren();
    if (!labels.length) target.append(create("small","",tr("Ingen dysedata fra printeren.")));
    for (const [name,size,mounted] of labels) {
      const item=create("span","lan-nozzle");
      const image=create("img");
      image.alt="";
      picture(image,"/api/slice/lan/art/hotend.png");
      item.append(image,create("small","",name),create("b","",size));
      if (mounted) item.append(create("small","lan-mounted",mounted));
      target.append(item);
    }
  }
  function printJob(card,r) {
    const {node,field,action}=card;
    const running=r.state==="RUNNING", paused=["PAUSE","PAUSED"].includes(r.state);
    const active=running || paused || r.state==="PREPARE";
    const idle=r.state==="IDLE";
    const job=node.querySelector(".lan-job");
    job.hidden=false;
    job.dataset.state=r.state;
    const label=tr(Object.hasOwn(states,r.state) ? states[r.state] : r.state || "Ukendt");
    const title=idle ? tr("Klar til print") : r.name || (active ? tr("Unavngivet job") : label);
    field("job").textContent=title;
    field("job").title=title;
    const bar=job.querySelector("progress");
    bar.hidden=idle || r.progress==null;
    bar.value=r.progress ?? 0;
    field("percent").textContent=bar.hidden ? "" : r.progress+" %";
    field("state").textContent=idle ? tr("Ingen aktive print") : !r.name && !active ? "" : label;
    field("layer").textContent=r.layer==null || idle ? "" : tr("Lag")+" "+r.layer+" / "+(r.layers ?? "—");
    const minutes=r.minutes;
    field("eta").textContent=!active || minutes==null ? "" :
      (minutes>=60 ? Math.floor(minutes/60)+" "+tr("t")+" " : "")+(minutes%60)+" "+tr("min tilbage");
    field("errors").textContent=[r.error && tr("Printfejl")+" "+r.error,...(r.hms || []).map(code=>"HMS "+code)].filter(Boolean).join(" · ");
    action("pause").hidden=!r.job || !running;
    action("resume").hidden=!r.job || !paused;
    action("stop").hidden=!r.job || !active;
    picture(field("thumbnail"),!idle && r.thumbnail || "");
  }

  function showDetails() {
    const {card, mode, slot}=detail;
    const r=card.latest, data=card.groups;
    const scroll=body.scrollTop;
    const content=document.createDocumentFragment();
    const tools=r.nozzles || [], all=data.flatMap(g=>g.reels);
    const item=all.find(s=>keyOf(s)===slot);
    const titles={job:"Printstatus",tools:"Dyser og hotends",heat:"Temperaturer",details:"Printerstyring",filaments:"Filament",spool:"Filament"};
    el("lanDetailTitle").textContent=item?.label || tr(titles[mode]);
    el("lanDetailPrinter").textContent=combine(card.printer.name,card.printer.model);
    function section(title) {
      content.append(create("h3","",title));
    }
    function row(name,value,swatch="") {
      const line=create("div","lan-detail-row");
      const label=create("span","",name);
      if (swatch) {
        const dot=create("i","lan-color");
        dot.style.backgroundColor=swatch;
        label.prepend(dot);
      }
      line.append(label,create("b","",value || "—"));
      content.append(line);
    }
    if (card.field("offline").textContent)
      content.append(create("p","lan-muted",card.field("offline").textContent));
    if (mode==="job") {
      const value=key=>card.field(key).textContent;
      const title=create("h3","",value("job"));
      title.setAttribute("data-i18n-ignore","");
      content.append(title);
      row(tr("Printstatus"),combine(value("state"),value("percent"),value("eta")));
      if (value("layer")) row(tr("Lag"),r.layer+" / "+(r.layers ?? "—"));
      if (value("errors")) row(tr("Fejl"),value("errors"));
    }
    if (mode==="details" || mode==="heat") {
      const {measurements,bed,chamber}=temperatures(r);
      section(tr("Målt / mål"));
      for (const [label,current,target] of [...measurements,bed,chamber]) {
        row(label,current==null && target==null ? "—" : pair(current,target)+"C");
      }
      if (r.bed_type) row(tr("Pladetype"),r.bed_type);
    }
    if (mode==="details" || mode==="tools" || mode==="heat" && tools.some(t=>t.position>=16)) {
      section(tr("Dyser og hotends"));
      if (!tools.length) content.append(create("p","lan-muted",tr("Ingen dysedata fra printeren.")));
      for (const tool of tools) {
        const spool=all.find(s=>s.unit===tool.loaded?.[0] && s.slot===tool.loaded[1]);
        const label=combine(toolName(tool),tool.position>=16 && tool.physical<16 && tr("Monteret"));
        row(label,combine(tool.diameter && tool.diameter+" mm",tool.flow,
          tool.temperature!=null && pair(tool.temperature,tool.target)+"C"));
        if (spool) row(tr("Filament"),combine(spool.label,material(spool)),spool.color);
      }
    }
    if (mode==="details" || mode==="filaments") {
      if (!data.length) content.append(create("p","lan-muted",tr("Ingen filamenter registreret.")));
      for (const group of data) {
        section(combine(group.title,group.humidity && tr("Luftfugtighed")+" "+group.humidity));
        for (const s of group.reels) {
          row(combine(s.short,material(s)),combine(s.remaining!=null && s.remaining+" %",
            s.route,s.loaded && tr("I brug"),s.color),s.color);
        }
      }
    }
    if (mode==="spool") {
      if (!item) content.append(create("p","lan-muted",tr("Pladsen findes ikke længere.")));
      else {
        row(tr("Materiale"),material(item),item.color);
        if (item.material) {
          if (item.variant) row(tr("Variant"),item.variant);
          if (item.code) row(tr("Filament-id"),item.code);
          row(tr("Farve"),item.color);
          row(tr("Resterende"),item.remaining==null ? tr("Ukendt") : item.remaining+" %");
          row(tr("Dyse"),combine(item.route,item.loaded && tr("I brug")));
          if (item.k!=null) row(tr("K-værdi"),String(item.k));
        } else if (item.present!==false) {
          content.append(create("p","lan-muted",tr("Printeren har ikke oplyst materialet.")));
        }
      }
    }
    setup.hidden=!inSlicer() || !canUse(card.printer) ||
      !(mode==="filaments" || mode==="spool" && item?.material);
    body.replaceChildren(content);
    body.scrollTop=scroll;
  }
  function open(card,mode,slot=null) {
    if (!card.latest || box.open) return;
    detail={card,mode,slot};
    showDetails();
    box.showModal();
    body.scrollTop=0;
  }
  function close() {
    detail=null;
    box.close();
  }
  el("lanDetailClose").onclick=el("lanDetailDone").onclick=close;
  box.onclose=()=>{if (!box.open) detail=null;};
  setup.onclick=()=>{
    if (!detail || !canUse(detail.card.printer)) return;
    const {slot}=detail;
    close();
    showSetup(slot);
  };

  function init(card) {
    const {printer,action,field}=card;
    field("illustration").alt=printer.model || "";
    for (const mode of ["job","details","tools","filaments"]) action(mode).onclick=()=>open(card,mode);
    action("library").onclick=()=>el(inSlicer() ? "editFilaments" : "settingsFilaments").click();
  }
  function update(card,r) {
    card.latest=r;
    const {node,field,action}=card;
    printJob(card,r);
    node.querySelector(".lan-controls").hidden=false;
    node.querySelector(".lan-materials").hidden=false;
    const lights=Object.values(r.lights || {});
    const lit=lights.includes("on");
    action("light").hidden=!lights.length;
    field("light").textContent=tr(lit ? "Tændt" : "Slukket");
    action("light").setAttribute("aria-checked",String(lit));
    gauges(card,r);
    card.groups=groups(r);
    renderReels(card,card.groups);
    if (detail?.card===card) showDetails();
  }
  function sync(card,visible) {
    if (visible && !card.artRequested) {
      const {printer,field}=card;
      if (printer.model) picture(field("illustration"),"/api/slice/lan/art/"+encodeURIComponent(printer.model)+".png?v=2");
      card.artRequested=true;
    }
    if (detail?.card!==card) return;
    if (!visible) close();
    else showDetails();
  }
  return {init,update,sync};
};
