// Read Studio's G-code in a worker. Stream the text so a large archive never
// needs both a decoded copy of the entire file and all the toolpaths in RAM.
"use strict";
function decoder() {
  const layers = [], features = ["Travel", "Print"], colors = [];
  const usedTools = new Set(), usedFeatures = new Set();
  let tool = 0, feature = 1, x = 0, y = 0, e = 0, xyzRelative = false, eRelative = false;
  let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
  // x0, y0, x1, y1, filament, feature, width and height in millimetres.
  const stride = 8;
  let layer, paths = new Float32Array(8192), used = 0, segments = 0, extrusions = 0;
  let width = 0, height = .2, diameters = [], ratios = [], nozzles = [];
  let estimated = 0, fallback = 0, skip = false, ended = false;
  const dimension = (n, otherwise) => Number(n)>0 && Number(n)<=10 ? Number(n) : otherwise;
  const numbers = text => text.trim().split(/[,;]/).map(Number);
  function flush() {
    if (layer && used) {
      const z = layer.z ?? Number(((layers.at(-1)?.z || 0) + layer.step).toFixed(5));
      layers.push({z, paths:paths.slice(0,used), end:extrusions});
    }
    used = 0;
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
    if (cmd === "G90" || cmd === "G91") xyzRelative = cmd === "G91";
    if (cmd === "M82" || cmd === "M83") eRelative = cmd === "M83";
    if (/^T\d+\b/.test(cmd)) {
      const next = parseInt(cmd.slice(1),10);
      if (next !== tool && next < 64) { tool = next; width = 0; }
    }
    if (!/^G(?:[0123]|92)\s/.test(cmd)) return;
    const a = {};
    for (const m of cmd.matchAll(/([XYEIJR])([-+]?(?:\d+\.?\d*|\.\d+))/g)) a[m[1]] = Number(m[2]);
    if (cmd.startsWith("G92")) {
      x = a.X ?? x; y = a.Y ?? y; e = a.E ?? e;
      return;
    }
    const nx = a.X == null ? x : a.X + (xyzRelative ? x : 0);
    const ny = a.Y == null ? y : a.Y + (xyzRelative ? y : 0);
    const de = a.E == null ? 0 : a.E - (eRelative ? 0 : e);
    e += de;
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
    return {layers,colors,features,usedTools:[...usedTools].sort((a,b)=>a-b),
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
