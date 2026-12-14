/* The cutting plane lives in print coordinates, outside the transform gizmo.
   Only the backend produces and validates the printable solids. */
"use strict";
window.initSliceCut = ({api,uiIcon,preview,bounds,render,dispose,open,selected,input,problem,finish,capacity,refresh}) => {
  const $ = id=>document.getElementById(id);
  const tool=$("sliceToolCutBtn"), card=$("cutCard"), canvas=$("slicePreviewCanvas");
  const mode=$("cutMode"), position=$("cutOffset"), slider=$("cutRange"), axis=$("cutAxis");
  const axes={z:["x","y"],x:["y","z"],y:["x","z"]};
  const fixed=n=>Number(n.toFixed(2));
  let view=null, group, mesh, box, pins=[], plane, frame=0, down, pending=false, vertices;
  const get=id=>$(id).valueAsNumber;
  const options=()=>({
    axis:axis.value, offset:get("cutOffset"), mode:mode.value, keep:$("cutKeep").value,
    side:$("cutSide").value, shape:$("cutShape").value, depth:get("cutDepth"), diameter:get("cutDiameter"),
    clearance:get("cutClearance"), extra:get("cutExtra"), flat:$("cutFlat").checked, pins,
  });
  const status=text=>{ $("cutStatus").hidden=!text; $("cutStatus").textContent=text; };
  function reset() {
    cancelAnimationFrame(frame);
    if (group) {
      view.scene.remove(group);
      dispose(group);
      group=null;
    }
  }
  function close() {
    if (!view || pending) return;
    reset();
    mesh.material.clippingPlanes=null;
    mesh.material.side=view.THREE.FrontSide;
    mesh.material.needsUpdate=true;
    view.renderer.localClippingEnabled=false;
    if (view.otherParts) view.otherParts.visible=true;
    view=null;
    vertices=null;
    mesh=null;
    plane=null;
    tool.classList.remove("active");
    tool.setAttribute("aria-pressed","false");
    card.classList.add("hidden");
    $("sliceToolViewBtn").classList.add("active");
    $("sliceToolViewBtn").setAttribute("aria-pressed","true");
    refresh();
    render();
  }
  function drawPins() {
    const list=$("cutPins");
    list.replaceChildren();
    pins.forEach((point,i)=>{
      const row=document.createElement("div");
      row.className="cut-pin";
      row.append(String(i+1));
      axes[axis.value].forEach((a,j)=>{
        const field=document.createElement("input"), label=document.createElement("label");
        field.type="number";
        field.step="0.1";
        field.value=point[j];
        field.setAttribute("aria-label",a.toUpperCase()+" · "+(i+1));
        field.oninput=()=>{ point[j]=field.valueAsNumber; };
        label.append(a.toUpperCase(),field);
        row.append(label);
      });
      const remove=document.createElement("button");
      remove.type="button";
      remove.className="icon-btn";
      remove.innerHTML=uiIcon("x");
      remove.setAttribute("aria-label","Fjern samling "+(i+1));
      remove.onclick=()=>{ pins.splice(i,1); drawPins(); redraw(); };
      row.append(remove);
      list.append(row);
    });
    $("cutAdd").disabled=pins.length>=24;
  }
  function setAxis() {
    const extent=box.max[axis.value]-box.min[axis.value];
    position.max=slider.max=String(Math.floor((extent-.01)*100)/100);
    position.value=slider.value=String(fixed(extent/2));
    pins=[];
    drawPins();
    redraw();
  }
  function addPin(point) {
    if (pins.length>=24) return;
    pins.push(point);
    drawPins();
    redraw();
  }
  // Draw only the edges that intersect the plane. This shows hollow areas
  // and curved outlines without recomputing a boolean on every slider event.
  function outline(THREE,level,index) {
    const lines=[];
    const data=vertices.array;
    for (let i=0;i<data.length;i+=9) {
      const first=data[i+index]<level;
      if (first===(data[i+3+index]<level) && first===(data[i+6+index]<level)) continue;
      for (let j=0;j<9;j+=3) {
        const a=i+j,b=i+(j+3)%9;
        const lo=data[a+index],hi=data[b+index];
        if ((lo<level)===(hi<level)) continue;
        const f=(level-lo)/(hi-lo);
        for (let k=0;k<3;k++) lines.push(data[a+k]+(data[b+k]-data[a+k])*f);
      }
    }
    const geo=new THREE.BufferGeometry();
    geo.setAttribute("position",new THREE.Float32BufferAttribute(lines,3));
    const edges=new THREE.LineSegments(geo,new THREE.LineBasicMaterial({color:0xffffff,depthTest:false,transparent:true}));
    edges.renderOrder=6;
    group.add(edges);
  }
  function draw() {
    if (!view) return;
    reset();
    const o=options(), {THREE}=view;
    const c=box.getCenter(new THREE.Vector3()), size=box.getSize(new THREE.Vector3());
    const [u,v]=axes[o.axis];
    const level=box.min[o.axis]+o.offset;
    const valid=o.offset>=.01 && o.offset<=Number(position.max);
    const needsPin=o.mode!=="none";
    const params=[o.depth,o.diameter,o.clearance,o.extra];
    $("cutApply").disabled=pending || !valid || (needsPin && (!pins.length || pins.flat().some(n=>!Number.isFinite(n)) ||
      params.some(n=>!Number.isFinite(n)) || o.diameter<.5 || o.depth<.25 || o.extra<0 || o.clearance<0));
    $("cutConnections").hidden=!needsPin;
    $("cutPlugSide").hidden=o.mode!=="plug";
    $("cutSizes").textContent=valid ? "A · "+fixed(o.offset)+" mm    /    B · "+fixed(size[o.axis]-o.offset)+" mm" : "";
    $("cutFit").textContent=Number.isFinite(o.diameter+o.clearance+o.depth+o.extra)
      ? "Hul · "+fixed(o.diameter+o.clearance*2)+" × "+fixed(o.depth+o.extra)+" mm" : "";
    if (!valid) { status("Placér snittet inde i modellen."); plane=null; render(); return; }
    c[o.axis]=level;
    group=new THREE.Group();
    view.scene.add(group);
    plane=new THREE.Mesh(new THREE.PlaneGeometry(size[u]+16,size[v]+16),
      new THREE.MeshBasicMaterial({color:0x42c7e9,side:THREE.DoubleSide,transparent:true,opacity:.23,depthWrite:false}));
    plane.position.copy(c);
    if (o.axis==="x") plane.rotation.set(Math.PI/2,Math.PI/2,0);
    if (o.axis==="y") plane.rotation.x=Math.PI/2;
    const frame=new THREE.LineSegments(new THREE.EdgesGeometry(plane.geometry),new THREE.LineBasicMaterial({color:0x75e0ff}));
    plane.add(frame);
    group.add(plane);
    const normal=new THREE.Vector3();
    normal[o.axis]=view.camera.position[o.axis]>level ? -1 : 1;
    const clip=$("cutSection").checked;
    mesh.material.clippingPlanes=clip ? [new THREE.Plane().setFromNormalAndCoplanarPoint(normal,c)] : null;
    mesh.material.side=clip ? THREE.DoubleSide : THREE.FrontSide;
    mesh.material.needsUpdate=true;
    outline(THREE,level,"xyz".indexOf(o.axis));
    if (needsPin && !$("cutApply").disabled) {
      const r=o.diameter/2;
      for (const point of pins) {
        const length=o.mode==="plug" ? o.depth : 2*o.depth;
        const geometry=o.shape==="square" ? new THREE.BoxGeometry(2*r,2*r,length) :
          new THREE.CylinderGeometry(r,r,length,o.shape==="hex" ? 6 : 48).rotateX(Math.PI/2);
        if (o.shape==="hex") geometry.rotateZ(Math.PI/2).scale(2/Math.sqrt(3),2/Math.sqrt(3),1);
        const pin=new THREE.Mesh(geometry,new THREE.MeshStandardMaterial({color:0xfbd05c,depthTest:false,
          transparent:true,opacity:.92}));
        pin.quaternion.copy(plane.quaternion);
        pin.position.copy(c);
        pin.position[u]+=point[0];
        pin.position[v]+=point[1];
        if (o.mode==="plug") pin.position[o.axis]+=length/2*(o.side==="a"?1:-1);
        pin.renderOrder=7;
        group.add(pin);
      }
    }
    render();
  }
  function redraw() {
    if (!view || pending) return;
    status("");
    cancelAnimationFrame(frame);
    frame=requestAnimationFrame(draw);
  }
  function start() {
    if (view) return close();
    const p=preview();
    const activeMesh=p?.modelGroup?.children.find(n=>n.isMesh);
    if (!activeMesh || canvas.hasAttribute("aria-busy") || !selected()) return problem("Indlæs en model før snittet.");
    if ($("sliceModalStartBtn").disabled) return problem("Vent til slicing er færdig.");
    open();
    view=p;
    view.modelDropOffset=null;
    if (view.otherParts) view.otherParts.visible=false;
    view.renderer.localClippingEnabled=true;
    mesh=activeMesh;
    box=bounds(view);
    mesh.updateWorldMatrix(true,false);
    vertices=mesh.geometry.attributes.position.clone().applyMatrix4(mesh.matrixWorld);
    $("sliceToolViewBtn").classList.remove("active");
    $("sliceToolViewBtn").setAttribute("aria-pressed","false");
    tool.classList.add("active");
    tool.setAttribute("aria-pressed","true");
    card.classList.remove("hidden");
    $("objects-workspace").scrollTop=0;
    $("sliceModalStartBtn").disabled=true;
    mode.value="none";
    axis.value="z";
    setAxis();
    position.focus({preventScroll:true});
  }
  canvas.addEventListener("pointerdown",e=>{
    down=view && e.button===0 ? [e.clientX,e.clientY] : null;
  },true);
  canvas.addEventListener("click",e=>{
    if (!view || !plane || pending || mode.value==="none" || !down || Math.hypot(e.clientX-down[0],e.clientY-down[1])>4) return;
    const {THREE}=view, rect=canvas.getBoundingClientRect(), ray=new THREE.Raycaster();
    ray.setFromCamera({x:(e.clientX-rect.left)/rect.width*2-1,y:1-(e.clientY-rect.top)/rect.height*2},view.camera);
    const hit=ray.intersectObject(plane,false)[0];
    if (hit) addPin(axes[axis.value].map(a=>fixed(hit.point[a]-plane.position[a])));
  });
  $("cutSettings").oninput=e=>{
    if (e.target===axis) return setAxis();
    if (e.target===slider) position.value=slider.value;
    if (e.target===position) slider.value=position.value;
    redraw();
  };
  $("cutAdd").onclick=()=>addPin([pins.length*(get("cutDiameter")+2),0]);
  tool.onclick=start;
  $("cutClose").onclick=$("cutCancel").onclick=close;
  $("cutApply").onclick=async()=>{
    if (!view || pending) return;
    const part=selected(), o=options();
    if ((o.keep==="both"?2:1)+(o.mode==="dowel"?pins.length:0)>capacity()) {
      status("Flyt først nogle dele til en anden plade. Der er plads til 32 dele."); return;
    }
    pending=true;
    $("cutSettings").disabled=$("cutApply").disabled=$("cutCancel").disabled=$("cutClose").disabled=true;
    status("Skærer model…");
    const modal=$("sliceModal");
    modal.classList.add("cut-pending");
    let result;
    try {
      result=await api("/api/files/"+part.file.id+"/cut",{method:"POST",body:{...input(),...o}});
    } catch (error) {status(error.message);}
    finally {
      pending=false;
      modal.classList.remove("cut-pending");
      $("cutSettings").disabled=$("cutApply").disabled=$("cutCancel").disabled=$("cutClose").disabled=false;
    }
    if (result && selected()===part) { close(); finish(result,pins.length); }
  };
  return {close,get active(){return !!view;},get pending(){return pending;}};
};
