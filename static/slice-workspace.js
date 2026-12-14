/* Slicer file picker. It has its own folder cursor so opening a model never
   navigates the user's library behind the slicer. */
(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  const el = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  };
  const tr = text => window.Fjord3DI18n?.translateText(text) || text;
  const button = (label, cls, click, icon) => {
    const node = el("button", cls);
    node.type = "button";
    if (icon) node.innerHTML = icon;
    if (label) node.append(el("span","",label));
    node.onclick = click;
    return node;
  };

  window.bindSlicePicker = ({api, uiIcon, initialFolder, destination, children, canOpen, upload, openModels, ready}) => {
    const picker = $("slicePicker"), drop = $("pickerDrop"), submit = $("pickerOpen"), local = $("pickerInput");
    const place = $("pickerPlacement"), output = $("pickerStatus"), overlay = $("sliceDropOverlay");
    const selected = new Map(), search = $("pickerSearch"), items = $("pickerList");
    let folder = "", files = [], version = 0, pending = false;
    const message = (text="", error=false) => {
      output.classList.toggle("error",error);
      output.textContent=text;
    };
    function update() {
      submit.disabled = pending || !selected.size;
      submit.textContent = tr("Indlæs model") + (selected.size ? " ("+selected.size+")" : "");
      drop.disabled = $("pickerClose").disabled = place.disabled = pending;
      items.inert = $("pickerPath").inert = pending;
    }
    function render() {
      const match = name => name.toLowerCase().includes(search.value.trim().toLowerCase());
      const rows = document.createDocumentFragment();
      for (const child of children(folder).filter(item=>match(item.name))) {
        const row = button(child.name,"picker-row folder",()=>browse(child.path),uiIcon("folder"));
        row.insertAdjacentHTML("beforeend",uiIcon("next"));
        rows.append(row);
      }
      for (const file of files.filter(item=>match(item.filename))) {
        const row = button(file.filename,"picker-row",()=>{
          if (selected.has(file.id)) selected.delete(file.id);
          else selected.set(file.id,file);
          row.setAttribute("aria-pressed",String(selected.has(file.id)));
          update();
        },uiIcon("box"));
        if (file.thumb_url) {
          const image = el("img");
          image.src=file.thumb_url;
          image.alt="";
          image.loading="lazy";
          row.firstElementChild.replaceWith(image);
        }
        row.title=file.filename;
        row.setAttribute("aria-pressed",String(selected.has(file.id)));
        row.append(el("small","",(file.file_size/1048576).toFixed(1)+" MB"));
        rows.append(row);
      }
      if (!rows.childNodes.length) rows.append(el("p","hint",tr("Ingen modeller eller mapper fundet.")));
      items.replaceChildren(rows);
      items.scrollTop=0;
    }
    async function browse(path) {
      const token = ++version;
      folder=path;
      search.value="";
      const nav=$("pickerPath");
      nav.replaceChildren(button(tr("Mapper"),"",()=>browse(""),uiIcon("folder")));
      const parts=folder.split("/").filter(Boolean);
      parts.forEach((name,i)=>{
        nav.insertAdjacentHTML("beforeend",uiIcon("next"));
        nav.append(button(name,"",()=>browse(parts.slice(0,i+1).join("/"))));
      });
      nav.scrollLeft=nav.scrollWidth;
      files=[];
      render();
      if (!pending) message(tr("Henter modeller…"));
      try {
        const data = await api("/api/files?folder="+encodeURIComponent(folder));
        if (version!==token || !picker.open) return;
        files=(data.items||[]).filter(canOpen).sort((a,b)=>a.filename.localeCompare(b.filename,undefined,{numeric:true}));
        render();
        if (!pending) message();
      } catch (error) { if (version===token && !pending) message(error.message,true); }
    }
    function show() {
      if (!ready() || pending) return;
      selected.clear();
      $("pickerDestination").textContent=destination();
      place.value="active";
      update();
      picker.showModal();
      browse(initialFolder());
    }
    async function accept(models) {
      await openModels(models,place.value==="separate");
      picker.close();
    }
    async function localFiles(list) {
      if (!list.length || pending) return;
      if (!picker.open) show();
      if (!picker.open) return;
      if (list.some(f=>!f.size || !/\.(stl|3mf)$/i.test(f.name) || /\.gcode\.3mf$/i.test(f.name))) {
        message(tr("Vælg STL- eller 3MF-modeller uden G-kode."),true);
        return;
      }
      pending=true;
      update();
      try {
        for (const [i,file] of list.entries()) {
          const item = await upload(file,destination(),percent=>message((i+1)+"/"+list.length+" · "+file.name+" · "+percent+" %"));
          if (!canOpen(item)) throw Error(tr("Modellen kunne ikke åbnes."));
          selected.set(item.id,item);
        }
        await accept([...selected.values()]);
      } catch(error) {
        message(error.message,true);
      } finally {pending=false; update();}
    }
    submit.onclick=async()=>{
      if (!selected.size || pending) return;
      pending=true;
      update();
      try { await accept([...selected.values()]); }
      catch(error) { message(error.message,true); }
      finally { pending=false; update(); }
    };
    local.onchange=()=>{ const files=Array.from(local.files); local.value=""; localFiles(files); };
    drop.onclick=()=>local.click();
    search.oninput=render;
    $("pickerClose").onclick=()=>picker.close();
    picker.onkeydown=e=>e.stopPropagation();
    picker.oncancel=e=>{ if(pending)e.preventDefault(); };
    picker.onclose=()=>{ version++; selected.clear(); message(); };
    for (const id of ["openSlicerPicker","sliceLoadModel","emptyPlateLoad","treeAdd"]) {
      if ($(id)) $(id).onclick=show;
    }
    function resetDrag() {
      overlay.classList.add("hidden");
      drop.classList.remove("dragging");
    }
    for (const target of [$("sliceModal"),picker]) {
      for (const name of ["dragenter","dragover","dragleave","drop"]) {
        target.addEventListener(name, e=>{
          if (!e.dataTransfer?.types.includes("Files") && name!=="dragleave") return;
          e.preventDefault();
          e.stopPropagation();
          if (name==="dragleave") {
            if (!target.contains(e.relatedTarget)) resetDrag();
          } else if (name==="drop") {
            resetDrag();
            localFiles(Array.from(e.dataTransfer.files));
          } else {
            e.dataTransfer.dropEffect="copy";
            if (target===picker) drop.classList.add("dragging");
            else {
              $("sliceDropDest").textContent=destination();
              overlay.classList.remove("hidden");
            }
          }
        });
      }
    }
  };

  window.renderSliceTree = ({plates, active, select, remove, uiIcon}) => {
    const nav=$("workPlates"), tree=$("plateTree"), move=$("movePartTo");
    const open = new Set([...tree.querySelectorAll("details[open]")].map(d=>d.dataset.key));
    const known = new Set([...tree.querySelectorAll("details")].map(d=>d.dataset.key));
    const scroll = nav.scrollLeft;
    nav.replaceChildren();
    tree.replaceChildren();
    move.replaceChildren(new Option(tr("Flyt del til…"),""));
    function branch(parent,key,title,expanded,icon) {
      const details=el("details"), summary=el("summary");
      details.dataset.key=key;
      details.open=expanded || open.has(key) || !known.has(key);
      summary.innerHTML=uiIcon(icon);
      summary.append(el("span","",title));
      summary.title=title;
      details.append(summary);
      parent.append(details);
      return details;
    }
    for (const [i,plate] of plates.entries()) {
      const current=plate===active;
      const title=tr("Plade")+" "+(i+1);
      const tab=button(String(i+1).padStart(2,"0"),"work-plate",()=>select(plate));
      tab.title=title+" · "+(plate.focus?.file.filename || tr("Tom plade"));
      tab.setAttribute("aria-pressed",String(current));
      tab.setAttribute("aria-label",tab.title);
      nav.append(tab);
      if (!current) move.append(new Option(title,plate.id));
      const entry=branch(tree,"p"+plate.id,title,current,"layers");
      entry.className="tree-plate";
      entry.classList.toggle("selected",current);
      const head=entry.firstElementChild;
      head.append(el("small","",plate.parts.length));
      if (plates.length>1) {
        const close=button("","icon-btn",e=>{ e.preventDefault(); e.stopPropagation(); remove(plate); },uiIcon("x"));
        close.setAttribute("aria-label",tr("Fjern plade")+" "+(i+1));
        head.append(close);
      }
      if (!plate.parts.length) {
        entry.append(button(tr("Tom plade"),"tree-part",()=>select(plate),uiIcon("plus")));
      }
      const groups=new Map();
      for (const part of plate.parts) {
        if (!groups.has(part.group)) {
          const model=branch(entry,plate.id+"m"+part.group,part.model,current && plate.focus===part,"box");
          groups.set(part.group,model);
        }
        const item=button(part.name,"tree-part",()=>select(plate,part),uiIcon("file"));
        item.title=part.file.filename;
        item.setAttribute("aria-pressed",String(current && plate.focus===part));
        const parent=groups.get(part.group);
        parent.append(item);
        for (const [j,object] of (part.structure || []).entries()) {
          const model=branch(parent,plate.id+"obj"+part.id+"-"+j,object.name,false,"box");
          for (const name of object.parts) model.append(el("span","tree-native",name));
        }
      }
    }
    move.append(new Option(tr("Ny plade"),"new"));
    move.disabled=$("removePart").disabled=!active.focus;
    $("arrangeParts").disabled=active.parts.length<2;
    $("allWorkPlates").hidden=plates.length<2;
    $("emptyPlateLoad").hidden=!!active.focus;
    nav.scrollLeft=scroll;
    nav.querySelector('[aria-pressed="true"]')?.scrollIntoView({block:"nearest",inline:"nearest"});
  };

  // A single WebGL context for all the plates, independent of the edit camera.
  window.showPlateOverview = async ({plates,active,select,modules,geometry,dispose,assets,pick}) => {
    const dialog=$("plateOverview"), canvas=$("overviewCanvas"), output=$("overviewStatus");
    const nav=$("overviewList"), sceneBox=$("overviewScene");
    if (dialog.open) return;
    const token=Symbol();
    dialog.session=token;
    const visible=()=>dialog.open && dialog.session===token;
    dialog.showModal();
    output.textContent=tr("Indlæser model…");
    const choose=plate=>{dialog.close();select(plate);};
    nav.replaceChildren(...plates.map((p,i)=>button((i+1)+" · "+(p.focus?.file.filename || tr("Tom plade")),
      "btn small"+(p===active?" primary":""),()=>choose(p))));
    $("overviewClose").onclick=()=>dialog.close();
    dialog.onkeydown=e=>e.stopPropagation();
    let scene,renderer,controls,observer;
    function clean() {
      observer?.disconnect();
      controls?.dispose();
      if (scene) {
        scene.traverse(n=>n.material?.map?.dispose());
        dispose(scene);
      }
      renderer?.dispose();
      canvas.onpointerdown=canvas.onclick=null;
      nav.replaceChildren();
    }
    dialog.onclose=clean;
    try {
      const {THREE,OrbitControls,STLLoader}=await modules();
      if (!visible()) return;
      scene=new THREE.Scene();
      renderer=new THREE.WebGLRenderer({canvas,antialias:true,alpha:true});
      renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1,2));
      const camera=new THREE.PerspectiveCamera(42,1,.1,100000);
      camera.up.set(0,0,1);
      controls=new OrbitControls(camera,canvas);
      controls.screenSpacePanning=true;
      const render=()=>{ if (visible()) renderer.render(scene,camera); };
      controls.addEventListener("change",render);
      scene.add(new THREE.HemisphereLight(0xfffaf3,0xaac0d8,1.4));
      const key=new THREE.DirectionalLight(0xfffaf5,2.4);
      key.position.set(-200,-350,500);
      scene.add(key);
      const w=Math.max(...plates.map(p=>p.setup.bed.width_mm))+48;
      const h=Math.max(...plates.map(p=>p.setup.bed.depth_mm))+60;
      const cols=Math.max(1,Math.ceil(Math.sqrt(plates.length)*(sceneBox.clientWidth < 500 ? .65 : 1)));
      const rows=Math.ceil(plates.length/cols);
      const groups=[];
      let tallest=0;
      function resize() {
        const width=sceneBox.clientWidth,height=sceneBox.clientHeight;
        if (!width || !height) return;
        renderer.setSize(width,height,false);
        camera.aspect=width/height;
        const distance=Math.max(w*cols/camera.aspect,h*rows)*1.58+tallest*.85;
        camera.position.set(distance*.14,-distance*.58,distance*.85);
        controls.target.set(0,0,tallest*.15);
        camera.updateProjectionMatrix();
        controls.update();
        render();
      }
      observer=new ResizeObserver(resize);
      observer.observe(sceneBox);
      const catalog=await assets().catch(()=>[]);
      const beds=new Map(),parts=new Map();
      let missed=0;
      for (const [i,p] of plates.entries()) {
        if (!visible()) return;
        const set=p.setup, {width_mm:width,depth_mm:depth}=set.bed;
        const group=new THREE.Group();
        group.position.set((i%cols-(cols-1)/2)*w,((rows-1)/2-Math.floor(i/cols))*h,0);
        groups.push(group);
        scene.add(group);
        const asset=pick(set.bedKey,catalog);
        const bedKey=asset?.url || "";
        if (bedKey && !beds.has(bedKey) && asset.ext===".stl") {
          const plate=await new STLLoader().loadAsync(bedKey).catch(()=>null);
          if (!visible()) { plate?.dispose(); return; }
          if (plate) {
            plate.computeBoundingBox();
            const center=plate.boundingBox.getCenter(new THREE.Vector3());
            const dim=plate.boundingBox.getSize(new THREE.Vector3());
            plate.translate(-center.x,-center.y,-plate.boundingBox.max.z);
            plate.scale(1/dim.x,1/dim.y,1);
            beds.set(bedKey,plate);
          }
        }
        const geo=beds.get(bedKey) || new THREE.BoxGeometry(1,1,1.2);
        const base=new THREE.Mesh(geo,new THREE.MeshStandardMaterial({color:p===active ? 0x705048 : 0x475161,roughness:.8}));
        base.scale.set(width,depth,1);
        group.add(base);
        const edges=new THREE.LineSegments(new THREE.EdgesGeometry(new THREE.PlaneGeometry(width,depth)),
          new THREE.LineBasicMaterial({color:p===active?0xff9868:0xafbdca}));
        edges.position.z=.2;
        group.add(edges);
        const badge=el("canvas");
        badge.width=160;badge.height=96;
        const ctx=badge.getContext("2d");
        ctx.fillStyle=p===active?"#c84b16":"#151b26";
        ctx.fillRect(0,0,160,96);
        ctx.fillStyle="#fff";ctx.textAlign="center";ctx.font="bold 60px sans-serif";
        ctx.fillText(String(i+1).padStart(2,"0"),80,70);
        const sprite=new THREE.Sprite(new THREE.SpriteMaterial({map:new THREE.CanvasTexture(badge),depthTest:false}));
        sprite.scale.set(54,32,1);
        sprite.position.set(0,-depth/2-14,4);
        sprite.renderOrder=10;
        group.add(sprite);
        for (const part of p.parts) {
          const partId=part.file.id+"-"+part.source;
          if (!parts.has(partId)) {
            const geo=await geometry(part).catch(()=>null);
            if (!visible()) { geo?.dispose();return; }
            if (!geo) { missed++;continue; }
            geo.computeVertexNormals();
            parts.set(partId,geo);
          }
          const model=new THREE.Mesh(parts.get(partId),new THREE.MeshStandardMaterial({color:set.primary.color,roughness:.67}));
          const g=part.geometry,r=part.rotation;
          model.scale.set(g.sx/100,g.sy/100,g.sz/100);
          model.rotation.set(r.x*Math.PI/180,r.y*Math.PI/180,r.z*Math.PI/180,"ZYX");
          const box=new THREE.Box3().setFromObject(model,true);
          const center=box.getCenter(new THREE.Vector3());
          tallest=Math.max(tallest,box.max.z-box.min.z);
          model.position.set(g.x-center.x,g.y-center.y,-box.min.z);
          group.add(model);
        }
        output.textContent=(i+1)+" / "+plates.length;
        resize();
      }
      output.textContent=missed ? tr("En eller flere modeller kunne ikke vises.") : tr("Klik på en plade for at åbne den.");
      let start;
      canvas.onpointerdown=e=>{start=[e.clientX,e.clientY];};
      canvas.onclick=e=>{
        if (!start || Math.hypot(start[0]-e.clientX,start[1]-e.clientY)>5) return;
        const rect=canvas.getBoundingClientRect(),ray=new THREE.Raycaster();
        ray.setFromCamera({x:(e.clientX-rect.left)/rect.width*2-1,y:1-(e.clientY-rect.top)/rect.height*2},camera);
        const hit=ray.intersectObjects(groups,true)[0];
        if (hit) choose(plates[groups.indexOf(hit.object.parent)]);
      };
    } catch (error) {if (visible()) output.textContent=error.message;}
  };
})();
