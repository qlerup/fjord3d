(() => {
  const sections = {
    Quality:"Kvalitet", Strength:"Styrke", Speed:"Hastighed", Other:"Øvrige", Others:"Øvrige",
    Support:"Støtte", Advanced:"Avanceret", Extruders:"Ekstrudere", "Flush options":"Skylning",
    "Support ironing":"Strygning af støtte", "Layer height":"Laghøjde", "Line width":"Linjebredde",
    Seam:"Søm", Precision:"Præcision", Ironing:"Strygning", "Wall generator":"Væggenerator",
    "Initial layer speed":"Hastighed på første lag", "Other layers speed":"Hastighed på øvrige lag",
    "Travel speed":"Flyttehastighed", "Bed adhesion":"Vedhæftning til pladen", "Prime tower":"Rensetårn",
    "Purge options":"Skylning", "Special mode":"Specialtilstande", "G-code output":"G-kode",
    "Post-processing scripts":"Efterbehandling", Notes:"Noter", Raft:"Fundament",
    "Filament for Supports":"Filament til støtte", Walls:"Vægge", "Top/bottom shells":"Top og bund",
    "Sparse infill":"Åbent fyld", "Other settings":"Andre indstillinger"
  };
  const previews = {
    layer_height:["height","Tynde lag","Tykke lag"],
    wall_loops:["walls","Én væg","Tre vægge"],
    sparse_infill_density:["density","Lav tæthed","Høj tæthed"],
    line_width:["width","Smalle spor","Brede spor"],
    enable_support:["support","Uden støtte","Med støtte"],
    support_top_z_distance:["gap","Lille afstand","Stor afstand"],
    brim_width:["brim","Smal kant","Bred kant"],
    wall_sequence:["order","Indefra","Udefra"],
    top_shell_layers:["top","Ét toplag","Tre toplag"],
    bottom_shell_layers:["bottom","Ét bundlag","Tre bundlag"],
    seam_placement_away_from_overhangs:["seam","Søm på udhæng","Søm på fast væg"],
    z_direction_outwall_speed_continuous:["speed","Brat skift","Gradvis ændring"],
    wipe_tower_no_sparse_layers:["tower","Alle tårnlag","Kun ved skift"]
  };
  const list = document.getElementById("sliceProcessSettingsList");
  const danish = () => (document.documentElement.lang || "da").startsWith("da");
  window.processHelp = {section: name => danish() && sections[name] || name, danish};
  if (!list) return;
  const tip = document.createElement("aside");
  tip.id = "processHelpTip";
  tip.setAttribute("role","tooltip");
  tip.setAttribute("data-i18n-ignore","");
  tip.hidden = true;
  document.body.append(tip);
  const assets = new URL("process-previews/",document.currentScript.src);
  let active, pinned = false, timer;
  function close() {
    clearTimeout(timer);
    active?.removeAttribute("aria-describedby");
    active = null;
    pinned = false;
    tip.hidden = true;
    tip.replaceChildren();
  }
  function show(button) {
    clearTimeout(timer);
    if (active === button) return;
    close();
    active = button;
    const key = button.dataset.processHelp;
    const [label, explanation] = window.processDanish[key];
    const title = document.createElement("strong");
    title.textContent = label;
    const text = document.createElement("p");
    text.textContent = explanation;
    tip.append(title,text);
    const preview = previews[key];
    if (preview && !matchMedia("(prefers-reduced-motion: reduce)").matches) {
      const [file,left,right] = preview;
      const figure = document.createElement("figure");
      const image = new Image(560,256);
      image.alt = "";
      image.onerror = () => figure.remove();
      image.src = new URL(file+".webp",assets);
      const caption = document.createElement("figcaption");
      for (const value of [left,right]) {
        const span = document.createElement("span");
        span.textContent = value;
        caption.append(span);
      }
      figure.append(image, caption);
      tip.append(figure);
    }
    tip.hidden = false;
    const rect = button.getBoundingClientRect();
    const w = tip.offsetWidth, h = tip.offsetHeight;
    const left = rect.left > w+16 ? rect.left-w-6 : Math.min(rect.left,innerWidth-w-8);
    const top = rect.left > w+16 ? rect.top : rect.bottom+6+h < innerHeight ? rect.bottom+6 : rect.top-h-6;
    tip.style.left = Math.max(8,left)+"px";
    tip.style.top = Math.max(8,Math.min(top,innerHeight-h-8))+"px";
    button.setAttribute("aria-describedby",tip.id);
  }
  const trigger = e => e.target.closest("[data-process-help]");
  const leave = () => { if (!pinned) timer = setTimeout(close,180); };
  list.addEventListener("pointerover",e=>{
    const button = trigger(e);
    if (button && !pinned && e.pointerType === "mouse") show(button);
  });
  list.addEventListener("pointerout",e=>{
    if (active && trigger(e) === active && !active.contains(e.relatedTarget)) leave();
  });
  tip.onpointerenter = () => clearTimeout(timer);
  tip.onpointerleave = leave;
  list.addEventListener("focusin",e=>{ if (trigger(e)) show(trigger(e)); });
  list.addEventListener("focusout",e=>{ if (active && trigger(e) === active) close(); });
  list.addEventListener("click",e=>{
    const button = trigger(e);
    if (!button) return;
    if (active === button && pinned) return close();
    show(button);
    pinned = true;
  });
  document.addEventListener("pointerdown",e=>{
    if (active && !active.contains(e.target) && !tip.contains(e.target)) close();
  },true);
  document.addEventListener("keydown",e=>{
    if (active && e.key === "Escape") {
      e.stopPropagation();
      e.preventDefault();
      close();
    }
  },true);
  document.addEventListener("scroll",e=>{ if (active && e.target !== tip) close(); },true);
  window.addEventListener("resize",close);
  new MutationObserver(()=>{ if (active && !active.isConnected) close(); }).observe(list,{childList:true});
})();
