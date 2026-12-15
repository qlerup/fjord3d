/* Fast local check for the same solid envelope as slice_connectors.Joint.
   Input is a non-indexed triangle soup in print coordinates. */
"use strict";
window.sliceConnectorFit = (() => {
  const EPS=1e-5;
  const planes={};
  for (const n of [4,6,64]) {
    planes[n]=Array.from({length:n},(_,i)=>{
      const angle=2*Math.PI*(i+(n===4 ? 0 : .5))/n;
      return [Math.cos(angle),Math.sin(angle)];
    });
  }

  // Clip a surface triangle against the open safety volume. This catches
  // thin walls, interior cavities and slopes between the two end faces.
  function clip(points,distance) {
    const next=[];
    let a=points.at(-1), da=distance(a);
    for (const b of points) {
      const db=distance(b);
      if ((da<0)!==(db<0)) {
        const f=da/(da-db);
        next.push([a[0]+(b[0]-a[0])*f,a[1]+(b[1]-a[1])*f,a[2]+(b[2]-a[2])*f]);
      }
      if (db<0) next.push(b);
      a=b; da=db;
    }
    return next;
  }
  function intersects(triangle,lo,hi,normals,apothem) {
    let points=clip(triangle,p=>lo-p[2]);
    if (points.length) points=clip(points,p=>p[2]-hi);
    for (const [nx,ny] of normals) {
      if (!points.length) return false;
      points=clip(points,p=>nx*p[0]+ny*p[1]-apothem);
    }
    return points.length>0;
  }
  // Each projected shared edge belongs to exactly one triangle, including
  // when the pointer lies on the diagonal of a triangulated rectangular face.
  const inside=(cross,dx,dy,sign)=>cross===0 ? (dy || -dx)*sign>0 : cross*sign>0;
  function crossing(ax,ay,az,bx,by,bz,cx,cy,cz) {
    const ab=ax*by-ay*bx, bc=bx*cy-by*cx, ca=cx*ay-cy*ax;
    const sign=Math.sign(ab+bc+ca);
    if (!sign || !inside(ab,bx-ax,by-ay,sign) || !inside(bc,cx-bx,cy-by,sign) ||
        !inside(ca,ax-cx,ay-cy,sign)) return 0;
    return (az*bc+bz*ca+cz*ab)*sign>0 ? sign : 0;
  }

  // Index once per axis. Large triangles are kept separately so projected
  // surfaces cannot multiply the index size by the entire grid area.
  return (data,box,axis)=>{
    const [z,u,v]=({x:[0,1,2],y:[1,0,2],z:[2,0,1]})[axis];
    const lo=box.min.toArray(), hi=box.max.toArray();
    const midU=(lo[u]+hi[u])/2, midV=(lo[v]+hi[v])/2;
    const n=Math.max(1,Math.min(64,Math.floor(Math.sqrt(data.length/360))));
    const cell=(k,x)=>Math.max(0,Math.min(n-1,Math.floor((x-lo[k])*n/Math.max(EPS,hi[k]-lo[k]))));
    const cells=Array.from({length:n*n},()=>[]), large=[];
    for (let i=0;i<data.length;i+=9) {
      const x0=cell(u,Math.min(data[i+u],data[i+3+u],data[i+6+u]));
      const x1=cell(u,Math.max(data[i+u],data[i+3+u],data[i+6+u]));
      const y0=cell(v,Math.min(data[i+v],data[i+3+v],data[i+6+v]));
      const y1=cell(v,Math.max(data[i+v],data[i+3+v],data[i+6+v]));
      if ((x1-x0+1)*(y1-y0+1)>6) {large.push(i); continue;}
      for (let x=x0;x<=x1;x++) for (let y=y0;y<=y1;y++) cells[y*n+x].push(i);
    }
    const seen=new Uint32Array(data.length/9);
    let query=0;
    return (point,o,skip=-1)=>{
      if (!point.every(Number.isFinite)) return "position";
      const sides=o.shape==="round" ? 64 : o.shape==="hex" ? 6 : 4;
      const normals=planes[sides];
      const apothem=(o.diameter/2+o.clearance)*(sides===64 ? Math.cos(Math.PI/64) : 1)+o.wall;
      const radius=apothem/(sides===4 ? 1 : Math.cos(Math.PI/sides));
      const [x,y]=point;
      if (o.pins.some(([a,b],i)=>i!==skip &&
          normals.every(([nx,ny])=>(x-a)*nx+(y-b)*ny < 2*apothem-EPS))) return "overlap";
      const height=side=>o.wall+(o.mode==="dowel" || o.side!==side ? o.depth+o.extra : .1);
      const bottom=-height("a")+EPS, top=height("b")-EPS;
      const cx=midU+x, cy=midV+y, level=lo[z]+o.offset;
      if (cx-radius<lo[u]-EPS || cx+radius>hi[u]+EPS || cy-apothem<lo[v]-EPS ||
          cy+apothem>hi[v]+EPS || level+bottom<lo[z] || level+top>hi[z]) return "wall";
      let winding=0;
      query++;
      function check(indices) {
        for (const i of indices) {
          if (seen[i/9]===query) continue;
          seen[i/9]=query;
          const ax=data[i+u]-cx, bx=data[i+3+u]-cx, dx=data[i+6+u]-cx;
          if (Math.min(ax,bx,dx)>radius || Math.max(ax,bx,dx)<-radius) continue;
          const ay=data[i+v]-cy, by=data[i+3+v]-cy, dy=data[i+6+v]-cy;
          if (Math.min(ay,by,dy)>radius || Math.max(ay,by,dy)<-radius) continue;
          const az=data[i+z]-level, bz=data[i+3+z]-level, dz=data[i+6+z]-level;
          if (Math.max(az,bz,dz)<=bottom) continue;
          winding+=crossing(ax,ay,az,bx,by,bz,dx,dy,dz);
          if (Math.min(az,bz,dz)<top && intersects([[ax,ay,az],[bx,by,bz],[dx,dy,dz]],
                bottom,top,normals,apothem-EPS)) return false;
        }
        return true;
      }
      if (!check(large)) return "wall";
      const x1=cell(u,cx+radius), y1=cell(v,cy+radius);
      for (let i=cell(u,cx-radius);i<=x1;i++) {
        for (let j=cell(v,cy-radius);j<=y1;j++) if (!check(cells[j*n+i])) return "wall";
      }
      return winding ? "" : "wall";
    };
  };
})();
