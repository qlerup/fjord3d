/* The cutting plane lives in print coordinates, outside the transform gizmo.
   Only the backend produces and validates the printable solids. */
"use strict";
window.initSliceCut = context => {
  const {api,uiIcon,preview,bounds,render,dispose,open,selected,input,problem,finish,capacity,refresh}=context;
  const split=window.initSliceSplit(context);
  const $ = id=>document.getElementById(id);
  const tool=$("sliceToolCutBtn"), card=$("cutCard"), canvas=$("slicePreviewCanvas");
  const mode=$("cutMode"), position=$("cutOffset"), slider=$("cutRange"), axis=$("cutAxis");
  const axes={z:["x","y"],x:["y","z"],y:["x","z"]};
  const fixed=n=>Number(n.toFixed(2));
  let view=null, group, mesh, box, pins=[], plane, frame=0, down, pending=false, vertices;
  let test, material, ghost, hoverFrame=0, pointer=null, depthEdited=false;
  const hint=$("cutHint");
  const get=id=>$(id).valueAsNumber;
  const options=()=>({
    axis:axis.value, offset:get("cutOffset"), mode:mode.value, keep:$("cutKeep").value,
    side:$("cutSide").value, shape:$("cutShape").value, depth:get("cutDepth"), diameter:get("cutDiameter"),
    wall:get("cutWall"), clearance:get("cutClearance"), extra:get("cutExtra"), flat:$("cutFlat").checked, pins,
  });
  function status(text,error=true) {
    $("cutStatus").hidden=!text;
    $("cutStatus").classList.toggle("error",error);
    $("cutStatus").textContent=text;
  }
  function warn(on) {
    const m=mesh.material;
    m.color.copy(material.color);
    m.emissive.copy(material.emissive);
    if (on) {
      m.color.setHex(0xf43230);
      m.emissive.setHex(0x9b0808);
    }
    canvas.classList.toggle("cut-invalid",on);
  }
  function clearHover() {
    cancelAnimationFrame(hoverFrame);
    pointer=null;
    if (ghost?.visible) {
      ghost.visible=false;
      warn(false);
      hint.hidden=true;
      render();
    }
  }
  function reset() {
    cancelAnimationFrame(frame);
    clearHover();
    ghost=null;
    if (group) {
      view.scene.remove(group);
      dispose(group);
      group=null;
    }
  }
  function close() {
    if (!view || pending) return;
    reset();
    mesh.material.dispose();
    mesh.material=material;
    test=material=down=null;
    view.renderer.localClippingEnabled=false;
    view=null;
    vertices=null;
    mesh=null;
    plane=null;
    card.classList.add("hidden");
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
    // A default 3 mm socket would break through a thin part. Only adjust
    // the initial suggestion, leaving any user-entered depth untouched.
    if (!depthEdited) {
      const room=Math.min(get("cutOffset"),extent-get("cutOffset"))-get("cutExtra")-get("cutWall");
      const depth=Math.floor((room+1e-6)*10)/10;
      $("cutDepth").value=depth>=.25 ? Math.min(Number($("cutDepth").defaultValue),depth) : .25;
    }
    pins=[];
    test=null;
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
  function pinMesh(o,translucent=false) {
    const {THREE}=view;
    const r=o.diameter/2;
    const length=o.mode==="plug" ? o.depth : 2*o.depth;
    const geometry=o.shape==="square" ? new THREE.BoxGeometry(2*r,2*r,length) :
      new THREE.CylinderGeometry(r,r,length,o.shape==="hex" ? 6 : 64).rotateX(Math.PI/2);
    if (o.shape==="hex") geometry.rotateZ(Math.PI/2).scale(2/Math.sqrt(3),2/Math.sqrt(3),1);
    const pin=new THREE.Mesh(geometry,new THREE.MeshStandardMaterial({color:0xfbd05c,
      depthTest:false,depthWrite:false,transparent:true,opacity:translucent ? .52 : .95}));
    pin.quaternion.copy(plane.quaternion);
    if (translucent) {
      const edge=new THREE.LineSegments(new THREE.EdgesGeometry(geometry,20),
        new THREE.LineBasicMaterial({depthTest:false,transparent:true,depthWrite:false}));
      edge.renderOrder=9;
      pin.add(edge);
      pin.visible=false;
    }
    pin.renderOrder=translucent ? 8 : 7;
    group.add(pin);
    return pin;
  }
  function place(pin,o,point) {
    const [u,v]=axes[o.axis];
    pin.position.copy(plane.position);
    pin.position[u]+=point[0];
    pin.position[v]+=point[1];
    if (o.mode==="plug") pin.position[o.axis]+=o.depth/2*(o.side==="a"?1:-1);
  }
  function reason(code,o) {
    if (code==="overlap") return "For tæt på en anden samling.";
    if (code==="position") return "Angiv begge koordinater.";
    return "Uden for modellen eller under "+o.wall+" mm væg.";
  }
  function inRange(id) {
    const field=$(id);
    return field.valueAsNumber>=Number(field.min) && field.valueAsNumber<=Number(field.max);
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
    const dimensions=["cutClearance","cutExtra","cutWall"].every(inRange);
    const printable=dimensions && inRange("cutDepth") && inRange("cutDiameter");
    $("cutApply").disabled=pending || !valid || (needsPin && (!pins.length || !printable));
    $("cutAuto").disabled=pending || !valid || (needsPin && !dimensions);
    $("cutAdd").disabled=pending || !valid || !printable || pins.length>=24;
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
    // The local Z axis points from A towards B on all three cut axes.
    if (o.axis==="x") plane.quaternion.setFromRotationMatrix(new THREE.Matrix4().makeBasis(
      new THREE.Vector3(0,1,0),new THREE.Vector3(0,0,1),new THREE.Vector3(1,0,0)));
    if (o.axis==="y") plane.rotation.set(-Math.PI/2,0,Math.PI);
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
    if (needsPin && printable) {
      test ||= window.sliceConnectorFit(vertices.array,box,o.axis);
      pins.forEach((point,i)=>{
        const error=test(point,o,i);
        $("cutPins").children[i].classList.toggle("invalid",!!error);
        if (error) {
          $("cutApply").disabled=true;
          status("Samling "+(i+1)+" · "+reason(error,o));
        }
        if (!point.every(Number.isFinite)) return;
        const pin=pinMesh(o);
        if (error) pin.material.color.setHex(0xee2211);
        place(pin,o,point);
      });
      if (pins.length<24) ghost=pinMesh(o,true);
    } else if (needsPin) {
      status("Kontrollér samlingens mål. Væggen skal være mindst 1 mm.");
    }
    render();
  }
  function redraw() {
    if (!view || pending) return;
    status("");
    $("cutApply").disabled=true;
    cancelAnimationFrame(frame);
    frame=requestAnimationFrame(draw);
  }
  function start() {
    if (view) return close();
    if (split.active) split.close();
    const p=preview();
    const activeMesh=p?.modelGroup?.children.find(n=>n.isMesh);
    if (!activeMesh || canvas.hasAttribute("aria-busy") || !selected()) return problem("Indlæs en model før snittet.");
    if ($("sliceModalStartBtn").disabled) return problem("Vent til slicing er færdig.");
    if (open("cut")===false) return;
    view=p;
    view.renderer.localClippingEnabled=true;
    mesh=activeMesh;
    material=mesh.material;
    mesh.material=material.clone();
    box=bounds(view);
    mesh.updateWorldMatrix(true,false);
    vertices=mesh.geometry.attributes.position.clone().applyMatrix4(mesh.matrixWorld);
    card.classList.remove("hidden");
    card.classList.remove("minimized");
    $("cutCollapse").textContent="Skjul felter";
    $("cutCollapse").setAttribute("aria-expanded","true");
    card.scrollTop=0;
    $("sliceModalStartBtn").disabled=true;
    mode.value="none";
    axis.value="z";
    depthEdited=false;
    setAxis();
    if (!matchMedia("(pointer:coarse)").matches) position.focus({preventScroll:true});
  }
  function hover(x,y) {
    if (!view || !plane || !ghost || pending || mode.value==="none") return;
    const {THREE}=view, rect=canvas.getBoundingClientRect(), ray=new THREE.Raycaster();
    ray.setFromCamera({x:(x-rect.left)/rect.width*2-1,y:1-(y-rect.top)/rect.height*2},view.camera);
    const hit=ray.intersectObject(plane,false)[0];
    if (!hit) {clearHover(); return;}
    const o=options();
    const point=axes[o.axis].map(a=>fixed(hit.point[a]-plane.position[a]));
    const error=test(point,o);
    place(ghost,o,point);
    ghost.visible=true;
    ghost.material.color.setHex(error ? 0xff241a : 0x21ffca);
    ghost.children[0].material.color.setHex(error ? 0xffb1ac : 0xbafff1);
    warn(!!error);
    const coords=point.map((n,i)=>axes[o.axis][i].toUpperCase()+" "+n).join(" · ")+" mm";
    hint.textContent=error ? reason(error,o) : coords;
    hint.classList.toggle("error",!!error);
    hint.hidden=false;
    render();
    if (!error) return point;
  }
  canvas.addEventListener("pointermove",e=>{
    if (!view || !ghost || pending) return;
    if (e.buttons) {clearHover(); return;}
    pointer=[e.clientX,e.clientY];
    cancelAnimationFrame(hoverFrame);
    hoverFrame=requestAnimationFrame(()=>{ if (pointer) hover(...pointer); });
  });
  for (const event of ["pointerleave","pointercancel","wheel"]) canvas.addEventListener(event,clearHover);
  canvas.addEventListener("pointerdown",e=>{
    down=view && e.button===0 ? [e.clientX,e.clientY] : null;
  },true);
  canvas.addEventListener("click",e=>{
    if (!view || !down || Math.hypot(e.clientX-down[0],e.clientY-down[1])>4) return;
    down=null;
    const point=hover(e.clientX,e.clientY);
    if (point) addPin(point);
  });
  $("cutSettings").oninput=e=>{
    if (e.target===$("cutDepth")) depthEdited=true;
    if (e.target===axis) return setAxis();
    if (e.target===slider) position.value=slider.value;
    if (e.target===position) slider.value=position.value;
    redraw();
  };
  $("cutAdd").onclick=()=>{
    const o=options();
    const step=fixed((o.diameter+2*(o.clearance+o.wall)+.5)*(o.shape==="hex" ? 2/Math.sqrt(3) : 1));
    const candidates=[[0,0]];
    for (let i=1;i<=pins.length+1;i++) {
      const d=fixed(step*i);
      candidates.push([d,0],[-d,0],[0,d],[0,-d]);
    }
    // A numeric row can still be edited on very thin or hollow models.
    addPin(candidates.find(p=>!test(p,o)) || [fixed(step*pins.length),0]);
  };
  tool.onclick=start;
  $("sliceToolSplitBtn").onclick=()=>{
    if (pending) return;
    if (view) close();
    split.start();
  };
  $("cutCollapse").onclick=()=>{
    const hide=card.classList.toggle("minimized");
    $("cutCollapse").textContent=hide ? "Vis felter" : "Skjul felter";
    $("cutCollapse").setAttribute("aria-expanded",String(!hide));
    view?.stage.fit("model");
  };
  $("cutClose").onclick=$("cutCancel").onclick=close;
  function busy(on) {
    clearHover();
    pending=on;
    $("cutSettings").disabled=$("cutApply").disabled=$("cutCancel").disabled=$("cutClose").disabled=on;
    $("sliceModal").classList.toggle("cut-pending",on);
  }
  async function submit(part,body,message) {
    // Automatic inspection and a manual cut share the same geometry worker.
    // A quick click on Apply must not race the check just started on load.
    if (context.jobs.checking) {
      status("Kontrollerer modellens overflade…",false);
      await context.jobs.checking;
    }
    if (!view || selected()!==part) return;
    status(message,false);
    return api("/api/files/"+part.file.id+"/cut",{method:"POST",body});
  }
  $("cutAuto").onclick=async()=>{
    if (!view || pending) return;
    if (mode.value==="none") {
      mode.value="plug";
      for (const id of ["cutClearance","cutExtra","cutWall"]) if (!inRange(id)) $(id).value=$(id).defaultValue;
    }
    const part=selected();
    busy(true);
    let response, failure;
    try {
      response=await submit(part,{...input(),...options(),action:"auto",pins:[]},"Analyserer snitfladen…");
    } catch (error) {failure=error.message;}
    finally {busy(false);}
    if (selected()!==part) return;
    if (response) {
      const suggestion=response.suggestion;
      pins=suggestion.pins;
      $("cutDiameter").value=suggestion.diameter;
      $("cutDepth").value=suggestion.depth;
      depthEdited=true;
      drawPins();
    }
    status("");
    draw();
    if (failure) status(failure);
    else if (!$("cutApply").disabled) status("Auto-plug · "+pins.length+" × Ø"+get("cutDiameter")+" mm · "+get("cutDepth")+" mm dyb",false);
    $("cutStatus").scrollIntoView({block:"nearest"});
  };
  $("cutApply").onclick=async()=>{
    if (!view || pending) return;
    const part=selected(), o=options();
    if ((o.keep==="both"?2:1)+(o.mode==="dowel"?pins.length:0)>capacity()) {
      status("Flyt først nogle dele til en anden plade. Der er plads til 32 dele."); return;
    }
    busy(true);
    let result;
    try {
      result=await submit(part,{...input(),...o},"Skærer model…");
    } catch (error) {status(error.message);}
    finally {busy(false);}
    if (result && selected()===part) { close(); finish(result,pins.length); }
  };
  return {close(){close(); split.close();},get active(){return !!view || split.active;},
    get pending(){return pending || split.pending;}};
};
