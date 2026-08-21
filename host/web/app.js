/* ===========================================================================
 *  Plug-and-Play RuView — dashboard
 *  Zero dependencies. Canvas 2D with a hand-rolled perspective projection,
 *  so you can read every line and change it without fighting a framework.
 *
 *  THE ONE RULE THIS FILE OBEYS
 *  ----------------------------
 *  Never draw more certainty than was measured.
 *
 *  RuView floored its confidence at 0.4 and rendered a fully articulated
 *  human skeleton above 0.3, so a convincing person appeared on screen
 *  whenever a fan tripped the presence gate. The failure was invisible to
 *  the user, which is the worst property a sensor UI can have.
 *
 *  Here, opacity and ellipse size are driven by the actual estimate. At zero
 *  confidence nothing is drawn at all and the view says so.
 * =========================================================================== */

// ---------------------------------------------------------------------------
// state
// ---------------------------------------------------------------------------

let S = null;
const cam = { az: -0.62, el: 0.50, dist: 12.5, tx: 0, ty: 0 };

const cv  = document.getElementById('view');
const ctx = cv.getContext('2d');
const wave = document.getElementById('wave');
const wctx = wave.getContext('2d');

function fit() {
  const dpr = window.devicePixelRatio || 1;
  const r = cv.getBoundingClientRect();
  if (r.width > 0) {
    cv.width = r.width * dpr; cv.height = r.height * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }
  return r.width > 0;
}
window.addEventListener('resize', fit);

// ---------------------------------------------------------------------------
// camera / projection
// ---------------------------------------------------------------------------

function project(p, W, H, room) {
  // centre the room at the origin, z up
  const cx = room.w / 2, cy = room.d / 2, cz = room.h / 2;
  let x = p[0] - cx, y = p[1] - cy, z = p[2] - cz;

  // yaw then pitch
  const ca = Math.cos(cam.az), sa = Math.sin(cam.az);
  let X = x * ca - y * sa;
  let Y = x * sa + y * ca;

  const ce = Math.cos(cam.el), se = Math.sin(cam.el);
  let Z2 = Y * se + z * ce;
  let Y2 = Y * ce - z * se;

  const depth = cam.dist - Y2;
  if (depth <= 0.15) return null;

  const f = Math.min(W, H) * 0.85;
  return {
    x: W / 2 + (X * f) / depth + cam.tx,
    y: H / 2 - (Z2 * f) / depth + cam.ty,
    d: depth
  };
}

// mouse
let drag = null;
cv.addEventListener('mousedown', e => drag = { x: e.clientX, y: e.clientY });
window.addEventListener('mouseup', () => drag = null);
window.addEventListener('mousemove', e => {
  if (!drag) return;
  cam.az += (e.clientX - drag.x) * 0.008;
  cam.el = Math.max(0.06, Math.min(1.45, cam.el + (e.clientY - drag.y) * 0.006));
  drag = { x: e.clientX, y: e.clientY };
});
cv.addEventListener('wheel', e => {
  e.preventDefault();
  cam.dist = Math.max(4, Math.min(32, cam.dist * (1 + Math.sign(e.deltaY) * 0.1)));
}, { passive: false });
document.getElementById('btn-reset').onclick = () => {
  cam.az = -0.62; cam.el = 0.50; cam.dist = 12.5; cam.tx = cam.ty = 0;
};

// ---------------------------------------------------------------------------
// colour helpers
// ---------------------------------------------------------------------------

function heatColor(v, a) {
  // 0 -> transparent blue, 1 -> hot amber. Perceptually monotone in lightness.
  v = Math.max(0, Math.min(1, v));
  const stops = [
    [  8,  22,  36],
    [ 22,  64, 110],
    [ 40, 128, 168],
    [200, 150,  60],
    [242, 140,  70],
  ];
  const t = v * (stops.length - 1);
  const i = Math.min(stops.length - 2, Math.floor(t));
  const f = t - i;
  const c = stops[i].map((s, k) => Math.round(s + (stops[i + 1][k] - s) * f));
  return `rgba(${c[0]},${c[1]},${c[2]},${a})`;
}

// ---------------------------------------------------------------------------
// draw
// ---------------------------------------------------------------------------

function draw() {
  const W = cv.clientWidth, H = cv.clientHeight;
  ctx.clearRect(0, 0, W, H);
  if (!S) return;

  const room = S.room || { w: 6, d: 5, h: 2.7 };
  const P = p => project(p, W, H, room);

  // ---- floor heatmap -----------------------------------------------------
  const hm = S.heatmap, g = S.grid;
  if (hm && hm.length && g && g.nx) {
    const dx = room.w / g.nx, dy = room.d / g.ny;
    const cells = [];
    for (let i = 0; i < g.nx; i++) {
      for (let j = 0; j < g.ny; j++) {
        const v = (hm[i] && hm[i][j]) || 0;
        if (v < 0.06) continue;
        const q = [
          P([i * dx, j * dy, 0]), P([(i + 1) * dx, j * dy, 0]),
          P([(i + 1) * dx, (j + 1) * dy, 0]), P([i * dx, (j + 1) * dy, 0])
        ];
        if (q.some(p => !p)) continue;
        cells.push({ q, v, d: (q[0].d + q[2].d) / 2 });
      }
    }
    cells.sort((a, b) => b.d - a.d);           // painter's algorithm
    for (const c of cells) {
      ctx.beginPath();
      ctx.moveTo(c.q[0].x, c.q[0].y);
      for (let k = 1; k < 4; k++) ctx.lineTo(c.q[k].x, c.q[k].y);
      ctx.closePath();
      ctx.fillStyle = heatColor(c.v, 0.10 + 0.62 * c.v);
      ctx.fill();
    }
  }

  // ---- floor grid --------------------------------------------------------
  ctx.strokeStyle = 'rgba(38,49,61,.85)';
  ctx.lineWidth = 1;
  const step = 1.0;
  for (let x = 0; x <= room.w + 1e-6; x += step) {
    const a = P([x, 0, 0]), b = P([x, room.d, 0]);
    if (a && b) { ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.stroke(); }
  }
  for (let y = 0; y <= room.d + 1e-6; y += step) {
    const a = P([0, y, 0]), b = P([room.w, y, 0]);
    if (a && b) { ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.stroke(); }
  }

  // ---- room wireframe ----------------------------------------------------
  const corners = [
    [0,0,0],[room.w,0,0],[room.w,room.d,0],[0,room.d,0],
    [0,0,room.h],[room.w,0,room.h],[room.w,room.d,room.h],[0,room.d,room.h]
  ].map(P);
  const edges = [[0,1],[1,2],[2,3],[3,0],[4,5],[5,6],[6,7],[7,4],[0,4],[1,5],[2,6],[3,7]];
  ctx.strokeStyle = 'rgba(58,72,88,.75)';
  ctx.lineWidth = 1.3;
  for (const [i, j] of edges) {
    if (!corners[i] || !corners[j]) continue;
    ctx.beginPath(); ctx.moveTo(corners[i].x, corners[i].y);
    ctx.lineTo(corners[j].x, corners[j].y); ctx.stroke();
  }

  // ---- links -------------------------------------------------------------
  const maxE = Math.max(1e-6, ...(S.links || []).map(l => l.energy));
  for (const l of (S.links || [])) {
    const a = P(l.tx), b = P(l.rx);
    if (!a || !b) continue;
    const t = Math.min(1, l.energy / maxE);
    ctx.strokeStyle = `rgba(63,185,80,${0.10 + 0.55 * t})`;
    ctx.lineWidth = 0.8 + 2.2 * t;
    ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.stroke();
  }

  // ---- nodes -------------------------------------------------------------
  const nodes = S.nodes || {};
  const marks = [];
  for (const k in nodes) {
    const n = nodes[k], p = P(n.pos);
    if (p) marks.push({ p, n, illum: false });
  }
  // illuminator, if we know where it is
  if (S.links && S.links.length) {
    const ip = P(S.links[0].tx);
    if (ip) marks.push({ p: ip, n: { name: 'ILLUM', alive: true }, illum: true });
  }
  marks.sort((a, b) => b.p.d - a.p.d);
  for (const m of marks) {
    const r = m.illum ? 7 : 5.5;
    ctx.beginPath(); ctx.arc(m.p.x, m.p.y, r, 0, 6.2832);
    ctx.fillStyle = m.illum ? '#d9a441' : (m.n.alive ? '#4d9fff' : '#3a4858');
    ctx.fill();
    ctx.strokeStyle = 'rgba(11,15,20,.9)'; ctx.lineWidth = 2; ctx.stroke();

    ctx.fillStyle = 'rgba(139,152,165,.9)';
    ctx.font = '10px ui-monospace,Consolas,monospace';
    ctx.fillText(m.n.name || '', m.p.x + 9, m.p.y + 3.5);
  }

  // ---- the person --------------------------------------------------------
  // Nothing is drawn unless there is evidence. This is the whole point.
  const conf = S.confidence || 0;
  const pos = S.position;
  const nd = document.getElementById('nodetect');

  if (!pos || conf <= 0.02 || !S.presence) {
    nd.classList.add('on');
    document.getElementById('nd-sub').textContent =
      `confidence ${conf.toFixed(2)} — nothing is being rendered`;
    return;
  }
  nd.classList.remove('on');

  const [px, py] = pos;

  // 95% confidence ellipse on the floor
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
    ctx.fillStyle = 'rgba(181,140,255,.10)';
    ctx.fill();
    ctx.strokeStyle = 'rgba(181,140,255,.62)';
    ctx.lineWidth = 1.4;
    ctx.setLineDash([6, 5]);
    ctx.stroke();
    ctx.setLineDash([]);
  }

  // A capsule, not a skeleton. We measured a position, so we draw a position.
  // Opacity tracks confidence, so a marginal detection LOOKS marginal.
  const alpha = 0.22 + 0.68 * conf;
  const hTop = 1.72, hBot = 0.02, rad = 0.24;

  const segs = [];
  for (let i = 0; i <= 14; i++) {
    const z = hBot + (hTop - hBot) * (i / 14);
    const q = P([px, py, z]);
    if (q) segs.push({ q, z });
  }
  if (segs.length > 1) {
    const scale = (Math.min(W, H) * 0.85) / segs[0].q.d;
    ctx.strokeStyle = `rgba(242,140,70,${alpha})`;
    ctx.lineWidth = Math.max(6, rad * 2 * scale);
    ctx.lineCap = 'round';
    ctx.beginPath();
    ctx.moveTo(segs[0].q.x, segs[0].q.y);
    for (const s of segs) ctx.lineTo(s.q.x, s.q.y);
    ctx.stroke();

    // head
    const head = P([px, py, hTop + 0.13]);
    if (head) {
      ctx.beginPath();
      ctx.arc(head.x, head.y, Math.max(5, 0.13 * scale), 0, 6.2832);
      ctx.fillStyle = `rgba(242,140,70,${alpha})`;
      ctx.fill();
    }

    // ground shadow
    const foot = P([px, py, 0]);
    if (foot) {
      ctx.beginPath();
      ctx.ellipse(foot.x, foot.y, Math.max(7, 0.3 * scale), Math.max(3, 0.13 * scale),
                  0, 0, 6.2832);
      ctx.fillStyle = `rgba(0,0,0,${0.35 * conf})`;
      ctx.fill();
    }
  }
}

// ---------------------------------------------------------------------------
// micro-motion trace
// ---------------------------------------------------------------------------

function drawWave() {
  // Size itself every call. Depending on a one-shot fit() at load time is a
  // race: if the panel has not laid out yet the canvas stays zero-width and
  // silently draws nothing for the rest of the session.
  const dpr = window.devicePixelRatio || 1;
  const w = Math.max(1, Math.round(wave.getBoundingClientRect().width));
  const h = 70;
  const bw = Math.round(w * dpr), bh = Math.round(h * dpr);
  if (wave.width !== bw || wave.height !== bh) { wave.width = bw; wave.height = bh; }
  wctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  wctx.clearRect(0, 0, w, h);

  const d = (S && S.micro_trace) || [];
  if (d.length < 4) {
    wctx.fillStyle = '#3a4858';
    wctx.font = '11px ui-monospace,Consolas,monospace';
    wctx.fillText('no signal', 10, h / 2 + 4);
    return;
  }

  // FIXED scale anchored at zero, NOT autoscaled to the data.
  //
  // Autoscaling a motion trace is actively dishonest: in an empty room the
  // only thing in the buffer is noise, and min/max normalisation stretches
  // that noise to fill the panel — so "nobody here" renders as a dramatic
  // wiggling trace indistinguishable from someone moving. Anchoring at 0 and
  // drawing the threshold line means a quiet room looks quiet: a flat trace
  // pinned near the bottom, visibly below the line.
  //
  // The top of the scale grows to fit peaks but never shrinks below 2x
  // threshold, so the threshold line stays in a stable place on screen.
  const top = Math.max(2, Math.min(10, Math.max.apply(null, d) * 1.15));
  const yOf = v => h - 6 - (Math.max(0, v) / top) * (h - 12);

  // threshold line at psi/eta = 1.0 — the whole point of the panel
  wctx.strokeStyle = 'rgba(210,153,34,.75)';
  wctx.lineWidth = 1;
  wctx.setLineDash([4, 3]);
  wctx.beginPath();
  wctx.moveTo(0, yOf(1)); wctx.lineTo(w, yOf(1)); wctx.stroke();
  wctx.setLineDash([]);
  wctx.fillStyle = 'rgba(210,153,34,.9)';
  wctx.font = '9px ui-monospace,Consolas,monospace';
  wctx.fillText('detect', 3, yOf(1) - 3);

  wctx.beginPath();
  for (let i = 0; i < d.length; i++) {
    const x = (i / (d.length - 1)) * w;
    i === 0 ? wctx.moveTo(x, yOf(d[i])) : wctx.lineTo(x, yOf(d[i]));
  }
  // green once the latest sample is over threshold, grey while it is noise
  wctx.strokeStyle = (d[d.length - 1] >= 1) ? '#3fb950' : '#56657a';
  wctx.lineWidth = 1.6;
  wctx.stroke();
}

// ---------------------------------------------------------------------------
// breathing waveform
// ---------------------------------------------------------------------------

const bwave = document.getElementById('breathwave');
const bctx = bwave.getContext('2d');

function drawBreath(br) {
  const dpr = window.devicePixelRatio || 1;
  const w = Math.max(1, Math.round(bwave.getBoundingClientRect().width));
  const h = 60;
  const bw = Math.round(w * dpr), bh = Math.round(h * dpr);
  if (bwave.width !== bw || bwave.height !== bh) { bwave.width = bw; bwave.height = bh; }
  bctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  bctx.clearRect(0, 0, w, h);

  const d = (br && br.waveform) || [];
  if (d.length < 8) {
    bctx.fillStyle = '#3a4858';
    bctx.font = '11px ui-monospace,Consolas,monospace';
    bctx.fillText(br && br.status ? br.status : 'no signal', 10, h / 2 + 4);
    return;
  }
  // waveform is zero-mean; scale to its own peak (shape is what matters,
  // absolute amplitude carries no meaning after normalisation)
  const m = Math.max(1e-6, Math.max.apply(null, d.map(Math.abs)));
  bctx.beginPath();
  for (let i = 0; i < d.length; i++) {
    const x = (i / (d.length - 1)) * w;
    const y = h / 2 - (d[i] / m) * (h / 2 - 6);
    i === 0 ? bctx.moveTo(x, y) : bctx.lineTo(x, y);
  }
  bctx.strokeStyle = br.status === 'locked' ? '#3fb950' : '#56657a';
  bctx.lineWidth = 1.6;
  bctx.stroke();
}

// ---------------------------------------------------------------------------
// panels
// ---------------------------------------------------------------------------

const $ = id => document.getElementById(id);

function panels() {
  if (!S) return;

  $('st-rate').textContent   = (S.rate_hz || 0).toFixed(1);
  $('st-frames').textContent = (S.frames || 0).toLocaleString();
  $('st-links').textContent  = (S.links || []).length;
  $('st-status').textContent = S.status || '—';

  // SIM vs LIVE — a demo fed by the simulator must LOOK like a demo.
  const src = S.source || '—';
  $('st-source').textContent = src;
  $('st-source').style.color = src === 'LIVE' ? 'var(--ok)' : 'var(--warn)';

  const dot = $('livedot');
  dot.className = 'dot' + (S.status === 'live' ? ' live' : ' stale');

  // presence
  const conf = S.confidence || 0;
  $('p-state').textContent = S.presence ? 'OCCUPIED' : 'EMPTY';
  $('p-state').style.color = S.presence ? 'var(--ok)' : 'var(--tx3)';
  $('p-conf').textContent = conf.toFixed(2);
  $('p-conf-bar').style.width = (conf * 100).toFixed(0) + '%';

  // position
  // Show it ONLY while there is presence. The tracker retains its last
  // estimate after a person leaves — displaying that is exactly the kind of
  // stale-but-plausible number this project exists to avoid. The panel and
  // the 3D view must never disagree about whether anyone is there.
  const shown = S.presence && S.position && (S.confidence || 0) > 0.02;
  const pos = shown ? S.position : null;
  $('p-pos').textContent = pos ? `${pos[0].toFixed(2)}, ${pos[1].toFixed(2)} m` : '—';
  $('p-zone').textContent =
    (S.position_mode === 'multi') ? 'multi-person — suspended'
                                  : (shown && S.zone ? S.zone : '—');
  $('p-speed').textContent = shown ? `${(S.speed || 0).toFixed(2)} m/s` : '—';
  $('p-ell').textContent = (shown && S.ellipse)
    ? `${S.ellipse[0].toFixed(2)} × ${S.ellipse[1].toFixed(2)} m` : '—';
  $('p-sharp').textContent = shown ? (S.sharp || 0).toFixed(2) : '—';
  $('p-nlink').textContent = (S.links || []).length;
  const trail = S.zone_trail || [];
  $('p-trail').textContent = trail.length
    ? trail.slice(-8).map(z => z[1]).join(' → ') : '—';

  // breathing
  const br = S.breathing || {};
  const bLocked = (br.confidence || 0) > 0.1 && (br.bpm || 0) > 0;
  $('b-bpm').textContent = bLocked ? br.bpm.toFixed(1) : '—';
  $('b-bpm').style.color = br.status === 'locked' ? 'var(--ok)' : 'var(--tx)';
  $('b-status').textContent = br.status || '—';
  $('b-conf').textContent = (br.confidence || 0).toFixed(2);
  $('b-conf-bar').style.width = ((br.confidence || 0) * 100).toFixed(0) + '%';
  $('b-acf').textContent = (br.acf_bpm || 0) > 0 ? br.acf_bpm.toFixed(1) + ' BPM' : '—';
  $('b-link').textContent = br.link ? 'node ' + br.link.split('>').pop() : '—';
  drawBreath(br);

  // occupancy count
  $('c-count').textContent = S.count_label != null ? S.count_label : '—';
  $('c-conf-bar').style.width = ((S.count_conf || 0) * 100).toFixed(0) + '%';
  $('c-status').textContent = S.count_status || '—';

  // micro-motion: psi / eta, i.e. the motion statistic in units of its own
  // analytic detection threshold. 1.0 is exactly the false-alarm limit.
  const mm = S.micro_motion || 0;
  $('p-micro').textContent = mm > 0 ? mm.toFixed(2) : '—';
  // Colour on the threshold, not on an arbitrary prettiness cutoff: grey
  // below 1.0 (indistinguishable from noise at the configured Pfa), green
  // above it. The number is meaningful either way, so it is always shown.
  $('p-micro').style.color = mm >= 1.0 ? 'var(--ok)' : 'var(--tx3)';
  // Bar saturates at 5x, which is comfortably "unambiguous motion".
  $('p-micro-bar').style.width =
    Math.min(100, (mm / 5) * 100).toFixed(0) + '%';

  // posture
  const po = S.posture || {};
  const order = ['standing', 'seated', 'lying'];
  $('p-posture').innerHTML = order.map(k => {
    const v = po[k] || 0;
    return `<div class="pb"><span class="lbl">${k}</span>
      <span class="track"><span class="bar" style="width:${(v*100).toFixed(0)}%"></span></span>
      <span class="val">${(v*100).toFixed(0)}%</span></div>`;
  }).join('');

  // nodes
  const nodes = S.nodes || {};
  $('p-nodes').innerHTML = Object.keys(nodes).map(k => {
    const n = nodes[k];
    const t = (n.type || 'csi').toUpperCase();
    const fs = n.fs ? `${n.fs.toFixed(0)} Hz` : '—';
    return `<div class="nd">
      <span class="led ${n.alive ? 'on' : ''}"></span>
      <span class="nm">${n.name}</span>
      <span class="ty ${n.type === 'rssi' ? 'rssi' : ''}">${t}</span>
      <span class="pos">${fs} · ${n.pos.map(v => v.toFixed(1)).join(', ')}</span>
    </div>`;
  }).join('') || '<div class="nd"><span class="nm">none</span></div>';

  // warnings
  const w = S.warnings || [];
  $('card-warn').style.display = w.length ? '' : 'none';
  $('p-warn').innerHTML = w.map(x => `<li>${x}</li>`).join('');
}

// ---------------------------------------------------------------------------
// stream
// ---------------------------------------------------------------------------

function connect() {
  const es = new EventSource('/stream');
  es.onmessage = e => {
    try { S = JSON.parse(e.data); } catch (_) { return; }
    panels();
    drawWave();
  };
  es.onerror = () => {
    document.getElementById('livedot').className = 'dot';
    $('st-status').textContent = 'disconnected';
    es.close();
    setTimeout(connect, 2000);
  };
}

function loop() { draw(); requestAnimationFrame(loop); }

// Retry until the layout settles, then stop.
let _fitTries = 0;
(function tryFit(){
  if (!fit() && _fitTries++ < 40) setTimeout(tryFit, 100);
})();
window.addEventListener('load', fit);

connect();
loop();
