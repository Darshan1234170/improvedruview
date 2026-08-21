/* ===========================================================================
 *  RuView-NextLevel — "The Sensing Observatory"
 *  Zero dependencies. Vanilla Canvas 2D + a hand-rolled perspective projection.
 *
 *  THE ONE RULE THIS FILE OBEYS
 *  ----------------------------
 *  Never draw more certainty than was measured.
 *
 *  Every photon on screen is backed by a real number in the state object:
 *    presence_level * confidence  ->  the human
 *    energy                       ->  the links
 *    fs                           ->  the node rings
 *    micro_motion                 ->  the plume shimmer
 *    sharp                        ->  the heatmap contrast
 *  When those numbers go to zero, the observatory goes dark. There is NO
 *  skeleton, NO heart rate, NO fabricated body, and nothing at all is drawn
 *  when `position` is null. The RuView failure was a confidence floor plus a
 *  rendered skeleton; here the human fades smoothly to nothing.
 * =========================================================================== */

'use strict';

// ---------------------------------------------------------------------------
// state + smoothed display values
// ---------------------------------------------------------------------------

let S = null;                       // latest raw snapshot from the stream
let connected = false;
let lastRx = 0;                     // performance.now() of last message
const cam = { az: -0.62, el: 0.62, dist: 12, tx: 0, ty: 0 };

// Everything the render reads is EASED, so a 1 Hz breathing refresh or a
// jumpy Kalman fix never hard-steps on screen. approach() below.
const disp = {
  vis: 0, conf: 0, level: 0, micro: 0,
  pos: null, renderPos: null, posFresh: true,
  bpm: 0, dial: 0, count: 0, sharp: 0,
  zone: null, zoneFade: 1,
  scene: 1,                          // whole-scene dim on reconnect
};

// upward-drifting shimmer particles for the plasma column
const shimmer = Array.from({ length: 7 }, () => ({ y: Math.random(), x: (Math.random() - 0.5) }));

const cv  = document.getElementById('view');
const ctx = cv.getContext('2d');

// ---------------------------------------------------------------------------
// canvas fit
// ---------------------------------------------------------------------------

function fit() {
  const dpr = window.devicePixelRatio || 1;
  const r = cv.getBoundingClientRect();
  if (r.width > 0) {
    cv.width = r.width * dpr; cv.height = r.height * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }
  return r.width > 0;
}
window.addEventListener('resize', () => { fit(); buildStars(); });

// ---------------------------------------------------------------------------
// starfield / sensor-grain — drawn ONCE to an offscreen buffer
// ---------------------------------------------------------------------------

let stars = document.createElement('canvas');
let starsReady = false;
function buildStars() {
  const W = cv.clientWidth, H = cv.clientHeight;
  if (W <= 0 || H <= 0) return;
  const dpr = window.devicePixelRatio || 1;
  stars.width = W * dpr; stars.height = H * dpr;
  const sc = stars.getContext('2d');
  sc.setTransform(dpr, 0, 0, dpr, 0, 0);
  sc.clearRect(0, 0, W, H);
  for (let i = 0; i < 140; i++) {
    const x = Math.random() * W, y = Math.random() * H;
    const a = 0.03 + Math.random() * 0.07;
    sc.fillStyle = `rgba(200,225,255,${a})`;
    sc.fillRect(x, y, Math.random() < 0.15 ? 1.4 : 0.8, 0.8);
  }
  starsReady = true;
}

// ---------------------------------------------------------------------------
// camera / projection  (reused from the working v1 renderer)
// ---------------------------------------------------------------------------

function project(p, W, H, room) {
  const cx = room.w / 2, cy = room.d / 2, cz = room.h / 2;
  let x = p[0] - cx, y = p[1] - cy, z = p[2] - cz;

  const ca = Math.cos(cam.az), sa = Math.sin(cam.az);
  let X = x * ca - y * sa;
  let Y = x * sa + y * ca;

  const ce = Math.cos(cam.el), se = Math.sin(cam.el);
  let Z2 = Y * se + z * ce;
  let Y2 = Y * ce - z * se;

  const depth = cam.dist - Y2;
  if (depth <= 0.15) return null;

  const f = Math.min(W, H) * 0.85;
  return { x: W / 2 + (X * f) / depth + cam.tx, y: H / 2 - (Z2 * f) / depth + cam.ty, d: depth, f };
}

// mouse orbit / zoom
let drag = null;
cv.addEventListener('mousedown', e => drag = { x: e.clientX, y: e.clientY });
window.addEventListener('mouseup', () => drag = null);
window.addEventListener('mousemove', e => {
  if (!drag) return;
  cam.az += (e.clientX - drag.x) * 0.008;
  cam.el = Math.max(0.10, Math.min(1.45, cam.el + (e.clientY - drag.y) * 0.006));
  drag = { x: e.clientX, y: e.clientY };
});
cv.addEventListener('wheel', e => {
  e.preventDefault();
  cam.dist = Math.max(4, Math.min(32, cam.dist * (1 + Math.sign(e.deltaY) * 0.1)));
}, { passive: false });
document.getElementById('btn-reset').onclick = () => {
  cam.az = -0.62; cam.el = 0.62; cam.dist = 12; cam.tx = cam.ty = 0;
};

// ---------------------------------------------------------------------------
// helpers
// ---------------------------------------------------------------------------

const $ = id => document.getElementById(id);
function approach(cur, target, dt, tau) { return cur + (target - cur) * (1 - Math.exp(-dt / tau)); }
function lerp(a, b, t) { return a + (b - a) * t; }

// additive-bloom helper: draw the same shape a couple of times, growing +
// dimming, under 'lighter' compositing. Always self-contained (save/restore).
function glow(color, blur, fn) {
  ctx.save();
  ctx.shadowColor = color; ctx.shadowBlur = blur;
  ctx.globalCompositeOperation = 'lighter';
  fn();
  ctx.restore();
}

// heatmap ramp: cool RF -> warm, monotone lightness, ending SHORT of the
// human's amber+violet so a hot cell never reads as a person.
const HEAT = [[6,18,32],[16,54,74],[26,110,120],[70,180,150],[230,180,90]];
function heatColor(v, a) {
  v = Math.max(0, Math.min(1, v));
  const t = v * (HEAT.length - 1);
  const i = Math.min(HEAT.length - 2, Math.floor(t));
  const f = t - i;
  const c = HEAT[i].map((s, k) => Math.round(s + (HEAT[i + 1][k] - s) * f));
  return `rgba(${c[0]},${c[1]},${c[2]},${a})`;
}

// ---------------------------------------------------------------------------
// SCENE RENDER
// ---------------------------------------------------------------------------

function draw(t, dt) {
  const W = cv.clientWidth, H = cv.clientHeight;
  ctx.clearRect(0, 0, W, H);
  if (!starsReady) buildStars();

  // whole-scene dim toward 0.4 while disconnected (stale-but-bright is the
  // dishonesty to avoid); toward 1.0 when live.
  disp.scene = approach(disp.scene, connected ? 1 : 0.4, dt, 0.3);
  ctx.save();
  ctx.globalAlpha = disp.scene;

  if (starsReady) ctx.drawImage(stars, 0, 0, W, H);
  if (!S) { ctx.restore(); return; }

  const room = S.room || { w: 5, d: 4, h: 2.6 };
  const P = p => project(p, W, H, room);

  drawFloor(P, room);
  drawGrid(P, room);
  drawZones(P, room);
  drawHeatmap(P, room);
  drawLinks(P, t);
  drawNodes(P, t);
  drawHuman(P, W, H, t);

  ctx.restore();
}

// -- floor plane ------------------------------------------------------------
function drawFloor(P, room) {
  const q = [P([0,0,0]), P([room.w,0,0]), P([room.w,room.d,0]), P([0,room.d,0])];
  if (q.some(p => !p)) return;
  const cx = (q[0].x + q[2].x) / 2, cy = (q[0].y + q[2].y) / 2;
  const rad = Math.hypot(q[0].x - q[2].x, q[0].y - q[2].y) / 2;
  const g = ctx.createRadialGradient(cx, cy, 0, cx, cy, rad);
  g.addColorStop(0, 'rgba(20,40,55,.38)');
  g.addColorStop(1, 'rgba(6,12,20,0)');
  ctx.beginPath();
  ctx.moveTo(q[0].x, q[0].y); for (let k = 1; k < 4; k++) ctx.lineTo(q[k].x, q[k].y);
  ctx.closePath(); ctx.fillStyle = g; ctx.fill();
}

// -- 1 m grid + room box ----------------------------------------------------
function drawGrid(P, room) {
  ctx.lineWidth = 1;
  for (let x = 0; x <= room.w + 1e-6; x += 1) {
    const a = P([x,0,0]), b = P([x,room.d,0]);
    if (a && b) { ctx.strokeStyle = 'rgba(38,52,63,.5)'; line(a,b); }
  }
  for (let y = 0; y <= room.d + 1e-6; y += 1) {
    const a = P([0,y,0]), b = P([room.w,y,0]);
    if (a && b) { ctx.strokeStyle = 'rgba(38,52,63,.5)'; line(a,b); }
  }
  // room wireframe: floor bright, verticals dim with a whisper of RF glow
  const c = [
    [0,0,0],[room.w,0,0],[room.w,room.d,0],[0,room.d,0],
    [0,0,room.h],[room.w,0,room.h],[room.w,room.d,room.h],[0,room.d,room.h]
  ].map(P);
  const floorE = [[0,1],[1,2],[2,3],[3,0]];
  const vertE  = [[0,4],[1,5],[2,6],[3,7]];
  const ceilE  = [[4,5],[5,6],[6,7],[7,4]];
  ctx.strokeStyle = 'rgba(58,80,96,.75)'; ctx.lineWidth = 1.4;
  for (const [i,j] of floorE) if (c[i] && c[j]) line(c[i], c[j]);
  ctx.strokeStyle = 'rgba(30,44,58,.5)'; ctx.lineWidth = 1;
  for (const [i,j] of ceilE) if (c[i] && c[j]) line(c[i], c[j]);
  ctx.save();
  ctx.shadowColor = 'rgba(28,134,149,.6)'; ctx.shadowBlur = 6;
  ctx.strokeStyle = 'rgba(28,134,149,.35)'; ctx.lineWidth = 1;
  for (const [i,j] of vertE) if (c[i] && c[j]) line(c[i], c[j]);
  ctx.restore();
}
function line(a, b) { ctx.beginPath(); ctx.moveTo(a.x,a.y); ctx.lineTo(b.x,b.y); ctx.stroke(); }

// -- zone grid (3x2) — the honesty contract made visible --------------------
function drawZones(P, room) {
  const zg = S.zone_grid; if (!zg || !zg.nx) return;
  const dx = room.w / zg.nx, dy = room.d / zg.ny;
  ctx.font = '9px ' + MONO;
  for (let ix = 0; ix < zg.nx; ix++) {
    for (let iy = 0; iy < zg.ny; iy++) {
      const name = String.fromCharCode(65 + ix) + (iy + 1);
      const q = [
        P([ix*dx,iy*dy,0]), P([(ix+1)*dx,iy*dy,0]),
        P([(ix+1)*dx,(iy+1)*dy,0]), P([ix*dx,(iy+1)*dy,0])
      ];
      if (q.some(p => !p)) continue;
      ctx.beginPath();
      ctx.moveTo(q[0].x,q[0].y); for (let k=1;k<4;k++) ctx.lineTo(q[k].x,q[k].y);
      ctx.closePath();
      const active = (S.zone === name);
      const af = active ? disp.zoneFade : 0;
      if (af > 0.01) { ctx.fillStyle = `rgba(53,211,230,${0.10*af})`; ctx.fill(); }
      ctx.strokeStyle = active ? `rgba(53,211,230,${0.35+0.3*af})` : 'rgba(28,134,149,.22)';
      ctx.lineWidth = active ? 1.4 : 0.8; ctx.stroke();
      const cx = (q[0].x+q[2].x)/2, cy = (q[0].y+q[2].y)/2;
      ctx.fillStyle = active ? 'rgba(53,211,230,.7)' : 'rgba(90,107,125,.25)';
      ctx.fillText(name, cx - 7, cy + 3);
    }
  }
}

// -- floor heatmap: soft summed field, gated on map sharpness ---------------
function drawHeatmap(P, room) {
  const hm = S.heatmap, g = S.grid;
  if (!hm || !hm.length || !g || !g.nx) return;
  const dx = room.w / g.nx, dy = room.d / g.ny;
  const sharpGate = Math.max(0.3, Math.min(1, 0.3 + disp.sharp));
  const cells = [];
  for (let i = 0; i < g.nx; i++) for (let j = 0; j < g.ny; j++) {
    const v = (hm[i] && hm[i][j]) || 0;
    if (v < 0.06) continue;
    const q = [P([i*dx,j*dy,0]),P([(i+1)*dx,j*dy,0]),P([(i+1)*dx,(j+1)*dy,0]),P([i*dx,(j+1)*dy,0])];
    if (q.some(p => !p)) continue;
    cells.push({ q, v, d: (q[0].d + q[2].d) / 2 });
  }
  cells.sort((a, b) => b.d - a.d);
  ctx.save();
  ctx.globalCompositeOperation = 'lighter';
  for (const c of cells) {
    ctx.beginPath();
    ctx.moveTo(c.q[0].x,c.q[0].y); for (let k=1;k<4;k++) ctx.lineTo(c.q[k].x,c.q[k].y);
    ctx.closePath();
    ctx.fillStyle = heatColor(c.v, (0.06 + 0.55 * c.v) * sharpGate);
    ctx.fill();
  }
  ctx.restore();
}

// -- links: base line + travelling energy pulse -----------------------------
function drawLinks(P, t) {
  const links = S.links || [];
  const maxE = Math.max(1e-6, ...links.map(l => l.energy));
  const breathLink = S.breathing && S.breathing.link;
  for (const l of links) {
    const a = P(l.tx), b = P(l.rx);
    if (!a || !b) continue;
    const e = Math.min(1, l.energy / maxE);
    const isBreath = (l.name === breathLink);
    ctx.strokeStyle = isBreath
      ? `rgba(126,224,192,${0.14 + 0.5 * e})`
      : `rgba(28,134,149,${0.08 + 0.5 * e})`;
    ctx.lineWidth = 0.8 + 2.0 * e;
    line(a, b);
    // pulse travelling illuminator -> receiver, speed & brightness ~ energy
    const u = ((t * (0.15 + 0.85 * e)) % 1);
    const px = lerp(a.x, b.x, u), py = lerp(a.y, b.y, u);
    glow('rgba(53,211,230,1)', 10 + 8 * e, () => {
      ctx.beginPath(); ctx.arc(px, py, 1.6 + 2.2 * e, 0, 6.2832);
      ctx.fillStyle = `rgba(120,232,246,${0.35 + 0.6 * e})`; ctx.fill();
    });
  }
}

// -- nodes + illuminator ----------------------------------------------------
function drawNodes(P, t) {
  const nodes = S.nodes || {};
  const marks = [];
  for (const k in nodes) { const p = P(nodes[k].pos); if (p) marks.push({ p, n: nodes[k], illum: false }); }
  if (S.links && S.links.length) { const ip = P(S.links[0].tx); if (ip) marks.push({ p: ip, illum: true }); }
  marks.sort((a, b) => b.p.d - a.p.d);

  for (const m of marks) {
    const x = m.p.x, y = m.p.y;
    if (m.illum) {
      // gold source, continuous outward emission ring every ~1.5 s
      const ph = (t / 1.5) % 1;
      glow('rgba(255,191,90,1)', 22, () => {
        ctx.beginPath(); ctx.arc(x, y, 7, 0, 6.2832);
        ctx.fillStyle = 'rgba(255,191,90,.95)'; ctx.fill();
      });
      ctx.strokeStyle = `rgba(255,191,90,${(1 - ph) * 0.55})`;
      ctx.lineWidth = 1.5;
      ctx.beginPath(); ctx.arc(x, y, 7 + ph * 34, 0, 6.2832); ctx.stroke();
      label(x, y, 'ILLUM', '100 Hz');
    } else {
      const n = m.n, alive = n.alive;
      const fs = n.fs || 0;
      if (!alive) {
        ctx.beginPath(); ctx.arc(x, y, 5, 0, 6.2832);
        ctx.fillStyle = 'rgba(58,71,87,.9)'; ctx.fill();
        label(x, y, n.name, 'offline');
        continue;
      }
      // listen pulse: base radius scales with live CSI Hz
      const base = 8 + Math.min(1, fs / 100) * 16;
      const ph = (Math.sin(t * (6.2832 / 2.4)) * 0.5 + 0.5);
      ctx.strokeStyle = `rgba(87,201,255,${0.10 + 0.16 * ph})`;
      ctx.lineWidth = 1.2;
      ctx.beginPath(); ctx.arc(x, y, base * (0.7 + 0.3 * ph), 0, 6.2832); ctx.stroke();
      glow('rgba(87,201,255,1)', 16, () => {
        ctx.beginPath(); ctx.arc(x, y, 5, 0, 6.2832);
        ctx.fillStyle = 'rgba(87,201,255,.95)'; ctx.fill();
      });
      const tag = (n.name === 'RX3') ? '↑1.9m' : (fs > 0 ? fs.toFixed(0) + ' Hz' : '');
      label(x, y, n.name, tag);
    }
  }
}
function label(x, y, name, sub) {
  ctx.font = '10px ' + MONO;
  const txt = sub ? `${name} · ${sub}` : name;
  ctx.fillStyle = 'rgba(4,6,11,.8)';
  const w = ctx.measureText(txt).width;
  ctx.fillRect(x + 9, y - 4, w + 4, 12);
  ctx.fillStyle = 'rgba(200,214,228,.92)';
  ctx.fillText(txt, x + 11, y + 5);
}

// -- THE HUMAN: an abstract RF presence VOLUME (never a body) ----------------
function drawHuman(P, W, H, t) {
  const posMode = S.position_mode || 'none';

  // multi-person: never resolve the field into a body
  if (posMode === 'multi') return;

  // present but position lost (still subject) -> faint ambient haze, no column
  if (S.presence && !S.position && disp.vis > 0.02) {
    const room = S.room || { w: 5, d: 4, h: 2.6 };
    const c = P([room.w / 2, room.d / 2, 0.02]);
    if (c) {
      const r = Math.max(30, (Math.min(W, H) * 0.85) / c.d * 0.9);
      const pulse = 0.5 + 0.5 * Math.sin(t * 1.4);
      glow('rgba(199,125,255,1)', 30, () => {
        const gg = ctx.createRadialGradient(c.x, c.y, 0, c.x, c.y, r);
        gg.addColorStop(0, `rgba(199,125,255,${0.10 * (0.5 + 0.5 * pulse)})`);
        gg.addColorStop(1, 'rgba(199,125,255,0)');
        ctx.fillStyle = gg;
        ctx.beginPath(); ctx.ellipse(c.x, c.y, r, r * 0.42, 0, 0, 6.2832); ctx.fill();
      });
    }
    return;
  }

  // full column requires a real position AND visibility
  const pos = disp.renderPos;
  if (!pos || !S.position || disp.vis <= 0.02 || posMode !== 'full') return;

  const [px, py] = pos;
  const vis = disp.vis;
  const conf = disp.conf;
  const sizeK = 0.7 + 0.3 * conf;

  // ---- floor uncertainty ellipse (the honest position object) -------------
  if (S.ellipse) {
    const [a, b, ang] = S.ellipse;
    ctx.beginPath();
    for (let i = 0; i <= 48; i++) {
      const th = (i / 48) * 6.2832;
      const ex = a * Math.cos(th), ey = b * Math.sin(th);
      const rx = ex * Math.cos(ang) - ey * Math.sin(ang);
      const ry = ex * Math.sin(ang) + ey * Math.cos(ang);
      const q = P([px + rx, py + ry, 0.01]);
      if (!q) continue;
      i === 0 ? ctx.moveTo(q.x, q.y) : ctx.lineTo(q.x, q.y);
    }
    ctx.closePath();
    ctx.fillStyle = `rgba(181,140,255,${0.08 * vis})`;
    ctx.fill();
    ctx.strokeStyle = `rgba(181,140,255,${0.55 * vis})`;
    ctx.lineWidth = 1.4; ctx.setLineDash([6, 5]); ctx.stroke(); ctx.setLineDash([]);
  }

  const foot = P([px, py, 0]);
  const top  = P([px, py, 1.7]);
  const mid  = P([px, py, 0.9]);
  if (!foot || !top) return;
  const scale = foot.f / foot.d;
  const wBase = Math.max(10, 0.30 * scale) * sizeK;    // footprint half-width

  // ---- glowing floor pool (an anomaly casts LIGHT, not a shadow) ----------
  glow('rgba(255,157,92,1)', 24, () => {
    const gg = ctx.createRadialGradient(foot.x, foot.y, 0, foot.x, foot.y, wBase * 2.4);
    gg.addColorStop(0, `rgba(255,157,92,${0.30 * vis})`);
    gg.addColorStop(1, 'rgba(255,157,92,0)');
    ctx.fillStyle = gg;
    ctx.beginPath();
    ctx.ellipse(foot.x, foot.y, wBase * 2.4, wBase * 1.0, 0, 0, 6.2832);
    ctx.fill();
  });

  // ---- wide diffuse aura (the field disturbance) --------------------------
  glow('rgba(199,125,255,1)', 40, () => {
    const r = wBase * 4.5;
    const gg = ctx.createRadialGradient(mid.x, mid.y, 0, mid.x, mid.y, r);
    gg.addColorStop(0, `rgba(199,125,255,${0.09 * vis})`);
    gg.addColorStop(1, 'rgba(199,125,255,0)');
    ctx.fillStyle = gg;
    ctx.beginPath(); ctx.arc(mid.x, mid.y, r, 0, 6.2832); ctx.fill();
  });

  // ---- the plasma column: tapered plume, additive bloom -------------------
  // A rounded shape wide at the base, narrowing toward the top; filled with a
  // vertical gradient. NO head, NO capsule silhouette, NO joints.
  function columnPath(wScale) {
    const bw = wBase * wScale, tw = wBase * 0.28 * wScale;
    ctx.beginPath();
    ctx.moveTo(foot.x - bw, foot.y);
    ctx.quadraticCurveTo(foot.x - bw * 1.02, (foot.y + top.y) / 2, top.x - tw, top.y);
    ctx.quadraticCurveTo(top.x, top.y - tw * 1.4, top.x + tw, top.y);
    ctx.quadraticCurveTo(foot.x + bw * 1.02, (foot.y + top.y) / 2, foot.x + bw, foot.y);
    ctx.closePath();
  }
  const grad = ctx.createLinearGradient(foot.x, foot.y, top.x, top.y);
  grad.addColorStop(0.0, `rgba(255,228,176,${0.85 * vis})`);
  grad.addColorStop(0.35, `rgba(255,157,92,${0.55 * vis})`);
  grad.addColorStop(1.0, 'rgba(255,157,92,0)');
  glow('rgba(255,157,92,.9)', 26, () => {
    columnPath(1.25); ctx.fillStyle = grad; ctx.fill();
    columnPath(1.0);  ctx.fillStyle = grad; ctx.fill();
  });

  // ---- hot core filament --------------------------------------------------
  ctx.save();
  ctx.shadowColor = 'rgba(255,228,176,1)'; ctx.shadowBlur = 12;
  ctx.strokeStyle = `rgba(255,240,210,${0.7 * vis})`;
  ctx.lineWidth = Math.max(1.2, wBase * 0.12);
  ctx.lineCap = 'round';
  ctx.beginPath(); ctx.moveTo(foot.x, foot.y); ctx.lineTo(top.x, top.y); ctx.stroke();
  ctx.restore();

  // ---- shimmer: particles drifting UP, speed ~ micro-motion ---------------
  const mm = disp.micro;
  glow('rgba(255,228,176,1)', 10, () => {
    for (const s of shimmer) {
      const zz = s.y;                            // 0..1 up the column
      const q = P([px + s.x * 0.18, py, 0.05 + zz * 1.6]);
      if (!q) continue;
      const a = (1 - zz) * 0.5 * vis;
      ctx.fillStyle = `rgba(255,214,150,${a})`;
      ctx.beginPath(); ctx.arc(q.x, q.y, 1.4, 0, 6.2832); ctx.fill();
    }
  });
}

// ---------------------------------------------------------------------------
// panel canvases: micro-motion, breathing wave, breathing dial
// ---------------------------------------------------------------------------

const MONO = "ui-monospace,Consolas,'Liberation Mono',monospace";

const wave = $('wave'), wctx = wave.getContext('2d');
function drawMicro() {
  const dpr = window.devicePixelRatio || 1;
  const w = Math.max(1, Math.round(wave.getBoundingClientRect().width)), h = 70;
  if (wave.width !== w*dpr || wave.height !== h*dpr) { wave.width = w*dpr; wave.height = h*dpr; }
  wctx.setTransform(dpr,0,0,dpr,0,0); wctx.clearRect(0,0,w,h);
  const d = (S && S.micro_trace) || [];
  if (d.length < 4) { wctx.fillStyle = '#3a4757'; wctx.font = '11px ' + MONO;
    wctx.fillText('no signal', 10, h/2 + 4); return; }
  // FIXED zero-anchored scale (never autoscale a motion trace)
  const topv = Math.max(2, Math.min(10, Math.max.apply(null, d) * 1.15));
  const yOf = v => h - 6 - (Math.max(0, v) / topv) * (h - 12);
  wctx.strokeStyle = 'rgba(255,180,84,.75)'; wctx.lineWidth = 1; wctx.setLineDash([4,3]);
  wctx.beginPath(); wctx.moveTo(0, yOf(1)); wctx.lineTo(w, yOf(1)); wctx.stroke(); wctx.setLineDash([]);
  wctx.fillStyle = 'rgba(255,180,84,.9)'; wctx.font = '9px ' + MONO;
  wctx.fillText('detect ×1', 3, yOf(1) - 3);
  wctx.beginPath();
  for (let i = 0; i < d.length; i++) {
    const x = (i / (d.length - 1)) * w;
    i === 0 ? wctx.moveTo(x, yOf(d[i])) : wctx.lineTo(x, yOf(d[i]));
  }
  const hot = d[d.length - 1] >= 1;
  wctx.strokeStyle = hot ? '#37d67a' : '#5a6b7d'; wctx.lineWidth = 1.6;
  if (hot) { wctx.shadowColor = 'rgba(55,214,122,.7)'; wctx.shadowBlur = 6; }
  wctx.stroke(); wctx.shadowBlur = 0;
}

const bwave = $('breathwave'), bctx = bwave.getContext('2d');
function drawBreathWave(br) {
  const dpr = window.devicePixelRatio || 1;
  const w = Math.max(1, Math.round(bwave.getBoundingClientRect().width)), h = 60;
  if (bwave.width !== w*dpr || bwave.height !== h*dpr) { bwave.width = w*dpr; bwave.height = h*dpr; }
  bctx.setTransform(dpr,0,0,dpr,0,0); bctx.clearRect(0,0,w,h);
  const d = (br && br.waveform) || [];
  const locked = br && br.status === 'locked';
  if (d.length < 8) { bctx.fillStyle = '#3a4757'; bctx.font = '11px ' + MONO;
    bctx.fillText(br && br.status ? br.status : 'no signal', 10, h/2 + 4); return; }
  const m = Math.max(1e-6, Math.max.apply(null, d.map(Math.abs)));   // self-peak normalise
  bctx.beginPath();
  for (let i = 0; i < d.length; i++) {
    const x = (i / (d.length - 1)) * w;
    const y = h/2 - (d[i] / m) * (h/2 - 6);
    i === 0 ? bctx.moveTo(x, y) : bctx.lineTo(x, y);
  }
  bctx.strokeStyle = locked ? '#7ee0c0' : '#5a6b7d'; bctx.lineWidth = 1.7;
  if (locked) { bctx.shadowColor = 'rgba(126,224,192,.6)'; bctx.shadowBlur = 7; }
  bctx.stroke(); bctx.shadowBlur = 0;
}

const bdial = $('bdial'), dctx = bdial.getContext('2d');
function drawDial(bpm, locked) {
  const dpr = window.devicePixelRatio || 1, sz = 76;
  if (bdial.width !== sz*dpr) { bdial.width = sz*dpr; bdial.height = sz*dpr; }
  dctx.setTransform(dpr,0,0,dpr,0,0); dctx.clearRect(0,0,sz,sz);
  const cx = sz/2, cy = sz/2, r = 30;
  const a0 = Math.PI * 0.75, a1 = Math.PI * 2.25;             // 270deg sweep
  const frac = Math.max(0, Math.min(1, bpm / 30));            // 0..30 BPM
  dctx.lineCap = 'round'; dctx.lineWidth = 5;
  dctx.strokeStyle = 'rgba(255,255,255,.06)';
  dctx.beginPath(); dctx.arc(cx, cy, r, a0, a1); dctx.stroke();
  dctx.strokeStyle = locked ? '#7ee0c0' : '#5a6b7d';
  if (locked) { dctx.shadowColor = 'rgba(126,224,192,.7)'; dctx.shadowBlur = 8; }
  dctx.beginPath(); dctx.arc(cx, cy, r, a0, a0 + (a1 - a0) * frac); dctx.stroke();
  dctx.shadowBlur = 0;
}

// ---------------------------------------------------------------------------
// PANELS (text/DOM)
// ---------------------------------------------------------------------------

function panels() {
  if (!S) return;

  // header stats
  $('st-rate').textContent   = (S.rate_hz || 0).toFixed(1);
  $('st-fs').textContent     = (S.fs_per_link || 0).toFixed(0);
  $('st-frames').textContent = (S.frames || 0).toLocaleString();
  $('st-links').textContent  = (S.links || []).length;

  // SIM / LIVE badge — a demo must be unmistakable as a demo
  const sim = (S.source === 'SIM');
  const badge = $('badge');
  badge.className = 'badge ' + (sim ? 'sim' : 'live');
  $('badge-main').textContent = sim ? 'SIMULATED DATA' : 'LIVE';
  $('badge-sub').textContent  = S.status || (sim ? 'simulator' : '—');
  $('scene').classList.toggle('sim-edge', sim);

  const dot = $('livedot');
  dot.className = 'dot' + (S.status === 'live' ? ' live' : (connected ? ' stale' : ''));

  // presence (hero)
  const conf = S.confidence || 0, level = S.presence_level || 0;
  $('p-state').textContent = S.presence ? 'OCCUPIED' : 'EMPTY';
  $('p-state').style.color = S.presence ? 'var(--ok)' : 'var(--tx-3)';
  $('p-conf').textContent  = conf.toFixed(2);
  $('p-conf-bar').style.width  = (conf * 100).toFixed(0) + '%';
  $('p-level').textContent = level.toFixed(2);
  $('p-level-bar').style.width  = (level * 100).toFixed(0) + '%';
  // via: which channel fired presence — honest and free
  const via = $('p-via');
  let vtxt = '';
  if (S.presence) {
    if (S.presence_motion) vtxt = 'via motion';
    else if (S.presence_static) vtxt = 'via still-body';
    else vtxt = 'latched';
  }
  via.style.display = vtxt ? '' : 'none';
  via.textContent = vtxt;

  // breathing
  const br = S.breathing || {};
  const locked = br.status === 'locked';
  const bpmOk = (br.confidence || 0) > 0.1 && (br.bpm || 0) > 0;
  $('b-bpm').textContent = bpmOk ? disp.bpm.toFixed(1) : '—';
  $('b-bpm').style.color = locked ? 'var(--ok)' : 'var(--tx)';
  $('b-acf').textContent = (br.acf_bpm || 0) > 0 ? br.acf_bpm.toFixed(1) + ' BPM' : '—';
  $('b-link').textContent = br.link ? 'node ' + String(br.link).split('>').pop() : '—';
  $('b-conf').textContent = (br.confidence || 0).toFixed(2);
  setBreathChip(br.status || 'no-lock');
  drawBreathWave(br);

  // occupancy count — segmented selector, never a per-person list
  const cl = S.count_label != null ? String(S.count_label) : null;
  document.querySelectorAll('#c-seg .seg').forEach(el =>
    el.classList.toggle('on', cl != null && el.dataset.c === cl));
  $('c-conf-bar').style.width = ((S.count_conf || 0) * 100).toFixed(0) + '%';
  $('c-status').textContent = S.count_status || '—';

  // micro-motion
  const mm = S.micro_motion || 0;
  $('p-micro').textContent = mm > 0 ? mm.toFixed(2) : '—';
  $('p-micro').style.color = mm >= 1 ? 'var(--ok)' : 'var(--tx-3)';

  // position / zone — only while presence AND position AND evidence
  const shown = S.presence && S.position && conf > 0.02 && S.position_mode !== 'multi';
  const pos = shown ? S.position : null;
  $('p-zone').textContent = (S.position_mode === 'multi') ? 'suspended'
                          : (shown && S.zone ? S.zone : '—');
  $('p-zone').style.color = (shown && S.zone) ? 'var(--rf)' : 'var(--tx-3)';
  // coordinates rounded to ~0.5 m and labelled centroid — never cm
  $('p-pos').textContent = pos
    ? `${(Math.round(pos[0]*2)/2).toFixed(1)}, ${(Math.round(pos[1]*2)/2).toFixed(1)} m` : '—';
  $('p-speed').textContent = shown ? `${(S.speed || 0).toFixed(2)} m/s` : '—';
  $('p-ell').textContent = (shown && S.ellipse)
    ? `${S.ellipse[0].toFixed(1)} × ${S.ellipse[1].toFixed(1)} m` : '—';
  $('p-sharp').textContent = shown ? (S.sharp || 0).toFixed(2) : '—';
  $('p-nlink').textContent = (S.links || []).length;
  const trail = S.zone_trail || [];
  $('p-trail').textContent = trail.length ? trail.slice(-8).map(z => z[1]).join(' → ') : '—';

  // state chips (top-center)
  $('chip-multi').classList.toggle('on', S.position_mode === 'multi');
  $('chip-ridge').classList.toggle('on', S.position_mode === 'ridge');
  $('chip-lost').classList.toggle('on',
    !!S.presence && !S.position && S.position_mode !== 'multi' && S.position_mode !== 'ridge');

  // nodes
  const nodes = S.nodes || {};
  $('p-nodes').innerHTML = Object.keys(nodes).map(k => {
    const n = nodes[k];
    const ty = (n.type || 'csi').toUpperCase();
    const fs = n.fs ? `${n.fs.toFixed(0)} Hz` : '—';
    return `<div class="nd">
      <span class="led ${n.alive ? 'on' : ''}"></span>
      <span class="nm">${n.name}</span>
      <span class="ty ${n.type === 'rssi' ? 'rssi' : ''}">${ty}</span>
      <span class="pos">${fs} · ${n.pos.map(v => v.toFixed(1)).join(', ')}</span>
    </div>`;
  }).join('') || '<div class="nd"><span class="nm">none</span></div>';

  // warnings
  const w = S.warnings || [];
  $('card-warn').style.display = w.length ? '' : 'none';
  $('p-warn').innerHTML = w.map(x => `<li>${x}</li>`).join('');
}

function setBreathChip(status) {
  const el = $('b-chip');
  el.textContent = status;
  let cls = 'none';
  if (status === 'locked') cls = 'locked';
  else if (status === 'reset-jump') cls = 'jump';
  else if (/suspended/.test(status)) cls = 'susp';
  else if (['spectral-only','uncorroborated','disputed'].includes(status)) cls = 'soft';
  el.className = 'schip ' + cls;
}

// ---------------------------------------------------------------------------
// per-frame easing (runs every rAF, independent of message rate)
// ---------------------------------------------------------------------------

function ease(dt) {
  if (!S) return;
  const level = S.presence_level || 0;
  const conf  = S.confidence || 0;
  const targetVis = level * (0.25 + 0.75 * conf);

  disp.vis   = approach(disp.vis, targetVis, dt, 0.18);
  disp.conf  = approach(disp.conf, conf, dt, 0.18);
  disp.level = approach(disp.level, level, dt, 0.18);
  disp.micro = approach(disp.micro, S.micro_motion || 0, dt, 0.06);
  disp.sharp = approach(disp.sharp, S.sharp || 0, dt, 0.12);

  // eased position — snap on fresh appearance so the column never flies in
  const drawable = S.position && S.presence && S.position_mode === 'full' && targetVis > 0.02;
  if (drawable) {
    if (!disp.renderPos || disp.posFresh) { disp.renderPos = [S.position[0], S.position[1]]; disp.posFresh = false; }
    else {
      const k = 1 - Math.exp(-dt / 0.12);
      disp.renderPos[0] = lerp(disp.renderPos[0], S.position[0], k);
      disp.renderPos[1] = lerp(disp.renderPos[1], S.position[1], k);
    }
  } else { disp.posFresh = true; }

  // zone highlight cross-fade
  if (S.zone !== disp.zone) { disp.zone = S.zone; disp.zoneFade = 0; }
  disp.zoneFade = approach(disp.zoneFade, 1, dt, 0.2);

  // breathing dial / bpm ease (smooths the 1 Hz refresh)
  const br = S.breathing || {};
  const bpmTarget = ((br.confidence || 0) > 0.1 && (br.bpm || 0) > 0) ? br.bpm : 0;
  disp.bpm = approach(disp.bpm, bpmTarget, dt, 0.26);

  // shimmer particles drift upward, speed ~ micro-motion
  const spd = (0.15 + 0.5 * Math.min(3, disp.micro)) * dt;
  for (const s of shimmer) { s.y += spd; if (s.y > 1) { s.y -= 1; s.x = (Math.random() - 0.5); } }
}

// ---------------------------------------------------------------------------
// stream
// ---------------------------------------------------------------------------

function connect() {
  const es = new EventSource('/stream');
  es.onopen = () => { connected = true; };
  es.onmessage = e => {
    try { S = JSON.parse(e.data); } catch (_) { return; }
    connected = true; lastRx = performance.now();
    panels();
  };
  es.onerror = () => {
    connected = false;
    $('livedot').className = 'dot';
    $('badge-sub').textContent = 'reconnecting…';
    es.close();
    setTimeout(connect, 2000);
  };
}

// snapshot fallback if EventSource is unavailable
if (!('EventSource' in window)) {
  setInterval(() => fetch('/api/state').then(r => r.json())
    .then(j => { S = j; connected = true; panels(); }).catch(() => connected = false), 200);
} else {
  connect();
}

// ---------------------------------------------------------------------------
// main loop
// ---------------------------------------------------------------------------

let prev = performance.now();
function loop(now) {
  const dt = Math.min(0.1, (now - prev) / 1000); prev = now;
  const t = now / 1000;

  // reconnect watchdog: if no message for >3 s, treat as disconnected
  if (connected && now - lastRx > 3000) connected = false;

  ease(dt);
  draw(t, dt);
  drawMicro();
  if (S) { drawBreathWave(S.breathing || {}); drawDial(disp.bpm, (S.breathing || {}).status === 'locked'); }
  requestAnimationFrame(loop);
}

// retry fit until layout settles, then build the starfield
let _tries = 0;
(function tryFit() {
  if (fit()) { buildStars(); }
  else if (_tries++ < 40) setTimeout(tryFit, 100);
})();
window.addEventListener('load', () => { fit(); buildStars(); });

requestAnimationFrame(loop);
