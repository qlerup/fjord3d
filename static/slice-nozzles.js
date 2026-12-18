/* Region choices describe required diameters. Studio slots are local to
   the profile until a connected printer's spool matcher confirms them. */
"use strict";
window.initNozzleRegions=({context,primary,changed,setSupport,open})=>{
  const $=id=>document.getElementById(id);
  const toggle=$("nozzleRegionsEnabled"), status=$("regionStatus"), support=$("regionSupport");
  const wall="wall_filament", base="support_filament", contact="support_interface_filament";
  const keys=[wall,"solid_infill_filament","sparse_infill_filament",base,contact];
  const parent=k=>k===contact ? base : wall;
  const labels=Object.fromEntries(keys.map(k=>[k,$("region-"+k).labels[0].textContent]));
  const mm=d=>String(d).replace(".",",")+" mm";
  const active=()=>!!context()?.plate?.regions;
  const conflict="Dysevalg kræver fordeling på samme model. Slå dysevalg fra for at bruge maling eller objektlisten. Dine valg er bevaret.";
  function inventory(ctx) {
    const {stock,printer,busy}=ctx.spools?.inventory() || {};
    // A selected printer with missing status must still be refreshed.
    // Only the profile picker can select operation without a printer.
    if (!printer) {
      const sizes=Object.keys(ctx.variants).filter(d=>ctx.variants[d].mixed && ctx.variants[d].layer_limits);
      return {profileOnly:true,sizes,error:sizes.length?"":"Der mangler H3C-profiler med kendte laghøjder."};
    }
    const tools=new Map();
    if (stock && stock.serial===printer.serial && stock.model==="Bambu Lab H3C") {
      for (const spool of stock.spools) for (const tool of spool.paths) {
        const d=tool.diameter;
        if (!ctx.variants[d]?.mixed || !tool.flow) continue;
        if (!tools.has(d)) tools.set(d,new Map());
        tools.get(d).set(tool.position,tool.label);
      }
    }
    const error=busy?"Henter dyser og spoler…":!stock?"Kunne ikke hente printerstatus. Prøv igen.":
      !tools.size?"Mangler en monteret dyse med kendt diameter, flowtype og tilknyttet spole. Kontrollér printerens AMS.":"";
    return {tools,sizes:[...tools.keys()],printer,stock,busy,error};
  }

  // Reuse a selected plate colour/profile where possible. If only the
  // diameter changes, carry the material to its corresponding Studio preset.
  // Never synthesize a physical slot or switch to another material.
  function equivalent(ctx,source,d,profileOnly) {
    const variant=ctx.variants[d];
    const short=name=>name.split(" @")[0];
    const profile=variant.filaments.includes(source.profile) ? source.profile :
      variant.filaments.find(p=>short(p)===short(source.profile));
    if (!profile) return null;
    const row={diameter:d,profile,color:source.color,flow:source.flow};
    if (profileOnly) {
      const flows=ctx.flows(variant,profile,0);
      if (!flows.length) return null;
      if (!flows.includes(row.flow)) row.flow=flows[0];
      return row;
    }
    return ctx.spools.paths(row).length ? row : null;
  }

  function build(ctx,live,project=false) {
    const {sizes,invalid}=ctx.plate.regions;
    const {profileOnly}=live;
    const palette=ctx.rows, rows=[],roles={},nozzle_regions={};
    const used=new Set();
    function add(row,index) {
      rows.push({...row});
      if (index!==undefined) used.add(index);
      return rows.length;
    }
    if (ctx.conflict) throw Error(conflict);
    if (live.error) throw Error(live.error);
    for (const k of keys) {
      const ignore=(k===base||k===contact) && !ctx.support;
      const d=k===wall ? palette[0].diameter : ignore ? "" : sizes[k];
      const inherited=roles[parent(k)];
      if (d==="") {
        roles[k]=inherited;
      } else {
        if (!live.sizes.includes(d) || (!profileOnly && invalid[k])) {
          const message=profileOnly ? "Vælg en dysestørrelse fra profilen." : "Vælg en monteret dyse igen.";
          throw Error(labels[k]+" · "+message);
        }
        if (k===wall) {
          if (!profileOnly && !ctx.spools.paths(palette[0]).length)
            throw Error("Primær · Ingen tilknyttet spole passer til materialet og "+mm(d)+". Kontrollér Filamenter.");
          roles[k]=add(palette[0],0);
        } else {
          // Explicitly selecting the primary diameter can request another
          // matching tool. An inherited selection always shares its parent.
          const same=rows.map((r,i)=>r.diameter===d ? i+1 : 0).filter(Boolean);
          const previous=(ctx.roles?.[k]||0)-1;
          const compatible=(row,i)=>!used.has(i) && row?.diameter===d && (profileOnly || ctx.spools.paths(row).length);
          const index=compatible(palette[previous],previous)?previous:palette.findIndex(compatible);
          // With only a profile, reuse an existing diameter unless the
          // plate explicitly supplies another filament of that size.
          const reuse=profileOnly ? index<0 && same.length>0 : same.length>=live.tools.get(d).size;
          if (reuse) {
            if (same.length!==1 && !same.includes(inherited))
              throw Error(labels[k]+" · Alle dyser på "+mm(d)+" er i brug. Vælg Primær eller en anden størrelse.");
            roles[k]=same.includes(inherited)?inherited:same[0];
          } else if (index>=0) {
            roles[k]=add(palette[index],index);
          } else {
            const row=equivalent(ctx,rows[inherited-1],d,profileOnly);
            if (!row) throw Error(labels[k]+" · Vælg et kompatibelt filament til "+mm(d)+" under Opsætning.");
            roles[k]=add(row);
          }
        }
      }
      nozzle_regions[k]=rows[roles[k]-1].diameter;
    }
    if (new Set(Object.values(nozzle_regions)).size>1 && ctx.combine)
      throw Error("Slå Infill combination fra i Styrke. Bambu Studio samordner allerede lagene ved blandede dyser.");
    const plan={rows,roles,nozzle_regions};
    const capacity=ctx.variants[rows[0].diameter].capacity;
    if (profileOnly) {
      // Preserve the user's slot numbers, including unused palette entries.
      // A diameter derived from F1 gets a free slot in the Studio profile.
      const free=Array.from({length:capacity},(_,i)=>i+1).filter(slot=>!palette.some(r=>r.slot===slot));
      for (const row of rows) {
        row.slot ||= free.shift();
        if (!row.slot) throw Error("Ingen ledig dyse i H3C-profilen. Fjern et ubrugt filament.");
        delete row.source;
      }
      plan.profile_only=true;
      plan.nozzle_slots=rows.map(r=>r.slot);
    } else {
      const proposed=ctx.spools.propose(rows);
      const missing=proposed.findIndex(x=>!x);
      if (missing>=0) {
        const role=keys.find(k=>roles[k]===missing+1);
        throw Error(labels[role]+" · Ingen ledig spole og dyse passer til "+mm(rows[missing].diameter)+". Kontrollér AMS og materialet.");
      }
      if (project) rows.forEach((row,i)=>{row.slot=proposed[i].tool.position-15;});
    }
    // A project stores portable roles, not a confirmed machine assignment.
    // Also retain unused palette entries so editing does not lose colours.
    if (project) {
      rows.forEach(row=>{delete row.linked;});
      palette.forEach((row,i)=>{
        if (!used.has(i) && !row.linked) rows.push(profileOnly ? {...row,source:undefined} : {...row,slot:undefined});
      });
      if (rows.length>capacity)
        throw Error("Gem pladen med færre filamenter, eller slå dysevalg fra for at gemme den oprindelige palet.");
    }
    return plan;
  }
  function sync() {
    const ctx=context(), state=ctx?.plate?.regions;
    toggle.checked=!!state;
    $("regionControls").hidden=$("openNozzleRegions").hidden=!state;
    $("h3cRoles").classList.toggle("region-active",!!state);
    $("nozzleRack").classList.toggle("region-active",!!state);
    const live=ctx && inventory(ctx);
    if (ctx) $("regionHint").textContent=live.profileOnly ?
      "Vælg dysestørrelser fra H3C-profilerne. Farver og materialer følger pladens filamenter." :
      "Vælg dysestørrelser her. Når du starter slicing, kan du kontrollere og ændre de foreslåede spoler og dyser.";
    for (const opt of $("sliceNozzleLeftDiameterSelect").options) {
      if (state && !live.sizes.includes(opt.value)) {
        opt.hidden=opt.disabled=true;
        opt.dataset.regionDisabled="";
      } else if (opt.hasAttribute("data-region-disabled")) {
        opt.hidden=opt.disabled=false;
        delete opt.dataset.regionDisabled;
      }
    }
    if (!state) return;
    const {tools,stock,printer,busy,profileOnly}=live;
    $("regionPrinter").textContent=printer?.name || printer?.model || "H3C · kun profil";
    $("regionRefresh").hidden=!!profileOnly;
    $("regionRefresh").disabled=!!busy;
    support.checked=ctx.support;
    support.disabled=ctx.conflict || !ctx.supportKey;
    // Keep profile choices when switching to a printer with fewer tools.
    // A missing physical tool still requires explicit reselection online.
    if (stock && !busy) {
      for (const key of keys) {
        const d=key===wall ? ctx.rows[0].diameter : state.sizes[key];
        if (d && (!tools.has(d) || tools.get(d).size < state.required[key])) state.invalid[key]=d;
        else if (state.invalid[key]!==d) delete state.invalid[key];
      }
    }
    let plan;
    try {
      plan=build(ctx,live);
      // Remember independent assignments. Losing the second hotend of
      // a diameter must not collapse its role into F1 on refresh.
      if (!profileOnly) {
        for (const key of keys.slice(1)) {
          const d=state.sizes[key];
          if (d && d===plan.nozzle_regions[key] && (ctx.support || !key.startsWith("support")))
            state.required[key]=plan.rows.slice(0,plan.roles[key]).filter(r=>r.diameter===d).length;
        }
      }
      status.textContent=profileOnly ? "Du kan slice uden printer. Kontrollér selv dyser og filamenter før print." :
        "Foreslået fordeling · Kontrollér spoler og dyser ved start.";
      status.classList.remove("error");
    } catch (e) {
      status.textContent=e.message;
      status.classList.toggle("error",!busy);
    }
    const sizes=live.sizes.sort((a,b)=>a-b);
    const values={};
    for (const k of keys) {
      const field=$("region-"+k);
      const needsSupport=(k===base||k===contact) && !ctx.support;
      const selected=k===wall ? ctx.rows[0].diameter : state.sizes[k];
      const invalid=(!profileOnly && state.invalid[k]) || (selected!=="" && !sizes.includes(selected));
      const d=values[k]=selected==="" ? values[parent(k)] : selected;
      field.disabled=needsSupport || !!ctx.conflict || !sizes.length || !!busy;
      field.replaceChildren();
      if (invalid) {
        const opt=new Option(sizes.length?"Vælg igen":"Ingen dyser","?");
        opt.disabled=true;
        field.add(opt);
      }
      if (k!==wall) field.add(new Option(k===contact?"Support":"Primær",""));
      for (const diameter of sizes) field.add(new Option(mm(diameter),diameter));
      field.value=invalid?"?":selected;
      const old=$("diameter-"+k);
      if (old) old.value=invalid ? "" : selected;
      const route=$("route-"+k);
      route.hidden=!!invalid || needsSupport || !sizes.includes(d) || (profileOnly && !plan);
      const row=plan?.rows[plan.roles[k]-1];
      const description=row ? "F"+plan.roles[k]+" · "+row.profile.split(" @")[0]+" · " : "";
      route.textContent=route.hidden ? "" : description+(profileOnly ? "Dyse "+row.slot : Array.from(tools.get(d).values()).join(", "));
    }
    return plan;
  }

  toggle.onchange=()=>{
    const ctx=context();
    if (!ctx?.plate) return;
    if (toggle.checked) {
      const sizes={};
      for (const k of keys.slice(1)) {
        const n=ctx.roles?.[k];
        sizes[k]=n && n!==ctx.roles[parent(k)] ? ctx.rows[n-1]?.diameter || "" : "";
      }
      ctx.plate.regions={sizes,required:{},invalid:{}};
    } else {
      const saved=ctx.plate.regions?.original;
      delete ctx.plate.regions;
      sync();
      if (saved) primary(saved.diameter,saved);
    }
    changed();
    if (toggle.checked) toggle.closest("label").scrollIntoView({block:"start"});
  };
  function selectPrimary(value) {
    const ctx=context(), state=ctx?.plate?.regions;
    if (!state) return;
    delete state.invalid[wall];
    if (ctx.rows[0].diameter!==value) {
      state.original ||= {...ctx.rows[0],process:ctx.process,overrides:ctx.overrides};
      primary(value);
    }
    changed();
  }
  for (const k of keys) $("region-"+k).onchange=e=>{
    const state=context()?.plate?.regions;
    if (!state) return;
    if (k===wall) return selectPrimary(e.target.value);
    delete state.invalid[k];
    delete state.required[k];
    state.sizes[k]=e.target.value;
    changed();
  };
  support.onchange=()=>setSupport(context().supportKey,support.checked);
  $("regionRefresh").onclick=()=>context()?.spools?.reload();
  $("openNozzleRegions").onclick=open;
  function plate(project=false) {
    const ctx=context();
    return build(ctx,inventory(ctx),project);
  }
  function report(data) {
    const box=$("nozzleResult"), out=$("nozzleReport");
    box.hidden=!data;
    box.open=false;
    out.replaceChildren();
    if (!data) return;
    const el=(name,text)=>{
      const node=document.createElement(name);
      node.textContent=text;
      return node;
    };
    for (const r of data.regions) {
      if (!r.heights.length) continue;
      const line=document.createElement("div"), dot=el("i","");
      dot.className="spool-dot";
      dot.style.backgroundColor=r.color;
      const tool=data.profile_only ? "F"+r.filament : "Hotend "+r.slot;
      line.append(dot,el("span",r.name+" · "+tool+" · "+mm(r.diameter)),
        el("strong",r.heights.map(h=>h.toLocaleString("da-DK",{minimumFractionDigits:2,maximumFractionDigits:4})).join(" / ")+" mm"));
      out.append(line);
    }
    out.append(el("small",data.switches+" dyseskift"+(data.min_hop?" · Mindste løft ved skift "+mm(data.min_hop):"")+
      " · "+data.tower_trips+" ture til/fra rensetårnet. Kontrolleret i G-koden."));
    if (data.profile_only) out.append(el("small","Kun profil. For at printe via LAN skal du vælge printeren under Opsætning og slice igen."));
  }
  return {active,plate,sync,report,selectPrimary};
};
