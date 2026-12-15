/* One panel and one status loop per account-owned device, shared by both views. */
window.initPrinters = function ({file, open, materials}) {
  const el = id => document.getElementById(id);
  const panel = el("printerPanel"), page = el("tab-printers"), dock = el("printerDock");
  const picker = el("lanSerial"), grid = el("lanCards"), message = el("lanMessage");
  const cards = new Map(), pending = new Map();
  let selected = "", printers = [], dashboard = false, workspace = false, slicer = false;
  let generation = 0, offer = false, fileId = null, listRequest;
  const visible = () => !document.hidden && (slicer ? workspace : dashboard);
  const devices = () => printers;
  const label = p => [p.name, p.model?.replace("Bambu Lab ", ""), p.serial].filter(Boolean).join(" · ");
  const spools = window.initSpoolPicker({el, call, note, select, devices, label, materials,
    current:() => selected, loaded:() => listRequest || Promise.resolve(true)});
  function showCard(serial) {
    requestAnimationFrame(() => {
      if (visible() && selected === serial) cards.get(serial)?.node.scrollIntoView({block:"nearest"});
    });
  }
  const tr = t => window.Fjord3DI18n?.translateText(t) || t;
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
    toast.onclick = () => { select(printer.serial); open(); showCard(printer.serial); toast.remove(); };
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
      select(p.serial);
      open();
      showCard(p.serial);
      cards.get(p.serial)?.poll();
    }});
  function select(serial) {
    selected = serial;
    picker.value = selected;
    spools.sync();
    sync();
  }
  picker.onchange = () => { select(picker.value); showCard(selected); };
  el("lanConnect").onclick = el("lanNow").onclick = () => {
    offer = false;
    el("lanAsk").close();
    setup();
  };
  el("lanLater").onclick = () => el("lanAsk").close();
  el("lanRefresh").onclick = () => refresh();
  el("lanHistory").onclick = () => calibration.open(selected, "history");
  el("resultLan").onclick = () => review(file(), selected);
  el("lanPlan").onclick = () => review(fileId, selected);

  function sync() {
    el("lanPlan").hidden = !slicer || !workspace || !fileId;
    for (const [serial,c] of cards) {
      c.node.hidden = slicer && serial !== selected;
      c.sync();
    }
  }
  function loading(active) {
    picker.hidden = active || !printers.length;
    for (const id of ["lanLoading","printerLoad"]) {
      const label = el(id);
      label.hidden = !active;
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
      select(selected);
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
    let requested = false, token = 0, controller, url, retry, full, failures = 0;
    function leave() {
      if (!full) return;
      node.querySelector(".lan-live").before(view);
      full.remove();
      full = null;
      action("full").textContent = tr("Fuld skærm");
    }
    function stop(close = false) {
      token++;
      if (close) requested = false;
      clearTimeout(retry);
      retry = null;
      controller?.abort();
      controller = null;
      leave();
      view.hidden = image.hidden = true;
      image.removeAttribute("src");
      if (url) URL.revokeObjectURL(url);
      url = null;
      action("camera").hidden = false;
    }
    async function stream() {
      const id = ++token;
      view.hidden = false;
      action("camera").hidden = true;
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
      if (node.hidden || !visible()) { if (controller || retry || url) stop(); return; }
      if (requested && !controller && !retry) stream();
    }
    action("camera").onclick = () => { requested = true; syncVideo(); };
    action("hide").onclick = () => stop(true);
    action("full").onclick = () => {
      if (full) return leave();
      full = document.createElement("dialog");
      full.className = "lan-full";
      full.setAttribute("aria-label", printer.name);
      document.body.append(full);
      full.append(view);
      action("full").textContent = tr("Tilbage");
      full.oncancel = e => { e.preventDefault(); leave(); };
      full.showModal();
    };
    return {syncVideo, stop};
  }

  function telemetry(card, r) {
    const {action, field, node} = card;
    const state = {IDLE:"Klar", RUNNING:"Printer", PREPARE:"Forbereder", FINISH:"Færdig",
      FAILED:"Fejl", PAUSE:"På pause", PAUSED:"På pause"};
    const active = ["RUNNING","PAUSE","PAUSED","PREPARE"].includes(r.state) && !!r.job;
    node.querySelector(".lan-job").hidden = false;
    field("state").textContent = state[r.state] || r.state || "Ukendt";
    field("job").textContent = r.state === "IDLE" ? "" : r.name || (active ? "Unavngivet job" : "");
    const bar = node.querySelector("progress");
    bar.hidden = r.progress == null || r.state === "IDLE";
    bar.value = r.progress ?? 0;
    field("percent").textContent = bar.hidden ? "" : r.progress+" %";
    field("layer").textContent = r.layer == null || r.state === "IDLE" ? "" : `${tr("Lag")} ${r.layer} / ${r.layers ?? "—"}`;
    field("eta").textContent = !active || r.minutes == null ? "" :
      (r.minutes >= 60 ? Math.floor(r.minutes/60)+" t " : "")+(r.minutes%60)+" min tilbage";
    field("errors").textContent = [r.error && "Printfejl "+r.error, ...(r.hms || []).map(code => "HMS "+code)].filter(Boolean).join(" · ");
    action("pause").hidden = !active || r.state !== "RUNNING";
    action("resume").hidden = !active || !["PAUSE","PAUSED"].includes(r.state);
    action("stop").hidden = !active;
    const lights = Object.values(r.lights || {});
    action("light").hidden = !lights.length;
    const lit = lights.includes("on");
    field("light").textContent = lit ? "Sluk lys" : "Tænd lys";
    action("light").setAttribute("aria-pressed", String(lit));

    const temps = [];
    function temp(name, value) {
      if (value == null) return;
      const parent = document.createElement("div"), reading = document.createElement("b");
      reading.textContent = Math.round(value)+" °C";
      parent.append(name, reading);
      temps.push(parent);
    }
    for (const t of r.nozzles || []) temp(t.label || "Dyse", t.temperature);
    if (!temps.length) temp("Dyse", r.nozzle);
    temp("Plade", r.bed);
    temp("Kammer", r.chamber);
    field("temperatures").replaceChildren(...temps);
    const units = [];
    for (const unit of r.units || []) {
      const row = document.createElement("div"), title = document.createElement("b");
      const humidity = u => u.humidity != null ? u.humidity+" %" : u.level ? "Niveau "+u.level+"/5" : "";
      const levels = (unit.zones || []).map(humidity).filter(Boolean);
      if (!levels.length && humidity(unit)) levels.push(humidity(unit));
      title.textContent = "AMS "+unit.id+(levels.length ? " · Fugt "+levels.join(" / ") : "");
      row.append(title);
      for (const s of r.slots.filter(t => t.unit === unit.id)) {
        const tag = document.createElement("span"), dot = document.createElement("i");
        dot.className = "lan-color";
        if (s.color) dot.style.backgroundColor = s.color;
        tag.append(dot, window.spoolName(s)+" · "+s.material);
        tag.title = [s.tool, s.variant, s.color, s.code, s.remaining!=null ? s.remaining+" %" : ""].filter(Boolean).join(" · ");
        row.append(tag);
      }
      units.push(row);
    }
    for (const spool of r.external || []) if (spool.material) {
      const row = document.createElement("div"), tag = document.createElement("span"), dot = document.createElement("i");
      dot.className = "lan-color";
      if (spool.color) dot.style.backgroundColor = spool.color;
      tag.append(dot, "Ekstern "+spool.id+" · "+spool.material);
      row.append(tag);
      units.push(row);
    }
    field("ams").replaceChildren(...units);
  }
  function makeCard(printer) {
    const {serial} = printer, node = el("lanCard").content.firstElementChild.cloneNode(true);
    const field = name => node.querySelector(`[data-field="${name}"]`);
    const actions = new Map([...node.querySelectorAll("[data-do]")].map(b => [b.dataset.do,b]));
    const action = name => actions.get(name);
    let timer, loading = false, operating = false, removed = false, report, ticket, previous;
    const card = {printer, node, field, action, poll, sync:syncCard, destroy};
    const camera = showCamera(card);
    field("name").textContent = printer.name;
    field("model").textContent = [printer.model, serial].filter(Boolean).join(" · ");
    field("notify").checked = printer.notify;
    action("camera").disabled = !printer.camera;
    if (!printer.camera) action("camera").title = "Slå LAN Only Liveview til, og vælg Redigér for at teste igen.";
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
    function syncCard() {
      node.classList.toggle("selected", serial === selected);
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
        field("time").textContent = "Opdateret "+new Date().toLocaleTimeString();
        field("online").textContent = "Online";
        field("online").className = "lan-indicator online";
        note(field("offline"));
        telemetry(card, report);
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
      } finally {
        loading = false;
        if (needed() && !operating) timer = setTimeout(poll, ticket && visible() && !node.hidden ? 6000 : 20000);
      }
    }
    function destroy() {
      removed = true;
      camera.stop(true);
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
    artifact(id) { fileId = Number(id) || null; el("lanPlan").hidden = !fileId || !workspace; },
    review:id => review(id, selected)
  };
};
