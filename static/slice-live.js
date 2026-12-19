// Studio sends stage events before it writes coordinates. Only the later
// samples are toolpaths. The initial sweep is a section of the original mesh.
window.createLiveSlice = function(p, render) {
  const {THREE:T,scene} = p;
  const key = document.getElementById("liveSliceKey");
  const scan = document.getElementById("liveSliceScan");
  const paths = document.getElementById("liveSlicePaths");
  const tags = [...document.getElementById("liveSliceFeatures").children];
  const colors = ["#54dfff","#ffb33a","#76ef9b","#e89aff"].map((hex,i)=>{
    tags[i].style.setProperty("--path-color",hex);
    return new T.Color(hex);
  });
  const ghosts = new Map(), history = [];
  const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const band = {value:0}, tint = {value:colors[0]};
  const surface = new T.ShaderMaterial({
    transparent:true, depthWrite:false, uniforms:{band,tint},
    vertexShader:`varying float height; varying vec3 vView;
      void main(){
        vec4 world = modelMatrix * vec4(position,1.);
        height = world.z;
        vView = (viewMatrix * world).xyz;
        gl_Position = projectionMatrix * vec4(vView,1.);
      }`,
    fragmentShader:`varying float height; varying vec3 vView;
      uniform float band;
      uniform vec3 tint;
      void main(){
        float d = abs(height-band) / max(fwidth(height),.08);
        float edge = 1.-smoothstep(.5,2.,d);
        float glow = 1.-smoothstep(0.,14.,d);
        vec3 normal = normalize(cross(dFdx(vView), dFdy(vView)));
        float rim = pow(1.-abs(dot(normal,normalize(vView))),3.);
        gl_FragColor = vec4(mix(vec3(.48,.6,.78),tint,glow),min(.98,.09+.18*rim+.25*glow+.64*edge));
        #include <colorspace_fragment>
      }`
  });
  let frame=0, lastTime=0, lastSample, height=0, started=0;
  function release(mesh, ghost) {
    mesh.visible = ghost.userData.wasVisible;
    scene.remove(ghost);
    ghosts.delete(mesh);
  }
  function sync(models, active, bounds) {
    height=0;
    for (const [mesh,ghost] of ghosts) {
      if (!ghost.userData.record.group.parent || ghost.userData.record.plate!==active) release(mesh,ghost);
    }
    for (const record of models.values()) {
      const {mesh,group,plate}=record;
      if (!mesh || plate!==active) continue;
      let ghost=ghosts.get(mesh);
      if (!ghost) {
        ghost=new T.Mesh(mesh.geometry,surface);
        ghost.userData={record,wasVisible:mesh.visible};
        ghost.matrixAutoUpdate=false;
        ghosts.set(mesh,ghost);
        scene.add(ghost);
      }
      mesh.visible=false;
      ghost.visible=group.visible && ghost.userData.wasVisible;
      ghost.matrix.copy(group.matrixWorld);
      ghost.matrixWorldNeedsUpdate=true;
      height=Math.max(height,bounds(record).max.z);
    }
  }
  function discard(line) {
    scene.remove(line);
    line.geometry.dispose();
    line.material.dispose();
  }
  function sample({z,lines}) {
    if (!Number.isFinite(z) || !lines || lines.length>24576) return;
    if (lastSample?.z===z && lastSample.lines===lines) return;
    const bytes=Uint8Array.from(atob(lines),c=>c.charCodeAt(0));
    if (bytes.length%9) return;
    const view=new DataView(bytes.buffer), positions=[], rgb=[], features=new Set();
    for (let i=0;i<bytes.length;i+=9) {
      const index=bytes[i], color=colors[index];
      if (!color) continue;
      features.add(index);
      for (const j of [i+1,i+5]) {
        positions.push(view.getInt16(j,true)/50-p.bedWidthMm/2,
          view.getInt16(j+2,true)/50-p.bedDepthMm/2,z);
        rgb.push(color.r,color.g,color.b);
      }
    }
    if (!positions.length) return;
    if (lastSample?.z===z) discard(history.pop());
    if (lastSample?.z>z) while (history.length) discard(history.pop());
    if (history.length>=10) discard(history.shift());
    const geometry=new T.BufferGeometry();
    geometry.setAttribute("position",new T.Float32BufferAttribute(positions,3));
    geometry.setAttribute("color",new T.Float32BufferAttribute(rgb,3));
    const line=new T.LineSegments(geometry,new T.LineBasicMaterial({
      vertexColors:true,transparent:true,depthWrite:false,depthTest:false
    }));
    line.userData.features=features;
    line.renderOrder=10;
    history.push(line);
    scene.add(line);
    history.forEach((v,i)=>{v.material.opacity=Math.pow(.76,history.length-1-i);});
    tags.forEach((tag,i)=>{tag.hidden=!history.some(v=>v.userData.features.has(i));});
    document.getElementById("liveSliceZ").textContent="Z "+z+" mm";
    scan.hidden=true;
    paths.hidden=false;
    band.value=-1e6;
    lastSample={z,lines};
    started=performance.now();
  }
  function tick(now) {
    frame=0;
    if (now-lastTime>=40 || reduced) {
      lastTime=now;
      if (lastSample) {
        const geometry=history.at(-1).geometry;
        const fraction=reduced ? 1 : Math.max(0,Math.min(1,(now-started)/250));
        geometry.setDrawRange(0,2*Math.ceil(geometry.attributes.position.count*fraction/2));
      } else {
        band.value=height*(reduced ? .5 : (now%3800)/3800);
      }
      render();
    }
    if (!reduced && (!lastSample || lastTime-started<250)) frame=requestAnimationFrame(tick);
  }
  function update(progress) {
    key.hidden=false;
    if (progress?.preview) sample(progress.preview);
    else if (lastSample) {
      // A retry can restart the same job with a different temporary file.
      while (history.length) discard(history.pop());
      lastSample=null;
    }
    if (!lastSample) {
      const stage=progress?.stage || "";
      tint.value=colors[stage.includes("fyld") ? 1 : stage.includes("støtte") ? 2 : 0];
      scan.hidden=false;
      paths.hidden=true;
    }
    if (!frame && (!lastSample || lastTime-started<250)) frame=requestAnimationFrame(tick);
  }
  function destroy() {
    cancelAnimationFrame(frame);
    for (const [mesh,ghost] of ghosts) release(mesh,ghost);
    history.forEach(discard);
    surface.dispose();
    key.hidden=true;
  }
  return {sync,update,destroy};
};
