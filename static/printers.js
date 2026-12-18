/* One panel and one status loop per account-owned device, shared by both views. */
window.initPrinters = function ({file, open, materials, showSetup, pickModels, uiIcon}) {
  const el = id => document.getElementById(id);
  const panel = el("printerPanel"), page = el("tab-printers"), dock = el("printerDock");
  const picker = el("lanSerial"), grid = el("lanCards"), message = el("lanMessage");
  const start = el("lanStart"), all = el("lanAll");
  const allOption = new Option("", "");
  let allPrinters = false;
  const compact = matchMedia("(max-width:880px)"), resultActions = el("openLayers").parentElement;
  const cards = new Map(), pending = new Map();
  let selected = "", printers = [], dashboard = false, workspace = false, slicer = false;
  let generation = 0, offer = false, fileId = null, listRequest;
  const visible = () => !document.hidden && (slicer ? workspace : dashboard);
  const devices = () => printers;
  const label = p => {
    const model = p.model?.replace("Bambu Lab ", "");
    return [p.name, p.name !== p.model && p.name !== model && model, p.serial].filter(Boolean).join(" · ");
  };
  const spools = window.initSpoolPicker({el, call, note, select, devices, label, materials,
    current:() => selected, loaded:() => listRequest || Promise.resolve(true)});
  function showCard(serial) {
    requestAnimationFrame(() => {
      if (!visible() || selected !== serial) return;
      const target = grid.classList.contains("single") ? panel : cards.get(serial)?.node;
      target?.scrollIntoView({block:"start"});
    });
  }
  const tr = t => window.Fjord3DI18n?.translateText(t) || t;
  const overview=window.initPrinterOverview({
    el, uiIcon, tr, inSlicer:()=>slicer, canUse:p=>spools.uses(p.serial),
    showSetup(slot) {
      showSetup();
      const row=[...el("spoolList").querySelectorAll("[data-spool]")].find(b=>b.dataset.spool===slot);
      (row || el("spoolRefresh")).focus({preventScroll:true});
      (row || el("spoolPanel")).scrollIntoView({block:"center"});
    }
  });
  const headers = {"Content-Type":"application/json","X-Fjord3D-LAN":"1"};
  function note(target, text = "", error = false) {
    target.textContent = text;
    target.classList.toggle("error", !!error);
  }
  async function call(action, body) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), action === "print" ? 600000 :
      ["retest","test","save","calibrations","control"].includes(action) ? 55000 : 25000);
    try {
      const response = await fetch("/api/slice/lan/"+action, {
        credentials:"same-origin", cache:"no-store", redirect:"error", signal:controller.signal,
        ...(body ? {method:"POST", headers, body:JSON.stringify(body)} : {})
      });
      const result = await response.json();
      if (!response.ok || result.ok !== true) throw Object.assign(new Error(result.error || "Ugyldigt svar."), {service:true});
      return result;
    } catch (e) {
      if (e.service) throw e;
      if (["control","print"].includes(action))
        throw new Error("Svaret gik tabt. Handlingen kan være udført. Kontrollér printerens display.");
      throw new Error("Kunne ikke hente svar fra Fjord3D. Tjek forbindelsen og din session.");
    } finally { clearTimeout(timeout); }
  }
  function ask(title, text, action) {
    const box = el("lanConfirm");
    el("lanConfirmTitle").textContent = title;
    el("lanConfirmText").textContent = text;
    el("lanAccept").textContent = action;
    box.returnValue = "";
    return new Promise(resolve => {
      box.onclose = () => resolve(box.returnValue === "yes");
      el("lanDecline").onclick = () => box.close();
      el("lanAccept").onclick = () => box.close("yes");
      box.showModal();
    });
  }
  function alertUser(printer, message, system = false) {
    const toast = document.createElement("button");
    toast.className = "btn";
    toast.type = "button";
    toast.textContent = printer.name+" · "+message;
    toast.onclick = () => { open(); select(printer.serial); showCard(printer.serial); toast.remove(); };
    el("printerAlerts").append(toast);
    setTimeout(() => toast.remove(), 12000);
    if (system && window.Notification?.permission === "granted") {
      try { new Notification("Fjord3D", {body:toast.textContent}); } catch { /* No OS notifications on some phones. */ }
    }
  }

  const calibration = window.initPrinterCalibrations({call, el, ask, note, devices, label,
    indicate(serial, show, denied = false) {
      const card = cards.get(serial);
      if (!card) return;
      card.action("changes").hidden = !show;
      card.action("changes").textContent = denied ? "Tjek K-adgang" : "Se nye K-værdier";
      if (show) alertUser(card.printer, denied ? "K-tabellen kunne ikke læses." : "Kalibreringen er opdateret. Gennemgå K-værdierne.");
    }});
  const setup = window.initPrinterSetup({el, call, note, paired(p) {
    offer = false;
    invalidateList();
    allPrinters = !slicer && !cards.has(p.serial) && printers.length>0;
    selected = p.serial;
    calibration.forget(p.serial);
    cards.get(p.serial)?.destroy();
    cards.delete(p.serial);
    open();
    refresh().then(ok => {
      if (ok) {
        note(message, p.name+" er forbundet. Brug samme LAN-kode under Device i Bambu Studio på pc'en.");
        if (printers.length > 1) showCard(p.serial);
        if (slicer && printers.length===1 && materials.model() && materials.model()!==p.model)
          materials.changeModel(p.model);
      }
    });
  }});
  const review = window.initPrinterPrint({el, call, note, select, devices, label, setup, refresh,
    job(p) {
      pending.set(p.serial, "Printeren accepterede printstart. Følg jobbet her.");
      open();
      select(p.serial);
      showCard(p.serial);
      cards.get(p.serial)?.poll();
    }});
  function select(serial, keepView=false) {
    if (!keepView) allPrinters = false;
    selected = serial;
    picker.value = selected;
    spools.sync();
    sync();
  }
  all.onclick = () => {
    allPrinters = true;
    sync();
    cards.get(selected)?.action("choose").focus();
  };
  picker.onchange = () => {
    if (!picker.value && allOption.parentElement===picker) {
      all.click();
      return;
    }
    select(picker.value);
    showCard(selected);
  };
  el("lanAddFirst").onclick = el("lanConnect").onclick = el("lanNow").onclick = () => {
    offer = false;
    el("lanAsk").close();
    setup();
  };
  el("lanLater").onclick = () => el("lanAsk").close();
  el("lanRefresh").onclick = () => refresh();
  el("lanHistory").onclick = () => calibration.open(selected, "history");
  el("resultLan").onclick = () => review(file(), selected);
  el("lanPlan").onclick = () => review(fileId, selected);

  function syncResultActions() {
    // On a phone the dashboard covers the stage. Move its actual actions,
    // preserving layer preview, download and the single print confirmation.
    const show = slicer && workspace && fileId;
    const host = show && compact.matches ? el("lanNotices") : el("sliceResultBox");
    if (resultActions.parentElement !== host) host.append(resultActions);
    el("lanPlan").hidden = !show || compact.matches || el("resultLan").disabled;
  }
  compact.addEventListener("change", syncResultActions);
  function sync() {
    syncResultActions();
    const multiple = !slicer && printers.length>1;
    if (!multiple) {
      allPrinters=false;
      allOption.remove();
    } else if (allOption.parentElement!==picker) {
      allOption.textContent=tr("Alle printere");
      picker.add(allOption);
    }
    picker.hidden = !printers.length || allPrinters;
    picker.value = selected;
    const single = !allPrinters;
    all.hidden = !multiple || allPrinters;
    grid.classList.toggle("single", single);
    const active=cards.get(selected)?.node;
    const choice=active?.querySelector(".lan-identity") || start;
    if (picker.parentElement!==choice) choice.append(picker);
    panel.classList.toggle("has-choice", printers.length>1 && !allPrinters);
    for (const [serial,c] of cards) {
      const {name,model} = c.printer;
      const duplicate = allPrinters && printers.some(p=>p.serial!==serial && p.name===name);
      c.field("model").textContent = [name!==model && model, duplicate && "SN · "+serial.slice(-6)].filter(Boolean).join(" · ");
      c.node.hidden = single && serial !== selected;
      c.action("choose").hidden = single;
      c.node.querySelector(".lan-monitor").inert = allPrinters;
      c.sync();
    }
  }
  function loading(active) {
    picker.disabled = printers.length<2;
    for (const id of ["lanLoading","printerLoad"]) {
      const label = el(id);
      label.hidden = !active || (id==="lanLoading" && printers.length>0);
      label.classList.toggle("lan-busy", active);
      label.textContent = active ? "Henter printere…" : "";
    }
    el("lanRefresh").disabled = active;
    el("lanEmpty").hidden = active || !!printers.length;
  }
  function invalidateList() {
    generation++;
    listRequest = null;
  }
  function refresh() {
    if (listRequest) return listRequest;
    const id = generation;
    loading(true);
    note(message);
    listRequest = call("list").then(data => {
      if (id !== generation) return false;
      if (!Array.isArray(data.printers)) throw new Error("Kunne ikke læse printerlisten.");
      if (dashboard && !slicer && data.printers.length>1 &&
          (printers.length<2 || !data.printers.some(p=>p.serial===selected))) allPrinters=true;
      printers = data.printers;
      for (const [serial, c] of cards) {
        const updated = printers.find(p => p.serial === serial);
        if (!updated || ["name","model","camera","transfer","unavailable"].some(key => c.printer[key] !== updated[key])) {
          c.destroy();
          cards.delete(serial);
          if (!updated) calibration.forget(serial);
        } else {
          // A saved calibration or notification setting must not restart video.
          c.printer.notify = updated.notify;
          if (!c.field("notify").disabled) c.field("notify").checked = !!updated.notify;
        }
      }
      picker.replaceChildren();
      for (const p of printers) {
        picker.add(new Option(label(p), p.serial));
        if (!cards.has(p.serial)) cards.set(p.serial, makeCard(p));
      }
      if (!cards.has(selected)) selected = printers[0]?.serial || "";
      select(selected, true);
      for (const c of cards.values()) if (visible() && !c.node.hidden) c.poll();
      if (offer && slicer && !printers.length && !document.querySelector("dialog[open]")) el("lanAsk").showModal();
      return true;
    }).catch(e => {
      if (id !== generation) return false;
      note(message, "Kunne ikke hente printerlisten. "+e.message, true);
      spools.failed();
      return false;
    }).finally(() => {
      if (id !== generation) return;
      offer = false;
      listRequest = null;
      loading(false);
      if (message.classList.contains("error")) {
        el("lanEmpty").hidden = true;
        const field = el("printerLoad");
        field.hidden = false;
        field.textContent = "Printerlisten er ikke tilgængelig. Prøv igen under Printer.";
      }
    });
    return listRequest;
  }

  function showCamera(card) {
    const {node, field, action, printer} = card, view = node.querySelector(".lan-view");
    const image = view.querySelector("img"), text = field("video");
    const hero=node.querySelector(".lan-hero"), product=node.querySelector(".lan-product");
    const live=action("camera"), still=action("product");
    function scene(streaming) {
      product.hidden=streaming;
      view.hidden=!streaming;
      live.setAttribute("aria-pressed",String(streaming));
      still.setAttribute("aria-pressed",String(!streaming));
    }
    let requested = false, token = 0, controller, url, retry, full, failures = 0;
    function leave() {
      if (!full) return;
      full.close();
      hero.append(view);
      full.remove();
      full = null;
      action("full").querySelector("span").textContent = tr("Fuld skærm");
    }
    function stop(close = false) {
      token++;
      if (close) requested = false;
      clearTimeout(retry);
      retry = null;
      controller?.abort();
      controller = null;
      leave();
      scene(false);
      image.hidden = true;
      image.removeAttribute("src");
      if (url) URL.revokeObjectURL(url);
      url = null;
      text.textContent="";
    }
    async function stream() {
      const id = ++token;
      scene(true);
      if (!url) text.textContent = "Åbner kamera…";
      controller = new AbortController();
      let frames = 0;
      try {
        const response = await fetch("/api/slice/lan/camera", {
          method:"POST", headers, credentials:"same-origin", cache:"no-store", redirect:"error",
          body:JSON.stringify({serial:printer.serial}), signal:controller.signal
        });
        if (!response.ok || !response.headers.get("content-type")?.startsWith("application/octet-stream"))
          throw new Error();
        const reader = response.body.getReader();
        let data = new Uint8Array(0);
        while (id === token) {
          const chunk = await reader.read();
          if (chunk.done || id !== token) break;
          const buffer = new Uint8Array(data.length+chunk.value.length);
          buffer.set(data);
          buffer.set(chunk.value, data.length);
          data = buffer;
          while (data.length >= 4) {
            const size = new DataView(data.buffer, data.byteOffset, 4).getUint32(0);
            if (!size || size > 2000000) throw new Error();
            if (data.length < size+4) break;
            const prev = url;
            url = URL.createObjectURL(new Blob([data.subarray(4,size+4)], {type:"image/jpeg"}));
            data = data.subarray(size+4);
            image.src = url;
            image.hidden = false;
            if (prev) URL.revokeObjectURL(prev);
            text.textContent = "";
            frames++;
            failures = 0;
          }
        }
      } catch { /* Reconnect only while the user is watching. */ }
      if (id !== token) return;
      controller.abort();
      controller = null;
      if (!frames) failures++;
      if (frames < 2) text.textContent = "Genopretter kamera… Tjek LAN Only Liveview.";
      retry = setTimeout(() => { retry = null; syncVideo(); }, frames ? 300 : Math.min(30000, 1500*2**failures));
    }
    function syncVideo() {
      if (allPrinters && requested) return stop(true);
      if (node.hidden || !visible()) { if (controller || retry || url) stop(); return; }
      if (requested && !controller && !retry) stream();
    }
    live.onclick = () => { requested = true; syncVideo(); };
    still.onclick = () => stop(true);
    action("hide").onclick = () => { stop(true); still.focus({preventScroll:true}); };
    let touch;
    hero.addEventListener("pointerdown",e=>{
      touch=e.isPrimary && e.button===0 && !e.target.closest("button,select") ?
        {id:e.pointerId,x:e.clientX,y:e.clientY} : null;
      if (touch && e.isTrusted) hero.setPointerCapture(e.pointerId);
    });
    hero.addEventListener("pointercancel",()=>{ touch=null; });
    hero.addEventListener("pointerup",e=>{
      if (touch?.id!==e.pointerId) return;
      const dx=e.clientX-touch.x, dy=e.clientY-touch.y;
      touch=null;
      if (Math.abs(dx)<42 || Math.abs(dx)<1.5*Math.abs(dy)) return;
      (dx<0 ? live : still).click();
    });
    node.querySelector(".lan-live").onkeydown=e=>{
      if (!["ArrowLeft","ArrowRight"].includes(e.key)) return;
      e.preventDefault();
      const target=e.key==="ArrowLeft" ? still : live;
      if (!target.disabled) {target.focus();target.click();}
    };
    action("full").onclick = () => {
      if (full) return leave();
      full = document.createElement("dialog");
      full.className = "lan-full";
      full.setAttribute("aria-label", printer.name);
      document.body.append(full);
      full.append(view);
      action("full").querySelector("span").textContent = tr("Tilbage");
      full.oncancel = e => { e.preventDefault(); leave(); };
      full.showModal();
    };
    return {syncVideo, stop};
  }

  function makeCard(printer) {
    const {serial} = printer, node = el("lanCard").content.firstElementChild.cloneNode(true);
    const field = name => node.querySelector(`[data-field="${name}"]`);
    const actions = new Map([...node.querySelectorAll("[data-do]")].map(b => [b.dataset.do,b]));
    const action = name => actions.get(name);
    let timer, loading = false, operating = false, removed = false, report, ticket, previous;
    const card = {printer, node, field, action, poll, sync:syncCard, destroy};
    const camera = showCamera(card);
    overview.init(card);
    field("name").textContent = printer.name;
    field("identity").textContent = [printer.model, serial].filter(Boolean).join(" · ");
    action("choose").onclick=()=>{
      select(serial);
      all.focus({preventScroll:true});
      showCard(serial);
    };
    action("slice").onclick=()=>{
      if (slicer) {
        if (spools.usePrinter(printer)) showSetup();
      } else {
        select(serial);
        pickModels();
      }
    };
    field("notify").checked = printer.notify;
    action("camera").disabled = !printer.camera;
    node.querySelector(".lan-camera-help").hidden = printer.camera || printer.unavailable;
    if (printer.unavailable) {
      field("online").textContent = "Kræver parring";
      note(field("offline"), "Forbindelsen kan ikke åbnes. Fjern den og forbind printeren igen.", true);
      for (const b of actions.values()) if (b !== action("forget")) b.hidden = true;
      field("notify").disabled = true;
    }
    action("calibrations").onclick = () => calibration.open(serial);
    action("changes").onclick = () => calibration.open(serial, "review");
    action("edit").onclick = () => setup(printer);
    action("retest").onclick = () => setup(printer, true);
    action("forget").onclick = async () => {
      if (!await ask("Fjern forbindelsen?", label(printer)+"\nGemte K-tabeller og filer bevares.", "Fjern")) return;
      try {
        await call("forget", {serial, confirmed:true});
        invalidateList();
        destroy();
        cards.delete(serial);
        printers = printers.filter(d => d.serial !== serial);
        calibration.forget(serial);
        refresh();
      } catch (e) { note(field("feedback"), e.message, true); }
    };
    field("notify").onchange = async e => {
      const control = e.target, enabled = control.checked;
      control.disabled = true;
      try {
        if (enabled && window.Notification?.permission === "default")
          try { await Notification.requestPermission(); } catch { /* In-page messages still work. */ }
        await call("notify", {serial, enabled});
        printer.notify = enabled;
        note(field("feedback"), enabled ? "Beskeder er slået til i Fjord3D." : "Beskeder er slået fra.");
        syncCard();
      } catch (e) {
        control.checked = printer.notify;
        note(field("feedback"), e.message, true);
      } finally { control.disabled = false; }
    };
    // Video always stops in the background. Only opted-in status checks
    // continue while the browser permits, at a lower rate.
    const needed = () => !removed && !printer.unavailable &&
      ((visible() && !node.hidden) || printer.notify);
    function notify(r) {
      if (previous && printer.notify) {
        if (r.state === "FINISH" && previous.state !== r.state)
          alertUser(printer, "Print færdigt · "+(r.name || previous.name), true);
        else if (r.state === "FAILED" && previous.state !== r.state || r.error && previous.error !== r.error ||
          r.hms?.some(code => !previous.hms?.includes(code)))
          alertUser(printer, "Tjek printeren · "+(r.name || r.error || "Fejl"), true);
      }
      previous = r;
    }
    function describeCard() {
      const job = ticket ? [field("job").textContent,field("state").textContent,field("percent").textContent] : [];
      action("choose").setAttribute("aria-label",[label(printer),field("online").textContent,...job].filter(Boolean).join(" · "));
    }
    function syncCard() {
      describeCard();
      node.classList.toggle("selected", serial === selected);
      const slice = action("slice");
      slice.hidden = printer.unavailable || !printer.model || !pickModels;
      const title = tr(slicer ? "Brug i slicer" : "Åbn slicer");
      slice.querySelector("span").textContent=title;
      slice.setAttribute("aria-label", title+" · "+printer.name);
      overview.sync(card, !node.hidden && (slicer ? workspace : dashboard));
      camera.syncVideo();
      if (pending.has(serial)) {
        note(field("feedback"), pending.get(serial));
        pending.delete(serial);
      }
      if (!needed()) { clearTimeout(timer); timer = null; }
      else if (!timer) poll();
    }
    function controls(disabled) {
      for (const key of ["pause","resume","stop","light"]) action(key).disabled = disabled;
    }
    async function poll() {
      if (!needed() || loading || operating) return;
      clearTimeout(timer);
      timer = null;
      loading = true;
      try {
        const response = await call("status", {serial});
        if (removed) return;
        report = response.status;
        ticket = response.token;
        field("time").textContent = tr("Opdateret")+" "+new Date().toLocaleTimeString("da-DK");
        field("online").textContent = "Online";
        field("online").className = "lan-indicator online";
        note(field("offline"));
        overview.update(card, report);
        notify(report);
        controls(operating);
        calibration.changed(serial, report.cali_version);
      } catch (e) {
        if (removed) return;
        ticket = null;
        controls(true);
        field("online").textContent = "Offline";
        field("online").className = "lan-indicator offline";
        note(field("offline"), e.message+(report ? " Viser seneste kendte status." : ""), true);
        overview.sync(card, true);
      } finally {
        loading = false;
        describeCard();
        if (needed() && !operating) timer = setTimeout(poll, ticket && visible() && !node.hidden ? 6000 : 20000);
      }
    }
    function destroy() {
      removed = true;
      overview.sync(card, false);
      camera.stop(true);
      if (node.contains(picker)) start.append(picker);
      clearTimeout(timer);
      node.remove();
    }
    for (const key of ["pause","resume","stop","light"]) action(key).onclick = async () => {
      if (!ticket || operating) return;
      const token = ticket, id = report.job;
      const job = label(printer)+"\n"+(report.name || "Unavngivet job");
      const act = key !== "light" ? key : Object.values(report.lights).includes("on") ? "light-off" : "light-on";
      if (key === "stop" && !await ask("Stop dette print?", job, "Stop print")) return;
      if (removed || !ticket || id !== report.job) return note(field("feedback"), "Jobbet har ændret sig. Hent status igen.", true);
      operating = true;
      controls(true);
      note(field("feedback"), "Afventer svar fra "+printer.name+"…");
      try {
        const result = await call("control", {serial, action:act, confirmed:key === "stop", token});
        if (!result.accepted) throw new Error("Intet sikkert svar. Se printerens display.");
        note(field("feedback"), "Printeren bekræftede handlingen.");
      } catch (e) { note(field("feedback"), e.message, true); }
      finally {
        ticket = null;
        operating = false;
        poll();
      }
    };
    grid.append(node);
    return card;
  }
  document.addEventListener("visibilitychange", () => {
    sync();
    if (visible()) for (const c of cards.values()) if (!c.node.hidden) c.poll();
  });
  window.addEventListener("pagehide", () => { for (const c of cards.values()) c.destroy(); cards.clear(); });
  window.addEventListener("pageshow", e => { if (e.persisted) refresh(); });

  // Keep the body usable with a software keyboard, including iOS Safari.
  const viewport = window.visualViewport;
  function fit() {
    document.documentElement.style.setProperty("--lan-height", Math.round(viewport?.height || innerHeight)+"px");
    document.documentElement.style.setProperty("--lan-offset", Math.round(viewport?.offsetTop || 0)+"px");
  }
  viewport?.addEventListener("resize", fit);
  viewport?.addEventListener("scroll", fit);
  fit();
  // Restore notification subscriptions on a fresh page even if the
  // user stays in the file library. Only subscribed cards will poll.
  refresh();
  return {
    spools,
    dashboard(value) {
      if (value && !dashboard && !slicer) allPrinters = true;
      dashboard = value;
      if (value && !slicer) { page.append(panel); refresh(); }
      sync();
    },
    openSlicer() {
      invalidateList();
      spools.begin();
      workspace = false;
      slicer = offer = true;
      dock.append(panel);
      sync();
      return refresh();
    },
    workspace(value) {
      if (!slicer) return;
      const entering = value && !workspace;
      workspace = value;
      sync();
      if (entering) refresh();
    },
    closeSlicer() {
      spools.end();
      invalidateList();
      workspace = slicer = offer = false;
      el("lanAsk").close();
      page.append(panel);
      sync();
      if (dashboard) refresh();
    },
    artifact(id) { fileId = Number(id) || null; syncResultActions(); },
    review:id => review(id, selected)
  };
};
