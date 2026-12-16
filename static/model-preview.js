"use strict";

// Keep the slicer, the viewer and the turntable on the same Three.js module.
window.loadFjordThree = async function () {
  const sources = [
    ["/static/vendor/three", "/build/three.module.min.js", ""],
    ["https://esm.sh/three@0.166.1", "", ""],
    ["https://cdn.jsdelivr.net/npm/three@0.166.1", "/+esm", "/+esm"]
  ];
  let lastError;
  for (const [base, entry, suffix] of sources) {
    try {
      const THREE = await import(base + entry);
      const addon = path => import(base + "/examples/jsm/" + path + ".js" + suffix);
      const [{ OrbitControls }, { STLLoader }, { OBJLoader }] = await Promise.all([
        addon("controls/OrbitControls"), addon("loaders/STLLoader"), addon("loaders/OBJLoader")
      ]);
      return { THREE, OrbitControls, STLLoader, OBJLoader, gltf:() => addon("loaders/GLTFLoader") };
    } catch (error) {
      lastError = error;
    }
  }
  throw lastError;
};

window.modelThumbnailHtml = function (file, displayName, esc) {
  const warning = file.thumb_status === "ready" && file.thumb_error
    ? `<span class="mesh-warning" title="${esc(file.thumb_error)}" aria-label="${esc(file.thumb_error)}">Ufuldstændig</span>`
    : "";
  return `<img class="${file.thumb_supported ? "mesh-thumb" : ""}" src="${esc(file.thumb_url)}" alt="${esc(displayName)}" loading="lazy" decoding="async">${warning}`;
};

/* A single canvas follows the active library card or the full preview.
   Coordinates match the slicer: X = width, Y = depth, Z = height. */
window.initModelPreview = function ({ modules, grid, fileById, formatSize, selecting, canSlice, slice }) {
  const el = id => document.getElementById(id);
  const dialog = el("modelModal"), pane = el("threePane"), canvas = el("threeCanvas");
  const help = dialog.querySelector(".model-help"), views = [...dialog.querySelectorAll("[data-view]")];
  const unit = el("modelUnit"), spin = el("modelSpin"), wire = el("modelWire"), compare = el("modelCompare");
  const canHover = matchMedia("(hover: hover) and (pointer: fine) and (prefers-reduced-motion: no-preference)");
  const native = file => [".glb", ".gltf"].includes(file.ext);
  const pressed = (button, on) => button.setAttribute("aria-pressed", String(on));
  const selectView = name => views.forEach(button => pressed(button, button.dataset.view === name));
  const orientation = { iso:[.82,-1.16,.71], front:[0,-1,0], side:[1,0,0], top:[0,-.00001,1] };
  let renderer, active, selected, hovered, hoverTimer, pressedOutside = false;

  function disposeTree(root) {
    const resources = new Set();
    root.traverse(node => {
      if (node.geometry) resources.add(node.geometry);
      if (node.shadow) resources.add(node.shadow);
      for (const material of [].concat(node.material || [])) {
        resources.add(material);
        for (const value of Object.values(material)) if (value?.isTexture) resources.add(value);
      }
    });
    resources.forEach(item => item.dispose());
  }

  async function loadObject(file, lib, signal, thumbnail) {
    const { THREE:T, STLLoader, OBJLoader } = lib;
    // Every card uses its own small, precomputed mesh. Never download the
    // original upload on hover. The full viewer is a separate, explicit action.
    const source = thumbnail ? file.thumb_url : file.ext === ".3mf" ? file.preview_model_url : file.content_url;
    if (!source) throw Error("missing model");
    const url = new URL(source, location.href);
    if (url.origin !== location.origin) throw Error("external resource");
    if (thumbnail) url.searchParams.set("turntable", "1");
    const response = await fetch(url, { signal, redirect:"error" });
    if (!response.ok || response.status === 204) throw Error("model unavailable");
    const bytes = await response.arrayBuffer();
    signal.throwIfAborted();
    let object;
    if (thumbnail) {
      if (!bytes.byteLength || bytes.byteLength % 36 || bytes.byteLength > 200000*36) throw Error("invalid mesh");
      const geometry = new T.BufferGeometry();
      geometry.setAttribute("position",new T.BufferAttribute(new Float32Array(bytes),3));
      geometry.computeVertexNormals();
      object = new T.Mesh(geometry);
    } else if (file.ext === ".stl") {
      const geometry = new STLLoader().parse(bytes);
      geometry.computeVertexNormals();
      object = new T.Mesh(geometry);
    } else if (file.ext === ".obj") {
      object = new OBJLoader().parse(new TextDecoder().decode(bytes));
    } else {
      const { GLTFLoader } = await lib.gltf();
      signal.throwIfAborted();
      // Preview self-contained uploads only. A model must not trigger arbitrary network requests.
      const manager = new T.LoadingManager();
      manager.setURLModifier(src => {
        if (!/^(blob:|data:)/i.test(src)) throw Error("external resource");
        return src;
      });
      object = (await new GLTFLoader(manager).parseAsync(bytes, "")).scene;
    }
    const model = new T.Group();
    model.add(object);
    if (!thumbnail && native(file)) object.rotateOnWorldAxis(new T.Vector3(1,0,0), Math.PI/2);
    object.traverse(node => {
      if (!node.isMesh) return;
      if (!thumbnail && !native(file)) {
        for (const material of [].concat(node.material || [])) material.dispose();
        node.material = new T.MeshStandardMaterial({
          color:0xf46c36, side:T.DoubleSide, roughness:.64, metalness:.025,
          flatShading:!node.geometry.attributes.normal
        });
      }
      node.castShadow = !thumbnail;
    });
    const bounds = new T.Box3().setFromObject(model, true);
    const size = bounds.getSize(new T.Vector3()), span = Math.max(...size.toArray());
    if (signal.aborted || bounds.isEmpty() || !Number.isFinite(span) || span <= 0) {
      disposeTree(model);
      throw Error("empty model");
    }
    object.position.sub(bounds.getCenter(new T.Vector3()));
    model.scale.setScalar(1/span);
    model.position.z = size.z/(2*span);
    return { model, size, span };
  }

  function lights(T, scene) {
    window.FjordTurntable.light(T,scene);
    // Cast a soft contact shadow almost straight down to keep the silhouette clear.
    const overhead = new T.DirectionalLight(0xffffff,.12);
    scene.add(overhead, overhead.target);
    overhead.castShadow = true;
    overhead.shadow.mapSize.set(512,512);
    overhead.shadow.radius = 12;
    overhead.shadow.blurSamples = 12;
    overhead.shadow.bias = -.0002;
    const floor = new T.Mesh(new T.PlaneGeometry(10,10),
      new T.ShadowMaterial({opacity:.14, color:0x182338, depthWrite:false}));
    floor.receiveShadow = true;
    floor.position.z = -.001;
    scene.add(floor);
    return function positionShadows(center, radius) {
      floor.position.set(center.x,center.y,-.001*radius);
      floor.scale.setScalar(radius);
      overhead.position.set(-.7,-1,5).multiplyScalar(radius).add(center);
      overhead.target.position.copy(center);
      const extent = radius * 1.65;
      Object.assign(overhead.shadow.camera, {left:-extent, right:extent, top:extent, bottom:-extent, near:radius, far:10*radius});
      overhead.shadow.camera.updateProjectionMatrix();
      renderer.shadowMap.needsUpdate = true;
    };
  }

  // Revolved aluminium profile with raised seams, a recessed lid and pull tab.
  function scaleCan(T) {
    const can = new T.Group();
    const metal = new T.MeshStandardMaterial({color:0xb8c3d0,roughness:.36,metalness:.38});
    const body = new T.MeshStandardMaterial({color:0x637892,roughness:.47,metalness:.22});
    const profile = [[0,0],[26,0],[27,1],[27,3],[32.5,7],[33,10],[33,109],[32.7,111],
      [28,117],[27,119],[27,120],[25,120],[24,118],[0,118]].map(([r,h]) => new T.Vector2(r,h));
    const shell = new T.Mesh(new T.LatheGeometry(profile,80),body);
    shell.rotation.x = Math.PI/2;
    can.add(shell);
    function ring(r,t,z,material) {
      const part = new T.Mesh(new T.TorusGeometry(r,t,10,80),material);
      part.position.z = z;
      can.add(part);
      return part;
    }
    ring(26.5,1.5,120.5,metal);
    ring(26,.7,.7,metal);
    ring(22,.6,118.4,metal);
    const lid = new T.Mesh(new T.CircleGeometry(25,80),metal);
    lid.position.z = 118.35;
    can.add(lid);
    const tab = ring(5,1.7,119.5,metal);
    tab.scale.y = 1.6;
    tab.position.y = -4;
    can.traverse(node => { if (node.isMesh) node.castShadow = true; });
    return can;
  }

  function rotateCard(lib, data, signal) {
    const pixels = Math.max(256, Math.min(640, 2 * canvas.parentElement.clientHeight));
    const {scene,draw} = window.FjordTurntable.create(lib.THREE, renderer, data.model, pixels);
    let frame, last = 0, angle = 0;
    function tick(now) {
      if (signal.aborted) return;
      if (document.hidden || !canvas.isConnected || !hovered?.matches(":hover") || selecting() ||
          grid.classList.contains("library-list") || document.querySelector("dialog[open],.modal:not(.hidden)")) {
        stopHover();
        return;
      }
      if (last) angle += .94*Math.min((now-last)/1000,.06);
      last = now;
      draw(angle);
      frame = requestAnimationFrame(tick);
    }
    signal.addEventListener("abort",() => {
      cancelAnimationFrame(frame);
      disposeTree(scene);
      renderer.renderLists.dispose();
    },{once:true});
    frame = requestAnimationFrame(tick);
  }

  function sceneFor(lib, data, signal) {
    const T = lib.THREE, {model, size, span} = data;
    const scene = new T.Scene();
    scene.add(model);
    const camera = new T.OrthographicCamera(-1,1,1,-1,.01,100);
    camera.up.set(0,0,1);
    const shadow = lights(T, scene);
    renderer.shadowMap.enabled = true;
    renderer.shadowMap.type = T.VSMShadowMap;
    renderer.shadowMap.autoUpdate = false;
    const controls = new lib.OrbitControls(camera, canvas);
    if (controls) {
      controls.enableDamping = false;
      controls.screenSpacePanning = true;
      controls.rotateSpeed = .85;
      controls.zoomSpeed = 1.05;
      controls.minZoom = .12;
      controls.maxZoom = 60;
    }
    const target = controls?.target || new T.Vector3();
    const bounds = new T.Box3(), center = new T.Vector3(), dimensions = new T.Vector3();
    const axes = [...el("modelAxes").children];
    const axisVectors = [new T.Vector3(1,0,0),new T.Vector3(0,1,0),new T.Vector3(0,0,1)];
    const direction = new T.Vector3();
    let radius = 1, frame = 0, last = 0, animate = false, can = null, showingCan = false;
    let width = 0, height = 0, view = "iso", wireframe = false;
    const keys = new Set();

    function drawAxes() {
      const inverse = camera.quaternion.clone().invert();
      axes.forEach((g,i) => {
        const axis = axisVectors[i].clone().applyQuaternion(inverse);
        const x = (axis.x*34).toFixed(2), y = (-axis.y*34).toFixed(2);
        g.firstElementChild.setAttribute("x2",x);
        g.firstElementChild.setAttribute("y2",y);
        g.lastElementChild.setAttribute("transform","translate("+x+" "+y+")");
        g.style.opacity = Math.abs(axis.z) > .98 ? "0" : "1";
      });
    }
    function render() {
      if (signal.aborted || !width || !height) return;
      renderer.render(scene,camera);
      drawAxes();
    }
    function schedule() {
      if (!frame && !document.hidden && !signal.aborted) frame = requestAnimationFrame(tick);
    }
    function tick(now) {
      frame = 0;
      if (signal.aborted || document.hidden) return;
      const dt = last ? Math.min((now-last)/1000,.06) : 0;
      last = now;
      if (animate) {
        direction.subVectors(camera.position,target).applyAxisAngle(camera.up,dt*.55);
        camera.position.copy(target).add(direction);
        camera.lookAt(target);
      }
      if (keys.size) {
        const held = (...codes) => codes.some(key => keys.has(key)) ? 1 : 0;
        const x = held("KeyD","ArrowRight")-held("KeyA","ArrowLeft");
        const y = held("KeyW","ArrowUp")-held("KeyS","ArrowDown");
        const z = held("KeyR")-held("KeyF");
        const delta = new T.Vector3(x,y,0).applyQuaternion(camera.quaternion);
        delta.z += z;
        delta.multiplyScalar(dt*radius*(held("ShiftLeft","ShiftRight") ? 2 : .65)/camera.zoom);
        target.add(delta);
        camera.position.add(delta);
      }
      render();
      if (animate || keys.size) schedule();
    }

    function measure() {
      bounds.setFromObject(model);
      if (showingCan) bounds.expandByObject(can);
      bounds.getCenter(center);
      bounds.getSize(dimensions);
      radius = Math.max(...dimensions.toArray());
      camera.near = radius*.01;
      camera.far = radius*100;
      shadow?.(center,radius);
    }
    function frameSize() {
      const aspect = width/height;
      // Project the bounding box onto the camera axes. Leave room for the toolbars.
      const horizontal = new T.Vector3(1,0,0).applyQuaternion(camera.quaternion);
      const vertical = new T.Vector3(0,1,0).applyQuaternion(camera.quaternion);
      const extent = axis => Math.abs(axis.x)*dimensions.x + Math.abs(axis.y)*dimensions.y + Math.abs(axis.z)*dimensions.z;
      const orbit = Math.hypot(dimensions.x,dimensions.y);
      const w = animate ? orbit : extent(horizontal);
      const h = animate ? orbit*Math.hypot(vertical.x,vertical.y) + Math.abs(vertical.z)*dimensions.z : extent(vertical);
      const room = Math.max(.54,Math.min(.78,1-146/height));
      const half = Math.max(h/room, w/(.84*aspect),radius*.18)*.5;
      Object.assign(camera,{left:-half*aspect, right:half*aspect, top:half, bottom:-half});
      camera.updateProjectionMatrix();
    }
    function resize() {
      const box = pane;
      if (!box || signal.aborted) return;
      width = Math.max(1,box.clientWidth);
      height = Math.max(1,box.clientHeight);
      renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1,2));
      renderer.setSize(width,height,false);
      frameSize();
      render();
    }
    function spinModel(value) {
      animate = value;
      pressed(spin, value);
      if (value) {
        selectView("");
        last = 0;
        schedule();
      }
    }
    function fit(name) {
      view = name || view;
      spinModel(false);
      selectView(view);
      if (showingCan) {
        const [x,y]=orientation[view];
        const right=new T.Vector3(-y,x,0).normalize();
        const halfWidth=(size.x*Math.abs(right.x)+size.y*Math.abs(right.y))/(2*span);
        can.position.copy(right).multiplyScalar(halfWidth+33*can.scale.x+Math.max(.15,can.scale.x*12));
        measure();
      }
      target.copy(center);
      camera.zoom = 1;
      direction.set(...orientation[view]).normalize();
      camera.position.copy(target).addScaledVector(direction,radius*6);
      camera.lookAt(target);
      controls?.update();
      resize();
    }
    function updateDimensions() {
      const factor = native(selected) ? 1000 : Number(unit.value);
      const format = new Intl.NumberFormat(document.documentElement.lang || "da", {maximumFractionDigits:2});
      ["X","Y","Z"].forEach((axis,i) => {
        el("modelSize"+axis).textContent = format.format(size.getComponent(i)*factor)+" mm";
      });
      if (showingCan) can.scale.setScalar(1/(factor*span));
      else measure();
      fit(view);
    }
    function bind(button, handler) {
      button.addEventListener("click",handler,{signal});
    }
    const observer = new ResizeObserver(resize);
    observer.observe(canvas.parentElement);
    signal.addEventListener("abort",() => {
      observer.disconnect();
      cancelAnimationFrame(frame);
      controls?.dispose();
      disposeTree(scene);
      renderer.renderLists.dispose();
    },{once:true});
    document.addEventListener("visibilitychange",() => {
      keys.clear();
      if (!document.hidden && animate) { last = 0; schedule(); }
    },{signal});
    controls.addEventListener("change", render);
    controls.addEventListener("start",() => { spinModel(false); help.open = false; });
    canvas.addEventListener("pointermove", e => {
      if (e.buttons === 1 || e.pointerType === "touch") selectView("");
    },{signal});
    views.forEach(button => bind(button,()=>fit(button.dataset.view)));
    bind(el("modelFit"),()=>fit("iso"));
    for (const [id,scale] of [["modelIn",1.25],["modelOut",.8]]) {
      bind(el(id),() => {
        camera.zoom = T.MathUtils.clamp(camera.zoom*scale,controls.minZoom,controls.maxZoom);
        camera.updateProjectionMatrix();
        render();
      });
    }
    bind(spin,()=> {
      if (!animate && Math.abs(camera.position.z-target.z) > 5.9*radius) fit("iso");
      spinModel(!animate);
      if (animate) frameSize();
    });
    bind(wire,()=> {
      wireframe = !wireframe;
      pressed(wire,wireframe);
      model.traverse(node => {
        if (node.isMesh) for (const material of [].concat(node.material)) material.wireframe = wireframe;
      });
      render();
    });
    bind(compare,()=> {
      if (!can) { can = scaleCan(T); scene.add(can); }
      can.visible = showingCan = !showingCan;
      pressed(compare, showingCan);
      updateDimensions();
    });
    unit.addEventListener("change",updateDimensions,{signal});
    dialog.addEventListener("keydown",event => {
      if (event.altKey || event.ctrlKey || event.metaKey || event.target === unit) return;
      if (event.code === "Digit0") { fit("iso"); return; }
      if (!/^(Key[WASDRF]|Arrow(Left|Right|Up|Down)|Shift(Left|Right))$/.test(event.code)) return;
      if (!event.shiftKey || !event.code.startsWith("Shift")) event.preventDefault();
      if (!keys.size) last = 0;
      keys.add(event.code);
      schedule();
    },{signal});
    dialog.addEventListener("keyup",event => keys.delete(event.code),{signal});
    window.addEventListener("blur",()=>keys.clear(),{signal});
    updateDimensions();
  }

  function stop() {
    active?.abort();
    active = null;
    if (canvas.parentElement !== pane) pane.append(canvas);
    canvas.classList.remove("model-turntable");
    canvas.tabIndex = 0;
  }
  function stopHover() {
    clearTimeout(hoverTimer);
    if (!hovered) return;
    hovered = null;
    stop();
  }

  async function load(file, thumbnail) {
    stop();
    active = new AbortController();
    const {signal} = active;
    try {
      const lib = await modules();
      signal.throwIfAborted();
      renderer ||= new lib.THREE.WebGLRenderer({canvas, antialias:true, alpha:true});
      const data = await loadObject(file,lib,signal,thumbnail);
      if (signal.aborted || (thumbnail && (!hovered?.isConnected || !hovered.matches(":hover")))) {
        disposeTree(data.model);
        return;
      }
      if (thumbnail) {
        canvas.classList.add("model-turntable");
        canvas.tabIndex = -1;
        hovered.querySelector(".file-preview").append(canvas);
      } else {
        dialog.dataset.state = "ready";
        pane.setAttribute("aria-busy","false");
        el("modelHint").textContent = "";
      }
      if (thumbnail) rotateCard(lib,data,signal);
      else sceneFor(lib,data,signal);
    } catch (error) {
      if (signal.aborted) return;
      if (thumbnail) { stopHover(); return; }
      stop();
      dialog.dataset.state = "error";
      pane.setAttribute("aria-busy","false");
      el("modelHint").textContent = "Modellen kunne ikke vises. Kontrollér filen, eller prøv igen.";
      el("modelRetry").hidden = false;
    }
  }

  // Never start a download while the mouse is simply passing through the grid.
  grid.addEventListener("pointerover", event => {
    if (event.pointerType !== "mouse" || !canHover.matches || selecting() || dialog.open ||
        document.hidden || grid.classList.contains("library-list") || navigator.connection?.saveData) return;
    const card = event.target.closest(".file-card");
    if (!card || card === hovered) return;
    stopHover();
    const file = fileById(card.dataset.fileId);
    if (!file?.thumb_url || file.is_external_link || !card.querySelector(".file-preview>img.mesh-thumb")) return;
    hovered = card;
    hoverTimer = setTimeout(() => {
      if (card === hovered && card.isConnected && card.matches(":hover") && !selecting() &&
          !document.querySelector("dialog[open],.modal:not(.hidden)")) load(file,true);
    },230);
  });
  grid.addEventListener("pointerout",event => {
    if (hovered && !hovered.contains(event.relatedTarget)) stopHover();
  });
  grid.addEventListener("pointerdown",stopHover);
  canHover.addEventListener("change",stopHover);
  window.addEventListener("blur",stopHover);
  document.addEventListener("visibilitychange",stopHover);

  function expand(on) {
    dialog.classList.toggle("expanded",on);
    const button = el("modelExpand");
    button.title = on ? "Gendan størrelse" : "Udvid visning";
    button.setAttribute("aria-label",button.title);
  }
  function close() {
    stop();
    dialog.close();
    selected = null;
    help.open = false;
    expand(false);
  }
  async function open(file) {
    stopHover();
    selected = file;
    const name = file.filename || "";
    el("modelTitle").textContent = name;
    el("modelTitle").title = name;
    const metadata = [file.ext.slice(1).toUpperCase(),formatSize(file.file_size)];
    if (file.ext === ".3mf") metadata.push(window.Fjord3DI18n.translateText("Første plade med modeller"));
    el("modelFacts").textContent = metadata.join(" · ");
    el("modelDownload").hidden = !file.download_url;
    el("modelDownload").href = file.download_url || "#";
    el("modelSlice").hidden = !canSlice(file);
    el("modelSourceUnits").hidden = ![".stl",".obj"].includes(file.ext);
    const hint = name.toLowerCase().match(/(?:^|[ _.-])(mm|cm|in|inch|m)(?=$|[ _.-])/);
    unit.value = String(({cm:10,in:25.4,inch:25.4,m:1000})[hint?.[1]] || 1);
    [spin,wire,compare].forEach(button => pressed(button, false));
    dialog.dataset.state = "loading";
    pane.setAttribute("aria-busy","true");
    el("modelHint").textContent = "Indlæser model…";
    el("modelRetry").hidden = true;
    if (!dialog.open) dialog.showModal();
    await load(file,false);
  }
  el("modelExpand").onclick = () => expand(!dialog.classList.contains("expanded"));
  el("modelRetry").onclick = () => open(selected);
  el("closeModelModalBtn").onclick = close;
  el("modelSlice").onclick = () => {
    const id = selected.id;
    close();
    slice(id);
  };
  dialog.addEventListener("cancel",event => {
    event.preventDefault();
    if (help.open) help.open = false;
    else close();
  });
  dialog.addEventListener("pointerdown",event => {
    pressedOutside = event.target === dialog;
    if (!help.contains(event.target)) help.open = false;
  });
  dialog.addEventListener("click",event => {
    if (pressedOutside && event.target === dialog) close();
    pressedOutside = false;
  });
  return open;
};
