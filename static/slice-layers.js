// Decode Studio's G-code in a worker. Keep one typed buffer per layer.
function decode(text) {
  const layers = [], features = ["Travel"], colors = [];
  let tool = 0, feature = 1, x = 0, y = 0, e = 0, xyzRelative = false, eRelative = false;
  let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
  // Segments contain x0,y0,x1,y1,tool,feature,width,height, all in mm.
  // Studio emits changes mid-layer, especially for variable-width walls.
  const stride = 8;
  let layer = null, paths = [], segments = 0, width = 0.4, height = 0.2;
  function dimension(raw, fallback) {
    const n = Number(raw.slice(raw.indexOf(":")+1));
    return Number.isFinite(n) && n > 0 && n <= 10 ? n : fallback;
  }
  function flush() {
    if (layer && paths.length) {
      const z = layer.z ?? Number(((layers.at(-1)?.z || 0) + height).toFixed(5));
      layers.push({ z, paths: new Float32Array(paths) });
    }
    paths = [];
  }
  function line(nx, ny, print) {
    if (layer && (nx !== x || ny !== y)) {
      if (++segments > 4500000) throw new Error("For mange linjer til forhåndsvisning.");
      if (print) {
        minX = Math.min(x, nx, minX); minY = Math.min(y, ny, minY);
        maxX = Math.max(x, nx, maxX); maxY = Math.max(y, ny, maxY);
      }
      paths.push(x, y, nx, ny, tool, print ? feature : 0, print ? width : 0, print ? height : 0);
    }
    x = nx; y = ny;
  }
  for (const match of text.matchAll(/[^\r\n]+/g)) {
    const raw = match[0].trim();
    if (raw.startsWith(";")) {
      if (raw.startsWith("; filament_colour =")) {
        colors.push(...raw.slice(raw.indexOf("=")+1).trim().split(";").map(c => /^#[0-9a-f]{6}/i.test(c) ? c.slice(0,7) : "#56bfee"));
      } else if (raw.startsWith("; CHANGE_LAYER")) {
        flush(); layer = { z: null };
      } else if (layer && raw.startsWith("; Z_HEIGHT:")) {
        const z = Number(raw.split(":")[1].trim());
        if (Number.isFinite(z) && z >= 0) layer.z = z;
      } else if (raw.startsWith("; LAYER_HEIGHT:")) {
        height = dimension(raw, height);
      } else if (raw.startsWith("; LINE_WIDTH:")) {
        width = dimension(raw, width);
      } else if (raw.startsWith("; FEATURE:")) {
        const name = raw.slice(10).trim();
        if (!features.includes(name)) features.push(name);
        feature = features.indexOf(name);
      } else if (raw.startsWith("; MACHINE_END_GCODE_START")) break;
      continue;
    }
    const cmd = raw.split(";", 1)[0].trim();
    if (cmd === "G90" || cmd === "G91") xyzRelative = cmd === "G91";
    if (cmd === "M82" || cmd === "M83") eRelative = cmd === "M83";
    if (/^T\d+\b/.test(cmd) && parseInt(cmd.slice(1)) < 64) tool = parseInt(cmd.slice(1));
    if (!/^G(?:[0123]|92)\s/.test(cmd)) continue;
    const a = {};
    for (const m of cmd.matchAll(/([XYEIJ])([-+]?(?:\d+\.?\d*|\.\d+))/g)) a[m[1]] = Number(m[2]);
    if (cmd.startsWith("G92")) {
      x = a.X ?? x; y = a.Y ?? y; e = a.E ?? e;
      continue;
    }
    const nx = a.X == null ? x : a.X + (xyzRelative ? x : 0);
    const ny = a.Y == null ? y : a.Y + (xyzRelative ? y : 0);
    const de = a.E == null ? 0 : a.E - (eRelative ? 0 : e);
    e += de;
    const print = de > 0 && feature !== 0 && features[feature] !== "Custom";
    if (/^G[23]\s/.test(cmd) && (a.I || a.J)) {
      const cx = x + (a.I || 0), cy = y + (a.J || 0);
      const start = Math.atan2(y-cy, x-cx), radius = Math.hypot(y-cy, x-cx);
      let angle = Math.atan2(ny-cy, nx-cx) - start;
      if (cmd.startsWith("G2") && angle >= 0) angle -= 2*Math.PI;
      if (cmd.startsWith("G3") && angle <= 0) angle += 2*Math.PI;
      const steps = Math.min(256, Math.ceil(Math.abs(angle) * radius / 0.35));
      for (let i=1; i<steps; i++) {
        const t = start + i * angle / steps;
        line(cx + radius*Math.cos(t), cy + radius*Math.sin(t), print);
      }
    }
    line(nx, ny, print);
  }
  flush();
  if (!layers.length || !Number.isFinite(minX)) throw new Error("Ingen printbaner fundet.");
  return { layers, colors, features, minX, minY, maxX, maxY, stride, segments };
}

self.onmessage = async ({ data }) => {
  try {
    const response = await fetch(data);
    if (!response.ok) throw new Error((await response.json()).error);
    const result = decode(await response.text());
    self.postMessage(result, result.layers.map(layer => layer.paths.buffer));
  } catch (error) {
    self.postMessage({ error: error.message });
  }
};
