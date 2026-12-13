/* Layer-by-layer rendering of a fluted vessel for the account screens. */
(() => {
  const canvas = document.getElementById("relief");
  const ctx = canvas?.getContext("2d");
  if (!ctx) return;
  const tau = Math.PI * 2;
  const sides = 216;
  const layers = 245;

  function ring(t, y) {
    const radius = 52 + 6 * Math.sin(tau * (t - .19)) - 15 * Math.exp(-(((t-.75)/.19)**2));
    return Array.from({length:sides}, (_,i) => {
      const a = i * tau / sides;
      const r = radius * (.954 + .07 * Math.cos(a * 24 + t * 10) + .04 * Math.cos(a * 3 - t * 5));
      return [r * Math.cos(a),r * Math.sin(a),y];
    });
  }

  function draw() {
    const w = canvas.clientWidth, h = canvas.clientHeight;
    if (!w || !h) return;
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    canvas.width = w * dpr;
    canvas.height = h * dpr;
    const narrow = w > h * 1.5;
    const scale = narrow ? Math.min(h/132, w/260) : Math.min(w/200,h/290);
    ctx.scale(scale*dpr,scale*dpr);
    ctx.translate(w/scale*(narrow ? .74 : .5),h/scale*(narrow?.68:.54));
    const project = p => [p[0],p[1]*.32 - p[2]*.94];
    const path = points => {
      ctx.beginPath();
      points.forEach(p => ctx.lineTo(...project(p)));
      ctx.closePath();
    };

    // Projection of the build plane and dimension ticks.
    ctx.save();
    ctx.translate(0,83);
    ctx.scale(1,.32);
    ctx.rotate(.55);
    ctx.lineWidth=.27;
    ctx.strokeStyle="#ffffff24";
    ctx.beginPath();
    for(let i=-100;i<=100;i+=10) {
      ctx.moveTo(-100,i);ctx.lineTo(100,i);
      ctx.moveTo(i,-100);ctx.lineTo(i,100);
    }
    ctx.stroke();
    ctx.restore();
    const shade = ctx.createRadialGradient(0,83,0,0,83,46);
    shade.addColorStop(0,"#000c");shade.addColorStop(1,"#0000");
    ctx.save();ctx.translate(0,53);ctx.scale(1,.37);
    ctx.fillStyle=shade;ctx.fillRect(-75,0,150,155);ctx.restore();

    const color = light => {
      const x = Math.max(0,Math.min(1,light));
      return "rgb(" + Math.min(255,111+230*x) + ","+(28+105*x)+","+(9+67*x)+")";
    };
    let last = ring(0,-88);
    for(let layer=1;layer<=layers;layer++) {
      const t=layer/layers;
      const next = ring(t, -88 + t*176);
      // Back faces are occluded by the print. Draw the inside separately at the rim.
      for(let i=0;i<sides;i++) {
        const j=(i+1)%sides;
        const a=last[i], b=last[j], c=next[i];
        const dx=b[0]-a[0], dy=b[1]-a[1], dz=c[2]-a[2];
        const x=dy*dz, y=-dx*dz, z=dx*(c[1]-a[1])-dy*(c[0]-a[0]);
        if (y+.34*z < 0) continue;
        const l=(-.57*x+.6*y+.55*z)/Math.hypot(x,y,z);
        const sheen=.12*Math.max(0,1-Math.abs(a[0]+19)/21);
        const lit=.25+.64*l+sheen;
        path([a,b,next[j],c]);
        ctx.fillStyle=color(lit);
        ctx.strokeStyle=ctx.fillStyle;
        ctx.lineWidth=.32;
        ctx.stroke();ctx.fill();
        ctx.beginPath();ctx.moveTo(...project(a));ctx.lineTo(...project(b));
        ctx.lineWidth=.15;ctx.strokeStyle="rgba(68,18,6,.45)";ctx.stroke();
      }
      last=next;
    }
    path(last);
    const inner = ctx.createLinearGradient(-34,-90,26,-67);
    inner.addColorStop(0,"#461303");inner.addColorStop(.64,"#932806");inner.addColorStop(1,"#f35c25");
    ctx.fillStyle=inner;ctx.fill();
    ctx.lineWidth=1.15;ctx.strokeStyle="#ff915b";ctx.stroke();
    for (const gap of [4,10,18]) {
      path(ring(1,88+gap));
      ctx.strokeStyle=gap===18?"#ff7746":"#fa622ee0";
      ctx.lineWidth=gap===18?.48:.76;ctx.stroke();
    }
  }
  let frame;
  new ResizeObserver(() => {
    cancelAnimationFrame(frame);
    frame=requestAnimationFrame(draw);
  }).observe(canvas);
})();
