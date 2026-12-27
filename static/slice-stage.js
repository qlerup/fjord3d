/* A single WebGL scene. Coordinates in a plate remain local millimetres.
   Switch the active origin by translating both camera and plates together. */
window.createSliceStage = function ({
  preview:p, project, read, dispose, render, choose, changePlate, move, rotate, fields, changed, validScale, measure
}) {
  const {THREE:T, camera, canvas, scene, controls} = p;
  const V = (...a) => new T.Vector3(...a), M = () => new T.Matrix4();
  const axes = {x:V(1,0,0), y:V(0,1,0), z:V(0,0,1)};
  const round = n => Math.round(n*1000)/1000;
  const rad = n => n * Math.PI/180;
  const mats = new Map(), models = new Map();
  const labels = document.getElementById("plateLabels"), svg = document.getElementById("stageGizmo");
  const ray = new T.Raycaster(), point = new T.Vector2();
  const listeners = new AbortController();
  const selectBox = new T.Box3Helper(new T.Box3(), 0xfff1bc);
  selectBox.material.depthTest = selectBox.material.depthWrite = false;
  selectBox.material.transparent = true;
  selectBox.renderOrder = 20;
  selectBox.visible = false;
  scene.add(selectBox);
  let live = true, sub, currentPlate, initialFit = true, lastCount = 0, lastSize = "", follow = "all";
  let gesture, handles = [], selectionBox;
  const focus = () => models.get(project().active?.focus);
  const localBox = (attr, matrix, ranges) => {
    const box = new T.Box3(), v = V();
    for (const [,start,count] of ranges || [[0,0,attr.count/3]]) {
      for (let i=start*3; i<(start+count)*3; i++) {
        v.fromBufferAttribute(attr,i);
        if (matrix) v.applyMatrix4(matrix);
        box.expandByPoint(v);
      }
    }
    return box;
  };
  function worldMatrix(record) {
    record.group.updateWorldMatrix(true,false);
    return record.group.matrixWorld;
  }
  function bounds(record = focus(), ranges = null) {
    if (!record?.mesh) return null;
    if (ranges) return localBox(record.mesh.geometry.attributes.position,worldMatrix(record),ranges);
    const key = record.basis;
    if (!record.bounds || key !== record.boundsKey) {
      const basis = M().copy(worldMatrix(record)).setPosition(0,0,0);
      record.bounds = localBox(record.mesh.geometry.attributes.position,basis);
      record.boundsKey = key;
    }
    return record.bounds.clone().translate(record.group.position);
  }
  // Use the same plate-local limits for the warning and the visible surface.
  // Evaluating per fragment also marks a plane crossing one large triangle.
  const bufferMm = 5, epsilon = .001;
  const warning = document.getElementById("volumeWarning");
  const marked = new WeakSet();
  function markMaterial(material, limits) {
    if (marked.has(material)) return;
    marked.add(material);
    const compile = material.onBeforeCompile, key = material.customProgramCacheKey();
    material.customProgramCacheKey = () => key+"-volume-v1";
    material.onBeforeCompile = function(shader,renderer) {
      compile.call(this,shader,renderer);
      shader.uniforms.plateOrigin = {value:limits.origin};
      shader.uniforms.plateLimit = {value:limits.limit};
      shader.vertexShader = "varying vec3 platePoint;\nuniform vec3 plateOrigin;\n"+shader.vertexShader.replace(
        "#include <project_vertex>", `#include <project_vertex>
          platePoint = (modelMatrix * vec4(transformed,1.)).xyz - plateOrigin;`);
      shader.fragmentShader = "varying vec3 platePoint;\nuniform vec3 plateLimit;\n"+shader.fragmentShader.replace(
        "#include <colorspace_fragment>", `#include <colorspace_fragment>
          vec3 clearance = plateLimit - vec3(abs(platePoint.xy),platePoint.z);
          float gap = min(clearance.x,min(clearance.y,clearance.z));
          bool outside = gap < -${epsilon} || platePoint.z < -${epsilon};
          if (outside || gap < ${bufferMm.toFixed(1)} - ${epsilon}) {
            float stripe = step(.5,fract((gl_FragCoord.x+gl_FragCoord.y)/12.));
            vec3 tint = outside ? vec3(1.,.08,.14) : vec3(1.,.62,.02);
            gl_FragColor.rgb = mix(gl_FragColor.rgb,tint,.72+.26*stripe);
          }`);
    };
    material.needsUpdate = true;
  }
  let lastWarning = "";
  function checkVolume(active) {
    let edge=false, top=false, below=false, outside=false;
    for (const record of models.values()) {
      if (!record.mesh) continue;
      const {mat,mesh,plate} = record;
      const height = plate===active ? p.bedHeightMm : plate.setup?.bed?.height_mm;
      const box = bounds(record).translate(V().sub(mat.origin));
      const sideGap = Math.min(mat.width/2-Math.max(-box.min.x,box.max.x),
        mat.depth/2-Math.max(-box.min.y,box.max.y));
      const topGap = height>0 ? height-box.max.z : Infinity;
      const low = box.min.z < -epsilon;
      const near = low || Math.min(sideGap,topGap) < bufferMm-epsilon;
      if (near || record.limits) {
        const limits = record.limits ||= {origin:V(),limit:V()};
        limits.origin.copy(mat.origin);
        limits.limit.set(mat.width/2,mat.depth/2,height>0 ? height : 1e9);
        if (near) mesh.traverse(child=>{
          if (child.isMesh && child.material.isMeshStandardMaterial) markMaterial(child.material,limits);
        });
      }
      if (!near || plate!==active) continue;
      top ||= topGap < bufferMm-epsilon;
      edge ||= sideGap < bufferMm-epsilon;
      below ||= low;
      outside ||= low || Math.min(sideGap,topGap) < -epsilon;
    }
    const key = [edge,top,below,outside,p.bedHeightMm].join(",");
    if (key===lastWarning) return;
    lastWarning=key;
    warning.hidden = !(edge || top || below);
    warning.classList.toggle("outside",outside);
    document.getElementById("volumeTitle").textContent = outside ?
      "Uden for byggevolumenet" : "Mindre end 5 mm til grænsen";
    const line = document.getElementById("volumeHeight");
    line.hidden = !top;
    if (top) line.querySelector("b").textContent = round(p.bedHeightMm-bufferMm);
    document.getElementById("volumeEdge").hidden = !edge;
    document.getElementById("volumeBelow").hidden = !below;
  }
  function place(record, geometry, rotation) {
    if (!record?.mesh) return;
    const {group,mesh} = record, g = geometry, r = rotation;
    const key = [g.sx,g.sy,g.sz,r.x,r.y,r.z].join(",");
    if (record.basis !== key) {
      group.scale.set(g.sx/100,g.sy/100,g.sz/100);
      group.rotation.set(rad(r.x),rad(r.y),rad(r.z),"ZYX");
      group.position.set(0,0,0);
      const box = localBox(record.base || mesh.geometry.attributes.position,worldMatrix(record));
      record.basis = key;
      record.origin = box.getCenter(V());
      record.origin.z = box.min.z;
      if (!record.base) { record.bounds = box; record.boundsKey = key; }
    }
    group.position.set(g.x, g.y, g.z || 0).sub(record.origin).add(record.mat.origin);
    group.updateMatrixWorld(true);
  }

  function nozzleBand(node,width,depth,span,side) {
    if (!(span>0 && span<width)) return;
    const texture=document.createElement("canvas");
    texture.height=1024;
    texture.width=Math.max(16,Math.round(1024*span/depth));
    const ctx=texture.getContext("2d");
    ctx.fillStyle="#151c2d99";
    ctx.fillRect(0,0,texture.width,texture.height);
    ctx.strokeStyle="#ffc57888";
    ctx.lineWidth=4;
    for (let y=-texture.width;y<texture.height;y+=36) {
      ctx.beginPath(); ctx.moveTo(0,y); ctx.lineTo(texture.width,y+texture.width); ctx.stroke();
    }
    ctx.translate(texture.width/2,512);
    ctx.rotate(side<0 ? -Math.PI/2 : Math.PI/2);
    ctx.fillStyle="#202839";
    ctx.fillRect(-240,-19,480,38);
    ctx.textAlign="center"; ctx.textBaseline="middle";
    ctx.fillStyle="#ffda9d"; ctx.font="bold 24px sans-serif";
    ctx.fillText((side<0 ? "Kun venstre dyse" : "Kun højre dyse")+" · "+span+" mm",0,0);
    const map=new T.CanvasTexture(texture);
    map.colorSpace=T.SRGBColorSpace;
    const band=new T.Mesh(new T.PlaneGeometry(span,depth),
      new T.MeshBasicMaterial({map,transparent:true,depthWrite:false,polygonOffset:true,polygonOffsetFactor:-2,polygonOffsetUnits:-2}));
    band.position.set(side*(width-span)/2,0,.08);
    band.renderOrder=3;
    node.add(band);
  }
  function buildMat(plate, width, depth, left, right) {
    const node = new T.Group(), label = document.createElement("span");
    const bed = new T.Mesh(new T.BoxGeometry(width, depth, 2.2),
      new T.MeshStandardMaterial({color:0x404956, roughness:0.9}));
    bed.position.z = -1.1;
    node.add(bed);
    scene.add(node);
    label.setAttribute("data-plate",plate.id);
    labels.append(label);
    nozzleBand(node,width,depth,left,-1);
    nozzleBand(node,width,depth,right,1);
    return {node,bed,label,width,depth,left,right,origin:node.position};
  }
  function dropMat(mat) {
    mat.label.remove();
    scene.remove(mat.node);
    for (const child of mat.node.children) child.material.map?.dispose();
    dispose(mat.node);
  }
  function dropModel(record) {
    if (record.group) {
      scene.remove(record.group);
      dispose(record.group);
    }
    models.delete(record.part);
  }
  function layout() {
    const {plates,active} = project();
    if (!live || !active) return;
    const origins = new Map();
    for (const [plate,mat] of mats) {
      if (!plates.includes(plate)) { dropMat(mat); mats.delete(plate); }
      else origins.set(plate, mat.origin.clone());
    }
    const parts = new Set(plates.flatMap(plate=>plate.parts));
    for (const [part,record] of models) if (!parts.has(part) || record.source !== part.source) dropModel(record);
    let cellX = 0, cellY = 0;
    for (const [i,plate] of plates.entries()) {
      const bed = plate === active ? {} : plate.setup?.bed || {};
      const w = bed.width_mm || p.bedWidthMm, d = bed.depth_mm || p.bedDepthMm;
      let mat = mats.get(plate);
      const {left_only_mm:left,right_only_mm:right}=(plate===active ? p.nozzleBed : bed) || {};
      if (!mat || mat.width !== w || mat.depth !== d || mat.left!==left || mat.right!==right) {
        if (mat) dropMat(mat);
        mat = buildMat(plate, w, d, left, right);
        mats.set(plate, mat);
      }
      const selected = plate === active;
      mat.bed.visible = !selected;
      mat.label.classList.toggle("current", selected);
      mat.label.classList.toggle("named", !!plate.name);
      mat.label.textContent = String(i+1).padStart(2,"0")+(plate.name ? " · "+plate.name : "");
      cellX = Math.max(cellX,w+40);
      cellY = Math.max(cellY,d+58);
    }
    const cols = plates.length <= 3 ? plates.length : Math.ceil(Math.sqrt(plates.length*1.35));
    const a = plates.indexOf(active);
    for (const [i,plate] of plates.entries()) {
      const mat = mats.get(plate);
      mat.origin.set(((i%cols)-(a%cols))*cellX, (Math.floor(a/cols)-Math.floor(i/cols))*cellY, 0);
      mat.node.updateMatrixWorld(true);
      for (const part of plate.parts) {
        const record = models.get(part);
        if (!record?.mesh) continue;
        const delta = mat.origin.clone().sub(record.placedAt);
        record.group.position.add(delta);
        record.placedAt.copy(mat.origin);
        record.mat = mat;
        record.plate = plate;
        record.group.updateMatrixWorld(true);
      }
    }
    if (currentPlate !== active && origins.has(active) && lastCount === plates.length) {
      const offset = origins.get(active);
      if (follow !== "plate") {
        camera.position.sub(offset);
        controls.target.sub(offset);
        controls.update();
      }
    }
    currentPlate = active;
    const size = cellX+","+cellY;
    if (lastCount !== plates.length || initialFit) {
      lastCount = plates.length;
      initialFit = true;
      follow = "all";
    } else if (size !== lastSize && follow) fit(follow);
    lastSize = size;
    canvas.dataset.plates = String(plates.length);
  }

  async function load(plate,part) {
    let record = models.get(part);
    if (record) return record.promise;
    record = {part,plate,source:part.source,poses:new Map()};
    models.set(part,record);
    record.promise = read(part).then(geometry => {
      if (!live || models.get(part) !== record || record.source !== part.source) { geometry.dispose(); return; }
      geometry.computeBoundingBox();
      if (geometry.boundingBox.isEmpty()) throw Error("Ingen geometri i modellen.");
      const c = geometry.boundingBox.getCenter(V());
      geometry.translate(-c.x,-c.y,-c.z);
      geometry.computeVertexNormals();
      geometry.computeBoundingSphere();
      const mesh = new T.Mesh(geometry,new T.MeshStandardMaterial({
        color:plate.setup?.primary?.color || "#ff6832", roughness:.65, metalness:.1
      }));
      const group = new T.Group(), mat = mats.get(plate);
      group.add(mesh);
      scene.add(group);
      Object.assign(record,{mesh,group,mat,placedAt:mat.origin.clone()});
      mesh.userData.partId = part.id;
      part.faceCount=geometry.attributes.position.count/3;
      if (part.geometry.edits?.length) {
        const ranges=part.structure?.flatMap(o=>o.ranges || []) || [];
        record.base=geometry.attributes.position.clone();
        record.normals=geometry.attributes.normal.clone();
        for (const {part:index,matrix} of part.geometry.edits) {
          const range=ranges.find(r=>r[0]===index);
          if (!range) throw Error("Projektet henviser til en ukendt del.");
          applyPartVertices(record,range[1],range[2],M().set(...matrix,0,0,0,1));
        }
        geometry.computeBoundingBox();
        geometry.computeBoundingSphere();
      }
      if (plate.setup?.mode==="paint" && part.paint) {
        const colors=[plate.setup.primary,...plate.setup.extras].map(r=>r.color);
        window.slicePaint.display(T,mesh,part.paint,colors);
      }
      place(record,part.geometry,part.rotation);
      return record;
    }).catch(error => {
      if (models.get(part) === record) dropModel(record);
      throw error;
    });
    return record.promise;
  }
  function activate() {
    p.modelGroup = focus()?.group || null;
    sub = null;
    selectionBox = null;
  }
  function arrangement(plate) {
    return plate.parts.map(part => ({part,size:bounds(models.get(part)).getSize(V())}));
  }
  function positionParts(plate) {
    for (const part of plate.parts) {
      const record = models.get(part);
      record.poses.clear();
      place(record,part.geometry,part.rotation);
    }
  }
  function colorModels(each) {
    for (const record of models.values()) {
      if (record.mesh && record.plate===currentPlate) each(record.mesh,record.part);
    }
  }

  // Fit projected corners including the outermost plates and tall parts.
  function fit(which = "all", direction = "angled") {
    const {active,tool} = project();
    if (!active || !mats.has(active)) return;
    if (["cut","split","paint"].includes(tool)) which="model";
    const width = canvas.clientWidth, height = canvas.clientHeight;
    if (width < 2 || height < 2) return;
    follow = which;
    const boundary = new T.Box3();
    const model=which==="model" && focus()?.mesh;
    if (model) boundary.union(bounds(focus(),sub?.ranges));
    else for (const [plate,mat] of mats) {
      if (which === "plate" && plate !== active) continue;
      const half = V(mat.width/2+6,mat.depth/2+6,0);
      boundary.expandByPoint(mat.origin.clone().sub(half));
      boundary.expandByPoint(mat.origin.clone().add(half));
      for (const part of plate.parts) {
        const record = models.get(part);
        if (record?.mesh) boundary.union(bounds(record));
      }
    }
    if (boundary.isEmpty()) return;
    const target = boundary.getCenter(V());
    if (!model) target.z *= .45;
    const named = !model && (which==="plate" ? active.name : project().plates.some(plate=>plate.name));
    const dir = (direction === "above" ? V(0,-.0001,1) :
      direction === "below" ? V(0,-.0001,-1) :
      which === "all" && mats.size>1 ? V(.16,-1,1.32) :
      named && width<720 ? V(.1,-1,.88) : V(.45,-1,1.3)).normalize();
    const right = V().crossVectors(camera.up,dir).normalize();
    const up = V().crossVectors(dir,right);
    const top = model || named ? Math.min(height*(model ? .65 : .4),Math.max(0,
      document.querySelector(".slice-stage-toolbar").getBoundingClientRect().bottom-canvas.getBoundingClientRect().top+(model ? 12 : 42)))
      : Math.min(height*.27, width < 720 ? 50 : 126);
    const bottom = Math.min(model || (named && width<720) ? 14 : 38,height*.1);
    const fy = Math.tan(rad(camera.fov)/2), fx = camera.aspect*fy;
    let dist = 1;
    for (const x of [boundary.min.x,boundary.max.x]) for (const y of [boundary.min.y,boundary.max.y])
      for (const z of [boundary.min.z,boundary.max.z]) {
        const v = V(x,y,z).sub(target);
        dist = Math.max(dist, v.dot(dir)+Math.max(
          Math.abs(v.dot(right))/(fx*.92),Math.abs(v.dot(up))/(fy*(1-(top+bottom)/height))));
      }
    controls.minDistance = 2;
    controls.maxDistance = Math.max(10000,dist*4);
    camera.far = Math.max(50000,dist*10);
    if (model || named || mats.size > 1) camera.setViewOffset(width,height,0,-(top-bottom)/2,width,height);
    else camera.clearViewOffset();
    camera.updateProjectionMatrix();
    controls.target.copy(target);
    camera.position.copy(target).addScaledVector(dir,dist*1.04);
    camera.lookAt(target);
    camera.updateMatrixWorld();
    controls.update();
    render();
  }
  function complete() {
    if (initialFit) {
      initialFit = false;
      fit("all");
    }
    selectBounds();
  }
  function resized() {
    if (follow && !initialFit) fit(follow);
    else if (camera.view?.enabled) {
      const w = canvas.clientWidth, h = canvas.clientHeight;
      if (w && h) camera.setViewOffset(w,h,0,-Math.min(h*.1,42),w,h);
    }
  }
  function projectPoint(point, width=canvas.clientWidth, height=canvas.clientHeight) {
    const v = point.clone().project(camera);
    return {x:(1+v.x)*width/2,y:(1-v.y)*height/2,z:v.z};
  }
  function selectBounds() {
    const record = focus();
    selectionBox = record?.mesh ? bounds(record, sub?.ranges) : null;
    if (selectionBox) selectBox.box.copy(selectionBox).expandByScalar(.35);
    if (project().tool==="scale") measure(selectionBox?.getSize(V()));
  }

  function selectFragment(key) {
    const record = focus();
    if (!key || !record?.mesh) { sub = null; selectBounds(); return; }
    const {part} = record, [kind,id] = key.split("-");
    const ranges = kind === "object" ? part.structure[+id]?.ranges :
      part.structure.flatMap(obj=>obj.ranges || []).filter(([n])=>n===+id);
    if (!ranges?.length) return;
    if (record.poses.has(key)) {
      sub = record.poses.get(key);
    } else {
      const box = bounds(record, ranges);
      const center = box.getCenter(V());
      const indices = new Set(ranges.map(([index])=>index));
      const initial = new Map((part.geometry.edits || []).filter(e=>indices.has(e.part)).map(e => [e.part,e.matrix]));
      const geometry = {x:round(center.x), y:round(center.y), z:round(box.min.z), sx:100, sy:100, sz:100};
      sub = {key, ranges, indices, center, initial, geometry, origin:{...geometry}, rotation:{x:0,y:0,z:0}};
    }
    fields(sub.geometry, sub.rotation);
    selectBounds();
  }
  function applyPartVertices(record, start, count, transform) {
    const {mesh}=record;
    const {position,normal}=mesh.geometry.attributes;
    const flipped=transform.determinant()<0;
    const v=V(),n=new T.Matrix3().getNormalMatrix(transform);
    const mirrored=mesh.userData.mirrored ||= new Uint8Array(position.count/3);
    mirrored.fill(Number(flipped),start,start+count);
    for (let i=start*3;i<(start+count)*3;i++) {
      const source=flipped ? i+2-2*(i%3) : i;
      v.fromBufferAttribute(record.base,source).applyMatrix4(transform);
      position.setXYZ(i,v.x,v.y,v.z);
      v.fromBufferAttribute(record.normals,source).applyNormalMatrix(n);
      normal.setXYZ(i,v.x,v.y,v.z);
    }
  }
  function transformFragment(record, g, r) {
    const {part,mesh} = record, geo = mesh.geometry;
    const pos = geo.attributes.position, normal = geo.attributes.normal;
    if (!record.base) {
      record.base = pos.clone();
      record.normals = normal.clone();
    }
    const {center,initial,origin,ranges} = sub;
    const pivot = center.clone().add(V(g.x-origin.x,g.y-origin.y,g.z-origin.z));
    const q = new T.Quaternion().setFromEuler(new T.Euler(rad(r.x),rad(r.y),rad(r.z),"ZYX"));
    const change = M().compose(pivot,q,V(g.sx/100,g.sy/100,g.sz/100)).multiply(M().makeTranslation(-center.x,-center.y,-center.z));
    const root = worldMatrix(record);
    // Fields mean centre X/Y and lowest Z for a whole object and for a
    // selected component. Rotating a component resting on the bed keeps
    // its base there. Reuse the correction during plain translation.
    const shape = [g.sx,g.sy,g.sz,r.x,r.y,r.z].join(",");
    if (sub.shape !== shape) {
      const box = new T.Box3();
      for (const range of ranges) {
        const before = initial.get(range[0]);
        const world = change.clone().multiply(root);
        if (before) world.multiply(M().set(...before,0,0,0,1));
        box.union(localBox(record.base,world,[range]));
      }
      const c = box.getCenter(V());
      sub.correction = V(g.x-c.x, g.y-c.y, g.z-box.min.z);
      sub.shape = shape;
    }
    const offset = sub.correction;
    change.premultiply(M().makeTranslation(offset.x,offset.y,offset.z));
    const local = root.clone().invert().multiply(change).multiply(root);
    // Keep the latest edits on siblings when a previously edited part is
    // selected again. An overlapping parent/child pose must be remeasured.
    const edits = new Map((part.geometry.edits || []).map(e=>[e.part,e.matrix]));
    for (const [key,pose] of record.poses) {
      if (key !== sub.key && pose.ranges.some(([i])=>sub.indices.has(i))) record.poses.delete(key);
    }
    record.poses.set(sub.key,sub);
    for (const [index,start,count] of ranges) {
      const before = initial.get(index);
      const transform = before ? local.clone().multiply(M().set(...before,0,0,0,1)) : local;
      edits.set(index,transform.clone().transpose().toArray().slice(0,12));
      applyPartVertices(record, start, count, transform);
    }
    part.geometry.edits = Array.from(edits, ([part,matrix])=>({part,matrix}));
    pos.needsUpdate = normal.needsUpdate = true;
    geo.computeBoundingBox();
    geo.computeBoundingSphere();
    record.bounds = null;
    sub.geometry = {...g};
    sub.rotation = {...r};
  }
  function apply(g,r) {
    const record = focus();
    if (!record?.mesh || record.group !== p.modelGroup || !Object.values(g).every(Number.isFinite)
        || ![g.sx,g.sy,g.sz].every(validScale)) return;
    const pose = sub || record.part;
    const changed = Object.keys(g).some(k=>g[k]!==pose.geometry[k]) || Object.keys(r).some(k=>r[k]!==pose.rotation[k]);
    if (sub) {
      if (changed) transformFragment(record,g,r);
    }
    else {
      const {geometry:old} = record.part;
      if (changed) record.poses.clear();
      Object.assign(old,g);
      record.part.rotation = {...r};
      place(record,g,r);
    }
    selectBounds();
  }
  function selectedPart(record, face) {
    const objects = record.part.structure;
    if (!objects || objects.length === 1 && objects[0].parts.length <= 1) return null;
    for (const obj of objects) for (const [index,start,count] of obj.ranges || [])
      if (start <= face && face < start+count) return "piece-"+index;
    return null;
  }

  // The paths sit above the rendered object. Both hit testing and drawing use
  // the same perspective projection, including the offset on small screens.
  function svgNode(name, props) {
    const element = document.createElementNS("http://www.w3.org/2000/svg",name);
    for (const [k,v] of Object.entries(props)) element.setAttribute(k,v);
    return element;
  }
  function makeHandles(mode) {
    svg.replaceChildren();
    handles = [];
    svg.dataset.tool = mode;
    if (!["rotate","move"].includes(mode)) return;
    for (const [i,axis] of [..."xyz"].entries()) {
      const g = svgNode("g",{"data-axis":axis, class:"dim-"+axis.toUpperCase()});
      const line = svgNode("path",{class:"gizmo-line"}), end = svgNode("path",{class:"gizmo-tip"});
      const hit = svgNode("path",{class:"gizmo-hit"});
      const tag = svgNode("text",{"text-anchor":"middle","dominant-baseline":"central"});
      tag.textContent = axis.toUpperCase();
      g.append(line,end,tag,hit);
      svg.append(g);
      const item = {axis,g,line,end,tag,hit, a:axes["yzx"[i]], b:axes["zxy"[i]]};
      handles.push(item);
      hit.addEventListener("pointerdown",e=>grab(e,item));
      hit.addEventListener("pointermove",drag);
      hit.addEventListener("pointerup",release);
      hit.addEventListener("pointercancel",cancel);
      hit.addEventListener("lostpointercapture",finish);
    }
  }
  const xy = u => u.x.toFixed(2)+","+u.y.toFixed(2);
  function labelPoint(plate,mat,w,h) {
    if (!plate.name) return projectPoint(mat.origin.clone().add(V(-mat.width/2+12,-mat.depth/2+12,1)),w,h);
    // Keep the text upright above the rear silhouette, even when orbiting.
    const center=projectPoint(mat.origin,w,h);
    let left=Infinity, right=-Infinity;
    for (const x of [-mat.width/2,mat.width/2]) for (const y of [-mat.depth/2,mat.depth/2]) {
      const corner=projectPoint(mat.origin.clone().add(V(x,y,0)),w,h);
      center.y=Math.min(center.y,corner.y);
      left=Math.min(left,corner.x);
      right=Math.max(right,corner.x);
    }
    center.y-=19;
    const available=mats.size===1 ? w-28 : Math.min(w-12,Math.max(60,(right-left)*.88));
    mat.label.style.maxWidth=Math.round(available)+"px";
    return center;
  }
  let liveSlice;
  function slicing(progress) {
    if (progress) {
      liveSlice ||= window.createLiveSlice(p, render);
      liveSlice.update(progress);
    } else if (liveSlice) {
      liveSlice.destroy();
      liveSlice=null;
      render();
    }
  }
  function draw() {
    if (!live || !canvas.clientWidth) return;
    const {tool,active} = project(), w = canvas.clientWidth, h = canvas.clientHeight;
    camera.updateMatrixWorld();
    if (canvas.dataset.tool==="support") {
      const label=document.getElementById("supportView");
      const z=camera.matrixWorld.elements[10];
      const view=z<-.08 ? "Set nedefra" : z>.08 ? "Set oppefra" : "Set fra siden";
      if (label.dataset.view!==view) {
        label.dataset.view=view;
        label.textContent=view;
      }
    }
    checkVolume(active);
    // Resolve visibility at draw time so late model/bed loads follow the current tool too.
    const isolate = ["cut","split","paint"].includes(tool);
    const showPlates = !isolate && camera.position.z >= (p.plateTopZ ?? 0);
    p.bedMesh.visible = showPlates && !p.plateGroup;
    if (p.plateGroup) p.plateGroup.visible = showPlates;
    for (const {group,mesh} of models.values()) {
      if (group) group.visible = !isolate || group===p.modelGroup;
      // Imported 3MF objects on one plate share a non-indexed mesh.
      const ranges=tool==="paint" && group===p.modelGroup ? sub?.ranges : null;
      if (mesh && (ranges || mesh.geometry.drawRange.count!==Infinity)) window.slicePaint.isolate(mesh,ranges);
    }
    liveSlice?.sync(models,active,bounds);
    for (const [plate,mat] of mats) {
      mat.node.visible = showPlates;
      if (!showPlates) { mat.label.hidden=true; continue; }
      const v = labelPoint(plate,mat,w,h);
      const hidden = Math.abs(v.z)>1 || v.x<0 || v.y<0 || v.x>w || v.y>h;
      mat.label.hidden = hidden;
      if (!hidden) mat.label.style.transform = `translate(${Math.round(v.x)}px,${Math.round(v.y)}px) translate(-50%,-50%)`;
    }
    const visible = !!selectionBox && !!active?.focus && !!p.modelGroup && !["view","paint","cut","split"].includes(tool);
    selectBox.visible = visible;
    const mode = visible ? tool : "";
    if (mode !== svg.dataset.tool) makeHandles(mode);
    if (!handles.length) return;
    const center = selectionBox.getCenter(V()), origin = projectPoint(center,w,h);
    svg.classList.toggle("hidden",Math.abs(origin.z)>1);
    const unit = camera.position.distanceTo(center)*2*Math.tan(rad(camera.fov)/2)/h;
    const mobile = w<650 || h<390;
    const radius = tool === "move" ? (mobile ? 58 : 78) :
      Math.max(mobile ? 46 : 68, Math.min(Math.min(w,h)*.32, selectionBox.getSize(V()).length()*.56/unit+14));
    const at = v=>projectPoint(v.clone().multiplyScalar(unit).add(center),w,h);
    const path = pts => "M"+pts.map(xy).join("L");
    for (const item of handles) {
      const {axis,a,b,line,end,hit,tag,g} = item;
      let d, target, points = [];
      if (tool === "move") {
        target = at(axes[axis].clone().multiplyScalar(radius));
        const dx = target.x-origin.x, dy = target.y-origin.y, len = Math.hypot(dx,dy);
        const vx = dx/(len || 1), vy = dy/(len || 1);
        // Keep the pivot itself free so a drag on a small object is an XY drag.
        const start = {x:origin.x+vx*13,y:origin.y+vy*13};
        g.setAttribute("visibility",len < 17 ? "hidden" : "visible");
        d = path([start,target]);
        end.setAttribute("d",path([target,{x:target.x-vx*13-vy*6,y:target.y-vy*13+vx*6},
          {x:target.x-vx*13+vy*6,y:target.y-vy*13-vx*6}])+"Z");
        target = {x:target.x+vx*12,y:target.y+vy*12};
      } else {
        for (let j=0; j<96; j++) {
          const t = j*Math.PI/48;
          points.push(at(a.clone().multiplyScalar(radius*Math.cos(t)).addScaledVector(b,radius*Math.sin(t))));
        }
        d = path(points)+"Z";
        target = points[({x:10,y:39,z:60})[axis]];
      }
      line.setAttribute("d", d);
      hit.setAttribute("d", d);
      tag.setAttribute("x",target.x);
      tag.setAttribute("y",target.y);
      item.points = points;
      item.center = center;
      item.unit = unit;
    }
  }

  function pointer(e) {
    const rect = canvas.getBoundingClientRect();
    const x = e.clientX-rect.left, y = e.clientY-rect.top;
    point.set(2*x/rect.width-1,1-2*y/rect.height);
    ray.setFromCamera(point,camera);
    return {x,y};
  }
  function base(e) {
    const record = focus();
    const pose = sub || record?.part;
    return {id:e.pointerId, target:e.currentTarget, x:e.clientX, y:e.clientY,
      g:{...pose?.geometry}, r:{...pose?.rotation}, record};
  }
  function seize(e,data) {
    e.stopImmediatePropagation();
    e.preventDefault();
    gesture = data;
    controls.enabled = false;
    canvas.classList.add("dragging");
    data.target.setPointerCapture(data.id);
  }
  function grab(e,item) {
    if (e.button !== 0 || !e.isPrimary || !project().editable || gesture) return;
    const pos = pointer(e), operation = project().tool, axis = item.axis;
    const data = {...base(e),item,axis};
    if (operation === "rotate") {
      data.points = item.points;
      data.angle = nearest(data.points,pos);
      data.delta = 0;
    } else {
      const o = projectPoint(item.center), b = projectPoint(item.center.clone().add(axes[axis]));
      const dx = b.x-o.x, dy = b.y-o.y, length2 = dx*dx+dy*dy;
      if (length2 < 1e-8) return;
      data.along = {x:dx/length2,y:dy/length2};
    }
    item.g.classList.add("engaged");
    seize(e,data);
  }
  function nearest(points, pos, last) {
    let best = Infinity, at = 0;
    for (const [i,a] of points.entries()) {
      const b = points[(i+1)%points.length], x = b.x-a.x, y = b.y-a.y;
      const t = Math.max(0,Math.min(1,((pos.x-a.x)*x+(pos.y-a.y)*y)/(x*x+y*y || 1)));
      const degrees = 360*(i+t)/points.length;
      const dist = (pos.x-a.x-x*t)**2 + (pos.y-a.y-y*t)**2;
      const proximity = last == null ? 0 : Math.abs((degrees-last+540)%360-180);
      const score = dist + proximity*proximity*.002;
      if (score < best) { best=score; at=degrees; }
    }
    return at;
  }
  function down(e) {
    const {tool,editable,active} = project();
    if (!e.isPrimary) { if (gesture?.pick) gesture = null; return; }
    if (gesture || e.button !== 0 || !editable || ["paint","cut","split"].includes(tool)) return;
    pointer(e);
    const candidates = [...models.values()].filter(r=>r.mesh);
    const match = ray.intersectObjects(candidates.map(r=>r.mesh),false)[0];
    const record = match && candidates.find(r=>r.mesh === match.object);
    const key = record ? selectedPart(record,match.faceIndex) : null;
    const onSelection = record && focus() === record && (!sub ||
      sub.ranges.some(([,start,count])=>match.faceIndex>=start && match.faceIndex<start+count));
    if (tool === "move" && onSelection) {
      const plane = new T.Plane(axes.z,-match.point.z);
      const origin = ray.ray.intersectPlane(plane,V());
      if (origin) return seize(e,{...base(e),key,plane,origin});
    }
    let plate = record?.plate;
    if (!record) {
      const plane = ray.ray.intersectPlane(new T.Plane(axes.z,0),V());
      if (plane) for (const [candidate,mat] of mats) {
        if (Math.abs(plane.x-mat.origin.x)<=mat.width/2 && Math.abs(plane.y-mat.origin.y)<=mat.depth/2) plate=candidate;
      }
    }
    // Leave OrbitControls in charge until a small, completed click is known.
    gesture = {...base(e), pick:true, match:record, plate, key, active};
  }
  function drag(e) {
    const d = gesture;
    if (!d || d.id !== e.pointerId) return;
    const dx=e.clientX-d.x, dy=e.clientY-d.y;
    if (!d.pick) e.stopImmediatePropagation();
    if (!d.moved && Math.hypot(dx,dy)<(d.pick || d.plane ? 4 : 1)) return;
    d.moved = true;
    if (d.pick) { follow = null; return; }
    if (d.record !== focus() || !project().editable) return finish(e);
    const pos = pointer(e);
    if (d.plane) {
      const point = ray.ray.intersectPlane(d.plane,V());
      if (!point) return;
      const delta = point.sub(d.origin);
      move({...d.g,x:round(d.g.x+delta.x),y:round(d.g.y+delta.y)});
    } else if (d.along) {
      const value = (d.g[d.axis] || 0)+dx*d.along.x+dy*d.along.y;
      move({...d.g,[d.axis]:round(d.axis==="z" ? Math.max(0,value) : value)});
    } else {
      const next = nearest(d.points,pos,d.angle);
      d.delta += (next-d.angle+540)%360-180;
      d.angle = next;
      const angle = Math.round(d.r[d.axis]+d.delta);
      rotate({...d.r,[d.axis]:((angle+180)%360+360)%360-180});
    }
    changed();
  }
  function finish(e) {
    if (!gesture || gesture.id !== e.pointerId) return;
    const data = gesture;
    gesture = null;
    data.item?.g.classList.remove("engaged");
    controls.enabled = true;
    canvas.classList.remove("dragging");
    if (data.target.hasPointerCapture(e.pointerId) && !data.pick) data.target.releasePointerCapture(e.pointerId);
  }
  function cancel(e) {
    if (gesture?.id === e.pointerId) finish(e);
  }
  function release(e) {
    const data = gesture;
    if (!data || data.id !== e.pointerId) return;
    if (!data.pick) e.stopImmediatePropagation();
    finish(e);
    if (data.moved || data.item || Math.hypot(e.clientX-data.x,e.clientY-data.y)>=4) return;
    if (data.pick && data.match) choose(data.match.plate,data.match.part,data.key);
    else if (data.plane && data.key && data.key !== sub?.key) choose(data.record.plate,data.record.part,data.key);
    else if (data.pick && data.plate && data.active !== data.plate) changePlate(data.plate);
  }
  for (const [event,callback] of Object.entries({pointerdown:down,pointermove:drag,pointerup:release,
    pointercancel:cancel,lostpointercapture:finish,wheel:()=>{follow=null;}})) {
    canvas.addEventListener(event,callback,{capture:true,signal:listeners.signal});
  }
  // Changing a connector mode can add several rows below the toolbar.
  // Leave the camera alone after the user has orbited or zoomed the model.
  const toolbar = canvas.closest(".slice-studio-stage")?.querySelector(".slice-stage-toolbar");
  const toolResize = toolbar && typeof ResizeObserver!=="undefined" ? new ResizeObserver(()=>{
    if (live && follow==="model" && ["cut","split"].includes(project().tool)) fit("model");
  }) : null;
  toolResize?.observe(toolbar);
  function destroy() {
    live = false;
    liveSlice?.destroy();
    warning.hidden = true;
    toolResize?.disconnect();
    listeners.abort();
    svg.replaceChildren();
    delete svg.dataset.tool;
    labels.replaceChildren();
    for (const record of models.values()) dropModel(record);
    for (const mat of mats.values()) dropMat(mat);
    scene.remove(selectBox);
    selectBox.dispose();
    p.modelGroup = null;
  }
  return {slicing,layout,load,activate,arrangement,positionParts,colorModels,complete,fit,resized,draw,apply,
    selectFragment,selectBounds,destroy,bounds:()=>bounds(),get fragment(){return sub?.key || null;},get ranges(){return sub?.ranges;}};
};
