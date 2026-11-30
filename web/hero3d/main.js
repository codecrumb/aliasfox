// Draggable, mouse-following 3D fox for the landing hero. Built to ../src/aliasfox/page_templates/hero3d.js
// (npm run build:hero) and loaded by hero.js when the browser is idle. Cosmetic only: any
// failure leaves the SVG fox in place.
import {
  AmbientLight, Box3, DirectionalLight, ExtrudeGeometry, Group, Mesh,
  MeshStandardMaterial, PerspectiveCamera, Scene, Vector3, WebGLRenderer
} from 'three';
import { SVGLoader } from 'three/examples/jsm/loaders/SVGLoader.js';

export function mount(el) {
  const d = el.querySelector('path')?.getAttribute('d');
  if (!d) return false;
  const renderer = new WebGLRenderer({ alpha: true, antialias: true });
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  const canvas = renderer.domElement;

  const svg = `<svg xmlns="http://www.w3.org/2000/svg"><path fill-rule="evenodd" fill="#000" d="${d}"/></svg>`;
  const shapes = new SVGLoader().parse(svg).paths.flatMap((p) => SVGLoader.createShapes(p));
  const geo = new ExtrudeGeometry(shapes, {
    depth: 90, bevelEnabled: true, bevelThickness: 14, bevelSize: 10, bevelSegments: 4
  });
  geo.center();
  const fox = new Mesh(geo, new MeshStandardMaterial({ color: 0xf77019, roughness: 0.4, metalness: 0.15 }));
  fox.scale.y = -1; // SVG y points down
  const pivot = new Group();
  pivot.add(fox);

  const scene = new Scene();
  scene.add(pivot, new AmbientLight(0xffffff, 1.1));
  const key = new DirectionalLight(0xffe2c8, 3);
  key.position.set(-300, 400, 600);
  const rim = new DirectionalLight(0xff9a4d, 2);
  rim.position.set(400, -200, -300);
  scene.add(key, rim);

  const size = new Box3().setFromObject(pivot).getSize(new Vector3());
  const camera = new PerspectiveCamera(30, 1, 10, 5000);
  // The canvas is PAD times the fox's box (see site.css) so a spinning ear is never clipped;
  // pulling the camera back by PAD keeps the fox the same size on screen.
  const PAD = 1.7;
  const fit = () => {
    const w = canvas.clientWidth, h = canvas.clientHeight;
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    camera.position.z = (Math.max(size.x / camera.aspect, size.y) / 2 / Math.tan((camera.fov * Math.PI) / 360)) * 1.02 * PAD;
    camera.updateProjectionMatrix();
  };
  fit();
  new ResizeObserver(fit).observe(el);

  // drag to spin, release to fling; springs back toward the front when idle
  let yaw = 0, pitch = 0, vYaw = 0, vPitch = 0, drag = null, visible = true, last = performance.now();
  el.addEventListener('pointerdown', (e) => {
    el.setPointerCapture(e.pointerId);
    drag = { x: e.clientX, y: e.clientY };
    el.classList.add('dragging');
  });
  el.addEventListener('pointermove', (e) => {
    if (!drag) return;
    vYaw = (e.clientX - drag.x) * 0.012;
    vPitch = (e.clientY - drag.y) * 0.012;
    yaw += vYaw;
    pitch += vPitch;
    drag = { x: e.clientX, y: e.clientY };
  });
  const release = () => {
    drag = null;
    el.classList.remove('dragging');
  };
  el.addEventListener('pointerup', release);
  el.addEventListener('pointercancel', release);

  // turn a little toward the mouse, wherever it is on the page (added on top of drag/spring)
  const FOLLOW_YAW = 0.4, FOLLOW_PITCH = 0.25; // radians at the window's edge
  let aimX = 0, aimY = 0, followYaw = 0, followPitch = 0;
  const unit = (n) => Math.max(-1, Math.min(1, n));
  addEventListener('pointermove', (e) => {
    if (e.pointerType !== 'mouse') return;
    const r = el.getBoundingClientRect();
    aimX = unit(((e.clientX - r.left - r.width / 2) / innerWidth) * 2);
    aimY = unit(((e.clientY - r.top - r.height / 2) / innerHeight) * 2);
  });
  document.documentElement.addEventListener('pointerleave', () => (aimX = aimY = 0));

  new IntersectionObserver(([e]) => (visible = e.isIntersecting)).observe(el);
  const tick = (now) => {
    requestAnimationFrame(tick);
    if (!visible) return;
    const dt = Math.min((now - last) / 16.7, 3);
    last = now;
    if (!drag) {
      yaw += vYaw * dt;
      pitch += vPitch * dt;
      vYaw *= 0.95;
      vPitch *= 0.95;
      // spring home along the shortest way round
      const home = Math.round(yaw / (2 * Math.PI)) * 2 * Math.PI;
      yaw += (home - yaw) * 0.03 * dt;
      pitch += -pitch * 0.05 * dt;
      // held still during a drag, so it doesn't fight the hand
      const ease = 1 - 0.95 ** dt;
      followYaw += (aimX * FOLLOW_YAW - followYaw) * ease;
      followPitch += (aimY * FOLLOW_PITCH - followPitch) * ease;
    }
    pivot.rotation.set(Math.max(-1.2, Math.min(1.2, pitch + followPitch)), yaw + followYaw, 0);
    pivot.position.y = Math.sin(now / 950) * 14;
    renderer.render(scene, camera);
  };
  requestAnimationFrame(tick);

  el.append(canvas);
  fit();
  canvas.getBoundingClientRect(); // commit the start state (scaled down, transparent) so the grow-in transitions
  el.classList.add('is3d');
  return true;
}
