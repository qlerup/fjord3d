/* Spool IDs are addresses on one specific printer. F1, F2, ... belong to
   the model and never change when a different machine is selected. */
window.spoolName = s => s.external ? "Ekstern "+s.unit :
  s.unit < 16 ? String.fromCharCode(65+s.unit)+(s.slot+1) : "AMS "+s.unit+" · "+(s.slot+1);

(() => {
  const clean = s => (s || "").trim().toLowerCase();
  const hex = s => /^#[a-f\d]{6}$/i.test(s || "") ? s.toUpperCase() : "";
  const flow = {standard:"Standard",high_flow:"High Flow",e3d_high_flow:"E3D High Flow",
    tpu285:"TPU285",tpu_high_flow:"TPU High Flow"};
  const routeName = t => [t.label,t.diameter+" mm",flow[t.flow] || "Tjek flow"].join(" · ");
  const spoolName = window.spoolName;
  function distance(a,b) {
    if (!hex(a) || !hex(b)) return 600;
    return Math.hypot(...[1,3,5].map(i=>parseInt(a.slice(i,i+2),16)-parseInt(b.slice(i,i+2),16)));
  }
  function candidates(row, live, count, mx) {
    const info = mx.info(row.profile);
    const paths = [];
    for (const spool of live.spools) {
      if (!info.material || clean(info.material)!==clean(spool.material) || (count>1 && spool.external)) continue;
      for (const tool of spool.paths) {
        if (row.diameter!==tool.diameter || !mx.supported(row.profile,tool)) continue;
        const id = !!info.filament_id && info.filament_id===spool.code;
        const color = distance(row.color,spool.color);
        const exact = color===0 && (!info.filament_id || !spool.code || id);
        const previous = row.source;
        const pinned = exact && previous?.serial===live.serial && previous.key===spool.key &&
          previous.position===tool.position && previous.profile===row.profile && previous.color===hex(row.color);
        const weight = 1e6 + (pinned ? 60000 : 0) + (exact ? 20000 : 0) +
          (color===0 ? 11000 : 0) + (id ? 6000 : 0) + (tool.loaded ? 300 : 0) +
          (tool.flow===row.flow ? 50 : 0) + (tool.position-15===row.slot ? 8 : 0) - color * 4;
        paths.push({key:spool.key+"@"+tool.position,spool,tool,weight,color,id,exact,pinned});
      }
    }
    return paths.sort((a,b)=>b.weight-a.weight);
  }

  // Maximum-weight assignment with one dummy column per unfilled row.
  // Reserve manual choices first. A greedy pass can strand an exact match
  // on another row, especially when profiles allow different extruders.
  function assign(options, locks, byTool=false) {
    // On the direct rack the scarce resource is a physical hotend. Two
    // distinct AMS addresses can otherwise win the same nozzle.
    const column=x=>byTool ? x.tool.position : x.spool.key;
    const chosen = options.map((xs,i)=>xs.find(x=>x.key===locks[i]));
    const reserved = new Set(chosen.filter(Boolean).map(column));
    const free = options.map((_,i)=>i).filter(i=>!locks[i]);
    const cols = [...new Set(options.flat().map(column).filter(k=>!reserved.has(k)))];
    const n=free.length, m=cols.length+n;
    const table=free.map(i=>cols.map(key=>options[i].find(x=>column(x)===key)));
    const u=Array(n+1).fill(0),v=Array(m+1).fill(0),p=Array(m+1).fill(0),way=Array(m+1).fill(0);
    for(let i=1;i<=n;i++) {
      p[0]=i;
      let j=0;
      const best=Array(m+1).fill(Infinity),used=new Set();
      do {
        used.add(j);
        const r=p[j];
        let delta=Infinity,next=0;
        for(let k=1;k<=m;k++) if (!used.has(k)) {
          const cost=-(table[r-1][k-1]?.weight || 0)-u[r]-v[k];
          if (cost<best[k]) { best[k]=cost;way[k]=j; }
          if (best[k]<delta) { delta=best[k]; next=k; }
        }
        for(let k=0;k<=m;k++) {
          if (used.has(k)) { u[p[k]]+=delta;v[k]-=delta; }
          else best[k]-=delta;
        }
        j=next;
      } while(p[j]);
      do { const k=way[j];p[j]=p[k];j=k; } while(j);
    }
    for(let j=1;j<=cols.length;j++) if(p[j]) chosen[free[p[j]-1]]=table[p[j]-1][j-1];
    // Multiple Vortek hotends can serve the same feeder. Prefer a free
    // compatible one, while keeping any manually selected path intact.
    const distinct=new Set(chosen.filter((x,i)=>x && locks[i]).map(x=>x.tool.position));
    for (const i of free) {
      const match = chosen[i];
      if (!match) continue;
      const tool = match.tool;
      if (tool.side==="right" && distinct.has(tool.position) && !match.pinned && !tool.loaded)
        chosen[i] = options[i].find(x=>x.spool===match.spool && x.tool.side==="right" &&
          !distinct.has(x.tool.position)) || match;
      distinct.add(chosen[i].tool.position);
    }
    return chosen;
  }

  window.initSpoolPicker = ({el,call,note,select,devices,label,materials:mx,current,loaded}) => {
    const box=el("spoolMatch"), list=el("spoolList"), panel=el("spoolPanel");
    const modelPicker=el("slicePrinterSelect");
    const picker=el("spoolPrinter"), target=el("spoolTarget"), status=el("spoolStatus");
    const action=el("spoolApply"), retry=el("spoolRetry"), refresh=el("spoolRefresh");
    const msgs=el("spoolFeedback"), matches=el("spoolMatches"), check=el("spoolCheck"), notice=el("spoolNotice");
    const element = (tag, cls, text="") => {
      const e=document.createElement(tag); e.className=cls; e.textContent=text; return e;
    };
    const dot = color => {
      const d=element("i","spool-dot"); d.style.backgroundColor=hex(color) || "transparent"; return d;
    };
    let active=false, ready=false, manual=false, failed=false, busy=false;
    let last="", sequence=0, printer=null, stock=null, result, resolve, rows=[], locks=[], warning="";
    let regions=null;
    function paths(row,count=1) {
      return stock ? candidates(row,stock,count,mx).filter(x=>x.tool.flow) : [];
    }
    function begin() {
      end();
      active=true;
    }
    function end() {
      ++sequence;
      finish(null);
      active=ready=manual=failed=busy=false;
      last=warning="";
      modelPicker.disabled=false;
      printer=stock=null;
      list.replaceChildren();
      panel.hidden=el("spoolPrinterRow").hidden=true;
    }
    function finish(answer) {
      if (box.open) box.close();
      const done=resolve;
      resolve=null;
      done?.(answer);
    }
    function unavailable() {
      if (!active) return;
      failed=true;
      ++sequence;
      stock=null;
      busy=false;
      mx.inventoryChanged?.();
      refresh.disabled=false;
      el("spoolActions").hidden=true;
      note(status,"Printerlisten kunne ikke hentes. Synkronisér igen.",true);
    }
    function sync(initial=false) {
      if (!active) return;
      if (initial) ready=true;
      if (!ready) return;
      const devs=devices().filter(p=>!p.unavailable);
      const model=mx.model();
      const manualLabel="Uden printer · kun profil";
      picker.replaceChildren(new Option(window.Fjord3DI18n?.translateText(manualLabel) || manualLabel,""),
        ...devs.map(p=>new Option(label(p),p.serial)));
      el("spoolPrinterRow").hidden=!devs.length;
      const preferred=devs.find(p=>p.serial===current());
      if (current()!==last) manual=false;
      last=current();
      const next = manual ? null : preferred?.model===model ? preferred : devs.find(p=>p.model===model);
      const changed = next?.serial!==printer?.serial || next?.name!==printer?.name || failed;
      failed=false;
      printer=next;
      picker.value=printer?.serial||"";
      modelPicker.disabled=!!printer;
      panel.hidden=!printer;
      if (changed) {
        ++sequence;
        busy=false;
        stock=null;
        msgs.hidden=true;
        el("spoolActions").hidden=true;
        if (printer) read(false);
        mx.refresh();
      }
      targets();
    }
    function targets() {
      if (!active || !ready || !printer) return;
      const prev=target.value;
      const palette=mx.rows();
      target.replaceChildren(...palette.map((row,i)=>new Option(
        `F${i+1} · ${row.profile.split(" @")[0]} · ${row.color.toUpperCase()}`,i)));
      if (palette.length<mx.limit()) target.add(new Option("+ Tilføj filament","add"));
      if ([...target.options].some(o=>o.value===prev)) target.value=prev;
      for (const card of list.children) {
        const selected=palette.flatMap((row,i)=>{
          const s=row.source;
          return s?.serial===printer.serial && s.key===card.dataset.spool &&
            s.profile===row.profile && s.color===hex(row.color) ? ["F"+(i+1)] : [];
        });
        const badge=card.querySelector(".spool-badge");
        badge.textContent=selected.join(", ");
        badge.hidden=!selected.length;
        card.classList.toggle("chosen",!!selected.length);
        card.setAttribute("aria-label",[card.title,...selected].join(" · "));
      }
    }
    function display() {
      list.replaceChildren();
      const spools=stock.spools;
      for (const spool of spools) {
        const card=element("button","spool-button");
        card.type="button";card.dataset.spool=spool.key;
        const name=clean(spool.name).includes(clean(spool.material)) ? spool.name :
          [spool.material,spool.name].filter(Boolean).join(" · ");
        const left=element("span","spool-title",spoolName(spool));
        left.prepend(dot(spool.color));
        left.append(element("span","spool-badge"));
        const meta=[spool.color || "Ukendt farve",spool.remaining!=null ? spool.remaining+" %" : ""].filter(Boolean);
        const path=spool.paths.find(t=>t.loaded) || spool.paths[0];
        const description=path ? (spool.paths.length>1 && !path.loaded ? spool.paths.length+" mulige dyser" :
          path.label+" · "+path.diameter+" mm") : "Tjek dyse";
        card.append(left,element("b","",name),element("small","",meta.join(" · ")),element("small","",description));
        card.title=[spoolName(spool),spool.material,name,spool.code,...meta,...spool.paths.map(routeName)].filter(Boolean).join(" · ");
        card.onclick=()=>{
          msgs.hidden=false;
          try {
            const index=target.value==="add" ? mx.rows().length : Number(target.value);
            const feedback=mx.use(spool,index,printer.serial);
            note(msgs,feedback);
            targets();
          } catch(e) {note(msgs,e.message,true);}
        };
        list.append(card);
      }
      targets();
      el("spoolActions").hidden=!spools.length;
      note(status,spools.length ? spools.length+" spoler · "+new Date().toLocaleTimeString("da-DK") :
        "Printeren rapporterer ingen spoler med kendt materiale.");
    }
    function usePrinter(next) {
      if (!ready || !active || !next || next.unavailable) return false;
      if (next.model!==mx.model() && !mx.changeModel(next.model)) {
        picker.value=printer?.serial||"";
        return false;
      }
      manual=false;
      select(next.serial);
      return true;
    }
    picker.onchange=()=>{
      const next=devices().find(p=>p.serial===picker.value);
      if (next) usePrinter(next);
      else { manual=true;warning="";sync(); }
    };
    async function read(review) {
      const request=++sequence, source=printer;
      if (!source) return;
      busy=refresh.disabled=retry.disabled=true;
      msgs.hidden=el("spoolActions").hidden=true;
      list.replaceChildren();
      stock=null;
      mx.inventoryChanged?.();
      note(status,"Synkroniserer filamenter…");
      status.classList.add("lan-busy");
      if (review) {
        action.disabled=true;
        matches.replaceChildren();
        check.classList.add("lan-busy");
        note(check,"Henter aktuelle spoler og dyser…");
        note(notice,"");
      }
      try {
        const data=await call("filaments",{serial:source.serial});
        if (!active || request!==sequence) return;
        if (data.model!==mx.model() || data.serial!==printer?.serial || !Array.isArray(data.spools))
          throw Error("Printeren passer ikke til den aktive profil.");
        stock=data;
        display();
        if (review && box.open) {
          note(check,"Synkroniseret · "+new Date().toLocaleTimeString("da-DK"));
          locks=[];
          render();
        }
      } catch(e) {
        if(request!==sequence) return;
        note(status,e.message,true);
        if(review) {
          note(check,"Kunne ikke synkronisere",true);
          note(notice,e.message+(regions ? " Synkronisér igen." : " Prøv igen, eller slice uden printer."),true);
        }
      } finally {
        if (request===sequence) {
          busy=refresh.disabled=retry.disabled=false;
          status.classList.remove("lan-busy");check.classList.remove("lan-busy");
          mx.inventoryChanged?.();
        }
      }
    }
    function render() {
      const pairs=rows.map(row=>regions ? paths(row,rows.length) : candidates(row,stock,rows.length,mx));
      const chosen=assign(pairs,locks,!!regions);
      matches.replaceChildren();
      let missing=false, changed=false, conflict=false;
      const used=new Set(), hotends=new Map();
      for (let i=0;i<rows.length;i++) {
        const row=rows[i], opts=pairs[i], selected=chosen[i];
        const card=element("section","match-row"), head=element("div","match-name");
        const info=mx.info(row.profile);
        head.append(dot(row.color),element("strong","",`F${row.number || i+1} · ${row.profile.split(" @")[0]}`),
          element("span","",row.color.toUpperCase()));
        head.setAttribute("data-i18n-ignore","");
        const pick=element("select","select");
        pick.setAttribute("data-i18n-ignore","");
        pick.setAttribute("aria-label","Spole og dyse til F"+(i+1));
        const explain=x=>(regions ?
          [x.tool.label,x.spool.color,spoolName(x.spool),x.spool.name,x.spool.material,x.tool.diameter+" mm",flow[x.tool.flow]] :
          [spoolName(x.spool),x.spool.name,x.spool.color,routeName(x.tool)]).filter(Boolean).join(" · ");
        pick.add(new Option(!locks[i] && selected ? "Auto · "+explain(selected) : "Automatisk",""));
        for(const x of opts) pick.add(new Option(explain(x),x.key));
        pick.value=locks[i]||"";
        pick.disabled=!opts.length;
        pick.onchange=()=>{
          locks[i]=pick.value;
          const scroll=box.querySelector(".lan-body").scrollTop;
          render();
          box.querySelector(".lan-body").scrollTop=scroll;
          matches.querySelectorAll("select")[i]?.focus({preventScroll:true});
        };
        card.append(head);
        if (regions) card.append(element("small","match-areas",regions[i]+" · "+row.diameter+" mm"));
        card.append(pick);
        if (!selected) {
          missing=true;
          card.classList.add("missing");
          const same=stock.spools.filter(s=>clean(s.material)===clean(info.material));
          const msg=same.length ? "Kontrollér plads, diameter, flow og AMS-forbindelse." : "Materialet findes ikke på printeren.";
          card.append(element("small","",`Ingen ledig spole til ${info.material || "profilen"} · ${row.diameter} mm. ${msg}`));
        } else {
          const {tool,spool}=selected;
          const duplicate=used.has(spool.key);
          const spec=tool.diameter+"/"+(tool.flow || row.flow);
          const collision=hotends.has(tool.position) && (mx.rack() || hotends.get(tool.position)!==spec);
          conflict ||= duplicate || collision;
          used.add(spool.key);hotends.set(tool.position,spec);
          const variant=!selected.id && info.filament_id && spool.code;
          const edited=!selected.exact || !tool.flow;
          const was=row.source?.serial===printer.serial && row.source?.key!==spool.key;
          const warning=duplicate?"Pladsen bruges allerede.":collision?"Konflikt på denne dyse.":
            !spool.color?"Farve ukendt":variant?"Anden profil · tjek materiale":
            selected.color>0?"Anden farve":!tool.flow?"Tjek flowtypen":
            was?"Ny plads":locks[i]?"Manuelt valg":selected.pinned?"Valgt spole":
            opts.filter(x=>x.exact && x.spool!==spool).length?"Flere ens · tjek plads":"Match";
          changed ||= !!edited || !!was;
          const line=element("div","match-result");
          card.classList.add(duplicate || collision ? "missing" : edited || was ? "check" : "confirmed");
          line.append(dot(spool.color),element("b","",warning),
            element("span","",[spoolName(spool),spool.material,spool.color,routeName(tool)].filter(Boolean).join(" · ")));
          card.append(line);
        }
        matches.append(card);
      }
      action.disabled=missing || conflict;
      action.textContent=changed && !action.disabled ? "Brug forslag og slice" : "Start slicing";
      note(notice,conflict ? "Vælg en unik plads og kompatibel dyse til hvert filament." :
        missing ? (regions ? "Kontrollér de monterede dyser og spoler, eller ret størrelserne i Dysevalg." :
          "Skift en spole, vælg en anden profil, eller slice uden printer.") :
        changed ? "Tjek de markerede valg. Printfilen bruger spolens kendte farve og din valgte filamentprofil." :
        "Fordelingen kan ændres ved hvert filament. Printeren kontrolleres igen inden slicing.",conflict || missing);
      result=action.disabled ? null : {serial:printer.serial,revision:stock.revision,chosen};
    }
    function review(profiles, warning="") {
      rows=profiles.plate?.rows || [profiles.paint_row || {...mx.rows()[0],color:profiles.filament_color}];
      regions=profiles.plate?.nozzle_regions ? rows.map((row,i)=>mx.roles
        .filter(([k])=>profiles.plate.roles[k]===i+1 && (!k.startsWith("support") || el("regionSupport").checked))
        .map(([k,label])=>k==="solid_infill_filament"?"Top og bund":k==="sparse_infill_filament"?"Infill":label)
        .join(", ")) : null;
      el("spoolOffline").hidden=!!regions;
      el("spoolMachine").textContent=label(printer);
      box.showModal();
      if (warning) el("spoolMachine").textContent+=" · "+warning;
      read(true);
      return new Promise(done=>{resolve=done;});
    }
    async function before(profiles) {
      if (!active) return null;
      await loaded();
      if (!active || box.open) return null;
      if (!ready) sync(true);
      const plate=profiles.plate;
      // The printer list may have changed since the region plan was built.
      // Never send a live plan without its review, or match a profile-only plan.
      if (plate?.profile_only) return printer ? null : {offline:true};
      if (!printer) return warning || plate?.nozzle_regions ? null : {offline:true};
      const problem=warning;
      warning="";
      const response=await review(profiles,problem);
      if (!response || !active) return null;
      if (response.offline) return response;
      const {serial,revision,chosen}=response;
      profiles.filament_match={serial,revision,choices:chosen.map(({spool,tool})=>({key:spool.key,position:tool.position}))};
      const mapped=chosen.map(({spool,tool},i)=>({...rows[i],color:spool.color || rows[i].color,
        flow:tool.flow || rows[i].flow || "standard"}));
      const tools=chosen.map(x=>x.tool);
      if (tools[0].side) {
        const ext=tools.map(t=>t.side==="right"?2:1);
        profiles.nozzle_left_flow=mapped[ext.indexOf(1)]?.flow || "standard";
        profiles.nozzle_right_flow=mapped[ext.indexOf(2)]?.flow || "standard";
        if (plate) {
          plate.extruders=ext;
          plate.side=tools[0].side;
          if (stock.model==="Bambu Lab H2C") plate.hotends=tools.map(t=>t.position);
        }
      } else profiles.nozzle_left_flow=mapped[0].flow;
      if (plate) plate.rows=mapped;
      else profiles.filament_color=mapped[0].color;
      if (mx.rack()) {
        profiles.plate ||= {rows:mapped,roles:Object.fromEntries(mx.roles.map(([k])=>[k,1]))};
        profiles.plate.nozzle_slots=tools.map(t=>t.position-15);
      }
      select(serial);
      return {nozzle:!profiles.plate ? tools[0].side : ""};
    }
    refresh.onclick=()=>read(false);
    retry.onclick=()=>read(true);
    el("spoolClose").onclick=el("spoolCancel").onclick=()=>finish(null);
    box.oncancel=e=>{e.preventDefault();finish(null);};
    el("spoolOffline").onclick=()=>{if (!regions) finish({offline:true});};
    action.onclick=()=>{if(!action.disabled && result && !busy) finish(result);};
    return {begin,end,failed:unavailable,sync,usePrinter,targets,before,warn:value=>{warning=value;},
      inventory:()=>({printer,stock,busy}),
      reload:()=>{if (printer && !busy) return read(false);},
      paths,
      propose:items=>assign(items.map(r=>paths(r,items.length)),[],true),
      prefer(rows) {
        const serials=new Set(rows.map(r=>r.source?.serial).filter(Boolean));
        if (serials.size!==1 || manual) return;
        const match=devices().find(p=>serials.has(p.serial) && p.model===mx.model() && !p.unavailable);
        if (match && match.serial!==current()) select(match.serial);
      },
      selected:()=>devices().find(p=>p.serial===current() && !p.unavailable),
      uses:serial=>active && printer?.serial===serial,
      has:model=>devices().some(p=>p.model===model && !p.unavailable),
      linked:()=>!!printer && active, busy:()=>box.open};
  };
})();
