/* The server owns geometry work. A browser keeps only its own job reference
   and the settings it needs to reopen the same preview. */
"use strict";
window.initModelJobs=({api,account,selected,replace,canReplace,notify})=>{
  const $=id=>document.getElementById(id);
  const dialog=$("meshRepairDialog"), check=$("checkSurface");
  const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const key=(part,kind)=>["fjord3d",account(),"geometry",part.file.id,part.source,part.file.draft||part.sourceModel||0,kind].join(":");
  function remembered(part,kind) {
    try {
      const saved=JSON.parse(localStorage.getItem(key(part,kind))||"null");
      if (!/^[0-9a-f]{32}$/.test(saved?.id)) return null;
      const action=saved.body?.action;
      if (kind==="split") return action==="preview" && saved.body.size?.length===3 ? saved : null;
      return action===kind ? saved : null;
    } catch {return null;}
  }
  function remember(job) {
    try {localStorage.setItem(job.key,JSON.stringify({id:job.id,body:job.body}));} catch {}
  }
  function forget(job) {
    try {
      if (JSON.parse(localStorage.getItem(job.key)||"null")?.id===job.id) localStorage.removeItem(job.key);
    } catch {}
  }
  async function stop(job) {
    if (!job) return;
    job.stop=true;
    if (job.url) {
      try {
        const result=await api(job.url+"/cancel",{method:"POST"});
        if (result.state==="canceled") forget(job);
      }
      catch (err) {job.stop=false; notify(err.message,true);}
    }
  }
  function stopPreview(part,saved) {
    return stop({id:saved.id,key:key(part,"split"),url:"/api/files/"+part.file.id+"/cut-jobs/"+saved.id});
  }
  function run(part,body,progress,saved=null) {
    if (part.file.draft) body={...body,draft:part.file.draft};
    const kind=["preview","divide"].includes(body.action)?"split":body.action;
    const job={key:key(part,kind),body};
    job.done=(async()=>{
      const endpoint="/api/files/"+part.file.id;
      const response=saved || await api(endpoint+"/cut",{method:"POST",body:{...body,background:true}});
      job.id=saved?.id || response.job_id;
      job.url=endpoint+"/cut-jobs/"+job.id;
      // A division belongs to one open editor. Another tab may only resume
      // analysis of the original or an explicit standalone repair.
      if (!body.draft && ["preview","repair"].includes(body.action) && !job.stop) remember(job);
      if (job.stop) await stop(job);
      let failures=0;
      for (;;) {
        let data;
        try {
          data=await api(job.url,{cache:"no-store"});
          failures=0;
        } catch (err) {
          if ([403,404,409].includes(err.status)) forget(job);
          if (err.status && err.status<500) throw err;
          if (++failures>5) throw Error("Forbindelsen blev afbrudt. Åbn modellen igen for at se status.");
          progress({stage:"Genopretter forbindelsen…"});
          await sleep(1500);
          continue;
        }
        if (data.state==="ready") {
          if (kind==="inspect") forget(job);
          return data;
        }
        if (data.state==="error" || data.state==="canceled") {
          forget(job);
          throw Error(data.error||"Opgaven blev annulleret.");
        }
        progress({...data,stage:data.state==="queued" ? "I kø · plads "+data.position : data.stage||"Starter beregning…"});
        await sleep(document.hidden?3000:600);
      }
    })();
    return job;
  }

  let version=0,repair=null,shown=null,checking=null;
  function show(part,info) {
    shown={part,info};
    const issues=[];
    $("meshRepairTitle").textContent=info.open || info.nonmanifold ? "Manifoldfejl fundet" : "Fejl i modellens overflade";
    if (info.open) issues.push(info.open===1 ? "1 åben kant" : info.open+" åbne kanter");
    if (info.nonmanifold) issues.push((info.nonmanifold===1 ? "1 kant" : info.nonmanifold+" kanter")+" med flere end to flader");
    if (info.reversed) issues.push(info.reversed===1 ? "1 forkert vendt kant" : info.reversed+" forkert vendte kanter");
    if (info.degenerate) issues.push(info.degenerate===1 ? "1 ugyldig trekant" : info.degenerate+" ugyldige trekanter");
    if (info.inverted) issues.push("indadvendt overflade");
    $("meshRepairErrors").textContent=issues.join(" · ");
    $("meshRepairFile").textContent=part.file.filename;
    $("meshRepairText").textContent=part.file.draft ? "Vil du rette fejlene i den midlertidige del? Brug Gem projekt for at beholde den." :
      "Vil du rette fejlene? Fjord3D gemmer en ny STL i samme mappe og bevarer originalen."+
      (/\.3mf$/i.test(part.file.filename) ? " Kopien indeholder kun geometrien fra det valgte objekt eller den valgte plade. Farver og printindstillinger følger ikke med." : "");
    $("meshRepairYes").hidden=false;
    $("meshRepairNo").textContent="Nej, behold originalen";
    $("meshRepairProgress").hidden=true;
    if (!dialog.open) dialog.showModal();
  }
  function close() {
    version++;
    checking=null;
    shown=null;
    if (dialog.open) dialog.close();
    check.disabled=false;
    check.textContent="Kontrollér";
  }
  async function fix(part,body,saved) {
    if (repair) return;
    const token=++version;
    $("meshRepairYes").hidden=true;
    $("meshRepairNo").textContent="Annuller";
    const bar=$("meshRepairProgress");
    bar.hidden=false;
    bar.value=0;
    $("meshRepairText").textContent="Reparerer en kopi…";
    if (!dialog.open) dialog.showModal();
    const job=run(part,body,info=>{
      if (token!==version) return;
      $("meshRepairText").textContent=info.stage;
      bar.value=info.percent||0;
    },saved);
    repair=job;
    try {
      const result=await job.done;
      if (token!==version || part!==selected()) return;
      forget(job);
      close();
      await replace(part,result.items[0]);
    } catch (err) {
      if (token!==version) return;
      $("meshRepairText").textContent=err.message;
      $("meshRepairNo").textContent="Luk";
      bar.hidden=true;
    } finally {repair=null;}
  }
  $("meshRepairYes").onclick=()=>{
    if (!shown || shown.part!==selected()) return;
    const {part,info}=shown;
    fix(part,{action:"repair",source_plate:part.source,source_model:part.sourceModel,confirmRepair:true,signature:info.signature});
  };
  $("meshRepairNo").onclick=()=>repair?stop(repair):close();
  dialog.oncancel=e=>{e.preventDefault();$("meshRepairNo").click();};

  async function inspect(part,manual=false) {
    if (!part?.file.id || part!==selected() || repair) return;
    const saved=remembered(part,"repair");
    if (saved) {
      $("meshRepairFile").textContent=part.file.filename;
      $("meshRepairErrors").textContent="";
      return fix(part,saved.body,saved);
    }
    const token=++version;
    const same=part.surface?.source===part.source;
    if (!manual && (same || remembered(part,"split"))) return;
    check.disabled=true;
    check.textContent="Tjekker…";
    try {
      const job=run(part,{action:"inspect",source_plate:part.source,source_model:part.sourceModel},()=>{});
      checking=job.done;
      const {inspection}=await job.done;
      if (token!==version || part!==selected()) return;
      part.surface={source:part.source,inspection};
      if (inspection.needsRepair) {
        // The printer wizard may be the first native dialog on a new account.
        while (document.querySelector("dialog[open]") && token===version) await sleep(250);
        if (token!==version || part!==selected()) return;
        if (canReplace()) show(part,inspection);
        else notify("Overfladefejl fundet. Vælg Kamera → Kontrollér for at reparere en kopi.",true);
      } else if (manual) notify("Ingen åbne kanter eller fejl i overfladen fundet.");
    } catch (err) {
      if (token===version && manual) notify(err.message,true);
      if (token===version) check.title=err.message;
    } finally {
      if (token===version) {
        checking=null;
        check.disabled=false;
        check.textContent=part.surface?.inspection?.needsRepair ? "Reparér" : "Kontrollér";
      }
    }
  }
  check.onclick=()=>inspect(selected(),true);
  return {run,stop,stopPreview,remembered,forget,inspect,close,get checking(){return checking;}};
};
