// The 3D rocket: built from the airframe numbers of the vehicle profile, with arrows for
// the three rocket axes. The estimator's quaternion (rocket axes to world, Z up) is mapped
// to the scene (Y up): scene x = world x, scene y = world z, scene z = -world y.
import * as THREE from '../vendor/three/three.module.min.js';
import { OrbitControls } from '../vendor/three/addons/controls/OrbitControls.js';

export const AXIS_COLORS = { x: '#e76624', y: '#00a888', z: '#338ced' };
const MM = 0.01; // scene units per millimetre

function label(text, color) {
  const c = document.createElement('canvas');
  c.width = c.height = 64;
  const g = c.getContext('2d');
  g.font = '700 44px "Inter", system-ui, sans-serif';
  g.textAlign = 'center';
  g.textBaseline = 'middle';
  g.fillStyle = color;
  g.fillText(text, 32, 34);
  const tex = new THREE.CanvasTexture(c);
  tex.colorSpace = THREE.SRGBColorSpace;
  const s = new THREE.Sprite(new THREE.SpriteMaterial({ map: tex, depthTest: false, transparent: true }));
  s.scale.setScalar(0.42);
  s.renderOrder = 5;
  return s;
}

/** Fill the small "X Y Z" key beside a 3D view. */
export function axesKey(el, vehicle) {
  const names = vehicle.profile.axes || {};
  for (const k of ['x', 'y', 'z']) {
    const item = document.createElement('span');
    const sw = document.createElement('i');
    sw.style.background = AXIS_COLORS[k];
    item.append(sw, k.toUpperCase());
    if (names[k]) item.title = `Rocket ${k.toUpperCase()}: ${names[k]}`;
    el.append(item);
  }
}

export class RocketView {
  constructor(host, vehicle) {
    this.host = host;
    this.ok = false;
    this.dirty = true;
    this.ghost = false;
    try {
      this.renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
    } catch (e) {
      const note = document.createElement('div');
      note.className = 'scene-overlay';
      note.textContent = 'The 3D view is not available: this browser has no WebGL.';
      host.append(note);
      return;
    }
    this.ok = true;
    this.renderer.setPixelRatio(Math.min(2, window.devicePixelRatio || 1));
    host.prepend(this.renderer.domElement);
    this.renderer.domElement.setAttribute('role', 'img');
    this.renderer.domElement.setAttribute('aria-label', '3D view of the rocket attitude');

    const scene = (this.scene = new THREE.Scene());
    this.camera = new THREE.PerspectiveCamera(32, 1, 0.1, 100);
    this.camera.position.set(7.4, 3.9, 10.9);
    scene.add(new THREE.HemisphereLight(0xffffff, 0x1c211e, 2.1));
    const sun = new THREE.DirectionalLight(0xffffff, 2.0);
    sun.position.set(4, 7, 5);
    scene.add(sun);

    const grid = new THREE.GridHelper(14, 14, 0x3a423d, 0x1f2421);
    grid.position.y = -3.3;
    scene.add(grid);

    this.rocket = new THREE.Group();
    scene.add(this.rocket);
    this._build(vehicle.profile.airframe || {});

    this.controls = new OrbitControls(this.camera, this.renderer.domElement);
    this.controls.enablePan = false;
    this.controls.enableZoom = false; // the wheel keeps scrolling the page
    this.controls.target.set(0, 0, 0);
    this.controls.addEventListener('change', () => (this.dirty = true));
    this.controls.update();

    new ResizeObserver(() => this._size()).observe(host);
    this._size();
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(() => (this.dirty = true));
  }

  _build(af) {
    const R = ((af.diameter_mm || 40) / 2) * MM;
    const bodyL = (af.body_length_mm || 380) * MM;
    const noseL = (af.nose_length_mm || 120) * MM;
    const total = bodyL + noseL;
    const base = -total / 2;
    this.solid = [];
    const mat = (color, rough = 0.55) => {
      const m = new THREE.MeshStandardMaterial({ color, roughness: rough, metalness: 0.05, side: THREE.DoubleSide });
      this.solid.push(m);
      return m;
    };
    const group = this.rocket;

    const body = new THREE.Mesh(new THREE.CylinderGeometry(R, R, bodyL, 48, 1, false), mat(0xdfe4e0));
    body.position.y = base + bodyL / 2;
    group.add(body);

    // tangent ogive nose
    const rho = (R * R + noseL * noseL) / (2 * R);
    const pts = [];
    for (let k = 0; k <= 24; k++) {
      const x = (noseL * k) / 24; // distance from the tip
      const r = Math.sqrt(rho * rho - (noseL - x) * (noseL - x)) + R - rho;
      pts.push(new THREE.Vector2(Math.max(0, r), noseL - x));
    }
    const nose = new THREE.Mesh(new THREE.LatheGeometry(pts.reverse(), 48), mat(0x4bc92a, 0.45));
    nose.position.y = base + bodyL;
    group.add(nose);
    const band = new THREE.Mesh(new THREE.CylinderGeometry(R * 1.012, R * 1.012, 0.06, 48, 1, true), mat(0x2b322e));
    band.position.y = base + bodyL - 0.03;
    group.add(band);

    // fins: a swept trapezoid in the plane of the rocket axis
    const f = af.fins || {};
    const root = (f.root_mm || 60) * MM;
    const tip = (f.tip_mm || 30) * MM;
    const span = (f.span_mm || 50) * MM;
    const sweep = (f.sweep_mm || 30) * MM;
    const thick = (f.thickness_mm || 3) * MM;
    const shape = new THREE.Shape();
    shape.moveTo(0, 0);
    shape.lineTo(0, root);
    shape.lineTo(span, root - sweep);
    shape.lineTo(span, root - sweep - tip);
    shape.closePath();
    const finGeo = new THREE.ExtrudeGeometry(shape, { depth: thick, bevelEnabled: false });
    finGeo.translate(R * 0.98, 0, -thick / 2);
    const finMat = mat(0x9aa39d);
    const count = f.count || 3;
    for (let k = 0; k < count; k++) {
      const fin = new THREE.Mesh(finGeo, finMat);
      fin.position.y = base;
      fin.rotation.y = (k * 2 * Math.PI) / count;
      group.add(fin);
    }

    // side pods (a camera): angle is measured about the rocket axis from +X toward +Y
    for (const pod of af.pods || []) {
      const len = (pod.length_mm || 80) * MM;
      const wid = (pod.width_mm || 30) * MM;
      const hei = (pod.height_mm || 25) * MM;
      const box = new THREE.Mesh(new THREE.BoxGeometry(hei, len, wid), mat(0x3a423d));
      const a = ((pod.angle_deg || 0) * Math.PI) / 180;
      const rr = R + hei / 2 - 0.01;
      // rocket (x, y, z) is scene (x, z, -y)
      box.position.set(rr * Math.cos(a), base + total - (pod.station_mm || 200) * MM, -rr * Math.sin(a));
      box.rotation.y = a;
      group.add(box);
    }

    // rocket axes: X and Y across the rocket, Z toward the nose
    this.axes = [];
    const arrow = (dir, color, len, name) => {
      const h = new THREE.ArrowHelper(dir, new THREE.Vector3(0, 0, 0), len, color, 0.28, 0.13);
      h.line.material.depthTest = false;
      h.cone.material.depthTest = false;
      h.renderOrder = 4;
      group.add(h);
      const l = label(name, color);
      l.position.copy(dir).multiplyScalar(len + 0.3);
      group.add(l);
      this.axes.push(h, l);
    };
    arrow(new THREE.Vector3(1, 0, 0), AXIS_COLORS.x, 1.7, 'X');
    arrow(new THREE.Vector3(0, 0, -1), AXIS_COLORS.y, 1.7, 'Y');
    arrow(new THREE.Vector3(0, 1, 0), AXIS_COLORS.z, total / 2 + 0.7, 'Z');

    this.ghostMat = new THREE.MeshBasicMaterial({ color: 0xa3aba6, transparent: true, opacity: 0.14, depthWrite: false });
    this.meshes = group.children.filter((c) => c.isMesh);
    for (const m of this.meshes) m.userData.solid = m.material;
  }

  _size() {
    if (!this.ok) return;
    const w = this.host.clientWidth;
    const h = this.host.clientHeight;
    if (!w || !h) return;
    this.renderer.setSize(w, h, false);
    this.camera.aspect = w / h;
    // keep the whole rocket in view when the panel is narrow
    this.camera.fov = w / h < 0.9 ? 44 : 32;
    this.camera.updateProjectionMatrix();
    this.dirty = true;
  }

  /** q is [w, x, y, z], rocket axes to world. ghost: the attitude is not known. */
  setAttitude(q, ghost = false) {
    if (!this.ok) return;
    this.rocket.quaternion.set(q[1], q[3], -q[2], q[0]);
    if (ghost !== this.ghost) {
      this.ghost = ghost;
      for (const m of this.meshes) m.material = ghost ? this.ghostMat : m.userData.solid;
      for (const a of this.axes) a.visible = !ghost; // no axes for an attitude that is not known
    }
    this.dirty = true;
  }

  render() {
    if (!this.ok || !this.dirty || !this.host.clientWidth) return;
    this.dirty = false;
    this.renderer.render(this.scene, this.camera);
  }
}
