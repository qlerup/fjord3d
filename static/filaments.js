/* Independent editor for the signed-in user's Bambu Studio filament presets. */
(() => {
  "use strict";
  const labels = {
    filament_type: "Materiale", filament_vendor: "Producent", default_filament_colour: "Standardfarve",
    filament_density: "Massefylde (g/cm³)", filament_cost: "Pris pr. kg", filament_diameter: "Diameter (mm)",
    filament_flow_ratio: "Flowforhold", filament_max_volumetric_speed: "Maks. volumenflow (mm³/s)",
    filament_shrink: "Krympning", filament_is_support: "Supportmateriale", filament_soluble: "Opløseligt",
    nozzle_temperature_initial_layer: "Dyse · første lag (°C)", nozzle_temperature: "Dyse · øvrige lag (°C)",
    nozzle_temperature_range_low: "Dyse · minimum (°C)", nozzle_temperature_range_high: "Dyse · maksimum (°C)",
    chamber_temperatures: "Kammer (°C)", temperature_vitrification: "Glasovergang (°C)",
    fan_min_speed: "Min. blæser (%)", fan_max_speed: "Maks. blæser (%)", additional_cooling_fan_speed: "Ekstra blæser (%)",
    close_fan_the_first_x_layers: "Lag uden blæser", fan_cooling_layer_time: "Tid til lagkøling (s)",
    filament_retraction_length: "Tilbagetrækning (mm)", filament_retraction_speed: "Hastighed (mm/s)",
    filament_z_hop: "Z-løft (mm)", filament_wipe: "Aftørring", filament_notes: "Noter",
    enable_pressure_advance: "Brug trykkompensation", pressure_advance: "Trykkompensation",
  };
  for (const [k, title] of Object.entries({cool:"Cool Plate", hot:"Smooth PEI", eng:"Engineering",
    textured:"Textured PEI", supertack:"SuperTack", effect:"3D Effect"})) {
    labels[k+"_plate_temp_initial_layer"] = title+" · første lag (°C)";
    labels[k+"_plate_temp"] = title+" · øvrige lag (°C)";
  }
  const main = ["default_filament_colour", "filament_type", "filament_vendor", "filament_cost", "filament_density",
    "filament_diameter", "filament_flow_ratio", "filament_max_volumetric_speed", "filament_shrink",
    "enable_pressure_advance", "pressure_advance", "filament_soluble", "filament_is_support"];
  const heat = ["nozzle_temperature_initial_layer", "nozzle_temperature", "nozzle_temperature_range_low",
    "nozzle_temperature_range_high", "chamber_temperatures", ...Object.keys(labels).filter(k => k.includes("_plate_temp"))];
  const groups = [
    ["Materiale og flow", k => main.includes(k)],
    ["Temperaturer", k => heat.includes(k) || /temperature|_temp/.test(k)],
    ["Køling", k => /cooling|fan|slow_down/.test(k)],
    ["Tilbagetrækning", k => /retract|wipe|z_hop/.test(k)],
    ["Hastighed og overhæng", k => /speed|overhang|bridge/.test(k)],
    ["Filamentskift og tårn", k => /tower|flush|ramming|prime|purge|change_length/.test(k)],
    ["Tørring", k => k.startsWith("filament_dev_")],
    ["Avanceret", () => true],
  ];
  function node(tag, name, content) {
    const el = document.createElement(tag);
    if (name) el.className = name;
    if (content !== undefined) el.textContent = content;
    return el;
  }
  const swatch = color => /^#[0-9a-f]{6}$/i.test(color) ? color : "#969fae";
  const $ = id => document.getElementById(id);
  const open = $("filamentDialog");
  const model = $("materialMachine"), nozzle = $("materialNozzle");
  const list = $("materialRows"), search = $("materialSearch");
  const fields = $("materialFields"), filter = $("materialFilter"), editor = $("materialEditor");
  const nameInput = $("materialRename"), variant = $("materialVariant"), status = $("materialStatus");
  const use = $("materialUse"), save = $("materialSave"), remove = $("materialDelete");
  const upload = $("materialFiles"), importer = $("materialImport");
  if (!open) return;
  window.initFilamentLibrary = ({api, uiIcon, load, selected, choose}) => {
    let catalog, profiles = new Map(), scope, folder = "", inSlice, entry, changes, token = 0, pending = false;
    const sort = new Intl.Collator(undefined, {numeric:true, sensitivity:"base"}).compare;
    const info = name => profiles.get(name) || catalog.filament_info[name] || {};
    const tr = text => window.Fjord3DI18n?.translateText(text) || text;
    function materialFamily(name) {
      // Studio distinguishes ABS-GF, PLA-CF, etc. Preserve the full type in the editor.
      const type = (info(name).material || "").trim().toUpperCase();
      return type.split(/[-+\s]/)[0] || tr("Andre materialer");
    }
    const post = body => api("/api/slice/filaments", {method:"POST", body});
    const message = (text="", error=false) => {
      status.hidden = !text;
      status.textContent = text;
      status.classList.toggle("error", error);
    };
    const printers = () => Array.from($("materialPrinters").querySelectorAll(":checked"), el => el.value);
    const dirty = () => entry && (Object.keys(changes).length || nameInput.value !== entry.initialName ||
      printers().length !== entry.profile.printers.length);
    const discard = () => !dirty() || window.confirm("Kassér dine ændringer i filamentprofilen?");
    function actions() {
      const editable = entry && !pending;
      const copy = entry && (!entry.revision || nameInput.value.trim() !== entry.profile.name);
      save.textContent = copy ? "Gem som ny" : "Gem ændringer";
      save.disabled = !editable || !nameInput.value.trim() || !printers().length ||
        (!entry.revision && nameInput.value.trim() === entry.profile.name) || (!copy && !dirty());
      remove.hidden = !entry?.revision;
      remove.disabled = !editable;
      importer.disabled = pending;
      $("materialClose").disabled = pending;
      use.hidden = !inSlice;
      use.disabled = !editable || Boolean(dirty()) || !entry?.profile.printers.includes(selected().machine);
    }
    function navigate(key) {
      const previous = folder;
      folder = key;
      renderList();
      list.scrollTo(0,0);
      const target = key ? list.querySelector(".material-back") :
        [...list.querySelectorAll(".material-folder")].find(b => b.dataset.family === previous);
      target?.focus();
    }
    function matches(machine) {
      return (!model.value || machine.model===model.value) &&
        (!nozzle.value || machine.diameter===nozzle.value);
    }
    function updateNozzles(preferred) {
      const sizes = new Set(Object.values(catalog.machines)
        .filter(m=>!model.value || m.model===model.value).map(m=>m.diameter));
      nozzle.replaceChildren(new Option(tr("Alle dyser"),""),
        ...[...sizes].sort((a,b)=>a-b).map(d=>new Option(d+" mm",d)));
      nozzle.value = sizes.has(preferred) ? preferred : "";
    }
    function renderList() {
      const filtered = model.value || nozzle.value;
      const names = filtered ? [...new Set(Object.values(catalog.machines)
        .filter(matches).flatMap(m=>m.filaments))] : catalog.filament_profiles;
      const query = search.value.toLowerCase().trim();
      const own = names.filter(n => profiles.has(n));
      const stock = names.filter(n => !profiles.has(n));
      $("materialOwnCount").textContent = own.length;
      $("materialStockCount").textContent = stock.length;
      document.querySelectorAll("[data-material-scope]").forEach(b =>
        b.setAttribute("aria-pressed", String(b.dataset.materialScope === scope)));
      const fragment = document.createDocumentFragment();
      const visible = (scope === "personal" ? own : stock).filter(name => {
        const p = info(name);
        return !query || [name,p.material,p.vendor].join(" ").toLowerCase().includes(query);
      }).sort(sort);
      const folders = new Map();
      for (const name of visible) {
        const family = materialFamily(name);
        if (!folders.has(family)) folders.set(family, []);
        folders.get(family).push(name);
      }
      if (!query && !folders.has(folder)) folder = "";
      if (!query && !folder) {
        for (const family of [...folders.keys()].sort(sort)) {
          const button = node("button","material-row material-folder");
          button.type = "button";
          button.dataset.family = family;
          button.innerHTML = uiIcon("folder");
          button.append(node("strong", null, family),node("small", null, folders.get(family).length));
          button.insertAdjacentHTML("beforeend", uiIcon("next"));
          button.onclick = () => navigate(family);
          fragment.append(button);
        }
      } else if (!query) {
        const back = node("button","material-row material-back");
        back.type = "button";
        back.innerHTML = uiIcon("back");
        back.append(node("strong",null,tr("Alle materialer")),node("small",null,folder));
        back.onclick = () => navigate("");
        fragment.append(back);
      }
      for (const name of query ? visible : (folders.get(folder) || [])) {
        const profile = info(name);
        const row = node("button", "material-row");
        const [title, ...suffix] = name.split(" @");
        const text = node("span");
        const icon = node("span","material-dot");
        icon.style.backgroundColor = swatch(profile?.color);
        text.append(node("strong", null, title), node("small", null, suffix.join(" @") || profile?.vendor || "Bambu Studio"));
        row.append(icon, text);
        row.type = "button";
        row.title = name;
        row.setAttribute("aria-pressed", String(name === entry?.profile.name));
        row.onclick = () => { if (!pending && discard()) loadEntry(name); };
        fragment.append(row);
      }
      if (!fragment.childNodes.length) {
        if (scope === "personal" && filtered && profiles.size && !own.length) {
          const all = node("button","material-row material-back",tr("Alle printere og dyser"));
          all.type = "button";
          all.onclick = () => { model.value=""; nozzle.value=""; model.onchange(); };
          fragment.append(node("p","hint",tr("Ingen egne profiler til denne dyse.")), all);
        } else {
          fragment.append(node("p","hint",tr(query ? "Ingen match." : "Vælg en standardprofil og gem en kopi, eller importér dine profiler fra Bambu Studio.")));
        }
      }
      list.replaceChildren(fragment);
      return visible[0];
    }
    function setWarning(lines) {
      const caution = $("materialCaution");
      caution.hidden = !lines.length;
      caution.textContent = lines.join(" ");
    }
    function refreshWarning() {
      const values = {...entry.values, ...changes};
      const low = Number(values.nozzle_temperature_range_low?.[0] ?? 0);
      const high = Number(values.nozzle_temperature_range_high?.[0] ?? 350);
      const messages = [];
      entry.profile.variants.forEach((v,i) => {
        for (const key of ["nozzle_temperature_initial_layer","nozzle_temperature"]) {
          const t = Number(values[key]?.[i] ?? values[key]?.[0]);
          if (t < low || t > high) {
            messages.push(v+" · "+t+" °C ligger uden for profilens interval på "+low+"–"+high+" °C.");
            break;
          }
        }
      });
      setWarning(messages);
    }
    function renderField(key, target, idx, quantity) {
      const schema = entry.schema[key];
      const values = changes[key] ?? entry.values[key];
      const scalar = typeof values === "string";
      const current = scalar ? values : values?.[idx] ?? values?.[0] ?? "";
      const label = node("label","material-field");
      const title = labels[key] || schema.label || key.replaceAll("_"," ");
      label.append(node("span", null, title + (quantity>1 ? " "+(idx+1) : "")));
      label.title = key;
      const choice = schema.kind === "Bools" || schema.choices;
      const control = node(choice ? "select" : "input", choice ? "select" : "input");
      control.dataset.filamentKey = key;
      control.setAttribute("data-i18n-ignore","");
      if (choice) {
        if (schema.nullable) control.add(new Option("Fra printer", "nil"));
        if (schema.kind === "Bools") {
          control.add(new Option("Nej","0"));
          control.add(new Option("Ja","1"));
        } else {
          schema.choices.forEach(v => control.add(new Option(
            key === "overhang_threshold_participating_cooling" && v === "95%" ? "100%" : v, v)));
        }
        if (!Array.from(control.options).some(o=>o.value===current)) control.add(new Option(current,current));
      } else if (key === "default_filament_colour") {
        control.type = "color";
      } else if (schema.kind === "Floats" || schema.kind === "Ints") {
        control.inputMode = "decimal";
        control.autocomplete = "off";
      }
      control.value = control.type === "color" ? swatch(current) : current;
      if (current === "nil" && !choice) {
        control.value = "";
        control.placeholder = "Fra printer";
      }
      control.addEventListener(choice ? "change" : "input", () => {
        let value = control.value;
        if (/^(Ints|Floats|Percents|FloatsOrPercents)$/.test(schema.kind)) value = value.trim().replace(",",".");
        if (!value && schema.nullable && !choice) value = "nil";
        if (scalar) changes[key] = value;
        else {
          const updated = [...(changes[key] || entry.values[key] || [])];
          if (schema.variant && updated.length === 1 && entry.profile.variants.length > 1) {
            while (updated.length < entry.profile.variants.length) updated.push(updated[0]);
          }
          updated[idx] = value;
          changes[key] = updated;
        }
        if (JSON.stringify(changes[key]) === JSON.stringify(entry.values[key])) delete changes[key];
        if (key === "default_filament_colour") $("materialReel").style.setProperty("--spool",value);
        refreshWarning();
        actions();
      });
      label.append(control);
      target.append(label);
    }
    function renderFields() {
      if (!entry) return;
      const query = filter.value.trim().toLowerCase();
      const keys = new Set([...main, ...heat, ...Object.keys(entry.values)].filter(k =>
        k in entry.schema && (k in entry.values || k==="default_filament_colour") &&
        [labels[k], k, entry.schema[k].label].join(" ").toLowerCase().includes(query)));
      const wasOpen = new Set(Array.from(fields.querySelectorAll("details[open]"), d=>d.dataset.section));
      fields.replaceChildren();
      groups.forEach(([title, test], index) => {
        const subset = [...keys].filter(k=> test(k) && (index===6 || !k.startsWith("filament_dev_")));
        if (!subset.length) return;
        const section = node("details");
        section.dataset.section = title;
        section.open = Boolean(query) || (wasOpen.size ? wasOpen.has(title) : index===0);
        section.append(node("summary",null,title));
        subset.forEach(key => {
          keys.delete(key);
          if (entry.schema[key].variant) renderField(key, section, Number(variant.value), 1);
          else {
            const count = Array.isArray(entry.values[key]) ? entry.values[key].length : 1;
            for (let i=0; i<count; i++) renderField(key, section, i, count);
          }
        });
        fields.append(section);
      });
      if (!fields.childElementCount) fields.append(node("p","hint","Ingen indstillinger matcher søgningen."));
    }
    async function loadEntry(name, notice="") {
      const current = ++token;
      entry = null;
      editor.hidden = true;
      actions();
      message("Henter profil…");
      try {
        const data = await post({action:"get",source:name});
        if (current !== token || !open.open) return;
        const p = data.profile;
        entry = data;
        changes = {};
        entry.initialName = data.revision ? p.name : p.name.split(" @")[0]+" - kopi";
        nameInput.value = entry.initialName;
        $("materialKind").textContent = data.revision ? "Min profil" : "Standardprofil · gem som kopi";
        $("materialName").textContent = p.name;
        $("materialReel").style.setProperty("--spool", swatch(p.color));
        $("materialCompatibility").textContent = p.printers.length===1 ? p.printers[0] :
          "Kompatibel med "+p.printers.length+" printer- og dysekombinationer";
        const options = $("materialPrinters");
        options.replaceChildren();
        for (const printer of p.printers) {
          const label = node("label");
          const input = node("input");
          input.type="checkbox";
          input.value=printer;
          input.checked=true;
          input.disabled=p.printers.length===1;
          input.onchange=actions;
          label.append(input,printer);
          options.append(label);
        }
        variant.replaceChildren(...p.variants.map((v,i)=>new Option(v,String(i))));
        variant.disabled = p.variants.length < 2;
        filter.value="";
        fields.replaceChildren();
        editor.hidden = false;
        editor.scrollTop=0;
        renderFields();
        refreshWarning();
        renderList();
        list.querySelector('[aria-pressed="true"]')?.scrollIntoView({block:"nearest",inline:"nearest"});
        actions();
        message(notice);
      } catch (e) {
        if (current===token) message(e.message,true);
      }
    }
    function display(modelName, diameter, newScope) {
      const models = new Set(Object.values(catalog.machines).map(m=>m.model));
      model.replaceChildren(new Option(tr("Alle printere"),""),
        ...[...models].sort(sort).map(name=>new Option(name,name)));
      model.value = models.has(modelName) ? modelName : "";
      updateNozzles(diameter);
      scope=newScope;
      folder="";
      search.value="";
      return renderList();
    }
    async function refresh() {
      catalog = await load(true);
      profiles=new Map(catalog.private_filaments.map(p=>[p.name,p]));
      $("settingsMaterialCount").textContent = (catalog.filament_profiles.length-profiles.size)+
        " standardprofiler · "+profiles.size+" egne filamentprofiler";
    }
    async function show(fromSlicer) {
      inSlice=fromSlicer;
      entry=null;
      list.replaceChildren();
      editor.hidden=true;
      open.showModal();
      pending=true;
      actions();
      message("Indlæser bibliotek…");
      try {
        await refresh();
        if (!open.open) return;
        const current = selected();
        const machine = inSlice && catalog.machines[current.machine];
        const initial = display(machine?.model, machine?.diameter,
          (inSlice ? profiles.has(current.name) : profiles.size) ? "personal" : "stock");
        const first = inSlice && current.name ? current.name : initial;
        if (first) await loadEntry(first);
        else message("Der er ingen tilgængelige profiler.");
      } catch (e) { message(e.message,true); }
      finally { pending=false; actions(); }
    }
    async function commit(deleting) {
      if (!entry || pending) return;
      if (deleting && !window.confirm("Slet din profil “"+entry.profile.name+"”?")) return;
      pending=true;
      actions();
      try {
        const source = entry.profile.name;
        const result = await post({action:deleting?"delete":"save",source,revision:entry.revision,
          values:changes,printers:printers(),name:nameInput.value.trim()});
        await refresh();
        if (inSlice) choose(!deleting && result.profile.printers.includes(selected().machine)
          ? result.profile.name : selected().name);
        const compatible = deleting || result.profile.printers.some(key =>
          catalog.machines[key] && matches(catalog.machines[key]));
        display(compatible ? model.value : "", compatible ? nozzle.value : "", "personal");
        if (deleting) {
          entry=null;
          editor.hidden=true;
          message("Profilen er slettet.");
        } else {
          folder=materialFamily(result.profile.name);
          await loadEntry(result.profile.name,"Profilen er gemt på din konto.");
        }
      } catch (e) {message(e.message,true);}
      finally {pending=false; actions();}
    }
    async function readFiles(files) {
      if (!files.length || pending) return;
      pending=true;
      actions();
      try {
        if (files.reduce((sum,f)=>sum+f.size,0)>8*1024*1024) throw Error("Vælg højst 8 MB pr. import.");
        const batch=[];
        for (const file of files) {
          let item;
          try { item=JSON.parse((await file.text()).replace(/^\uFEFF/,"")); }
          catch { throw Error("En fil indeholder ugyldig JSON."); }
          if (Array.isArray(item)) batch.push(...item);
          else batch.push(item);
        }
        if (!batch.length || batch.length>512) throw Error("Vælg 1 til 512 profiler.");
        message("Kontrollerer "+batch.length+" profiler…");
        const preview=await post({action:"import",profiles:batch,preview:true});
        const text = preview.created+" nye · "+preview.unchanged+" uændrede"+
          (preview.warnings?" · "+preview.warnings+" med temperaturadvarsel":"");
        let replace=false;
        if (preview.conflicts) {
          replace=window.confirm(preview.conflicts+" profiler har ændringer. Vil du overskrive dine eksisterende profiler? Vælg Annuller for at beholde dem.");
        }
        if (!window.confirm("Importér på din konto?\n"+text+(preview.conflicts ?
          "\n"+preview.conflicts+(replace?" erstattes.":" springes over."):""))) {
          message("Importen blev annulleret.");
          return;
        }
        const result=await post({action:"import",profiles:batch,replace});
        await refresh();
        if (inSlice) choose(selected().name);
        display("","","personal");
        await loadEntry(batch[0].name,"Import gennemført · "+text+(result.updated?" · "+result.updated+" opdateret":"")+
          (result.conflicts?" · "+result.conflicts+" sprunget over":""));
      } catch (e) {message(e.message,true);}
      finally {pending=false; actions();}
    }
    $("settingsFilaments").onclick=()=>show(false);
    $("editFilaments").onclick=()=>show(true);
    function close() {
      if (pending || !discard()) return;
      token++;
      open.close();
    }
    $("materialClose").onclick=close;
    open.oncancel=e=>{e.preventDefault(); close();};
    open.onkeydown=e=>e.stopPropagation();
    nameInput.oninput=actions;
    search.oninput=()=>{ renderList(); list.scrollTo(0,0); };
    function filterChanged() {
      folder="";
      const first = renderList();
      list.scrollTo(0,0);
      if (pending || dirty()) return;
      if (first) loadEntry(first);
      else {
        token++;
        entry=null;
        editor.hidden=true;
        message();
        actions();
      }
    }
    model.onchange=()=>{
      updateNozzles(nozzle.value);
      filterChanged();
    };
    nozzle.onchange=filterChanged;
    variant.onchange=renderFields;
    filter.oninput=renderFields;
    document.querySelectorAll("[data-material-scope]").forEach(b=>b.onclick=()=>{
      scope=b.dataset.materialScope;
      folder="";
      renderList();
      list.scrollTo(0,0);
    });
    importer.onclick=()=>{ if (discard()) upload.click(); };
    upload.onchange=()=>{
      const files=Array.from(upload.files);
      upload.value="";
      readFiles(files);
    };
    remove.onclick=()=>commit(true);
    save.onclick=()=>commit(false);
    use.onclick=()=>{if (entry && !dirty()) {choose(entry.profile.name); close();}};
  };
})();
