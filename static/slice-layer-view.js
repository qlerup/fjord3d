/* Instanced extrusions in physical coordinates. Each corner has a round
   endcap, each profile a flat crown and rounded shoulders. All resolutions
   use the same path count, dimensions and contact points. */
(() => {
  "use strict";

  function section(T, half, bands) {
    // A unit capsule around a line. Encode which end of the line to use in
    // position.x, its radial direction in yz and the profile arc in normal.
    const pos = [], slope = [], indices = [], ring = 2*(half+1);
    for (let k=0;k<=bands;k++) {
      const t = Math.PI*(k/bands-.5);
      for (const end of [1,0]) {
        for (let i=0;i<=half;i++) {
          const theta = Math.PI*(i/half+.5-end);
          pos.push(end,Math.cos(theta),Math.sin(theta));
          slope.push(Math.cos(t),Math.sin(t),0);
        }
      }
      if (k) for (let i=0;i<ring;i++) {
        const a = (k-1)*ring+i, b = (k-1)*ring+(i+1)%ring;
        indices.push(a,b,b+ring,a,b+ring,a+ring);
      }
    }
    const last = ring*bands;
    for (let i=1;i<ring-1;i++) indices.push(0,i+1,i,last,last+i,last+i+1);
    const profile = new T.BufferGeometry();
    profile.setAttribute("position",new T.Float32BufferAttribute(pos,3));
    profile.setAttribute("normal",new T.Float32BufferAttribute(slope,3));
    profile.setIndex(indices);
    return profile;
  }

  const vertexShader = `
    attribute vec4 endpoints;
    attribute vec4 bead;
    attribute vec4 motion;
    varying vec4 speedProfile;
    varying float along;
    uniform vec3 filament[64];
    uniform vec3 feature[16];
    uniform float ceiling;
    uniform bool byTool;
    varying vec3 pigment;
    varying vec3 surface;
    void main() {
      vec2 u = normalize(endpoints.zw-endpoints.xy);
      vec2 r = u*position.y + vec2(-u.y,u.x)*position.z;
      float w = bead.x*.5, h = bead.y*.5;
      float radius = min(w,h);
      vec2 xy = mix(endpoints.xy,endpoints.zw,position.x);
      xy += r*(w-radius + radius*normal.x);
      vec2 axis = endpoints.zw-endpoints.xy;
      along = dot(xy-endpoints.xy,axis)/max(dot(axis,axis),1.e-12);
      speedProfile = motion;
      vec3 pos = vec3(xy,bead.z + h*(normal.y-1.));
      surface = vec3(r*normal.x,normal.y*max(radius/h,0.01));
      int index = int(bead.w);
      pigment = byTool ? filament[index % 64] : feature[(index/64) % 16];
      // Depth cue for sparse infill above an otherwise identical colour.
      float depth = max(0.,ceiling-bead.z);
      pigment *= 1.-.55*(1.-exp(-depth/1.6))*abs(viewMatrix[2].z);
      gl_Position = projectionMatrix * modelViewMatrix * vec4(pos,1.);
    }
  `;
  const fragmentShader = `
    uniform bool bySpeed;
    uniform bool estimate;
    uniform float scaleMax;
    uniform vec3 ramp[5];
    varying vec4 speedProfile;
    varying float along;
    vec3 speedColor() {
      if (speedProfile.x <= 0.) return vec3(.443,.518,.616);
      float t = clamp(along,0.,1.);
      float v2 = min(speedProfile.x,min(speedProfile.z + speedProfile.y*t,
                                        speedProfile.w + speedProfile.y*(1.-t)));
      if (!estimate) v2=speedProfile.x;
      float slot = clamp(4.*sqrt(max(v2,0.))/scaleMax,0.,4.);
      int i = min(int(slot),3);
      return mix(ramp[i],ramp[i+1],slot-float(i));
    }
    varying vec3 pigment;
    varying vec3 surface;
    void main() {
      vec3 n = normalize(surface);
      vec3 key = normalize(vec3(-.44,-.58,.85));
      vec3 fill = normalize(vec3(.8,.52,.52));
      vec3 view = vec3(viewMatrix[0].z,viewMatrix[1].z,viewMatrix[2].z);
      float shine = pow(max(dot(n,normalize(key+view)),0.),22.);
      float light = .51 + .49*max(dot(key,n),0.) + .18*max(dot(fill,n),0.);
      // Match the legend's sRGB interpolation, keeping only subtle relief.
      if (bySpeed) {
        gl_FragColor = vec4(speedColor()*(.90 + .10*light),1.);
        return;
      }
      gl_FragColor = vec4(max(pigment,vec3(.009))*light + vec3(.07*shine),1.);
      #include <colorspace_fragment>
    }
  `;

  function material(T, data, palette) {
    return new T.ShaderMaterial({
      vertexShader,fragmentShader,
      uniforms:{
        filament:{value:Array.from({length:64},(_,i)=>new T.Color(data.colors[i] || palette[1]))},
        feature:{value:palette.slice(1).map(hex=>new T.Color(hex))},
        bySpeed:{value:false}, estimate:{value:false}, scaleMax:{value:data.scaleMax},
        ramp:{value:data.speedColors.map(hex=>new T.Color(hex).convertLinearToSRGB())},
        byTool:{value:true}, ceiling:{value:0}
      }
    });
  }

  // Pack 12 floats per extrusion. Draw in bounded groups, top layers first,
  // so the depth buffer rejects hidden internal paths early. Changing the
  // layer slider only changes instance counts, never the path buffers.
  function pack(T, scene, data, resin, profiles) {
    const groups = [], batch = 4096;
    let shape, coords, motion, used=0, box;
    for (const layer of data.layers) {
      const {paths:p,z} = layer;
      for (let j=0;j<p.length;j+=data.stride) {
        if (!p[j+5]) continue;
        const i = used % batch;
        if (!i) {
          const count = Math.min(batch, data.extrusions-used);
          coords = new Float32Array(count*4);
          shape = new Float32Array(count*4);
          motion = new Float32Array(count*4);
          const rates = new T.InstancedBufferAttribute(motion,4);
          const ends = new T.InstancedBufferAttribute(coords,4);
          const dims = new T.InstancedBufferAttribute(shape,4);
          box = new T.Box3();
          const variants = profiles.map(base=>{
            const g = new T.InstancedBufferGeometry();
            g.setIndex(base.index);
            g.setAttribute("position",base.attributes.position);
            g.setAttribute("normal",base.attributes.normal);
            g.setAttribute("endpoints",ends);
            g.setAttribute("bead",dims);
            g.setAttribute("motion",rates);
            return g;
          });
          const mesh = new T.Mesh(variants[0],resin);
          mesh.renderOrder = -1-groups.length;
          scene.add(mesh);
          groups.push({mesh,variants,from:used,count,box});
        }
        const offset = i*4, radius = p[j+6]/2;
        coords[offset]=p[j]; coords[offset+1]=p[j+1];
        coords[offset+2]=p[j+2]; coords[offset+3]=p[j+3];
        shape[offset]=p[j+6]; shape[offset+1]=p[j+7];
        shape[offset+2]=z; shape[offset+3]=p[j+4]+64*(p[j+5]-1);
        for (let k=0;k<4;k++) motion[offset+k]=p[j+8+k];
        box.min.x = Math.min(box.min.x,p[j]-radius,p[j+2]-radius);
        box.min.y = Math.min(box.min.y,p[j+1]-radius,p[j+3]-radius);
        box.min.z = Math.min(box.min.z,z-p[j+7]);
        box.max.x = Math.max(box.max.x,p[j]+radius,p[j+2]+radius);
        box.max.y = Math.max(box.max.y,p[j+1]+radius,p[j+3]+radius);
        box.max.z = Math.max(box.max.z,z);
        used++;
      }
    }
    for (const {variants,box} of groups) {
      const sphere=box.getBoundingSphere(new T.Sphere());
      for (const g of variants) g.boundingSphere=sphere;
    }
    return groups;
  }

  function travel(T,scene,data,color) {
    const coords = new Float32Array((data.segments-data.extrusions)*6), ends = [];
    let n=0;
    for (const {paths:p,z} of data.layers) {
      for (let j=0;j<p.length;j+=data.stride) if (!p[j+5]) {
        coords[n++]=p[j]; coords[n++]=p[j+1]; coords[n++]=z+.01;
        coords[n++]=p[j+2]; coords[n++]=p[j+3]; coords[n++]=z+.01;
      }
      ends.push(n/3);
    }
    const geo = new T.BufferGeometry();
    geo.setAttribute("position",new T.BufferAttribute(coords,3));
    const lines = new T.LineSegments(geo,new T.LineBasicMaterial({color,transparent:true,opacity:.8,depthWrite:false}));
    scene.add(lines);
    return {lines,ends};
  }

  window.createLayerScene = function ({THREE:T,OrbitControls}, canvas, data, palette) {
    const scene=new T.Scene(), camera=new T.OrthographicCamera(-1,1,1,-1,.01,10000);
    const renderer=new T.WebGLRenderer({canvas,antialias:true,alpha:true});
    camera.up.set(0,0,1);
    const controls=new OrbitControls(camera,canvas);
    controls.zoomToCursor=true;
    controls.minZoom=.12;
    controls.maxZoom=300;
    const sx=data.maxX-data.minX, sy=data.maxY-data.minY;
    const height=data.layers.at(-1).z;
    const cx=(data.minX+data.maxX)/2, cy=(data.minY+data.maxY)/2;
    const span=Math.max(5,Math.hypot(sx,sy,height));
    const grid=new T.GridHelper(span*1.35,24,0x596778,0x3e495e);
    grid.rotation.x=Math.PI/2;
    grid.position.set(cx,cy,-.08);
    grid.material.transparent=true;
    grid.material.opacity=.35;
    grid.material.depthWrite=false;
    scene.add(grid);
    const profiles=[section(T,2,2),section(T,4,4),section(T,8,6)];
    const resin=material(T,data,palette);
    const groups=pack(T,scene,data,resin,profiles);
    let moves, index=data.layers.length-1, pending, disposed=false, interacting=false, settle;
    const frustum = new T.Frustum(), clip = new T.Matrix4();
    function render() {
      pending=null;
      if (disposed || canvas.classList.contains("hidden")) return;
      const end=data.layers[index].end;
      const pixelsPerMm=camera.zoom*canvas.width/(camera.right-camera.left);
      // Increase curvature resolution as the actual millimetres are enlarged.
      const detail=interacting ? 0 : pixelsPerMm>45 && end<100000 ? 2 :
        pixelsPerMm>9 && end<350000 ? 1 : 0;
      camera.updateMatrixWorld();
      frustum.setFromProjectionMatrix(clip.multiplyMatrices(camera.projectionMatrix,camera.matrixWorldInverse));
      for (const {mesh,variants,from,count,box} of groups) {
        mesh.visible=from<end && frustum.intersectsBox(box);
        if (!mesh.visible) continue;
        mesh.geometry=variants[detail];
        mesh.geometry.instanceCount=Math.min(count,end-from);
      }
      renderer.render(scene,camera);
    }
    function schedule() {
      if (!pending && !disposed) pending=requestAnimationFrame(render);
    }
    function interact() {
      // While orbiting, keep every path and use fewer faces on its curves.
      interacting=true;
      schedule();
      clearTimeout(settle);
      settle=setTimeout(()=>{interacting=false; schedule();},160);
    }
    function resize() {
      if (!canvas.clientWidth || !canvas.clientHeight) return;
      const ratio=Math.min(2,window.devicePixelRatio || 1,1600/Math.max(canvas.clientWidth,canvas.clientHeight));
      renderer.setSize(Math.round(canvas.clientWidth*ratio),Math.round(canvas.clientHeight*ratio),false);
      const aspect=canvas.clientWidth/canvas.clientHeight;
      const space=Math.min(.25,52/canvas.clientHeight);
      camera.right=span*.55*Math.max(1,aspect/(1-space));
      camera.top=span*.55*Math.max(1,1/aspect/(1-space));
      camera.setViewOffset(canvas.width,canvas.height,0,canvas.height*space/2,canvas.width,canvas.height);
      camera.left=-camera.right;
      camera.bottom=-camera.top;
      camera.far=Math.max(10000,span*12);
      camera.updateProjectionMatrix();
      schedule();
    }
    function reset(which="angled") {
      const dir = which==="above" ? [0,-.00001,1] : which==="side" ? [0,-1,0] : [.7,-1.3,1.15];
      camera.zoom=which==="above" ? span/Math.max(sx,sy,2) : which==="side" ? span/Math.max(sx,height,2) : 1;
      controls.target.set(cx,cy,height/2);
      camera.position.set(...dir).setLength(span*3).add(controls.target);
      camera.lookAt(controls.target);
      camera.updateProjectionMatrix();
      controls.update();
      clearTimeout(settle);
      interacting=false;
      schedule();
    }
    const observer=new ResizeObserver(resize);
    observer.observe(canvas);
    controls.addEventListener("change",interact);
    resize();
    reset();
    return {
      reset,
      draw(i,scheme,includeMoves,estimate) {
        if (index!==i) interact();
        index=i;
        resin.uniforms.byTool.value=scheme==="filament";
        resin.uniforms.estimate.value=estimate;
        resin.uniforms.bySpeed.value=scheme==="speed";
        resin.uniforms.ceiling.value=data.layers[index].z;
        if (includeMoves && !moves) moves=travel(T,scene,data,palette[0]);
        if (moves) {
          moves.lines.visible=includeMoves;
          moves.lines.geometry.setDrawRange(0,moves.ends[index]);
        }
        schedule();
      },
      dispose() {
        disposed=true;
        cancelAnimationFrame(pending);
        clearTimeout(settle);
        observer.disconnect();
        controls.dispose();
        for (const {variants} of groups) for (const geo of variants) geo.dispose();
        for (const profile of profiles) profile.dispose();
        resin.dispose();
        for (const item of [grid,moves?.lines]) {
          item?.material.dispose();
          item?.geometry.dispose();
        }
        renderer.dispose();
      }
    };
  };
})();
