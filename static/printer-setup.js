/* The only browser copy of a LAN code is the transient password field. */
window.initPrinterSetup = function ({call, paired, note, el}) {
  const box = el("lanSetup"), form = el("lanForm"), code = el("lanCode");
  const steps = [...form.querySelectorAll("section")];
  const retry = el("lanRetry");
  const next = el("lanNext"), back = el("lanBack"), verified = el("lanVerified");
  const DETAILS = 2, CONTACT = 3, TEST = 4, SAVE = 5;
  const names = ["Forbind printer", "Indstil printeren", "Find forbindelsen", "Kontakt", "Test forbindelse", "Gem forbindelsen"];
  const checks = [
    ["auth", "Godkendelse", "Tjek den aktuelle Access Code og Developer Mode."],
    ["status", "Printerstatus", "Kontrollér printerens serienummer og Developer Mode."],
    ["camera", "Kamera", "Kamera er valgfrit."],
    ["calibration", "Flow Dynamics", "Tjek Developer Mode. Nogle firmwareversioner viser kun aktive K-værdier."],
    ["transfer", "Filkanal", "Tjek Developer Mode og lokal adgang til filoverførsel. Testen sender ingen filer."],
  ];
  let step = 0, generation = 0, editing, pins, ticket, timeout, saving = false, previous, probeFailed;

  const search = el("lanSearch"), results = el("lanResults"), status = el("lanSearchStatus");
  const host = el("lanHost"), serial = el("lanId");
  function choose(printer) {
    host.value = printer.host;
    serial.value = printer.serial;
    note(el("lanProblem"));
    status.textContent = "Kontrollér IP og SN på printeren.";
  }
  async function discover() {
    const id = generation;
    search.disabled = true;
    results.replaceChildren();
    status.classList.add("lan-busy");
    status.textContent = "Søger efter Bambu-printere…";
    try {
      const {printers} = await call("discover", {});
      if (id !== generation) return;
      if (!printers.length) {
        status.textContent = "Ingen svar på serverens lokalnet. Tjek, at server og printer er på samme net, eller indtast IP og SN.";
        return;
      }
      if (printers.length === 1 && !host.value && !serial.value && !code.value) {
        choose(printers[0]);
        return;
      }
      status.textContent = "Vælg en printer på lokalnettet";
      for (const printer of printers) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "btn";
        button.textContent = printer.model + " · " + printer.host + " · " + printer.serial;
        button.onclick = () => {
          if (host.value !== printer.host || serial.value !== printer.serial) code.value = "";
          choose(printer);
          code.focus();
        };
        results.append(button);
      }
    } catch (error) {
      if (id === generation) status.textContent = error.service ? error.message :
        "Søgningen mislykkedes. Indtast IP og SN manuelt.";
    } finally {
      if (id === generation) {
        search.disabled = false;
        status.classList.remove("lan-busy");
      }
    }
  }
  search.onclick = discover;

  function conceal() {
    clearTimeout(timeout);
    code.type = "password";
    el("lanReveal").textContent = "Vis";
    el("lanReveal").setAttribute("aria-pressed", "false");
  }
  el("lanReveal").onclick = () => {
    if (code.type === "text") return conceal();
    code.type = "text";
    el("lanReveal").textContent = "Skjul";
    el("lanReveal").setAttribute("aria-pressed", "true");
    timeout = setTimeout(conceal, 6500);
  };
  document.addEventListener("visibilitychange", () => { if (document.hidden) conceal(); });

  function discard(data) {
    if (data?.token) call("discard", {serial:data.serial, token:data.token}).catch(() => {});
  }
  function reset() {
    generation++;
    conceal();
    discard(ticket);
    ticket = pins = previous = null;
    verified.checked = false;
    el("lanPins").replaceChildren();
    el("lanTrust").hidden = true;
    el("lanVerifyText").textContent = "";
    el("lanChecks").replaceChildren();
    results.replaceChildren();
    form.reset();
    el("lanManual").hidden = true;
    code.value = "";
  }
  box.addEventListener("cancel", e => { if (saving) e.preventDefault(); });
  box.addEventListener("close", reset);
  window.addEventListener("pagehide", () => {
    if (box.open) box.close();
    reset();
  });
  el("lanCancel").onclick = () => box.close();

  function details() {
    return {serial:el("lanId").value.trim().toUpperCase(),
      host:el("lanHost").value.trim().replaceAll(",", "."), model:el("lanModel").value, editing:!!editing};
  }

  function renderChecks(result = {}, testing = false) {
    const list = el("lanChecks");
    list.replaceChildren();
    for (const [key, title, tip] of checks) {
      const row = document.createElement("div"), state = document.createElement("b");
      const value = result[key];
      row.append(title, state);
      state.textContent = value === true ? (key === "calibration" ? `${result.readings} værdier` :
        key === "transfer" ? "Fundet" : "OK") : value === false ? "Tjek" : testing ? "Tester…" : "Afventer";
      state.className = value === true ? "ok" : value === false ? "error" : testing ? "lan-busy" : "";
      if (value === false) {
        const small = document.createElement("small");
        if (key === "camera" && result.camera_issue) {
          const issue = document.createElement("span");
          issue.textContent = result.camera_issue;
          small.append(issue, " ");
        }
        small.append(tip);
        row.append(small);
      }
      list.append(row);
    }
  }

  function show(n) {
    conceal();
    generation++;
    step = n;
    steps.forEach((s,i) => { s.hidden = n !== i; });
    el("lanStep").hidden = !!previous;
    el("lanStep").textContent = `Trin ${n+1} af ${steps.length}`;
    el("lanSetupTitle").textContent = previous ? "Test forbindelse" : !n && editing ? "Redigér printer" : names[n];
    note(el("lanProblem"));
    back.hidden = !n || !!previous;
    retry.hidden = n !== TEST || !ticket;
    next.hidden = n === CONTACT;
    next.disabled = false;
    next.textContent = previous ? "Luk" : ["Næste","Næste","Tjek certifikat","Prøv igen","Test forbindelse","Gem forbindelse"][n];
    el("lanReadOnly").hidden = !!previous;
    el("lanTrust").hidden = n !== TEST || !!previous || !pins || !!ticket;
    if (n === 1) {
      const model = editing?.model || "Bambu Lab-printer";
      el("lanGuide").textContent = `På skærmen på din ${model}`;
      el("lanFirmware").textContent = model.endsWith("H2D")
        ? "På H2D kan kontakten hedde Developer Mode (only for 3D printing). Begge valg ligger på LAN Only-siden. Rul ned, hvis du ikke ser dem."
        : "Menuen varierer med model og firmware. Se også under Settings → Network → LAN Only. Hvis Developer Mode eller Liveview mangler, så brug testen til at se, hvad printeren tillader. Kameraet er valgfrit.";
    }
    if (n === DETAILS) {
      el("lanDiscovery").hidden = !!editing;
      if (!editing) {
        if (!host.value && !serial.value) discover();
        else {
          status.classList.remove("lan-busy");
          status.textContent = "Kontrollér IP og SN på printeren.";
          search.disabled = false;
        }
      }
    }
    if (n === SAVE) {
      el("lanSummary").textContent = `${ticket.model} · ${ticket.serial}`;
      const missing = checks.filter(([k]) => ticket.checks[k] === false).map(([,label]) => label);
      el("lanCapabilities").textContent = missing.length ?
        "Status virker. Disse funktioner er endnu ikke tilgængelige – "+missing.join(", ")+"." :
        "Printeren svarer. Kamera, filkanal og kalibreringstabel er tilgængelige.";
    }
    form.scrollTop = 0;
    el("lanSetupTitle").focus({preventScroll:true});
  }
  function problem(message) {
    note(el("lanProblem"), message, true);
    el("lanProblem").scrollIntoView({block:"nearest"});
  }
  function busy(value) {
    next.disabled = value;
    next.classList.toggle("lan-busy", value);
  }
  function valid() {
    const d = details();
    if (step === TEST && !el("lanManual").hidden && !d.model) return "Vælg printermodel, og test igen.";
    if (step === DETAILS) {
      if (!d.host && !editing) return "Angiv printerens lokale IP-adresse.";
      if (!/^[A-Z0-9]{8,32}$/.test(d.serial)) return "Tjek serienummeret på printeren.";
      if ((code.value || !editing) && !/^[A-Za-z0-9]{6,32}$/.test(code.value)) return "Indtast den aktuelle LAN-kode.";
    }
  }
  async function probe() {
    pins = null;
    el("lanManual").hidden = true;
    el("lanModel").value = "";
    probeFailed = false;
    verified.checked = false;
    const d = details();
    el("lanContactTarget").textContent = [d.host, d.serial].filter(Boolean).join(" · ");
    el("lanContact").hidden = false;
    el("lanContactHelp").hidden = true;
    show(CONTACT);
    const id = generation;
    try {
      const data = await call("probe", d);
      if (generation !== id) return;
      pins = data.pins;
      el("lanPins").textContent = Object.entries(pins).map(([k, v]) =>
        ({"8883":"Status","990":"Filkanal","322":"Kamera"})[k]+" · "+v.match(/.{1,4}/g).join(" ")).join("\n");
      el("lanChanged").hidden = !data.changed;
      el("lanVerifyText").textContent = `Jeg har kontrolleret IP og serienummer på printeren (${d.serial}) og godkender certifikaterne.`;
      renderChecks();
      show(TEST);
      next.disabled = true;
    } catch (e) {
      if (generation !== id) return;
      el("lanContact").hidden = true;
      el("lanContactHelp").hidden = false;
      next.hidden = false;
      problem(e.message);
    }
  }
  verified.onchange = () => { next.disabled = !verified.checked; };
  retry.onclick = () => {
    const refresh = ticket && (!pins?.["322"] || ticket.checks.camera_reverify);
    discard(ticket);
    ticket = null;
    note(el("lanProblem"));
    if (refresh) return probe();
    test();
  };
  async function test() {
    retry.hidden = true;
    const d = previous || details(), id = generation;
    busy(true);
    next.textContent = "Tester forbindelse…";
    el("lanTrust").hidden = true;
    renderChecks({}, true);
    try {
      const result = previous ? await call("retest", {serial:d.serial}) :
        await call("test", {...d, pins, verified:verified.checked, code:code.value});
      if (generation !== id) return discard({serial:d.serial, token:result.token});
      renderChecks(result.checks);
      retry.hidden = !previous && !result.token;
      busy(false);
      if (result.token) {
        ticket = {serial:d.serial, token:result.token, checks:result.checks, model:result.model};
        el("lanManual").hidden = true;
        el("lanName").value = result.name;
        el("lanName").placeholder = result.name;
        next.textContent = "Næste";
      } else {
        if (result.needs_model) el("lanManual").hidden = false;
        if (result.reason) problem(result.reason);
        next.textContent = previous ? "Luk" : "Test igen";
        el("lanTrust").hidden = !!previous;
      }
    } catch (e) {
      if (generation !== id) return;
      busy(false);
      retry.hidden = !previous;
      next.textContent = previous ? "Luk" : "Prøv igen";
      probeFailed = true;
      el("lanChecks").replaceChildren();
      problem(e.message);
    }
  }
  async function save() {
    busy(true);
    saving = true;
    back.disabled = el("lanCancel").disabled = true;
    try {
      const {printer} = await call("pair", {token:ticket.token, serial:ticket.serial, name:el("lanName").value.trim(), confirmed:true});
      ticket = null;
      code.value = "";
      box.close();
      paired(printer);
    } catch (e) {
      problem(e.message);
    } finally {
      saving = false;
      busy(false);
      back.disabled = el("lanCancel").disabled = false;
    }
  }
  back.onclick = () => {
    if (step === SAVE) { show(TEST); next.textContent = "Næste"; renderChecks(ticket.checks); return; }
    discard(ticket);
    ticket = pins = null;
    verified.checked = false;
    busy(false);
    show(step === TEST ? DETAILS : step-1);
  };
  form.onsubmit = e => { e.preventDefault(); if (step <= DETAILS) next.click(); };
  next.onclick = () => {
    const msg = valid();
    if (msg) return problem(msg);
    note(el("lanProblem"));
    if (previous) return box.close();
    if (step < DETAILS) return show(step+1);
    if (step === DETAILS || step === CONTACT || (step === TEST && probeFailed)) return probe();
    if (step === TEST) return ticket ? show(SAVE) : test();
    if (step === SAVE) return save();
  };
  return function start(printer, retest = false) {
    reset();
    editing = printer;
    busy(false);
    el("lanId").disabled = !!printer;
    el("lanReuse").hidden = !printer;
    el("lanId").value = printer?.serial || "";
    box.showModal();
    if (retest) {
      previous = printer;
      show(TEST);
      test();
    } else show(0);
  };
};
