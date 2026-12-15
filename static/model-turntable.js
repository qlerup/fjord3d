"use strict";

// Both the upload worker and the interactive card draw this exact first frame.
// A square drawing surface fits the same way in every card via object-fit: contain.
window.FjordTurntable = (() => {
  function light(T, scene) {
    const sky = new T.HemisphereLight(0xfffbf6,0xc0cce2,1.56);
    sky.position.set(0,0,1);
    const key = new T.DirectionalLight(0xfff8ec,2.1);
    key.position.set(-2.2,-3.3,5);
    const edge = new T.DirectionalLight(0xe4eeff,1.65);
    edge.position.set(2.5,3.8,2.1);
    scene.add(sky, key, edge);
  }

  function create(T, renderer, model, pixels) {
    const scene = new T.Scene();
    const material = new T.MeshStandardMaterial({
      color:0x8299b6, side:T.DoubleSide, roughness:.64, metalness:.025, flatShading:true
    });
    model.traverse(node => {
      if (!node.isMesh) return;
      for (const old of [].concat(node.material || [])) {
        for (const value of Object.values(old)) if (value?.isTexture) value.dispose();
        old.dispose();
      }
      node.material = material;
    });
    scene.add(model);
    light(T,scene);
    const bounds = new T.Box3().setFromObject(model,true);
    const center = bounds.getCenter(new T.Vector3()), size = bounds.getSize(new T.Vector3());
    // Reserve room for the whole rotation. The camera never changes zoom as the model turns.
    const direction = new T.Vector3(1,-.78,.565).normalize();
    const orbit = Math.hypot(size.x,size.y);
    const height = orbit*direction.z + Math.hypot(direction.x,direction.y)*size.z;
    const span = Math.max(orbit/.95, height/.84);
    if (!Number.isFinite(span) || span <= 0) throw new Error("Empty model");
    const half = span/2;
    const camera = new T.OrthographicCamera(-half,half,half,-half,span*.01,span*12);
    camera.up.set(0,0,1);
    renderer.setPixelRatio(1);
    renderer.setSize(pixels,pixels,false);
    renderer.shadowMap.enabled = false;
    function draw(angle) {
      camera.position.copy(direction).applyAxisAngle(camera.up,angle).multiplyScalar(span*4).add(center);
      camera.lookAt(center);
      renderer.render(scene,camera);
    }
    draw(0);
    return {scene,draw};
  }
  return {create,light};
})();
