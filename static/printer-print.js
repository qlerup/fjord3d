window.initPrinterPrint = function ({call, el, note, select, devices, label, setup, job, refresh}) {
  const box = el("lanPrint"), picker = el("lanTarget"), review = el("lanReview");
  const external = el("lanExternal"), mapping = el("lanMapping"), send = el("lanSend");
  const empty = el("lanEmptyBed"), approve = el("lanApprove"), status = el("lanPrintStatus");
  const progress = el("lanProgress"), recheck = el("lanRecheck"), close = el("lanPrintClose");
  let generation = 0, fileId, plan, target, sending = false, choices;

  function reset() {
    generation++;
    plan = target = null;
    send.disabled = true;
    review.hidden = progress.hidden = true;
    external.checked = empty.checked = approve.checked = false;
    mapping.replaceChildren();
    choices = [];
    note(status);
  }
  function validate() {
    const slots = choices.filter(Boolean).map(s => s.value);
    const valid = external.checked || (slots.every(Boolean) && new Set(slots).size === slots.length);
    send.disabled = !plan || !valid || !empty.checked || !approve.checked || sending ||
      !["IDLE","FINISH"].includes(plan.status.state) || plan.status.error !== 0;
  }
  function update() {
    approve.checked = false;
    for (const select of choices) if (select) select.disabled = external.checked;
    validate();
  }
  function materials(data) {
    const {plate, status:r} = data;
    el("lanExternalRow").hidden = !plate.external;
    el("lanExternalInfo").textContent = plate.external ?
      [plate.external.tool, plate.external.material, plate.external.color, plate.external.code].filter(Boolean).join(" · ") : "";
    for (const [i,m] of plate.materials.entries()) {
      if (!m) continue;
      const row = document.createElement("label"), title = document.createElement("strong");
      const color = document.createElement("i");
      color.className = "lan-color";
      if (/^#[0-9A-F]{6}$/i.test(m.color)) color.style.backgroundColor = m.color;
      title.append(color, ` F${i+1} · ${m.material} ${m.color}`);
      const info = document.createElement("small");
      info.textContent = [m.tool, m.diameter+" mm", m.flow, !m.flow_verified && "Bekræft flowtypen på printeren"].filter(Boolean).join(" · ");
      const select = document.createElement("select");
      select.className = "select";
      select.setAttribute("data-i18n-ignore", "");
      select.add(new Option(m.compatible.length ? "Vælg AMS-plads" : "Ingen kompatibel AMS-plads", ""));
      for (const [unit,slot] of m.compatible) {
        const s = r.slots.find(t => t.unit === unit && t.slot === slot);
        select.add(new Option([window.spoolName(s), s.tool, s.material, s.color, s.code].filter(Boolean).join(" · "), unit+","+slot));
      }
      select.value = data.choices[i]?.join(",") || "";
      select.onchange = update;
      choices[i] = select;
      row.append(title, info, select);
      mapping.append(row);
    }
    external.checked = !!data.use_external;
    update();
  }
  async function check() {
    if (sending) return;
    reset();
    const id = generation, serial = picker.value;
    target = devices().find(p => p.serial === serial);
    recheck.disabled = !target;
    el("lanPrintPair").hidden = !!target;
    if (!target) return note(status, "Tilslut først en printer.");
    select(serial);
    recheck.disabled = true;
    note(status, "Tjekker fil, dyser og AMS…");
    status.classList.add("lan-busy");
    try {
      const data = await call("plan", {serial, file_id:fileId});
      if (id !== generation) return;
      plan = data;
      const {plate, status:r} = data;
      el("lanFilename").textContent = data.filename;
      el("lanPlate").textContent = `${plate.model} · ${plate.bed} · ${r.state}`;
      el("lanBedCheck").textContent = `Jeg har kontrolleret, at pladen er tom og af typen ${plate.bed}.`;
      el("lanStartCheck").textContent = `Dyser, flow, farver og filamenter passer. Start dette print på ${target.name} (${serial}).`;
      materials(data);
      review.hidden = false;
      const idle = ["IDLE","FINISH"].includes(r.state) && r.error === 0;
      note(status, !idle ? "Printeren er optaget eller melder fejl. Tjek igen, når den er klar." :
        data.changed ? "En spole er ændret siden slicing. Vælg en ny plads, eller slice igen." :
        data.matched ? "Fordelingen fra slicing passer stadig. Kontrollér valget inden print." :
        "Printet starter, når du trykker på Send og start print.", !idle || data.changed);
    } catch (e) {
      if (id === generation) note(status, e.message, true);
    } finally {
      if (id === generation) { recheck.disabled = false; status.classList.remove("lan-busy"); }
    }
  }
  async function open(id, selected) {
    if (!id || sending || box.open) return;
    reset();
    fileId = Number(id);
    box.showModal();
    const turn = generation;
    picker.disabled = recheck.disabled = true;
    el("lanPrintPair").hidden = true;
    picker.replaceChildren();
    note(status, "Henter printere…");
    try {
      if (!devices().length && !await refresh()) throw new Error("Printerlisten kunne ikke hentes. Luk og prøv igen.");
      if (turn !== generation) return;
      const available = devices().filter(p => !p.unavailable);
      for (const p of available) picker.add(new Option(label(p), p.serial));
      if (available.some(p => p.serial === selected)) picker.value = selected;
      picker.disabled = !available.length;
      await check();
    } catch (e) {
      if (turn === generation) note(status, e.message, true);
    }
  }
  send.onclick = async () => {
    validate();
    if (send.disabled) return;
    const {plate,token} = plan, printer = target;
    const payload = {token, serial:printer.serial, file_id:fileId, bed:plate.bed, md5:plate.md5,
      confirmed:approve.checked, empty:empty.checked,
      choices:external.checked ? null : plan.plate.materials.map((m,i) => m ? choices[i].value.split(",").map(Number) : null)};
    sending = true;
    plan = null; // No retry, even after a lost response.
    picker.disabled = send.disabled = recheck.disabled = close.disabled = true;
    review.inert = true;
    progress.hidden = false;
    progress.removeAttribute("value");
    note(status, "Kontrollerer printeren før overførsel…");
    let timer;
    async function poll() {
      if (!sending) return;
      try {
        const {sent,total} = await call("progress", {token});
        if (!sending) return;
        if (total) {
          progress.value = sent/total*100;
          note(status, sent === total ? "Filen er overført. Afventer printerens svar…" : "Overfører · "+Math.floor(progress.value)+" %");
        }
      } catch { /* Progress is advisory. Never resubmit the job. */ }
      if (sending) timer = setTimeout(poll, 800);
    }
    timer = setTimeout(poll, 400);
    try {
      const result = await call("print", payload);
      if (!result.accepted) throw new Error("Printeren bekræftede ikke starten.");
      box.close();
      job(printer);
    } catch (e) {
      note(status, e.message+" Kontrollér printerens display, før du eventuelt prøver igen.", true);
      progress.hidden = true;
      empty.checked = approve.checked = false;
    } finally {
      clearTimeout(timer);
      sending = false;
      review.inert = false;
      picker.disabled = recheck.disabled = close.disabled = false;
    }
  };
  picker.onchange = recheck.onclick = check;
  empty.onchange = approve.onchange = validate;
  external.onchange = update;
  close.onclick = () => box.close();
  box.oncancel = e => { if (sending) e.preventDefault(); };
  box.onclose = reset;
  el("lanPrintPair").onclick = () => { box.close(); setup(); };
  return open;
};
