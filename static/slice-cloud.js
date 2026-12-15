"use strict";

// AMS unit ids 128 and above refer to single-slot AMS HT units.
function sliceTrayName({unit,slot}) {
  if (unit >= 128) return "HT-" + (unit < 154 ? String.fromCharCode(65 + unit - 128) : unit - 127);
  return "AMS " + String.fromCharCode(65 + unit) + (slot + 1);
}

function cloudPickerLoading(select,text="") {
  const status=select.nextElementSibling;
  if (status.textContent===text && status.hidden===!text) return;
  status.textContent=text;
  status.hidden=!text;
  if (text) select.setAttribute("aria-busy","true");
  else select.removeAttribute("aria-busy");
}

function initStudioCalibrations({call, getPrinters, target, hide, tr}) {
  const el=id=>document.getElementById("studio"+id);
  const cloud=id=>document.getElementById("cloud"+id);
  const all=cloud("Groups"), filter=cloud("Filter"), review=el("Review");
  let groups=[], snapshot=null, revision=0;
  const sideName=side=>tr(({left:"Venstre",right:"Højre",single:"Enkelt",all:"Alle positioner"})[side] || "Dyse")+" "+(/^[1-9]$/.test(side)?side:"");
  const description=g=>[g.printer,sideName(g.side).trim(),g.diameter+" mm"].join(" · ");
  const current=()=>groups.find(g=>String(g.id)===all.value);

  function rows(list,data,search="",changes=null) {
    const entries=[];
    for (const r of data) {
      const label=r.name.replace(/^(?:Left|Right)_(?:STD|Standard|HF|HighFlow)_/i,"").replaceAll("_"," ");
      const parts=[r.filament,r.flow,r.position && tr("Dyse")+" "+r.position].filter(Boolean);
      if (search && ![label,r.name,...parts].join(" ").toLowerCase().includes(search)) continue;
      const row=document.createElement("div");
      const meta=document.createElement("div");
      const title=document.createElement("strong");
      const value=document.createElement("b");
      const detail=document.createElement("small");
      title.textContent=label || r.name;
      title.title=r.name;
      detail.textContent=parts.join(" · ");
      row.setAttribute("data-i18n-ignore","");
      value.textContent="K "+r.value.toFixed(3);
      meta.append(title);
      if (changes?.has(r)) {
        const tag=document.createElement("em");
        tag.textContent=changes.get(r);
        meta.append(tag);
      }
      meta.append(detail);
      row.append(meta,value);
      entries.push(row);
    }
    list.replaceChildren(...entries);
    if (!entries.length && search) list.textContent=tr("Ingen match.");
  }
  function display() {
    const g=current();
    all.hidden=filter.hidden=cloud("Forget").hidden=!g;
    cloud("Source").textContent=g?tr("Gemt")+" "+new Date(g.recorded*1000).toLocaleString():tr("Ingen gemte tabeller endnu.");
    rows(cloud("Readings"),g?.results||[],filter.value.trim().toLowerCase());
  }
  function update(data,selectedId) {
    revision++;
    groups=data.groups;
    all.replaceChildren(...groups.map(g=>new Option(description(g),g.id)));
    if (selectedId && groups.some(g=>String(g.id)===selectedId)) all.value=selectedId;
    filter.value="";
    display();
  }
  async function history() {
    try {
      const version=++revision;
      const saved=await call("history");
      if (revision!==version) return;
      const printer=target();
      const side=cloud("Side").value;
      const preferred=saved.groups.find(g=>g.printer===printer && g.side===side)
        || saved.groups.find(g=>g.printer===printer);
      update(saved, String(preferred?.id || all.value));
    } catch (err) {
      cloud("Source").textContent=err.message;
    }
  }
  cloud("Calib").ontoggle=()=>{
    if (cloud("Calib").open && cloud("Calib").getClientRects().length) history();
  };
  cloud("Side").onchange=history;
  all.onchange=()=>{filter.value="";display();};
  filter.oninput=display;
  cloud("Forget").onclick=async()=>{
    const g=current();
    if (!g || !confirm(tr("Fjern kun den gemte tabel i Fjord3D?")+"\n"+description(g))) return;
    try {
      update(await call("forget",{id:g.id}));
    } catch (err) {cloud("Source").textContent=err.message;}
  };
  el("ReviewClose").onclick=el("Back").onclick=()=>review.close();
  review.onclose=()=>{snapshot=null;el("Rows").replaceChildren();};
  review.onkeydown=e=>e.stopPropagation();
  el("Save").onclick=async()=>{
    if (!snapshot) return;
    for (const id of ["Device","Side","Diameter"]) if (!el(id).reportValidity()) return;
    const target={printer:el("Device").value.trim(),side:el("Side").value,diameter:el("Diameter").value};
    if (groups.some(g=>description(g)===description(target)) &&
        !confirm(tr("Erstat den gemte tabel i Fjord3D?")+"\n"+description(target))) return;
    el("Save").disabled=true;
    el("SaveStatus").textContent=tr("Gemmer…");
    try {
      const saved=await call("record",{...target,fingerprint:snapshot.fingerprint});
      const found=saved.groups.find(g=>description(g)===description(target));
      update(saved,String(found?.id));
      review.close();
      hide();
      cloud("Calib").open=true;
      cloud("Calib").scrollIntoView({block:"nearest"});
    } catch(err) {
      el("SaveStatus").textContent=err.message;
    } finally {el("Save").disabled=false;}
  };
  function compare() {
    if (!snapshot) return;
    const target={printer:el("Device").value.trim(),side:el("Side").value,diameter:el("Diameter").value};
    const saved=groups.find(g=>description(g)===description(target));
    const key=r=>JSON.stringify([r.name,r.filament,r.flow,r.position]);
    const old=new Map((saved?.results||[]).map(r=>[key(r),r.value]));
    const changes=new Map();
    for (const r of snapshot.results) {
      const was=old.get(key(r));
      old.delete(key(r));
      if (was===undefined) changes.set(r,tr("Ny"));
      else if (was!==r.value) changes.set(r,tr("Ændret fra")+" "+was.toFixed(3));
    }
    const ordered=snapshot.results.slice().sort((a,b)=>Number(changes.has(b))-Number(changes.has(a)));
    rows(el("Rows"),ordered,"",changes);
    const status=el("Comparison");
    status.hidden=!saved;
    status.textContent=!changes.size && !old.size ? tr("Tabellen er uændret.") :
      changes.size+" "+tr("nye eller ændrede")+" · "+old.size+" "+tr("fjernet fra printeren");
  }
  for (const field of ["Device","Side","Diameter"]) el(field).oninput=compare;
  async function show(data) {
    if (review.open) return;
    snapshot=data;
    el("Devices").replaceChildren(...getPrinters().map(p=>new Option(p.model,p.name)));
    el("Device").value=data.printer || "";
    el("Device").readOnly=!!data.printer;
    el("Diameter").value=data.diameter || "";
    el("Diameter").disabled=!!data.diameter;
    el("Side").value=data.results.some(r=>r.position) ? "all" : data.side || "";
    el("Side").disabled=["left","right","all"].includes(el("Side").value);
    el("SaveStatus").textContent="";
    el("Save").disabled=true;
    compare();
    review.showModal();
    await history();
    if (review.open && snapshot===data) {
      compare();
      el("Save").disabled=false;
    }
  }
  return {show,history};
}

// Stream only the dedicated, temporary Studio client. The browser never has
// access to a host desktop, a printer token or a network-plugin library.
function initStudioPanel({api,getFile,getPrinters,selected}) {
  const byId = name => document.getElementById(name);
  const dialog=byId("studioConsole"), screen=byId("studioScreen"), input=byId("studioType");
  const display=byId("studioDisplay"), notice=byId("studioNotice"), zoom=byId("studioZoom");
  const ctx=screen.getContext("2d",{alpha:false});
  const headers={"X-Fjord3D-Cloud":"1","Content-Type":"application/json"};
  const call=(action,body={})=>api("/api/slice/studio/"+action,{method:"POST",headers,body:{view,...body}});
  const readButton=byId("studioRead"), instructions=byId("studioInstructions");
  const guide="Vælg Calibration → Flow Dynamics → Manage Result og dyse. Vent på tabellen, og tryk på Hent K-værdier.";
  const steps={
    setup:"Vælg Device og derefter Install Network Plug-in. Tryk på OK, og log ind via husikonet → Login/Register.",
    install:"Klik på den grønne Install Network Plug-in i midten af vinduet. Installationen sker på serveren.",
    downloading:"Vent på, at pluginet er installeret. Tryk på OK og derefter på husikonet → Login/Register.",
    login:"Log ind hos Bambu i vinduet. Panelet har sit eget login, som er adskilt fra hurtig status.",
    saved:"Kalibreringen er gemt på printeren. Tryk OK for at hente den til Fjord3D.",
    calibration:"Vælg dyse, og vent på tabellen. Tryk derefter på Hent K-værdier."
  };
  let lastStage="", nextStep="";
  function showStep(stage) {
    if (lastStage===stage || reading) return;
    lastStage=stage;
    instructions.classList.remove("cloud-error");
    instructions.textContent=tr(steps[stage] || nextStep);
  }
  let view="", reading=false, opening=false, discovering=false;
  const tr = text => window.Fjord3DI18n?.translateText(text) || text;
  let generation=0, events=[], pending=false, timer, started=false, seen=false, failed=false;
  let focus="", continueAfterTip, printAfterLogin=0, authMode=false, loginShown=false, loginGone=0, area={x:0,y:0,w:1280,h:900};
  function viewport(x,y,w,h) {
    area={x,y,w,h};
    if (screen.width===w && screen.height===h) return;
    screen.width=w;
    screen.height=h;
    resize();
  }
  function showMessage(text,error=false) {
    notice.hidden=!text;
    notice.textContent=tr(text);
    notice.classList.toggle("cloud-error",error);
  }
  function resize() {
    const fit=Math.min(display.clientWidth/area.w,display.clientHeight/area.h);
    const scale=zoom.getAttribute("aria-pressed")==="true" ? Math.max(fit,1) : fit;
    screen.style.width=Math.floor(area.w*scale)+"px";
    screen.style.height=Math.floor(area.h*scale)+"px";
  }
  new ResizeObserver(resize).observe(display);
  zoom.onclick=()=>{
    zoom.setAttribute("aria-pressed",String(zoom.getAttribute("aria-pressed")!=="true"));
    resize();
  };
  function hide() {
    generation++;
    clearTimeout(timer);
    events=[];
    seen=false;
    readButton.disabled=true;
    input.value="";
    ctx.clearRect(0,0,1280,900);
    dialog.close();
  }
  function queue(evt) {
    if (!seen || failed || !dialog.open || events.length>=160 || (focus==="tip" && evt.key!=="Escape")) return;
    events.push(evt);
    if (!pending) {
      clearTimeout(timer);
      timer=setTimeout(()=>frame(generation),10);
    }
  }
  function pointer(e,button) {
    const box=screen.getBoundingClientRect();
    if (!box.width || !box.height) return;
    queue({x:area.x+Math.max(0,Math.min(area.w-1,Math.floor((e.clientX-box.left)*area.w/box.width))),
      y:area.y+Math.max(0,Math.min(area.h-1,Math.floor((e.clientY-box.top)*area.h/box.height))),button});
  }
  screen.onclick=e=>{screen.focus({preventScroll:true});pointer(e,1);};
  screen.onwheel=e=>{
    if (e.ctrlKey || e.shiftKey) return;
    e.preventDefault();
    pointer(e,Math.abs(e.deltaX)>Math.abs(e.deltaY)?(e.deltaX<0?6:7):(e.deltaY<0?4:5));
  };
  dialog.onkeydown=e=>{
    e.stopPropagation();
    if (e.target!==screen && e.target!==input) return;
    const keys=["Backspace","Tab","Enter","Escape","ArrowLeft","ArrowRight","ArrowUp","ArrowDown","Delete","Home","End"];
    const textKey=e.target===screen && /^[ -~]$/.test(e.key);
    const altGr=e.getModifierState("AltGraph") || (e.ctrlKey && e.altKey);
    if (!e.metaKey && ((!e.ctrlKey && !e.altKey && (keys.includes(e.key) || textKey))
        || (altGr && textKey))) {
      e.preventDefault();
      queue({key:e.key});
    }
  };
  byId("studioKeys").onclick=()=>input.focus({preventScroll:true});
  function type(text) {
    if (!text) return;
    if (!/^[ -~]{1,128}$/.test(text) || events.length+text.length>160) {
      instructions.textContent=tr("Panelet understøtter op til 128 almindelige tegn på et engelsk tastatur ad gangen.");
      return;
    }
    for (const key of text) queue({key});
  }
  screen.onpaste=e=>{
    e.preventDefault();
    type(e.clipboardData?.getData("text/plain"));
  };
  input.oninput=()=>{
    const text=input.value;
    input.value="";
    type(text);
  };
  function frameArea(bounds) {
    const [x,y,w,h]=String(bounds || "").split(",").map(Number);
    return x>=0 && y>=0 && w>0 && h>0 && x+w<=1280 && y+h<=900 ? {x,y,w,h} : null;
  }
  async function frame(token) {
    if (pending || failed || token!==generation || !dialog.open || document.hidden) return;
    if (reading || byId("studioReview").open) {
      timer=setTimeout(()=>frame(token),300);
      return;
    }
    pending=true;
    const batch=events;
    events=[];
    try {
      const res=await fetch("/api/slice/studio/frame",{method:"POST",credentials:"same-origin",
        headers,body:JSON.stringify({view,events:batch,login_only:authMode,focus})});
      if (token!==generation) return;
      if (!res.ok) {
        const data=await res.json().catch(()=>({}));
        if (token===generation && [410,412].includes(res.status)) sessionState(false);
        throw Error(data.error||tr("Forbindelsen til Bambu-panelet blev afbrudt."));
      }
      const stage=res.headers.get("X-Studio-Stage") || "ready";
      const region=frameArea(res.headers.get("X-Studio-Region"));
      if (focus==="print" && stage==="review_closed") {
        hide();
        noticeSession("Printvinduet er lukket. Kontrollér status under Printer.");
        return;
      }
      if (focus==="tip" && stage!=="tip") {
        hide();
        continueAfterTip();
        return;
      }
      if (stage==="login") loginShown=true;
      if (authMode || (focus==="panel" && loginShown)) {
        // Some logins return directly to the main window. Others show a
        // profile question, sometimes a little after the login window closes.
        if (stage==="ready" && loginShown) loginGone ||= Date.now();
        else loginGone=0;
        if (!opening && (stage==="profiles" || (loginGone && Date.now()-loginGone>1500))) {
          seen=false;
          events=[];
          ctx.clearRect(0,0,screen.width,screen.height);
          if (!printAfterLogin) hide();
          await discover(stage,printAfterLogin);
          return;
        }
        if (authMode && (stage!=="login" || !region)) {
          seen=false;
          events=[];
          ctx.clearRect(0,0,screen.width,screen.height);
          showMessage("Venter på Bambu…");
          return;
        }
      }
      if (!authMode) {
        byId("studioReturn").hidden=focus!=="print" || stage!=="print";
        const previous=lastStage;
        showStep(stage);
        if (!reading && stage!==previous) {
          const saved=previous==="saved" && stage==="ready";
          if (stage==="calibration" || saved) {
            setTimeout(()=>{
              if (token===generation && lastStage===stage) readPanel(!saved);
            },saved?1250:400);
          }
        }
      }
      if (region) viewport(region.x,region.y,region.w,region.h);
      else viewport(0,0,1280,900);
      if (res.status!==204) {
        const image=await createImageBitmap(await res.blob());
        try {
          if (token===generation && image.width===area.w && image.height===area.h) {
            ctx.drawImage(image,0,0);
            seen=true;
            if (focus==="tip") byId("studioNext").disabled=false;
            readButton.disabled=reading || authMode;
            showMessage("");
          }
        } finally {image.close();}
      }
    } catch (error) {
      if (token===generation) {
        failed=true;
        events=[];
        showMessage(error.message,true);
      }
    } finally {
      if (token===generation) pending=false;
      if (token===generation && !failed) timer=setTimeout(()=>frame(token),events.length?0:batch.length?70:320);
    }
  }
  const targets=byId("cloudTarget");
  const target=()=>targets.options.length?targets.value:selected()?.name || "";
  const calibration=initStudioCalibrations({call,getPrinters,target,hide,tr});
  function targetOptions(names=[],preferred="") {
    const choices=[...new Set([...names,...getPrinters().map(p=>p.name)])];
    targets.replaceChildren(new Option(tr("Valgt hos Bambu"),""),
      ...choices.map(name=>new Option(name,name)));
    targets.value=choices.includes(preferred)?preferred:"";
  }
  targets.onchange=()=>{noticeSession();calibration.history();};
  // A preset download can take minutes. Keep one view and use short requests
  // so the user can still end the session while Studio is busy.
  async function afterProfiles(action,args,token,profiles=false) {
    const until=Date.now()+10*60*1000;
    while (token===generation) {
      const status=profiles?"Henter Bambu-profiler…":"Henter printere…";
      if (action==="printers") cloudPickerLoading(targets,tr(status));
      if (dialog.open) showMessage(action==="printers" || profiles ? status : "Starter Bambu-panelet…");
      const response=await call(profiles?"profiles":action,profiles?{}:args);
      if (token!==generation) return;
      if (!profiles && response.status!=="profiles") return response;
      if (Date.now()>=until) throw Error(tr("Bambu henter stadig profiler. Prøv at opdatere printerlisten om lidt."));
      if (profiles && response.status==="profiles") await new Promise(resolve=>setTimeout(resolve,1500));
      profiles=response.status==="profiles";
    }
  }
  async function discover(stage="",fileId=0) {
    if (opening || reading || (dialog.open && !fileId)) return;
    const token=++generation;
    busy(true);
    noticeSession();
    cloudPickerLoading(targets,tr(stage==="profiles"?"Henter Bambu-profiler…":"Henter printere…"));
    try {
      if (!stage) await attach();
      if (token!==generation) return;
      discovering=true;
      byId("cloudEnd").disabled=byId("studioEnd").disabled=false;
      if (stage) byId("cloudConnectIntro").hidden=true;
      const response=await afterProfiles("printers",{},token,stage==="profiles");
      if (token!==generation) return;
      sessionState(true,true);
      const preferred=[targets.value, selected()?.name, response.printer].find(name=>response.names.includes(name));
      targetOptions(response.names,preferred || response.names[0]);
      cloudPickerLoading(targets);
      await calibration.history();
    } catch (err) {
      if (token!==generation) return;
      if ([410,412].includes(err.status)) sessionState(false);
      if (stage) byId("cloudConnectIntro").hidden=false;
      noticeSession(err.message,true);
    } finally {
      if (token===generation) {
        discovering=false;
        cloudPickerLoading(targets);
        busy(false);
        // Never submit a job here. Return to the official review dialog
        // even if the device list itself could not be read.
        if (fileId) {
          hide();
          if (started) open(fileId,"print");
        }
      }
    }
  }
  const sessionNote=byId("cloudSessionNote");
  const sessionButtons=["cloudRead","cloudConnect","cloudDevice","cloudCalibrate","cloudEnd","cloudStop",
    "cloudOfficial","cloudTarget","cloudDiscover","cloudSide","studioConnect"];
  function noticeSession(text="",error=false) {
    sessionNote.textContent=tr(text);
    sessionNote.classList.toggle("cloud-error",error);
  }
  function sessionState(active,connected=false) {
    started=active;
    byId("cloudEnd").hidden=byId("cloudTargets").hidden=!active;
    if (!active || !targets.options.length) targetOptions([],selected()?.name);
    if (!active || connected) byId("cloudConnectIntro").hidden=connected;
  }
  function busy(value) {
    opening=value;
    byId("studioEnd").disabled=value;
    for (const id of sessionButtons) byId(id).disabled=value;
  }
  async function attach(fileId=0) {
    let session;
    try {
      session=await call("open",{file_id:fileId});
    } catch (err) {
      if (err.status!==423 || !fileId) throw err;
      if (!confirm(tr("Skift plade i Bambu? Vent til overførslen er færdig. Ændringer i det åbne Studio-projekt går tabt."))) return false;
      const previous=await call("open");
      view=previous.view;
      session=await call("switch",{file_id:fileId,confirmed:true});
    }
    view=session.view;
    sessionState(true);
    return true;
  }
  async function finish() {
    if ((opening && !discovering) || reading) return false;
    if (started && !confirm(tr("Afslut Bambu-sessionen? Vent til overførslen er færdig. Et igangværende print fortsætter."))) return false;
    generation++;
    clearTimeout(timer);
    events=[];
    discovering=false;
    cloudPickerLoading(targets);
    busy(true);
    if (started) {
      try {
        if (!view) await call("logout");
        else await call("close");
      }
      catch(err) {
        if (![410,412].includes(err.status)) {
          if (dialog.open) showMessage(err.message,true);
          else noticeSession(err.message,true);
          failed=true;
          busy(false);
          return false;
        }
      }
    }
    sessionState(false);
    view="";
    noticeSession();
    hide();
    busy(false);
    return true;
  }
  async function open(fileId=0,mode="panel",printer=target()) {
    if (dialog.open || opening || reading) return;
    focus=mode;
    printAfterLogin=mode==="connect"?fileId:0;
    nextStep=mode==="calibration" ? "Gem resultatet på printeren. Når du har trykket OK, henter Fjord3D K-værdierne."
      : mode==="device" ? "Kontrollér printer og job før stop. Du kan skjule visningen og vende tilbage senere."
      : fileId ? "Kontrollér printer, plade og filamenter, og godkend hos Bambu. Vent på overførslen, før du lukker."
      : "Vælg Device for at se eller stoppe et print. Brug Login/Register i panelet til at logge ind.";
    lastStage="";
    showStep("ready");
    authMode=mode==="connect";
    loginShown=false;
    loginGone=0;
    viewport(0,0,1280,900);
    dialog.classList.toggle("auth",authMode);
    dialog.classList.toggle("job",mode==="print");
    dialog.classList.remove("setup","tip");
    byId("studioNext").hidden=byId("studioReturn").hidden=true;
    byId("studioSetup").hidden=true;
    byId("studioExpand").hidden=mode==="panel";
    readButton.disabled=true;
    dialog.showModal();
    screen.focus({preventScroll:true});
    resize();
    seen=failed=false;
    const token=++generation;
    byId("studioSelection").textContent=fileId ? byId("sliceResultFileMeta")?.title || "" : "";
    if (authMode) instructions.textContent=tr("Log ind i Bambus egen boks. Fjord3D gemmer ikke din adgangskode.");
    showMessage(authMode?"Henter netværksplugin og åbner Bambu-login…":"Starter Bambu-panelet…");
    noticeSession();
    busy(true);
    try {
      if (!await attach(fileId)) {hide();return;}
      if (token!==generation) return;
      if (mode!=="panel") {
        const response=mode==="print" ? await afterProfiles(mode,{printer},token) : await call(mode,{printer});
        if (token!==generation) return;
        if (mode==="connect" && response.status==="profiles") loginShown=true;
        if (response.status==="print") sessionState(true,true);
        if (response.status==="tip") {
          authMode=false;
          focus="tip";
          dialog.classList.remove("auth","job");
          dialog.classList.add("tip");
          nextStep="Bambu har en anbefaling til din plade. Læs den, og vælg Fortsæt. Indstillingerne ændres ikke.";
          continueAfterTip=()=>open(fileId,mode,printer);
          byId("studioNext").disabled=true;
          byId("studioNext").hidden=false;
        } else if (response.status==="setup") {
          dialog.classList.add("setup");
          byId("studioSetup").hidden=false;
          showMessage("");
          byId("studioConnect").onclick=()=>{hide();open(fileId,"connect");};
          return;
        }
      }
      pending=false;
      await frame(token);
    } catch(err) {
      if (generation===token) {
        if ([410,412].includes(err.status)) sessionState(false);
        if (mode==="panel" || fileId) {
          failed=true;
          showMessage(err.message,true);
        } else {
          hide();
          noticeSession(err.message,true);
        }
      }
    } finally {busy(false);}
  }
  document.addEventListener("visibilitychange",()=>{
    if (dialog.open && !document.hidden && started && !failed && !opening && byId("studioSetup").hidden) {
      clearTimeout(timer);
      frame(generation);
    }
  });
  dialog.oncancel=e=>{e.preventDefault();if(!opening)hide();};
  byId("studioHide").onclick=()=>{if(!opening)hide();};
  byId("studioNext").onclick=()=>{if (focus==="tip" && !events.length) queue({key:"Escape"});};
  byId("studioReturn").onclick=()=>{
    if (focus==="print" && lastStage==="print" && !events.length) queue({key:"Escape"});
  };
  byId("studioEnd").onclick=byId("cloudEnd").onclick=finish;
  byId("studioExpand").onclick=()=>{
    if (opening) return;
    hide();
    open();
  };
  async function readPanel(automatic=false) {
    if (reading || !seen || failed || authMode || !dialog.open || byId("studioReview").open) return;
    const token=generation;
    reading=readButton.disabled=true;
    instructions.classList.remove("cloud-error");
    instructions.textContent=tr("Henter K-værdier…");
    try {
      const current=automatic || lastStage!=="ready";
      const table=await call(current?"calibrations":"sync",current?{}:{side:byId("cloudSide").value});
      if (token===generation) {
        lastStage="calibration";
        instructions.textContent=tr(guide);
        await calibration.show(table);
      }
    } catch (err) {
      if (token===generation) {
        instructions.classList.add("cloud-error");
        instructions.textContent=tr(err.message);
      }
    } finally {
      reading=false;
      readButton.disabled=!seen;
    }
  }
  async function sync() {
    if (opening || reading || dialog.open) return;
    busy(true);
    noticeSession("Henter K-værdier…");
    try {
      await attach();
      const table=await call("sync",{side:byId("cloudSide").value,printer:target()});
      sessionState(true,true);
      if (table.printer) targetOptions([table.printer,...[...targets.options].map(o=>o.value).filter(Boolean)],table.printer);
      noticeSession();
      await calibration.show(table);
    } catch(err) {
      if ([410,412].includes(err.status)) sessionState(false);
      noticeSession(err.message,true);
    } finally {busy(false);}
  }
  readButton.onclick=()=>readPanel();
  byId("cloudRead").onclick=sync;
  byId("cloudConnect").onclick=()=>open(0,"connect");
  byId("cloudOfficial").onclick=()=>open();
  byId("cloudDiscover").onclick=()=>discover();
  byId("cloudDevice").onclick=()=>open(0,"device");
  byId("cloudStop").onclick=()=>open(0,"device",selected()?.name);
  byId("cloudCalibrate").onclick=()=>open(0,"calibration");
  byId("resultCloud").onclick=()=>open(getFile(),"print");
  async function resume() {
    if (!opening && !dialog.open && !reading) {
      try {
        const token=generation;
        const state=await call("session");
        if (token===generation && !opening && !reading && !dialog.open && started!==state.active) {
          sessionState(state.active);
          if (!started) view="";
        }
      } catch {} // Account history can still be viewed when Studio is unavailable.
    }
    await calibration.history();
  }
  return {resume,history:calibration.history,choosePrinter(name) {
    targetOptions([...targets.options].map(o=>o.value).filter(Boolean),name);
    calibration.history();
  }};
}

window.initSliceCloud = function({api, profile, getFile}) {
  const box = document.getElementById("cloudPanel");
  if (!box) return;
  const el = key => document.getElementById("cloud" + key);
  const tr = text => window.Fjord3DI18n?.translateText(text) || text;
  const call = (action,body={}) => api("/api/slice/cloud/"+action, {
    method:"POST", headers:{"X-Fjord3D-Cloud":"1"}, body
  });
  const states = {
    IDLE:"Klar", RUNNING:"Printer", PREPARE:"Forbereder", PAUSE:"Sat på pause",
    FINISH:"Færdig", SUCCESS:"Færdig", FAILED:"Mislykket", FAILED_STOP:"Stoppet"
  };
  let printers=[], timer, visible=false, loading=false, lastRead=0;
  let connected=false, needsCheck=true;
  const selected = () => printers.find(p=>p.serial === el("Printer").value);
  function message(text="", error=false) {
    el("Message").textContent=tr(text);
    el("Message").classList.toggle("cloud-error",error);
  }
  const studio=document.getElementById("studioConsole")
    ? initStudioPanel({api,getFile,getPrinters:()=>printers,selected}) : null;
  function screen({connected:active=false,pending=false}={}) {
    connected=active;
    el("Login").hidden=active;
    el("Devices").hidden=!active;
    el("Out").hidden=!active;
    el("Address").hidden=pending;
    el("Email").disabled=pending || active;
    el("Verify").hidden=!pending;
    el("Code").disabled=!pending;
    el("Code").value="";
    el("Change").hidden=!pending;
    el("Resume").hidden=pending;
    el("Submit").textContent=tr(pending?"Log ind":"Send kode på mail");
    if (active || pending) {
      el("Email").value="";
      el("Quick").open=true;
    }
    if (!active) {
      clearTimeout(timer);
      printers=[];
      el("Printer").replaceChildren();
      display();
    }
  }
  function display(status) {
    const device = selected();
    const online = device?.online;
    const state = status?.state || device?.state;
    el("State").textContent = device ? (online ? tr(states[state] || state || "Online") : tr("Offline")) : "";
    el("State").classList.toggle("online",!!online);
    el("Status").hidden=!device;
    el("Time").textContent = status ? new Date().toLocaleTimeString([], {hour:"2-digit",minute:"2-digit",second:"2-digit"}) : "";
    const n=Number(status?.progress);
    const progress = status?.progress!=null && n>=0 && n<=100;
    el("Progress").hidden=!progress;
    el("Progress").value=progress?n:0;
    el("Job").textContent=status?.name || "";
    const notes=[];
    if (progress) notes.push(n+" %");
    if (status?.minutes != null && status.minutes>0) notes.push(status.minutes+" min");
    if (status?.layers > 0) notes.push(tr("Lag")+" "+(status.layer??"–")+"/"+status.layers);
    if (status?.bed != null) notes.push(tr("Plade")+" "+status.bed+" °C");
    if (status?.nozzle != null) notes.push(tr("Dyse")+" "+status.nozzle+" °C");
    if (status?.error) notes.push(tr("Fejl")+" "+status.error);
    el("Readout").textContent=notes.join(" · ");
    el("Trays").replaceChildren(...(status?.slots || []).map(s=>{
      const row=document.createElement("span");
      if (/^#[0-9A-F]{6}$/i.test(s.color)) row.style.setProperty("--spool",s.color);
      row.textContent=sliceTrayName(s)+" · "+s.material+(s.k>0?" · K "+s.k.toFixed(3):"");
      return row;
    }));
    el("Stop").hidden=!["RUNNING","PAUSE","PREPARE"].includes(state);
  }
  function schedule() {
    clearTimeout(timer);
    if (!visible || !connected || document.hidden) return;
    timer=setTimeout(()=>run(()=>refresh(false)),60000);
  }
  async function run(task) {
    if (loading) return;
    loading=true;
    clearTimeout(timer);
    for (const field of box.querySelectorAll("#cloudLogin button,#cloudOut,#cloudRefresh,#cloudPrinter")) field.disabled=true;
    box.setAttribute("aria-busy","true");
    message("Henter…");
    try {
      await task();
    } catch (err) {
      if (err.status===401) screen();
      message(err.message,true);
    } finally {
      loading=false;
      box.removeAttribute("aria-busy");
      for (const field of box.querySelectorAll("#cloudLogin button,#cloudOut,#cloudRefresh,#cloudPrinter")) field.disabled=false;
      schedule();
    }
  }
  async function refresh(list) {
    if (list || !selected()?.online) {
      const current=selected()?.serial;
      cloudPickerLoading(el("Printer"),tr("Henter printere…"));
      let response;
      try {response=await call("list");}
      finally {cloudPickerLoading(el("Printer"));}
      printers=response.printers;
      const normalize=s=>s?.toLowerCase().replace(/^bambu lab\s*/,"");
      const match = printers.find(p=>p.serial===current) ||
        printers.find(p=>p.online && normalize(p.model)===normalize(profile()?.model)) ||
        printers.find(p=>p.online) || printers[0];
      el("Printer").replaceChildren(...printers.map(p=>new Option(p.name+" · "+p.model,p.serial)));
      el("Printer").value=match?.serial || "";
      if (visible) studio?.history();
    }
    const p=selected();
    display();
    if (!p) return message("Ingen printere på denne Bambu-konto.");
    if (!p.online) return message("Printeren er offline.");
    message("Henter printerstatus…");
    lastRead=Date.now();
    const response=await call("status",{serial:p.serial});
    if (selected()!==p) return;
    display(response.status);
    message();
  }
  el("Resume").onclick=()=>{
    if (!el("Email").reportValidity()) return;
    run(async()=>{
      screen(await call("resume",{email:el("Email").value.trim()}));
      el("Code").focus();
      message("Indtast koden fra Bambu på mail.");
    });
  };
  el("Login").onsubmit=e=>{
    e.preventDefault();
    run(async()=>{
      if (el("Code").disabled) {
        const response=await call("code",{email:el("Email").value.trim()});
        screen(response);
        el("Code").focus();
        message("Indtast koden fra Bambu på mail.");
      } else {
        const code=el("Code").value.trim();
        el("Code").value="";
        const response=await call("login",{code});
        screen(response);
        await refresh(true);
      }
    });
  };
  el("Change").onclick=el("Out").onclick=()=>run(async()=>{
    await call("logout");
    screen();
    message();
  });
  el("Refresh").onclick=()=>run(()=>refresh(true));
  el("Printer").onchange=()=>{
    studio?.choosePrinter(selected()?.name);
    display();
    run(()=>refresh(false));
  };
  function show(open) {
    visible=open;
    clearTimeout(timer);
    if (!open || document.hidden) {
      el("Code").value="";
      return;
    }
    studio?.resume();
    if (needsCheck || (connected && Date.now()-lastRead>30000)) run(async()=>{
      const session=await call("session");
      needsCheck=false;
      screen(session);
      message();
      if (session.connected) await refresh(true);
    });
    else schedule();
  }
  document.addEventListener("visibilitychange",()=>show(visible));
  return {show};
};
