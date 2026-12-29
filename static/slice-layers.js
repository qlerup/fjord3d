// Read Studio's G-code in a worker. Stream the text so a large archive never
// needs both a decoded copy of the entire file and all the toolpaths in RAM.
"use strict";
function decoder() {
  const layers = [], features = ["Travel", "Print"], colors = [];
  const usedTools = new Set(), usedFeatures = new Set();
  let tool = 0, feature = 1, x = 0, y = 0, e = 0, xyzRelative = false, eRelative = false;
  let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
  // x0, y0, x1, y1, filament, feature, width and height in millimetres.
  // Each extrusion carries v_limit², 2*a*length, v_entry² and v_exit².
  // Distances are mm, time is in seconds. Keep arc subdivisions continuous.
  const stride = 12;
  let feed=0, factor=1, acceleration=0, jerkX=9, jerkY=9;
  let maxSpeed=0, missingSpeed=false, fixedSpeed=false;
  let prevX=0, prevY=0, interrupted=true;
  function motion(cmd) {
    const params={};
    for (const match of cmd.matchAll(/([SPXY])([-+]?[\d.]+)/g)) {
      const n=Number(match[2]);
      if (Number.isFinite(n) && n>=0) params[match[1]]=n;
    }
    if (cmd.startsWith("M204")) acceleration=params.P ?? params.S ?? acceleration;
    if (cmd.startsWith("M205")) {
      jerkX=params.X ?? jerkX;
      jerkY=params.Y ?? jerkY;
    }
    if (cmd.startsWith("M220") && params.S>0) factor=params.S/100;
  }
  function speeds() {
    // Limit acceleration in the forward pass, then propagate braking back
    // from the next corner. Travel and retractions break a continuous run.
    let available=0;
    for (let j=0;j<used;j+=stride) {
      const entry=paths[j+8] && !paths[j+9] ? paths[j+8] : Math.min(paths[j+10],available);
      paths[j+10]=entry;
      available=Math.min(paths[j+8],entry+paths[j+9]);
    }
    let next=0, peak=0, low=Infinity, high=0;
    for (let j=used-stride;j>=0;j-=stride) {
      const limit=paths[j+8], gain=paths[j+9];
      if (limit) { low=Math.min(low,limit); high=Math.max(high,limit); }
      const exit=gain ? Math.min(next,limit) : limit;
      const entry=Math.min(paths[j+10],exit+gain);
      paths[j+10]=entry;
      paths[j+11]=exit;
      next=entry;
      peak=Math.max(peak,Math.min(limit,(entry+exit+gain)/2));
    }
    const speed=Math.sqrt(peak);
    layer.feedMin=Number.isFinite(low) ? Math.sqrt(low) : 0;
    layer.feedMax=Math.sqrt(high);
    maxSpeed=Math.max(maxSpeed,layer.feedMax);
    return speed;
  }
  let layer, paths = new Float32Array(1024*stride), used = 0, segments = 0, extrusions = 0;
  let width = 0, height = .2, diameters = [], ratios = [], nozzles = [];
  let estimated = 0, fallback = 0, skip = false, ended = false;
  const dimension = (n, otherwise) => Number(n)>0 && Number(n)<=10 ? Number(n) : otherwise;
  const numbers = text => text.trim().split(/[,;]/).map(Number);
  function flush() {
    if (layer && used) {
      const z = layer.z ?? Number(((layers.at(-1)?.z || 0) + layer.step).toFixed(5));
      const speed=speeds();
      layers.push({z,speed,feedMin:layer.feedMin,feedMax:layer.feedMax,paths:paths.slice(0,used), end:extrusions});
    }
    used = 0;
    interrupted = true;
  }
  function line(nx, ny, w) {
    if (layer && (nx !== x || ny !== y)) {
      if (++segments > 4500000) throw new Error("For mange linjer til forhåndsvisning.");
      if (w) {
        minX = Math.min(x, nx, minX); minY = Math.min(y, ny, minY);
        maxX = Math.max(x, nx, maxX); maxY = Math.max(y, ny, maxY);
        usedTools.add(tool);
        usedFeatures.add(feature);
        extrusions++;
      }
      if (used === paths.length) {
        const larger = new Float32Array(used*2);
        larger.set(paths);
        paths = larger;
      }
      paths[used++] = x;
      paths[used++] = y;
      paths[used++] = nx;
      paths[used++] = ny;
      paths[used++] = tool;
      paths[used++] = w ? feature : 0;
      paths[used++] = w;
      paths[used++] = w ? height : 0;
      const speed=w ? feed*factor : 0;
      let entry=0, gain=0;
      if (w && !speed) missingSpeed=true;
      if (speed) {
        const length=Math.hypot(nx-x,ny-y), ux=(nx-x)/length, uy=(ny-y)/length;
        if (!acceleration) fixedSpeed=true;
        gain=2*acceleration*length;
        if (!interrupted) {
          const dx=Math.abs(ux-prevX), dy=Math.abs(uy-prevY);
          entry=Math.min(speed,dx ? jerkX/dx : Infinity,dy ? jerkY/dy : Infinity);
        }
        prevX=ux; prevY=uy;
      }
      interrupted=!speed;
      paths[used++] = speed*speed;
      paths[used++] = gain;
      paths[used++] = entry*entry;
      paths[used++] = 0;
    }
    x = nx; y = ny;
  }
  function bead(de, length) {
    if (!layer || skip || de <= 0 || !length || feature === 0) return 0;
    if (width) return width;
    // A flat central strip with two semicircular sides. Invert Studio's
    // area = h*(w-h) + pi*(h/2)^2. E already includes the flow multiplier.
    const d = dimension(diameters[tool] ?? diameters[0],1.75);
    const volume = de * Math.PI*d*d / (4 * dimension(ratios[tool] ?? ratios[0],1));
    const area = volume/length;
    const w = area/height + height*(1-Math.PI/4);
    if (w >= .01 && w <= 10) {
      estimated++;
      return w;
    }
    fallback++;
    return dimension(nozzles[tool] ?? nozzles[0],.4);
  }
  function comment(raw) {
    if (raw === "CHANGE_LAYER" || raw === "LAYER_CHANGE") {
      flush();
      layer = {z:null,step:height};
    } else if (raw === "MACHINE_END_GCODE_START" || raw === "EXECUTABLE_BLOCK_END") {
      ended = true;
    } else if (/^(?:WIPE_START|FLUSH_START|FilamentChangeGCodeStart)\b/.test(raw)) {
      skip = true;
    } else if (/^(?:WIPE_END|FLUSH_END|FilamentChangeGCodeEnd)\b/.test(raw)) {
      skip = false;
    } else if (raw.startsWith("filament_colour =")) {
      colors.splice(0,colors.length,...raw.split("=")[1].trim().split(/[;,]/).slice(0,64)
        .map(c=>/^#[0-9a-f]{6}/i.test(c.trim()) ? c.trim().slice(0,7) : "#56bfee"));
    } else if (raw.startsWith("filament_diameter =") || raw.startsWith("filament_diameter:")) {
      diameters = numbers(raw.split(/[:=]/)[1]);
    } else if (raw.startsWith("filament_flow_ratio =")) {
      ratios = numbers(raw.split("=")[1]);
    } else if (raw.startsWith("filament_diameter_map =") || (!nozzles.length && raw.startsWith("nozzle_diameter ="))) {
      nozzles = numbers(raw.split("=")[1]);
    } else if (layer && /^(?:Z_HEIGHT|Z):/.test(raw)) {
      const z = Number(raw.split(":")[1]);
      if (Number.isFinite(z) && z >= 0) {
        layer.z = z;
        if (!layer.explicit) height = layer.step = dimension(z-(layers.at(-1)?.z || 0),height);
      }
    } else if (/^(?:LAYER_HEIGHT|HEIGHT):/.test(raw)) {
      height = dimension(raw.split(":")[1],height);
      if (layer && !layer.explicit) {
        layer.step = height;
        layer.explicit = true;
      }
    } else if (/^(?:LINE_WIDTH|WIDTH):/.test(raw)) {
      width = dimension(raw.split(":")[1],0);
    } else if (/^(?:FEATURE|TYPE):/.test(raw)) {
      const name = raw.slice(raw.indexOf(":")+1).trim().slice(0,120) || "Print";
      if (!features.includes(name) && features.length < 512) features.push(name);
      feature = name === "Custom" ? 0 : Math.max(1,features.indexOf(name));
    }
  }
  function read(raw) {
    if (ended) return;
    raw = raw.trim();
    if (!raw) return;
    if (raw[0] === ";") return comment(raw.slice(1).trim());
    const cmd = raw.split(";",1)[0].trim();
    if (/^M(?:204|205|220)\b/.test(cmd)) return motion(cmd);
    if (/^(?:G4|M400)\b/.test(cmd)) interrupted=true;
    if (cmd === "G90" || cmd === "G91") xyzRelative = cmd === "G91";
    if (cmd === "M82" || cmd === "M83") eRelative = cmd === "M83";
    if (/^T\d+\b/.test(cmd)) {
      const next = parseInt(cmd.slice(1),10);
      if (next !== tool && next < 64) { tool = next; width = 0; interrupted=true; }
    }
    if (!/^G(?:[0123]|92)\s/.test(cmd)) return;
    const a = {};
    for (const m of cmd.matchAll(/([XYEIJRF])([-+]?(?:\d+\.?\d*|\.\d+))/g)) a[m[1]] = Number(m[2]);
    if (cmd.startsWith("G92")) {
      x = a.X ?? x; y = a.Y ?? y; e = a.E ?? e;
      return;
    }
    if (a.F>0 && Number.isFinite(a.F)) feed=a.F/60;
    const nx = a.X == null ? x : a.X + (xyzRelative ? x : 0);
    const ny = a.Y == null ? y : a.Y + (xyzRelative ? y : 0);
    const de = a.E == null ? 0 : a.E - (eRelative ? 0 : e);
    e += de;
    if (de<0) interrupted=true;
    if (!layer) { x = nx; y = ny; return; }
    const length = Math.hypot(nx-x,ny-y);
    if (/^G[23]\s/.test(cmd) && (a.I || a.J || a.R && length && length <= 2*Math.abs(a.R))) {
      const cw = cmd[1] === "2";
      let cx = x + (a.I || 0), cy = y + (a.J || 0);
      if (a.R && length && !a.I && !a.J) {
        const k = (cw ? -1 : 1)*Math.sign(a.R)*Math.sqrt(a.R*a.R-length*length/4)/length;
        cx = (x+nx)/2 - k*(ny-y); cy = (y+ny)/2 + k*(nx-x);
      }
      const start = Math.atan2(y-cy, x-cx), radius = Math.hypot(y-cy,x-cx);
      let angle = Math.atan2(ny-cy,nx-cx)-start;
      if (cw && angle >= 0) angle -= 2*Math.PI;
      if (!cw && angle <= 0) angle += 2*Math.PI;
      const w = bead(de,Math.abs(angle)*radius);
      // Bound the deviation from the arc, even for small round holes. The
      // volume belongs to the entire arc, never to each subdivision.
      const step = 2*Math.acos(Math.max(0,1-.01/Math.max(radius,.01)));
      const steps = Math.min(4096,Math.ceil(Math.abs(angle)/Math.min(.26,step)));
      for (let i=1;i<steps;i++) {
        const t = start + i*angle/steps;
        line(cx+radius*Math.cos(t),cy+radius*Math.sin(t),w);
      }
      line(nx,ny,w);
    } else {
      line(nx,ny,bead(de,length));
    }
  }
  function finish() {
    flush();
    if (!layers.length || !Number.isFinite(minX)) throw new Error("Ingen printbaner fundet.");
    return {layers,colors,features,maxSpeed,missingSpeed,fixedSpeed,usedTools:[...usedTools].sort((a,b)=>a-b),
            usedFeatures:[...usedFeatures],minX,minY,maxX,maxY,stride,segments,extrusions,estimated,fallback};
  }
  return {read,finish};
}

self.onmessage = async ({data}) => {
  try {
    const response = await fetch(data);
    if (!response.ok) throw new Error((await response.json()).error);
    const stream = response.body.getReader(), text = new TextDecoder(), program = decoder();
    let pending = "";
    while (true) {
      const {value,done} = await stream.read();
      const chunk = pending + text.decode(value,{stream:!done});
      let start = 0, end;
      while ((end=chunk.indexOf("\n",start)) !== -1) {
        program.read(chunk.slice(start,end));
        start=end+1;
      }
      pending=chunk.slice(start);
      if (done) break;
    }
    if (pending) program.read(pending);
    const result = program.finish();
    self.postMessage(result,result.layers.map(layer=>layer.paths.buffer));
  } catch (error) {
    self.postMessage({error:error.message});
  }
};
