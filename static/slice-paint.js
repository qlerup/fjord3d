/* Keep the original STL face order for raycasting, undo, 3MF and slicing.
   A number covers one whole triangle. A string is a Studio paint_color tree. */
window.slicePaint = (() => {
  const edges = new WeakMap(), overlays = new WeakMap();
  const maxFaces = 250000, maxDetail = 2500000;
  const leaf = n => typeof n==="string" ? n : n<3 ? String(n*4) : (n-3).toString(16).toUpperCase()+"C";

  function unpack(value, visit=n=>n) {
    if (typeof value!=="string") return visit(value || 1);
    let at = value.length;
    const nibble=()=>parseInt(value[--at],16);
    function read(depth) {
      const node = nibble(), splits=node&3;
      if (at<0 || depth>10) throw Error("Ugyldig farvemaling.");
      if (!splits) return visit(node===12 ? 3+nibble() : node/4 || 1);
      const children = [];
      for (let n=splits;n>=0;n--) children[n]=read(depth+1);
      return {node,children};
    }
    return read(0);
  }
  function pack(tree) {
    if (typeof tree==="number") return tree;
    const colors = tree.children.map(pack);
    if (typeof colors[0]==="number" && colors.every(v=>v===colors[0])) return colors[0];
    return colors.map(leaf).join("")+tree.node.toString(16).toUpperCase();
  }
  function reflect(tree,order=[2,1,0]) {
    if (typeof tree==="number") return tree;
    if (tree.node!==3) throw Error("Denne importerede detaljemaling kan ikke spejles uden farvetab.");
    const middle=order.map((_,i)=>(order[(i+2)%3]+1)%3);
    return {node:3,children:[...order.map(i=>reflect(tree.children[i],order)),reflect(tree.children[3],middle)]};
  }
  function remap(paint, numbers) {
    const out={};
    for (const [i,v] of Object.entries(paint)) {
      const mapped=pack(unpack(v,n=>numbers[n] || 1));
      if (mapped!==1) out[i]=mapped;
    }
    return out;
  }

  // 1 = unmarked, 2 = normal, 3 = blocker, 4 = tree, 5 = stabilizer. Keep the two
  // enforcer states distinct even within one subdivided source triangle.
  function supportKinds(faces) {
    let normal=false, tree=false;
    for (const value of Object.values(faces || {})) {
      unpack(value,n=>{normal ||= n===2; tree ||= n===4; return n;});
      if (normal && tree) break;
    }
    return {normal,tree};
  }
  function restoreSupports(layer) {
    if (!layer) return {};
    if (!layer.typed && layer.type.startsWith("tree"))
      return remap(layer.faces,{1:1,2:4,3:3,5:5});
    return layer.faces;
  }

  // Compact a painting for the print job only. Unused palette entries stay in
  // the editor and project, and do not require a matching spool or a purge.
  function plan(parts, rows) {
    const used=new Set();
    for (const part of parts) {
      const values=Object.values(part.paint || {});
      if (!part.faceCount) throw Error("Vent på, at modellerne er indlæst.");
      if (values.length<part.faceCount) used.add(1);
      for (const v of values) {
        if (typeof v==="number") used.add(v);
        else unpack(v,n=>used.add(n));
      }
    }
    const numbers=[...used].sort((a,b)=>a-b);
    if (numbers.some(n=>!rows[n-1])) throw Error("En farve mangler i filamentlisten.");
    const lookup=Object.fromEntries(numbers.map((n,i)=>[n,i+1]));
    return {numbers,layers:parts.map(p=>remap(p.paint || {},lookup))};
  }
  function split(a,b,c,node=3) {
    const start=node>>2;
    if (start===1) [a,b,c]=[b,c,a];
    if (start===2) [a,b,c]=[c,a,b];
    const bc=b.clone().lerp(c,.5);
    if ((node&3)===1) return [[a,b,bc],[bc,c,a]];
    const ab=a.clone().lerp(b,.5),ca=c.clone().lerp(a,.5);
    if ((node&3)===2) return [[a,ab,ca],[ab,b,ca],[b,c,ca]];
    return [[a,ab,ca],[ab,b,bc],[bc,c,ca],[ab,bc,ca]];
  }

  // STL is a triangle soup. Weld identical coordinates, then join only edges
  // with two incident faces in the same 3MF volume. A shared point alone
  // must never let a bucket spill into the next object.
  function topology(position, structure) {
    const cached=edges.get(position);
    if (cached?.version===position.version) return cached.links;
    const count=position.count, xyz=position.array;
    const words=new Uint32Array(xyz.buffer,xyz.byteOffset,xyz.length);
    const ids=new Uint32Array(count),links=new Int32Array(count).fill(-1);
    const table=new Uint32Array(2**Math.ceil(Math.log2(count*1.6))),mask=table.length-1;
    const volumes=structure?.flatMap(o=>o.ranges || []) || [];
    const vertex=(i,k)=>xyz[3*i+k]===0 ? 0 : words[3*i+k];
    const next=i=>i%3===2 ? i-2 : i+1;
    function connect(begin,end) {
      const start=begin*3,stop=end*3;
      for (let i=start;i<stop;i++) {
        const h=Math.imul(vertex(i,0),73856093)^Math.imul(vertex(i,1),19349663)^Math.imul(vertex(i,2),83492791);
        let k=(h^(h>>>16)) & mask;
        while (table[k]>start) {
          const j=table[k]-1;
          if (xyz[3*i]===xyz[3*j] && xyz[3*i+1]===xyz[3*j+1] && xyz[3*i+2]===xyz[3*j+2]) break;
          k=(k+1)&mask;
        }
        if (table[k]<=start) table[k]=i+1;
        ids[i]=table[k]-1;
      }
    }
    if (volumes.length) for (const [,start,size] of volumes) connect(start,start+size);
    else connect(0,count/3);
    table.fill(0);
    for (let i=0;i<count;i++) {
      const a=ids[i], b=ids[next(i)];
      if (a===b) continue;
      let k=(Math.imul(Math.min(a,b),73856093)^Math.imul(Math.max(a,b),19349663)) & mask;
      for (;;k=(k+1)&mask) {
        if (!table[k]) { table[k]=i+1; break; }
        const j=table[k]-1,c=ids[j],d=ids[next(j)];
        if ((a!==c || b!==d) && (a!==d || b!==c)) continue;
        if (links[j]===-1) {links[j]=i; links[i]=j;}
        else if (links[j]>=0) {links[links[j]]=-2;links[j]=-2;}
        break;
      }
    }
    edges.set(position,{version:position.version,links});
    return links;
  }

  // project_mesh emits each object's volumes consecutively, in face order.
  // Keep the original indices for picking, saved paint and 3MF export.
  function span(ranges) {
    if (!ranges?.length) return [0,Infinity];
    const [,last,count]=ranges[ranges.length-1];
    return [ranges[0][1],last+count];
  }
  function isolate(mesh,ranges) {
    const [first,end]=span(ranges);
    const start=first*3, count=(end-first)*3;
    const {drawRange}=mesh.geometry;
    if (drawRange.start===start && drawRange.count===count) return;
    mesh.geometry.setDrawRange(start,count);
    overlays.get(mesh)?.sync();
  }

  function region(T,mesh,structure,paint,start,{mode,angle,protect},firstFace,end) {
    const {position,normal}=mesh.geometry.attributes;
    const links=topology(position,structure);
    const seed=paint[start] || 1, useColor=mode==="fill" || (mode==="smart" && protect);
    if (useColor && typeof seed==="string")
      throw Error("Tryk på en ensfarvet flade, eller slå farvegrænser fra.");
    const normals=new T.Matrix3().getNormalMatrix(mesh.matrixWorld);
    const n=new T.Vector3(),m=new T.Vector3();
    const read=(out,i)=>out.fromBufferAttribute(normal,i*3).applyMatrix3(normals).normalize();
    const first=read(new T.Vector3(),start);
    const threshold=Math.cos(angle*Math.PI/180)-1e-6;
    const seen=new Uint8Array(position.count/3), queue=new Uint32Array(position.count/3);
    seen[start]=1;
    queue[0]=start;
    let length=1;
    for (let i=0;i<length;i++) {
      const face=queue[i];
      if (mode==="smart") read(n,face);
      for (let k=face*3;k<face*3+3;k++) {
        const edge=links[k];
        if (edge<0) continue;
        const other=Math.floor(edge/3);
        if (other<firstFace || other>=end || seen[other] || (useColor && (paint[other] || 1)!==seed)) continue;
        if (mode==="plane" && first.dot(read(m,other))<.9999) continue;
        if (mode==="smart" && n.dot(read(m,other))<threshold) continue;
        seen[other]=1;
        queue[length++]=other;
      }
    }
    return queue.subarray(0,length);
  }

  // Walk only the front-facing patch under the pointer. A distance test alone
  // also reaches other shells and the far side of thin walls.
  function* brushFaces(T,mesh,structure,hit,origin,radius,first,end) {
    const {position,normal}=mesh.geometry.attributes;
    const links=topology(position,structure);
    const normals=new T.Matrix3().getNormalMatrix(mesh.matrixWorld);
    const edge=new T.Line3(), near=new T.Vector3(), facing=new T.Vector3();
    const seen=new Set([hit.faceIndex]), queue=[hit.faceIndex];
    for (let cursor=0;cursor<queue.length;cursor++) {
      const face=queue[cursor], start=face*3;
      yield start;
      for (let k=0;k<3;k++) {
        const other=Math.floor(links[start+k]/3);
        if (other<first || other>=end || seen.has(other)) continue;
        edge.start.fromBufferAttribute(position,start+k).applyMatrix4(mesh.matrixWorld);
        edge.end.fromBufferAttribute(position,start+(k+1)%3).applyMatrix4(mesh.matrixWorld);
        edge.closestPointToPoint(hit.point,true,near);
        if (near.distanceToSquared(hit.point)>radius*radius) continue;
        seen.add(other);
        facing.fromBufferAttribute(normal,other*3).applyMatrix3(normals);
        if (facing.dot(near.subVectors(origin,edge.start))>0) queue.push(other);
      }
    }
  }

  function dab(T, mesh, hit, ray, structure, values, {mode,radius,choice}, first, end) {
    const point=hit.point;
    const height=mode==="height", limit=radius*radius;
    const {position}=mesh.geometry.attributes;
    const near=new T.Vector3(),tri=new T.Triangle(), changes=new Map();
    const delta=height ? p=>Math.abs(p.z-point.z)*2<=radius : p=>p.distanceToSquared(point)<=limit;
    const minEdge=Math.min(.35,Math.max(.06,radius/8))**2;
    let budget=400000;
    function color(a,b,c,tree,depth) {
      if (tree===choice) return tree;
      if (height) {
        if (Math.min(a.z,b.z,c.z)>point.z+radius/2 || Math.max(a.z,b.z,c.z)<point.z-radius/2) return tree;
      } else {
        if (Math.min(a.x,b.x,c.x)>point.x+radius || Math.max(a.x,b.x,c.x)<point.x-radius ||
            Math.min(a.y,b.y,c.y)>point.y+radius || Math.max(a.y,b.y,c.y)<point.y-radius) return tree;
        tri.a=a; tri.b=b; tri.c=c;
        if (tri.closestPointToPoint(point,near).distanceToSquared(point)>limit) return tree;
      }
      if (delta(a) && delta(b) && delta(c)) return choice;
      if (--budget<0) throw Error("Vælg en mindre pensel, eller mal området med spanden.");
      const divided=typeof tree!=="number";
      if (depth>=10 || (!divided &&
          Math.max(a.distanceToSquared(b),b.distanceToSquared(c),c.distanceToSquared(a))<=minEdge)) {
        return delta(near.copy(a).add(b).add(c).multiplyScalar(1/3)) ? choice : tree;
      }
      const node=tree.node || 3;
      const children=split(a,b,c,node).map(([v,w,x],i)=>color(v,w,x,divided ? tree.children[i] : tree,depth+1));
      return {node,children};
    }
    const a=new T.Vector3(),b=new T.Vector3(),c=new T.Vector3();
    const faces=mode==="brush" ? brushFaces(T,mesh,structure,hit,ray.origin,radius,first,end)
      : (function*(){for (let i=first*3;i<end*3;i+=3) yield i;})();
    for (const i of faces) {
      const old=values[i/3] || 1;
      if (old===choice) continue;
      a.fromBufferAttribute(position,i).applyMatrix4(mesh.matrixWorld);
      b.fromBufferAttribute(position,i+1).applyMatrix4(mesh.matrixWorld);
      c.fromBufferAttribute(position,i+2).applyMatrix4(mesh.matrixWorld);
      // Quick rejection avoids decoding old brush strokes outside the dab.
      if (Math.abs(point.z-a.z)>radius && Math.abs(point.z-b.z)>radius && Math.abs(point.z-c.z)>radius &&
          (Math.min(a.z,b.z,c.z)>point.z || Math.max(a.z,b.z,c.z)<point.z)) continue;
      const mirrored=mesh.userData.mirrored?.[i/3];
      const input=unpack(old);
      const output=color(a,b,c,mirrored ? reflect(input) : input,0);
      const value=pack(mirrored ? reflect(output) : output);
      if (value!==old) changes.set(i/3,value);
    }
    return changes;
  }

  function apply(T, mesh, part, values, ray, settings, ranges) {
    const {choice,mode}=settings;
    const [first,limit]=span(ranges), end=Math.min(limit,mesh.geometry.attributes.position.count/3);
    let changes, faces;
    if (mode==="selection") {
      faces=(function*(){for (let i=first;i<end;i++) yield i;})();
    } else {
      const hit=ray.intersectObject(mesh,false)[0];
      if (!hit || hit.faceIndex<first || hit.faceIndex>=end) return false;
      if (["brush","sphere","height"].includes(mode))
        changes=dab(T,mesh,hit,ray.ray,part.structure,values,settings,first,end);
      else if (mode==="face") faces=[hit.faceIndex];
      else faces=region(T,mesh,part.structure,values,hit.faceIndex,settings,first,end);
    }
    const keys=Object.keys(values);
    let total=keys.length, detail=0;
    for (const key of keys) detail+=values[key].length || 0;
    if (!changes) {
      changes=new Map();
      for (const i of faces) if ((values[i] || 1)!==choice) changes.set(i,choice);
    }
    for (const [i,v] of changes) {
      total+=Number(v!==1)-Number(!!values[i]);
      detail+=(v.length || 0)-(values[i]?.length || 0);
      if (v.length>160000) throw Error("Der er for mange detaljer på denne trekant.");
    }
    if (total>maxFaces || detail>maxDetail) throw Error("For mange malede trekanter eller detaljer. Vælg et mindre område.");
    for (const [i,v] of changes) {
      if (v===1) delete values[i];
      else values[i]=v;
    }
    // Let a continuous stroke start on paint of the same colour without
    // stealing the gesture for orbit or committing an empty undo entry.
    if (!changes.size && (mode==="brush" || mode==="sphere")) return "hit";
    return !!changes.size;
  }

  // Keep the original triangles for raycasting and face IDs, but discard their
  // pixels wherever a subdivided triangle replaces them. Drawing both at the
  // same depth causes stippling on thin surfaces and at grazing angles.
  function display(T,mesh,values,colors,underside=null) {
    const {geometry,material}=mesh;
    const pos=geometry.attributes.position;
    const current=overlays.get(mesh)?.surface;
    if (current) {
      mesh.remove(current);
      current.geometry.dispose();
      current.material.dispose();
      overlays.delete(mesh);
    }
    const palette=colors.map(hex=>new T.Color(hex));
    const details=[];
    const down=underside && new T.Color(underside);
    const normal=new T.Vector3();
    const worldNormals=down && new T.Matrix3().getNormalMatrix(mesh.matrixWorld);
    function baseColor(i) {
      if (down && normal.fromBufferAttribute(geometry.attributes.normal,i).applyMatrix3(worldNormals).normalize().z < -.001)
        return down;
      return palette[0];
    }
    if (values) {
      if (geometry.attributes.color?.itemSize!==4)
        geometry.setAttribute("color",new T.BufferAttribute(new Float32Array(pos.count*4),4));
      const layer=geometry.attributes.color;
      for (let i=0;i<pos.count;i+=3) {
        const value=values[i/3] || 1;
        const col=(typeof value==="number" && value>1 && palette[value-1]) || baseColor(i);
        const detailed=typeof value==="string";
        if (detailed) details.push(i);
        for (let j=i;j<i+3;j++) layer.setXYZW(j,col.r,col.g,col.b,detailed ? 0 : 1);
      }
      layer.needsUpdate=true;
    }
    material.alphaTest=values ? .5 : 0;
    if (material.vertexColors!==!!values) {
      material.vertexColors=!!values;
      material.needsUpdate=true;
    }
    material.color.set(values ? 0xffffff : colors[0]);
    if (!details.length) return;
    let size=0;
    for (const i of details) unpack(values[i/3],()=>{size+=9;});
    const vertices=new Float32Array(size),rgb=new Float32Array(size);
    let at=0, base;
    function write(a,b,c,tree) {
      if (typeof tree==="number") {
        const color=tree===1 ? base : palette[tree-1] || base;
        for (const p of [a,b,c]) {
          p.toArray(vertices,at);
          color.toArray(rgb,at);
          at+=3;
        }
      } else {
        split(a,b,c,tree.node).forEach(([v,w,x],i)=>write(v,w,x,tree.children[i]));
      }
    }
    const v=i=>new T.Vector3().fromBufferAttribute(pos,i);
    const offsets=new Uint32Array(details.length+1);
    let index=0;
    for (const i of details) {
      offsets[index++]=at/3;
      base=baseColor(i);
      const tree=unpack(values[i/3]);
      write(v(i),v(i+1),v(i+2),mesh.userData.mirrored?.[i/3] ? reflect(tree) : tree);
    }
    offsets[index]=at/3;
    const detail=new T.BufferGeometry();
    detail.setAttribute("position",new T.BufferAttribute(vertices,3));
    detail.setAttribute("color",new T.BufferAttribute(rgb,3));
    detail.computeVertexNormals();
    const surface=new T.Mesh(detail,material.clone());
    surface.material.alphaTest=0;
    mesh.add(surface);
    // Each original triangle can expand to a different number of vertices.
    // Map both ends of the visible interval to the detailed surface.
    function offset(vertex) {
      let low=0,high=details.length;
      while (low<high) {
        const mid=(low+high)>>>1;
        if (details[mid]<vertex) low=mid+1;
        else high=mid;
      }
      return offsets[low];
    }
    function sync() {
      const {start,count}=geometry.drawRange, from=offset(start);
      detail.setDrawRange(from,offset(start+count)-from);
    }
    overlays.set(mesh,{surface,sync});
    sync();
  }
  return {apply,display,isolate,span,plan,remap,supportKinds,restoreSupports};
})();

window.bindSlicePaint = function ({canvas,preview,active,open,close,limit,add,change,setColor,undo,redo,clear,ready}) {
  const el=id=>document.getElementById(id);
  const tool=el("paintMode"), size=el("paintSize");
  const palette=el("paintPalette"), message=el("paintMessage"), slider=el("paintAngle");
  const whole=el("paintSelection"), tint=el("paintTint");
  let stroke,down,choice="";
  const report=text=>{ message.hidden=!text;message.textContent=text; };
  const radius=()=>Math.max(.1,Math.min(200,size.valueAsNumber || 3));
  const cursor=document.createElement("div");
  cursor.id="paintCursor";
  cursor.hidden=true;
  cursor.setAttribute("aria-hidden","true");
  canvas.after(cursor);
  let pointer, frame;
  function hideCursor() {
    pointer=null;
    cursor.hidden=true;
  }
  function refreshCursor() {
    if (!pointer || frame) return;
    frame=requestAnimationFrame(()=>{
      frame=null;
      cursor.hidden=true;
      if (!pointer || !active() || !ready() || !choice || !["brush","sphere"].includes(tool.value)) return;
      const p=preview(), mesh=p?.modelGroup?.children.find(n=>n.isMesh);
      if (!mesh) return;
      const rect=canvas.getBoundingClientRect();
      const x=pointer.clientX-rect.left, y=pointer.clientY-rect.top;
      if (x<0 || y<0 || x>=rect.width || y>=rect.height) return;
      const ray=new p.THREE.Raycaster();
      ray.setFromCamera({x:x*2/rect.width-1,y:1-y*2/rect.height},p.camera);
      const hit=ray.intersectObject(mesh,false)[0];
      if (!hit) return;
      // The projection's vertical scale converts the diameter at the hit depth to CSS pixels.
      const depth=-hit.point.applyMatrix4(p.camera.matrixWorldInverse).z;
      const diameter=radius()*rect.height*p.camera.projectionMatrix.elements[5]/depth;
      if (!(diameter>0)) return;
      cursor.style.width=cursor.style.height=diameter+"px";
      cursor.style.left=x+"px";
      cursor.style.top=y+"px";
      cursor.hidden=false;
    });
  }
  function trackPointer(e) {
    if (!active() || !["brush","sphere"].includes(tool.value)) return;
    pointer=e;
    refreshCursor();
  }
  canvas.addEventListener("pointermove",trackPointer,true);
  canvas.addEventListener("pointerdown",trackPointer,true);
  canvas.addEventListener("pointerleave",hideCursor);
  canvas.addEventListener("pointercancel",hideCursor);
  canvas.addEventListener("pointerup",e=>{if(e.pointerType==="touch") hideCursor();});
  size.addEventListener("input",refreshCursor);
  function updateTool() {
    hideCursor();
    const height=tool.value==="height";
    const sized=["brush","sphere","height"].includes(tool.value);
    el("paintAngleRow").hidden=tool.value!=="smart";
    el("paintSizeRow").hidden=!sized;
    el("paintSizeRow").querySelector("span").textContent=height?"Højde":"Radius";
    el("paintTip").textContent=height?"Tryk midt i båndet":tool.value==="sphere"?"Alle sider i kuglen":"Træk for at male";
    report("");
  }
  function status(back,forward) {
    el("paintBack").disabled=!back;
    el("paintForward").disabled=!forward;
  }
  function mark() {
    el("braceControls").hidden=!supportMode || choice!=="5";
    for (const b of palette.children) {
      const current=b.value===(choice || "1");
      b.setAttribute("aria-pressed",String(current));
      if (current) {
        cursor.style.color=b.dataset.color;
        tint.value=b.dataset.color;
      }
    }
  }
  let supportMode=false, savedChoice="", supportChoice="2";
  function render(rows, fragment, support=false) {
    if (support!==supportMode) {
      if (support) { savedChoice=choice; choice=supportChoice; }
      else { supportChoice=choice; choice=savedChoice; }
      supportMode=support;
    }
    el("supportControls").hidden=!support;
    el("paintPanel").classList.toggle("support-mode",support);
    palette.toggleAttribute("data-i18n-ignore",!support);
    palette.setAttribute("aria-label",support ? "Mal support" : "Filamentfarver");
    palette.replaceChildren();
    for (const [i,row] of rows.entries()) {
      const n=String(support ? row.value || 2 : i+1), short=support ? row.label : "F"+n;
      const name=support ? short : [short,row.profile.split(" @")[0],row.color.toUpperCase()].join(" · ");
      const b=document.createElement("button"),swatch=document.createElement("i");
      b.type="button";b.value=n;b.title=name;
      b.setAttribute("aria-label",name);
      b.dataset.color=row.color;
      swatch.style.backgroundColor=row.color;
      b.append(swatch,short);
      if (row.kind) b.dataset.kind=row.kind;
      b.onclick=()=>{
        choice=n;
        if (support && n==="5" && tool.value==="smart") {
          tool.value="brush";
          updateTool();
        }
        mark();
        report("");
      };
      palette.append(b);
    }
    if (rows.length<2) choice="";
    else if (![...palette.children].some(b=>b.value===choice)) choice="2";
    mark();
    whole.textContent=fragment?(fragment.startsWith("object-")?"Hele objektet":"Hele delen"):"Hele modellen";
    whole.disabled=tool.disabled=rows.length<2;
    el("paintAdd").disabled=rows.length>=limit();
    report(rows.length<2?"Tilføj et filament med + eller vælg en spole i opsætningen.":"");
  }
  function paint(e,first,selection=false) {
    if (!active() || !ready() || !choice) return false;
    const mode=selection?"selection":tool.value;
    const mm=radius();
    try {
      const updated=change(e,first,{mode,choice:Number(choice),angle:slider.valueAsNumber,
        radius:mm,protect:el("paintProtect").checked});
      if (updated) report("");
      return updated;
    } catch (problem) {
      report(problem.message);
      stroke=null;
      return false;
    }
  }
  slider.oninput=()=>{ el("paintDegrees").textContent=slider.value+"°"; };
  tool.onchange=updateTool;
  tint.oninput=()=>setColor(Number(choice || 1)-1,tint.value);
  el("sliceToolPaintBtn").onclick=open;
  el("paintFinish").onclick=close;
  el("paintBack").onclick=()=>{undo();report("");};
  el("paintForward").onclick=()=>{redo();report("");};
  el("paintClear").onclick=()=>{clear();report("");};
  el("paintAdd").onclick=()=>{
    add();
    open();
    choice=String(palette.children.length);
    mark();
    palette.scrollLeft=palette.scrollWidth;
  };
  whole.onclick=()=>paint(null,true,true);
  canvas.addEventListener("pointerdown",e=>{
    down=null;
    if (!active() || !ready() || e.button!==0 || !e.isPrimary || !choice) return;
    if (!["brush","sphere"].includes(tool.value)) {
      down={x:e.clientX,y:e.clientY,id:e.pointerId};
      return;
    }
    // A stroke on empty space should orbit, just like a drag with the bucket.
    const changed=paint(e,true);
    if (!changed) return;
    e.stopImmediatePropagation();
    canvas.setPointerCapture(e.pointerId);
    stroke={id:e.pointerId,x:e.clientX,y:e.clientY,recorded:changed===true};
  },true);
  canvas.addEventListener("pointermove",e=>{
    if (down && Math.hypot(e.clientX-down.x,e.clientY-down.y)>5) down=null;
    if (stroke?.id!==e.pointerId || !(e.buttons&1)) return;
    e.stopImmediatePropagation();
    const previous=stroke;
    const dx=e.clientX-previous.x,dy=e.clientY-previous.y;
    const steps=Math.min(8,Math.ceil(Math.hypot(dx,dy)/4));
    for (let i=1;i<=steps && stroke;i++) {
      const changed=paint({clientX:previous.x+dx*i/steps,clientY:previous.y+dy*i/steps},!stroke.recorded);
      if (stroke && changed===true) stroke.recorded=true;
    }
    if (stroke) {stroke.x=e.clientX;stroke.y=e.clientY;}
  },true);
  canvas.addEventListener("pointerup",e=>{
    if (down?.id===e.pointerId && Math.hypot(e.clientX-down.x,e.clientY-down.y)<5) paint(e,true);
    down=stroke=null;
  },true);
  canvas.addEventListener("pointercancel",()=>{down=stroke=null;});
  canvas.addEventListener("lostpointercapture",()=>{stroke=null;});
  document.addEventListener("keydown",e=>{
    if (!active() || !ready() || e.target.closest("input,select,textarea,[contenteditable],dialog")) return;
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase()==="z") {
      e.preventDefault();
      if (e.shiftKey) redo(); else undo();
    } else if (!e.metaKey && !e.ctrlKey && /^[1-9]$/.test(e.key) && Number(e.key)<=palette.children.length) {
      palette.children[Number(e.key)-1].click();
    }
  });
  updateTool();
  return {render,status,report,refreshCursor,hideCursor};
};
