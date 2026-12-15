/* Per-printer snapshots. An active AMS value never stands in for a saved table. */
window.initPrinterCalibrations = function ({call, note, el, ask, devices, label, indicate}) {
  const box = el("lanK"), target = el("lanKPrinter"), tools = el("lanKTool");
  const groups = el("lanKGroup"), query = el("lanKQuery"), list = el("lanKRows");
  const save = el("lanKSave"), remove = el("lanKDelete"), fetchButton = el("lanKFetch");
  const status = el("lanKStatus"), fresh = el("lanKNew");
  const latest = new Map(), versions = new Map(), reading = new Set();
  let snapshots = [], stock = {}, current, displayed, historyError, turn = 0, busy = false;

  function compare(rows, old) {
    // Match duplicate names with the same physical tool and material as a multiset.
    const key = r => JSON.stringify([r.serial, r.nozzle, r.position, r.diameter, r.flow,
      r.name, r.filament, r.setting]);
    const pool = new Map();
    for (const row of old) {
      if (!pool.has(key(row))) pool.set(key(row), []);
      pool.get(key(row)).push(row);
    }
    const result = rows.map(row => {
      const bucket = pool.get(key(row)), index = bucket?.findIndex(r => r.value === row.value);
      if (index >= 0) { bucket.splice(index, 1); return {row}; }
      return {row, pending:true};
    });
    for (const item of result) {
      if (!item.pending) continue;
      const prev = pool.get(key(item.row))?.shift();
      item.tag = prev ? "Ændret fra "+format(prev.value) : "Ny";
    }
    for (const bucket of pool.values()) for (const row of bucket) result.push({row, tag:"Fjernet"});
    return result.sort((a,b) => Number(!!b.tag)-Number(!!a.tag));
  }
  function format(v) {
    return Number.isFinite(v) ? v.toLocaleString("en-US", {minimumFractionDigits:3, maximumFractionDigits:7}) : "—";
  }
  const groupId = g => (g.legacy ? "legacy:" : "saved:")+g.id;
  const legacyName = g => [g.printer, ({left:"Venstre",right:"Højre",all:"Alle dyser"})[g.side] || g.side,
    g.diameter && g.diameter+" mm"].filter(Boolean).join(" · ");
  const printerGroups = () => snapshots.filter(g => target.value === "legacy" ? g.legacy : g.serial === target.value);
  const fromPrinter = () => devices().some(d => d.serial === target.value && !d.unavailable);
  const snapshot = () => printerGroups().find(g => groupId(g) === groups.value);
  const pos = r => r.nozzle != null ? String(r.nozzle) : r.position || "?";

  function renderRows() {
    const filter = query.value.trim().toLowerCase(), nodes = [];
    for (const {row:r, tag} of current || []) {
      if (tools.value && pos(r) !== tools.value) continue;
      const name = r.name || r.setting || r.filament || "Ukendt profil";
      const filament = Object.hasOwn(stock, r.filament) ? stock[r.filament]+" ("+r.filament+")" : r.filament;
      const fields = [filament, r.setting && r.setting !== name && r.setting, r.position,
        r.diameter && r.diameter+" mm", r.flow].filter(Boolean).join(" · ");
      if (filter && ![name,fields,tag].join(" ").toLowerCase().includes(filter)) continue;
      const line = document.createElement("div"), info = document.createElement("div");
      const title = document.createElement("strong"), meta = document.createElement("small");
      const val = document.createElement("b");
      info.setAttribute("data-i18n-ignore", "");
      title.textContent = name;
      meta.textContent = fields;
      val.textContent = "K "+format(r.value);
      info.append(title, meta);
      if (tag) {
        const change = document.createElement("em");
        change.textContent = tag;
        change.classList.toggle("removed", tag === "Fjernet");
        info.append(change);
      }
      line.append(info, val);
      nodes.push(line);
    }
    list.replaceChildren(...nodes);
    if (!nodes.length && current?.length) list.textContent = "Ingen værdier passer til filteret.";
  }

  function display() {
    const prior = snapshot(), live = prior ? null : latest.get(target.value);
    fresh.hidden = true;
    const previous = printerGroups()[0];
    const complete = live?.source === "table";
    displayed = complete ? live : null;
    remove.hidden = !prior;
    save.hidden = !complete || !live?.rows.length || historyError || previous?.fingerprint === live?.fingerprint;
    let message = "";
    if (prior) {
      current = prior.results.map(row => ({row}));
      message = prior.legacy ? "Historisk tabel uden serienummer. Den er ikke knyttet til en ny printer." : "Gemt på din konto.";
    } else if (complete) {
      current = compare(live.rows, previous?.results || []);
      const gone = current.filter(i => i.tag === "Fjernet").length;
      const changes = current.filter(i => i.tag && i.tag !== "Fjernet").length;
      message = !live.rows.length ? "Printeren bekræfter en tom tabel. Gemte tabeller bevares." :
        !previous ? `${live.rows.length} værdier i hele tabellen.` :
        changes || gone ? `${changes} nye eller ændrede · ${gone} fjernet fra printeren.` : "Tabellen er uændret.";
    } else if (live) {
      current = live.active.map(t => ({row:{name:`AMS ${t.unit} · Plads ${t.slot+1}`, filament:t.material,
        nozzle:t.position, position:t.tool, diameter:t.diameter, flow:t.flow, value:t.k}}));
      message = (live.source === "active" ? "Kun aktive AMS-værdier. " : "")+live.reason+" Gemte værdier bevares.";
    } else {
      current = [];
      message = fromPrinter() ? "Ingen gemte tabeller. Hent K-værdier fra printeren." : "Der er ingen gemte tabeller.";
    }
    if (historyError) message = "K-historikken kunne ikke hentes. Luk og åbn igen for at sammenligne.";
    note(status, message, historyError || !!live && !complete);
    const selected = tools.value;
    const positions = new Map();
    if (complete) for (const t of live.tools) positions.set(String(t.position), t.label);
    for (const {row} of current) if (!positions.has(pos(row))) positions.set(pos(row), row.position || "Ukendt dyse");
    tools.replaceChildren(new Option("Alle dyser", ""));
    for (const [k,v] of positions) tools.add(new Option(v || "Position "+k, k));
    tools.value = positions.has(selected) ? selected : "";
    tools.disabled = busy || !positions.size;
    renderRows();
  }
  function showGroups(savedFirst = false) {
    groups.replaceChildren();
    const available = printerGroups();
    if (latest.has(target.value)) groups.add(new Option("Seneste aflæsning", "live"));
    for (const g of available) {
      const title = (g.legacy ? legacyName(g)+" · " : "")+new Date(g.recorded*1000).toLocaleString();
      groups.add(new Option(title, groupId(g)));
    }
    if (!groups.length) groups.add(new Option("Ingen tabeller", ""));
    if (savedFirst && available[0]) groups.value = groupId(available[0]);
    groups.disabled = busy || groups.length < 2;
    display();
  }
  function selectPrinter(preferred) {
    target.replaceChildren();
    for (const p of devices()) target.add(new Option(label(p), p.serial));
    for (const g of snapshots) {
      if (!g.legacy && ![...target.options].some(o => o.value === g.serial))
        target.add(new Option(`${g.printer} · ${g.serial} (arkiv)`, g.serial));
    }
    if (snapshots.some(g => g.legacy)) target.add(new Option("Tidligere tabeller uden serienummer", "legacy"));
    if ([...target.options].some(o => o.value === preferred)) target.value = preferred;
    if (!target.length) target.add(new Option("Ingen printere", ""));
  }
  function loading(active, msg) {
    busy = active;
    target.disabled = active || !target.value;
    fetchButton.disabled = active || !fromPrinter();
    save.disabled = remove.disabled = active;
    groups.disabled = active || groups.length < 2;
    if (active) {
      fresh.hidden = true;
      note(status, msg);
      status.classList.add("lan-busy");
      save.hidden = remove.hidden = true;
      current = [];
      tools.disabled = true;
      list.replaceChildren();
    } else status.classList.remove("lan-busy");
  }
  async function history() {
    try {
      const data = await call("history");
      snapshots = data.groups;
      stock = data.filaments || {};
      historyError = false;
    } catch {
      historyError = true;
      snapshots = [];
    }
  }
  async function read(serial, force = false) {
    const id = ++turn;
    loading(true, "Henter den gemte tabel…");
    try {
      const data = force || !latest.has(serial) ? await call("calibrations", {serial}) : latest.get(serial);
      if (id !== turn) return;
      latest.set(serial, data);
      if (data.version) versions.set(serial, data.version);
      indicate(serial, false);
      loading(false);
      showGroups();
    } catch (e) {
      if (id !== turn) return;
      latest.delete(serial);
      loading(false);
      showGroups(true);
      note(status, e.message+" Gemte værdier bevares.", true);
    }
  }
  async function open(serial, mode = "fetch") {
    const id = ++turn;
    box.showModal();
    query.value = tools.value = "";
    loading(true, "Henter K-historik…");
    await history();
    if (id !== turn) return;
    selectPrinter(serial);
    if (mode !== "history" && fromPrinter()) return read(target.value, mode === "fetch");
    loading(false);
    showGroups(true);
  }
  async function changed(serial, version) {
    // Never replace a table being reviewed. Save always rechecks its fingerprint.
    const device = devices().find(p => p.serial === serial);
    if (!version || !device || reading.has(serial)) return;
    const old = versions.get(serial) || device.saved_version;
    if (old === version) return;
    if (!old) { versions.set(serial, version); return; }
    reading.add(serial);
    try {
      const update = await call("calibrations", {serial});
      if (!devices().some(p => p.serial === serial)) return;
      const previous = latest.get(serial)?.fingerprint || device.saved_fingerprint;
      versions.set(serial, update.version || version);
      latest.set(serial, update);
      const denied = update.source !== "table";
      if (!denied && previous === update.fingerprint) return;
      if (box.open && target.value === serial && !busy) {
        fresh.hidden = false;
        save.disabled = true;
      }
      indicate(serial, true, denied);
    } catch { /* A later read-only status cycle can check the version again. */ }
    finally { reading.delete(serial); }
  }
  save.onclick = async () => {
    const serial = target.value, data = displayed;
    if (save.disabled || !data?.rows?.length || snapshot() || data.fingerprint !== latest.get(serial)?.fingerprint) return;
    const id = ++turn;
    loading(true, "Kontrollerer og gemmer alle dyser…");
    try {
      await call("save", {serial, confirmed:true, fingerprint:data.fingerprint});
      await history();
      if (id !== turn) return;
      loading(false);
      showGroups(true);
    } catch (e) {
      if (id !== turn) return;
      loading(false);
      showGroups();
      note(status, e.message, true);
    }
  };
  remove.onclick = async () => {
    const group = snapshot(), serial = target.value;
    if (!group || !await ask("Slet denne tabel?", groups.selectedOptions[0].text, "Slet")) return;
    const id = ++turn;
    loading(true, "Sletter…");
    try {
      await call("delete-history", {id:group.id, legacy:group.legacy, confirmed:true});
      await history();
      if (id !== turn) return;
      selectPrinter(serial);
      loading(false);
      showGroups(true);
    } catch (e) {
      if (id !== turn) return;
      loading(false);
      showGroups(true);
      note(status, e.message, true);
    }
  };
  target.onchange = () => {
    query.value = tools.value = "";
    fetchButton.disabled = !fromPrinter();
    showGroups();
  };
  groups.onchange = () => { query.value = tools.value = ""; display(); };
  query.oninput = tools.onchange = renderRows;
  fresh.onclick = () => read(target.value);
  fetchButton.onclick = () => read(target.value, true);
  el("lanKClose").onclick = () => box.close();
  box.onclose = () => { turn++; };
  return {open, changed, forget(serial) { versions.delete(serial); latest.delete(serial); }};
};
