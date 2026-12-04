// Shared 3D code for the contact sheet, the map and the full viewer.
// Reads the .glb files written by common/glb.py (Y-up, relative to the project origin).
import * as THREE from "three";
import { OrbitControls } from "ghde/orbit";

export { THREE };

const css = (name, fallback) => getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback;

// ------------------------------------------------------------------ GLB
export function parseGLB(buf) {
  const dv = new DataView(buf);
  if (dv.getUint32(0, true) !== 0x46546c67) throw new Error("glb ではありません");
  const jlen = dv.getUint32(12, true);
  const json = JSON.parse(new TextDecoder().decode(new Uint8Array(buf, 20, jlen)));
  const bin = 20 + jlen + 8;
  const accessor = (i) => {
    const a = json.accessors[i], v = json.bufferViews[a.bufferView];
    const n = a.count * ({ SCALAR: 1, VEC2: 2, VEC3: 3, VEC4: 4 }[a.type]);
    const off = bin + (v.byteOffset || 0) + (a.byteOffset || 0);
    return a.componentType === 5126 ? new Float32Array(buf, off, n) : new Uint32Array(buf, off, n);
  };
  const parts = [];
  for (const node of json.nodes || []) {
    for (const prim of json.meshes[node.mesh].primitives) {
      const g = new THREE.BufferGeometry();
      g.setAttribute("position", new THREE.BufferAttribute(accessor(prim.attributes.POSITION), 3));
      if (prim.attributes.NORMAL !== undefined) g.setAttribute("normal", new THREE.BufferAttribute(accessor(prim.attributes.NORMAL), 3));
      if (prim.indices !== undefined) g.setIndex(new THREE.BufferAttribute(accessor(prim.indices), 1));
      g.computeBoundingSphere();
      const c = ((json.materials || [])[prim.material] || {}).pbrMetallicRoughness?.baseColorFactor || [0.85, 0.85, 0.85, 1];
      parts.push({ name: node.name, mode: prim.mode ?? 4, geometry: g, color: new THREE.Color(c[0], c[1], c[2]) });
    }
  }
  return { parts, extras: json.asset?.extras || {}, bytes: buf.byteLength };
}

// where the bytes come from: fetch() on the server, embedded scripts in the read-only export
let fetchBuffer = (url) => fetch(url, { cache: "no-cache" }).then((r) => {
  if (!r.ok) throw new Error("HTTP " + r.status);
  return r.arrayBuffer();
});
export function setFetcher(fn) { fetchBuffer = fn; }

// small LRU of parsed files (geometry is shared between uses, disposed on eviction)
const cache = new Map();
const CACHE_MAX = 24;
export function loadGLB(url) {
  if (cache.has(url)) {
    const p = cache.get(url);
    cache.delete(url);
    cache.set(url, p);
    return p;
  }
  const p = fetchBuffer(url).then(parseGLB);
  p.catch(() => cache.delete(url));
  cache.set(url, p);
  while (cache.size > CACHE_MAX) {
    const [oldUrl, old] = cache.entries().next().value;
    cache.delete(oldUrl);
    old.then((g) => g.parts.forEach((part) => part.geometry.dispose())).catch(() => {});
  }
  return p;
}

// ------------------------------------------------------------------ engine
const toThree = (v) => new THREE.Vector3(v[0], v[2], -v[1]); // Rhino Z-up direction -> three Y-up

export class Engine {
  /** background: CSS variable used for the clear colour (e.g. "--bg", "--panel") */
  constructor({ background = "--bg", edges = true } = {}) {
    this.backgroundVar = background;
    this.renderer = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer: true });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    this.canvas.style.display = "block";
    this.scene = new THREE.Scene();
    this.camera = new THREE.PerspectiveCamera(35, 4 / 3, 10, 1e7);
    this.scene.add(this.camera);
    this.scene.add(new THREE.HemisphereLight(0xffffff, 0x7b8794, 1.15));
    const sun = new THREE.DirectionalLight(0xffffff, 1.5);
    sun.position.set(0.4, 1, 0.6);
    this.camera.add(sun); // light follows the camera
    this.controls = new OrbitControls(this.camera, this.canvas);
    this.controls.enableDamping = true;
    this.controls.dampingFactor = 0.12;
    this.controls.screenSpacePanning = true;
    this.model = new THREE.Group();
    this.context = new THREE.Group();
    this.edgeGroup = new THREE.Group();
    this.scene.add(this.context, this.model, this.edgeGroup);
    this.showEdges = edges;
    this.wireframe = false;
    this.origin = [0, 0, 0];
    this._edgeCache = new WeakMap();
    this._running = false;
    this.applyTheme();
    matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => { this.applyTheme(); this.render(); });
  }

  get canvas() { return this.renderer.domElement; }

  setSize(w, h) {
    this.renderer.setSize(Math.max(1, w), Math.max(1, h), false);
    this.camera.aspect = Math.max(1, w) / Math.max(1, h);
    this.camera.updateProjectionMatrix();
  }

  applyTheme() {
    this.scene.background = new THREE.Color(css(this.backgroundVar, "#f4f4f2"));
    const ink = new THREE.Color(css("--muted", "#6b7078"));
    for (const g of [this.context, this.edgeGroup]) g.traverse((o) => { if (o.isLineSegments) o.material.color.copy(ink); });
  }

  _add(group, parts, faded) {
    for (const p of parts) {
      const obj = p.mode === 1
        ? new THREE.LineSegments(p.geometry, new THREE.LineBasicMaterial({ color: css("--muted", "#6b7078") }))
        : new THREE.Mesh(p.geometry, new THREE.MeshStandardMaterial({
          color: p.color, roughness: 0.85, metalness: 0, side: THREE.DoubleSide, wireframe: this.wireframe && !faded,
          polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1,
          transparent: !!faded, opacity: faded ? 0.55 : 1 }));
      obj.name = p.name || ""; // part name chosen in Rhino's 3D tab (shown as a toggle in the viewer)
      group.add(obj);
    }
  }

  static _clear(group) { // geometry is owned by the GLB cache
    for (const o of [...group.children]) { group.remove(o); o.material?.dispose(); }
  }

  setContext(glb) {
    Engine._clear(this.context);
    if (glb) this._add(this.context, glb.parts, true);
    this.applyTheme();
  }

  setModel(glb) {
    Engine._clear(this.model);
    if (glb) {
      this.origin = glb.extras.origin || this.origin;
      this._add(this.model, glb.parts, false);
    }
    this.rebuildEdges();
  }

  rebuildEdges() {
    Engine._clear(this.edgeGroup);
    if (!this.showEdges) return;
    this.model.traverse((o) => {
      if (!o.isMesh) return;
      let eg = this._edgeCache.get(o.geometry);
      if (!eg) { eg = new THREE.EdgesGeometry(o.geometry, 35); this._edgeCache.set(o.geometry, eg); }
      this.edgeGroup.add(new THREE.LineSegments(eg, new THREE.LineBasicMaterial({
        color: css("--muted", "#6b7078"), transparent: true, opacity: 0.55 })));
    });
  }

  setWireframe(on) {
    this.wireframe = on;
    this.model.traverse((o) => { if (o.isMesh) o.material.wireframe = on; });
  }

  bounds() {
    const box = new THREE.Box3().setFromObject(this.model);
    return box.isEmpty() ? new THREE.Box3().setFromObject(this.context) : box;
  }

  /** frame the model along a view definition (as stored in params.json "views"); null = default ISO */
  look(vdef) {
    const box = this.bounds();
    if (box.isEmpty()) return;
    const sphere = box.getBoundingSphere(new THREE.Sphere());
    const rel = (p) => toThree([p[0] - this.origin[0], p[1] - this.origin[1], p[2] - this.origin[2]]);
    if (vdef && vdef.mode === "fixed" && vdef.location && vdef.target) {
      this.camera.position.copy(rel(vdef.location));
      this.controls.target.copy(rel(vdef.target));
      this.camera.fov = vdef.lens ? THREE.MathUtils.radToDeg(2 * Math.atan(12 / vdef.lens)) : 35;
    } else {
      const d = toThree(vdef?.direction || [-1, 1, -1]).normalize();
      if (Math.abs(d.y) > 0.999) d.z -= 0.0001; // straight down: keep OrbitControls' up axis defined
      this.camera.fov = 35;
      const dist = sphere.radius / Math.sin(THREE.MathUtils.degToRad(this.camera.fov / 2)) * 1.05;
      this.controls.target.copy(sphere.center);
      this.camera.position.copy(sphere.center).addScaledVector(d.normalize(), -dist);
    }
    this._clip(sphere);
    this.controls.update();
  }

  _clip(sphere) {
    this.camera.near = Math.max(sphere.radius / 1000, 1);
    this.camera.far = sphere.radius * 200;
    this.camera.updateProjectionMatrix();
  }

  getView() {
    return { p: this.camera.position.toArray(), t: this.controls.target.toArray(), fov: this.camera.fov };
  }

  setView(v) {
    this.camera.position.fromArray(v.p);
    this.controls.target.fromArray(v.t);
    this.camera.fov = v.fov;
    const box = this.bounds(); // a view taken on another model: fit near/far to this one
    if (!box.isEmpty()) this._clip(box.getBoundingSphere(new THREE.Sphere()));
    else this.camera.updateProjectionMatrix();
    this.controls.update();
  }

  render() {
    this.controls.update();
    this.renderer.render(this.scene, this.camera);
  }

  snapshot(type = "image/jpeg", quality = 0.88) {
    this.render();
    return this.canvas.toDataURL(type, quality);
  }

  start() {
    if (this._running) return;
    this._running = true;
    const loop = () => {
      if (!this._running) return;
      this.render();
      requestAnimationFrame(loop);
    };
    requestAnimationFrame(loop);
  }

  stop() { this._running = false; }
}
