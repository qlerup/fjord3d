/* Show only cuts returned by the solver. An invalid or pending request
   must never be confused with a printable arrangement. */
"use strict";
window.initSliceSplit = ({jobs,restoreTransform,preview,bounds,render,dispose,open,selected,input,problem,divide,splitContext,refresh}) => {
  const $=id=>document.getElementById(id);
  const card=$("splitCard"), canvas=$("slicePreviewCanvas");
  const fields=["splitX","splitY","splitZ"].map($);
  const plugs=$("splitPlugs"), analyze=$("splitAnalyze"), apply=$("splitApply");
  const connectorMode=()=>plugs.checked ? "dowel" : "none";
  const format=n=>Number(n.toFixed(2));
  const dimensions=size=>size.map(format).join(" × ")+" mm";
  let view,mesh,original,box,context,texture,uniforms,connectors,fragments,plan;
  let marked=-1, hoverFrame=0, down, stepIndex=0;
  let revision=0, job, pending=false;

  function surface() {
    const {THREE:T}=view;
    // Two rows for up to 2 * 512 - 1 nodes, including the leaves.
    const width=1024;
    texture=new T.DataTexture(new Float32Array(width*2*4),width,2,T.RGBAFormat,T.FloatType);
    texture.needsUpdate=true;
    uniforms={
      splitTree:{value:texture}, splitOrigin:{value:box.min}, splitSpan:{value:box.getSize(new T.Vector3())},
      splitGroups:{value:new T.Vector4(-1,-1,-1,-1)},
      splitReady:{value:false}, splitMark:{value:-1}
    };
    original=mesh.material;
    mesh.material=new T.MeshStandardMaterial({roughness:.72,metalness:.03});
    mesh.material.customProgramCacheKey=()=>"fjord-split-v4";
    mesh.material.onBeforeCompile=shader=>{
      Object.assign(shader.uniforms,uniforms);
      shader.vertexShader="varying vec3 splitPoint;\nuniform vec3 splitOrigin;\n"+shader.vertexShader.replace(
        "#include <project_vertex>",`#include <project_vertex>
        splitPoint=(modelMatrix*vec4(transformed,1.)).xyz-splitOrigin;`);
      shader.fragmentShader=`varying vec3 splitPoint;
        uniform highp sampler2D splitTree;
        uniform vec3 splitSpan;
        uniform vec4 splitGroups;
        uniform bool splitReady;
        uniform float splitMark;
      `+shader.fragmentShader.replace("#include <color_fragment>",`
        vec3 span=max(splitSpan,vec3(.00001));
        vec3 p=clamp(splitPoint,vec3(0.),span);
        vec3 dx=dFdx(splitPoint), dy=dFdy(splitPoint);
        float part=0., edge=1.e6;
        if (splitReady) {
          int node=0;
          for (int stepNo=0;stepNo<26;++stepNo) {
            vec4 row=texelFetch(splitTree,ivec2(node,0),0);
            if (row.x<0.) {part=row.y; break;}
            int axis=int(row.x);
            // A separator is in empty space between existing shells. It
            // chooses the correct branch without drawing a new seam.
            vec3 n=texelFetch(splitTree,ivec2(node,1),0).xyz;
            float distanceToCut=dot(p,n)-row.y;
            float pixel=max(abs(dot(dx,n))+abs(dot(dy,n)),.00001);
            if (axis!=3) edge=min(edge,abs(distanceToCut)/pixel);
            node=int(distanceToCut<0. ? row.z : row.w);
          }
        }
        vec3 tint=splitReady ? .47+.37*cos(vec3(.25,2.4,4.35)+part*2.399963) : vec3(.38,.47,.59);
        if (splitGroups.x>=0.) {
          float id=part+1.;
          bool hold=id>=splitGroups.x && id<=splitGroups.y;
          bool move=id>=splitGroups.z && id<=splitGroups.w;
          tint=hold ? vec3(.12,.52,.85) : move ? vec3(.99,.33,.09) : vec3(.10,.135,.18);
        }
        if (splitMark>=0.) tint=part==splitMark ? mix(tint,vec3(1.),.38) : tint*.65;
        vec3 seam=mix(vec3(.025,.034,.05),vec3(.98),smoothstep(.42,.95,edge));
        diffuseColor.rgb=mix(seam,tint,smoothstep(1.,1.7,edge));
      `);
    };
  }
  function clearOverlays() {
    for (const overlay of [connectors,fragments]) {
      if (!overlay) continue;
      view.scene.remove(overlay);
      dispose(overlay);
      overlay.dispose();
    }
    connectors=fragments=null;
    $("splitFragments").hidden=true;
    $("splitFragmentsAccept").checked=false;
  }
  function showFragments(omitted) {
    const {THREE:T}=view;
    // Keep even sub-millimetre chips visible on a full-size model.
    const minDiameter=Math.max(...uniforms.splitSpan.value.toArray())*.014;
    fragments=new T.InstancedMesh(new T.SphereGeometry(.5,12,8),
      new T.MeshBasicMaterial({color:0xe32c47,depthTest:false,depthWrite:false,transparent:true,opacity:.85}),omitted.length);
    const obj=new T.Object3D(), end=new T.Vector3();
    let largest=[];
    omitted.forEach(([low,high],i)=>{
      const size=high.map((v,k)=>v-low[k]);
      if (Math.max(...size)>Math.max(...largest)) largest=size;
      obj.position.fromArray(low).lerp(end.fromArray(high),.5).add(box.min);
      obj.scale.set(...size.map(v=>Math.max(v,minDiameter)));
      obj.updateMatrix();
      fragments.setMatrixAt(i,obj.matrix);
    });
    fragments.renderOrder=9;
    fragments.frustumCulled=false;
    view.scene.add(fragments);
    $("splitFragmentCount").textContent="Småstykker · "+omitted.length+" · Størst "+dimensions(largest);
    $("splitFragments").hidden=false;
  }
  function activeStep() {
    return $("splitSteps").open && plan?.assembly?.steps[stepIndex];
  }
  function showStep(requested=0) {
    if (!plan || !view || pending) return;
    const guide=plan.assembly;
    stepIndex=Math.max(0,Math.min(requested,guide.steps.length-1));
    const step=activeStep();
    uniforms.splitGroups.value.set(-1,-1,-1,-1);
    if (step) {
      const part=n=>String(n).padStart(3,"0");
      const label=([lo,hi])=>"Del "+part(lo)+(hi===lo ? "" : "–"+part(hi));
      uniforms.splitGroups.value.set(...step.a,...step.b);
      $("stepIndex").textContent="Trin "+(stepIndex+1)+" af "+guide.steps.length;
      $("stepPrev").disabled=stepIndex===0;
      $("stepNext").disabled=stepIndex===guide.steps.length-1;
      $("stepHold").textContent=label(step.a);
      $("stepMove").textContent=label(step.b);
      $("stepDirection").textContent=step.direction?.replaceAll("-","−") || "−"+"XYZ"[step.axis];
      $("stepMatches").replaceChildren(...step.matches.map(id=>{
        const pair=guide.pairs[id], tag=document.createElement("span");
        const number=document.createElement("b");
        number.textContent=pair.number;
        if (pair.label) number.className="engraved";
        tag.append(number,"Del "+pair.parts.map(part).join(" ↔ "));
        if (pair.label) {
          const height=document.createElement("small");
          height.textContent=pair.label.height.toLocaleString(document.documentElement.lang || "da")+" mm";
          tag.append(height);
        }
        return tag;
      }));
    }
    showConnectors();
  }
  $("stepPrev").onclick=()=>showStep(stepIndex-1);
  $("stepNext").onclick=()=>showStep(stepIndex+1);
  $("splitSteps").ontoggle=()=>{
    if (!plan || !view) return;
    unmark();
    showStep(stepIndex);
  };
  function showConnectors() {
    const all=plan?.joints || [];
    const step=activeStep();
    const joints=step ? step.matches.flatMap(id=>plan.assembly.pairs[id].joints.map(i=>all[i]))
      : marked<0 ? (all.length<=24 ? all : []) : all.filter(j=>j.parts.includes(marked+1));
    if (connectors) connectors.visible=false;
    if (joints.length && $("splitShow").checked) {
      const {THREE:T}=view;
      if (!connectors) {
        connectors=new T.InstancedMesh(new T.CylinderGeometry(.5,.5,1,24),
          new T.MeshBasicMaterial({color:0x173468,depthTest:false,depthWrite:false,transparent:true,opacity:.88}),all.length);
        connectors.renderOrder=8;
        connectors.frustumCulled=false;
        view.scene.add(connectors);
      }
      const base=new T.Vector3(0,1,0), axis=new T.Vector3(), obj=new T.Object3D();
      joints.forEach(({xyz,axis:k,normal,diameter,depth},i)=>{
        if (normal) axis.fromArray(normal);
        else axis.set(0,0,0).setComponent(k,1);
        obj.position.fromArray(xyz).add(box.min);
        obj.quaternion.setFromUnitVectors(base,axis);
        obj.scale.set(diameter,depth*2,diameter);
        obj.updateMatrix();
        connectors.setMatrixAt(i,obj.matrix);
      });
      connectors.count=joints.length;
      connectors.instanceMatrix.needsUpdate=true;
      connectors.visible=true;
    }
    render();
  }
  function mark(index) {
    if (!plan || marked===index) return;
    marked=uniforms.splitMark.value=index;
    $("splitHint").hidden=index<0;
    if (index>=0) {
      const plate=plan.layout[index][0];
      const number=plate===0 ? context.activePlate : context.otherPlates+1+plate;
      const nums=plan.assembly.pairs.filter(p=>p.label && p.parts.includes(index+1)).map(p=>p.number);
      $("splitHint").textContent="Del "+String(index+1).padStart(3,"0")+" · "+dimensions(plan.sizes[index])+" · Plade "+number+
        (nums.length ? " · Nr. "+nums.join(", ") : "");
    }
    showConnectors();
  }
  function inspect(e) {
    if (!plan || plan.count<2 || pending) return;
    cancelAnimationFrame(hoverFrame);
    hoverFrame=requestAnimationFrame(()=>{
      if (!plan || pending) return;
      const {THREE:T}=view, rect=canvas.getBoundingClientRect(), ray=new T.Raycaster();
      ray.setFromCamera({x:(e.clientX-rect.left)/rect.width*2-1,y:1-(e.clientY-rect.top)/rect.height*2},view.camera);
      const hit=ray.intersectObject(mesh,false)[0];
      if (!hit) return mark(-1);
      const xyz=hit.point.sub(box.min).toArray();
      let node=plan.nodes[0];
      while (node[0]!==-1) {
        const pos=node[0]>=3 ? xyz[0]*node[4]+xyz[1]*node[5]+xyz[2]*node[6] : xyz[node[0]];
        node=plan.nodes[pos<node[1] ? node[2] : node[3]];
      }
      mark(node[1]);
    });
  }
  function unmark() {
    cancelAnimationFrame(hoverFrame);
    mark(-1);
    $("splitHint").hidden=true;
    marked=-1;
  }
  canvas.addEventListener("pointermove",e=>{ if (!e.buttons && e.pointerType!=="touch") inspect(e); });
  canvas.addEventListener("pointerleave",e=>{ if (e.pointerType!=="touch") unmark(); });
  canvas.addEventListener("pointerdown",e=>{ if (view) {unmark(); down=[e.clientX,e.clientY];} },true);
  canvas.addEventListener("click",e=>{
    if (view && down && Math.hypot(e.clientX-down[0],e.clientY-down[1])<4) inspect(e);
    down=null;
  });
  function status(text,detail="",error=false,loading=false) {
    $("splitSummary").setAttribute("aria-busy",String(loading));
    $("splitStatus").textContent=text;
    $("splitStatus").classList.toggle("error",error);
    $("splitStats").textContent=detail;
  }
  function updateApply() {
    analyze.hidden=!!job || !!plan || pending;
    apply.hidden=!plan;
    apply.disabled=!!job || pending || !plan || plan.count<2 || (!!plan.missing.length && !$("splitAccept").checked) ||
      (!!plan.islands?.length && !$("splitSurfaceAccept").checked) ||
      (!!plan.omitted?.length && !$("splitFragmentsAccept").checked);
  }
  function validate(result) {
    // A resumed job may predate the connector choice or compulsory labels.
    if (result.mode!==connectorMode() || result.joints.some(j=>!plugs.checked || j.loose!==true)) {
      throw new Error("Indstillingerne er ændret. Start analysen igen.");
    }
    const assembly=result.assembly;
    if ($("splitEngrave").checked && (!assembly.engraved || assembly.unmarked?.length || assembly.pairs.some(p=>!p.label))) {
      throw new Error("Der blev ikke fundet plads til læsbare samlenumre på begge sider af alle samlinger. Prøv større dele, rotér modellen, eller slå indgravering fra.");
    }
  }
  function display(result) {
    const assembly=result.assembly;
    plan=result;
    stepIndex=0;
    $("splitSteps").hidden=!assembly.steps.length;
    $("splitStepCount").textContent=assembly.steps.length+" trin · "+assembly.pairs.length+" fladepar";
    $("splitSeparate").hidden=assembly.groups.length<=1;
    result.nodes.forEach((row,i)=>{
      texture.image.data.set(row.slice(0,4),4*i);
      if (row[0]>=0) {
        const n=row[0]>=3 ? row.slice(4) : [0,1,2].map(k=>Number(k===row[0]));
        texture.image.data.set(n,4*(texture.image.width+i));
      }
    });
    texture.needsUpdate=true;
    uniforms.splitReady.value=true;
    const qty=plan.joints.length;
    const plates=new Set(plan.layout.map(row=>row[0])).size;
    const summary=plan.count+" dele · "+plates+(plates===1 ? " plade" : " plader");
    if (plan.count===1) status("Modellen passer allerede inden for målene.","Vælg mindre mål for at opdele modellen.");
    else {
      status(summary);
      $("splitTip").hidden=false;
      if (qty) {
        const span=document.createElement("span");
        span.textContent=qty+" "+(qty===1 ? "løs plug" : "løse plugs");
        $("splitStats").append(span);
      }
    }
    if (plan.omitted?.length) showFragments(plan.omitted);
    showConnectors();
    if (plan.islands?.length) {
      $("splitSurface").hidden=false;
      $("splitSurfaceText").textContent="Fortsæt med løse stykker i del "+plan.islands.join(", ")+". De skal placeres enkeltvis.";
    }
    if (plan.missing.length) {
      $("splitWarning").hidden=false;
      $("splitMissing").textContent="For lidt plads til løse plugs · "+
        plan.missing.length+(plan.missing.length===1 ? " snitflade" : " snitflader");
      $("splitPairs").textContent=plan.missing.map(([a,b])=>a+" ↔ "+b).join(" · ");
    }
    updateApply();
  }
  function showWarnings() {
    if (!plan || document.activeElement?.type==="number") return;
    if (!plan.missing.length && !plan.islands?.length && !plan.omitted?.length) return;
    // On shorter phones the entire card scrolls instead of the fieldset.
    // Wait until the progress panel has given the final actions their space.
    const scroller=$("splitScroll");
    scroller.scrollTop=scroller.scrollHeight;
    card.scrollTop=card.scrollHeight;
  }
  function progress(data) {
    $("splitJob").hidden=false;
    const bar=$("splitProgress");
    if (data.percent) bar.value=data.percent;
    else bar.removeAttribute("value");
    $("splitPercent").textContent=data.percent ? data.percent+" %" : "";
    status(data.stage,data.peak_mb ? "Højeste RAM-forbrug · "+data.peak_mb+" MiB" : "",false,true);
  }
  async function send(body,id,saved=null) {
    const part=selected(), running=body.action==="divide";
    if (running) busy(true);
    progress({stage:saved?"Henter opgave…":"Starter beregning…"});
    const task=jobs.run(part,body,data=>{if (id===revision && view) progress(data);},saved);
    job=task;
    updateApply();
    let result;
    try {
      result=await task.done;
      if (revision!==id || !view || part!==selected()) return;
      jobs.forget(task);
      validate(result.plan);
      if (!running) display(result.plan);
    } catch (error) {
      if (view && revision===id) {
        status(error.message,"",true);
        plan=null;
        $("splitSteps").hidden=$("splitSeparate").hidden=true;
        uniforms.splitGroups.value.set(-1,-1,-1,-1);
        uniforms.splitReady.value=false;
        clearOverlays();
        render();
        updateApply();
      }
      return;
    } finally {
      if (job===task) {
        job=null;
        $("splitJob").hidden=true;
        if (running) busy(false);
        else {
          updateApply();
          showWarnings();
        }
      }
    }
    if (result && running && selected()===part && revision===id) {
      // Never replace a different plate with a stale layout after a reconnect.
      const now={...input(),...splitContext()};
      if (["draft","geometry","rotation","bed","occupied","otherModels","otherPlates","activePlate"].some(k=>JSON.stringify(now[k])!==JSON.stringify(body[k]))) {
        status("Pladen er ændret. Start en ny analyse for at placere delene.");
        return;
      }
      close();
      divide(result);
    }
  }
  $("splitStop").onclick=()=>jobs.stop(job);
  function params() {
    return {...input(),...context,size:fields.map(el=>el.valueAsNumber),mode:connectorMode(),
      engrave:$("splitEngrave").checked, guide:$("splitGuide").checked,reviewFragments:true,
      wall:$("splitWall").valueAsNumber,clearance:$("splitClearance").valueAsNumber,extra:$("splitExtra").valueAsNumber};
  }
  function change(saved=null,run=false) {
    if (!view || pending) return;
    const id=++revision, body=params();
    if (job) jobs.stop(job);
    job=null;
    $("splitJob").hidden=$("splitSurface").hidden=true;
    $("splitSurfaceAccept").checked=false;
    unmark();
    $("splitTip").hidden=true;
    plan=null;
    $("splitSteps").open=false;
    $("splitSteps").hidden=$("splitSeparate").hidden=true;
    uniforms.splitGroups.value.set(-1,-1,-1,-1);
    clearOverlays();
    analyze.disabled=$("splitWarning").hidden=true;
    $("splitAccept").checked=false;
    const pins=plugs.checked;
    $("splitVisibility").hidden=!pins;
    $("splitConnectors").hidden=!pins && !body.engrave;
    $("splitClearance").parentElement.hidden=$("splitExtra").parentElement.hidden=!pins;
    $("splitExplain").hidden=!pins;
    uniforms.splitReady.value=false;
    updateApply();
    const span=uniforms.splitSpan.value.toArray();
    const limit=body.size.map((n,i)=>Math.min(n,context.bed[i]));
    $("splitDimensions").textContent="Model · "+dimensions(span);
    if (saved?.id && saved.body.action==="divide") {
      // An export is always resumed by ID to avoid saving a second copy.
      render();
      send(saved.body,id,saved);
      return;
    }
    if (!body.size.every((n,i)=>n>=Number(fields[i].min) && n<=Number(fields[i].max))) {
      status("Angiv mål mellem 15 og 2000 mm.","",true);
      render();
      return;
    }
    if (limit.some((n,i)=>n!==body.size[i])) {
      $("splitDimensions").textContent+=" · Begrænset af printeren til "+dimensions(limit);
    }
    render();
    if (limit.some((n,i)=>n<Number(fields[i].min))) {
      status("Angiv mindst 15 mm på alle tre akser inden for printerens byggevolumen.","",true);
      return;
    }
    if (span.some((n,i)=>n<Number(fields[i].min)-0.00001)) {
      status("Modellen måler under 15 mm på mindst én akse. Rotér eller skalér modellen før opdeling.","",true);
      return;
    }
    if (((pins || body.engrave) && !(body.wall>=1 && body.wall<=10)) ||
        (pins && !(body.clearance>=0 && body.clearance<=5 && body.extra>=0 && body.extra<=5))) {
      status("Kontrollér samlingens mål. Væggen skal være mindst 1 mm.","",true);
      return;
    }
    analyze.disabled=false;
    if (saved?.id && ["draft","mode","geometry","rotation","occupied","bed","otherModels","otherPlates","activePlate","engraveNozzle"].every(
          k=>JSON.stringify(body[k])===JSON.stringify(saved.body[k]))) {
      // Only poll a job the user already started. Never submit work on open.
      send(saved.body,id,saved);
    } else {
      if (saved?.id) jobs.stopPreview(selected(),saved);
      if (run) send({...body,action:"preview"},id);
      else status("Klar til analyse");
    }
  }
  function close() {
    if (!view || pending) return;
    revision++;
    unmark();
    if (job) jobs.stop(job);
    job=plan=down=null;
    clearOverlays();
    texture.dispose();
    mesh.material.dispose();
    mesh.material=original;
    view=mesh=texture=uniforms=original=box=context=null;
    card.classList.add("hidden");
    refresh();
    render();
  }
  function start() {
    if (view) return close();
    const p=preview();
    const active=p?.modelGroup?.children.find(n=>n.isMesh);
    if (!active || canvas.hasAttribute("aria-busy") || !selected()) return problem("Indlæs en model før snittet.");
    if ($("sliceModalStartBtn").disabled) return problem("Vent til slicing er færdig.");
    const saved=jobs.remembered(selected(),"split");
    if (saved) restoreTransform(saved.body);
    if (open("split")===false) return;
    view=p;
    mesh=active;
    box=bounds(view);
    context=splitContext();
    surface();
    card.classList.remove("hidden","minimized");
    card.scrollTop=0;
    $("splitCollapse").textContent="Skjul felter";
    $("splitCollapse").setAttribute("aria-expanded","true");
    $("sliceModalStartBtn").disabled=true;
    $("splitGuide").checked=false;
    if (saved?.body?.size) {
      const o=saved.body;
      fields.forEach((f,i)=>{f.value=o.size[i];});
      plugs.checked=o.mode!=="none";
      $("splitEngrave").checked=o.engrave;
      $("splitGuide").checked=o.guide;
      $("splitWall").value=o.wall;
      $("splitClearance").value=o.clearance;
      $("splitExtra").value=o.extra;
    }
    change(saved);
    if (!matchMedia("(pointer:coarse)").matches) {
      fields[0].focus({preventScroll:true});
      fields[0].select();
    }
  }
  $("splitSettings").oninput=e=>{
    if (e.target===$("splitGuide")) return;
    if (e.target===$("splitShow")) return showConnectors();
    if (e.target===$("splitAccept") || e.target===$("splitSurfaceAccept") || e.target===$("splitFragmentsAccept")) return updateApply();
    change();
  };
  $("splitCollapse").onclick=()=>{
    const hide=card.classList.toggle("minimized");
    $("splitCollapse").textContent=hide ? "Vis felter" : "Skjul felter";
    $("splitCollapse").setAttribute("aria-expanded",String(!hide));
    view?.stage.fit("model");
  };
  analyze.onclick=()=>{
    if (view && !pending && !plan && !job && !analyze.disabled) change(null,true);
  };
  $("splitClose").onclick=$("splitCancel").onclick=close;
  function busy(value) {
    pending=value;
    $("splitSettings").disabled=$("splitCancel").disabled=$("splitClose").disabled=value;
    $("sliceModal").classList.toggle("cut-pending",value);
    updateApply();
  }
  apply.onclick=()=>{
    if (!view || pending || !plan || apply.disabled) return;
    unmark();
    send({...params(),action:"divide",signature:plan.signature,allowMissing:$("splitAccept").checked,
      acceptSurface:$("splitSurfaceAccept").checked,acceptFragments:$("splitFragmentsAccept").checked},++revision);
  };
  return {start,close,get active(){return !!view;},get pending(){return pending;}};
};
