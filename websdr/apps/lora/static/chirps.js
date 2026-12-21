'use strict';
/* WebSDR · LoRa — educational chirp view: high-resolution spectrogram of the packet's real IQ, with layers
   (symbols, phases, values, ideal chirp), dechirp, zoom/pan, tooltip and PNG export. Vanilla JS. */
(() => {
const $ = id => document.getElementById(id);
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
const cv = $('kcv'), ctx = cv.getContext('2d'), tip = $('kTip');
const K = {m: null, img: null, view: [0, 1], mode: 'packet', sel: null, key: '', timer: 0, drag: null, mouse: null, raf: 0};
const ML = 54, MB = 22, MT = 18;                       // plot margins (css px)
const BAND = {pre: ['#4cc2ff', 'Preamble'], sync: ['#b48cff', 'Sync'], sfd: ['#ffb84d', 'SFD ↓'], hdr: ['#3ddc97', 'Header'], pay: ['#ff7ab6', 'Payload']};

const LUT = new Uint32Array(256);
(function () {
  const st = [[0, 8, 8, 28], [.14, 20, 40, 120], [.3, 20, 120, 200], [.45, 30, 200, 190], [.6, 110, 230, 80], [.78, 250, 220, 40], [.92, 250, 110, 30], [1, 255, 250, 235]];
  for (let i = 0; i < 256; i++) {
    const t = i / 255; let k = 0;
    while (k < st.length - 2 && t > st[k + 1][0]) k++;
    const a = st[k], b = st[k + 1], u = clamp((t - a[0]) / (b[0] - a[0]), 0, 1);
    const c = [1, 2, 3].map(j => Math.round(a[j] + (b[j] - a[j]) * u));
    LUT[i] = (255 << 24) | (c[2] << 16) | (c[1] << 8) | c[0];
  }
})();

const opt = () => ({grid: $('kGrid').checked, bands: $('kBands').checked, vals: $('kVals').checked, ideal: $('kIdeal').checked});
const reqKey = () => `${K.mode === 'live' ? 'live' : K.sel}|${$('kRes').value}|${$('kDechirp').checked ? 1 : 0}`;

/* ---------- request / response ---------- */
function request() {
  if (!window.loraSend) return;
  const id = K.mode === 'live' ? 'live' : K.sel;
  if (id == null) return;
  window.loraSend({type: 'get_chirps', id, res: $('kRes').value, dechirp: $('kDechirp').checked});
}
function setMode(m) {
  K.mode = m;
  document.querySelectorAll('#kMode button').forEach(b => b.classList.toggle('on', b.dataset.m === m));
  clearInterval(K.timer); K.timer = 0;
  if (m === 'live') { request(); K.timer = setInterval(request, 1500); } else if (K.sel != null) request();
}
window.addEventListener('lora-select', e => { K.sel = e.detail.id; if (K.mode === 'live') setMode('packet'); else request(); });
window.addEventListener('lora-chirps', e => {
  const m = e.detail;
  if (K.mode === 'live' ? m.id !== 'live' : m.id !== K.sel) return;
  const first = K.key !== reqKey() || !K.m || K.mode !== 'live';
  K.key = reqKey();
  K.m = m;
  buildImage(m);
  if (first || K.view[1] <= K.view[0]) K.view = [0, m.n_samples];
  info(); redraw();
});
$('kMode').addEventListener('click', e => { const b = e.target.closest('button'); if (b) setMode(b.dataset.m); });
['kRes', 'kDechirp'].forEach(i => $(i).addEventListener('change', request));
['kGrid', 'kBands', 'kVals', 'kIdeal'].forEach(i => $(i).addEventListener('change', redraw));

function info() {
  const m = K.m; if (!m) return;
  const ms = m.n_samples / m.fs * 1000;
  $('kInfo').textContent = (m.live ? 'Live' : `Packet #${m.id}`) + ` · SF${m.sf} · ${m.bw / 1000} kHz · ${m.live ? '' : m.n_syms + ' symbols · '}${ms.toFixed(0)} ms · ${m.rows}×${m.cols}`;
}
function buildImage(m) {
  const bin = atob(m.u8_b64), rows = m.rows, cols = m.cols;
  const off = document.createElement('canvas'); off.width = cols; off.height = rows;
  const c = off.getContext('2d'), id = c.createImageData(cols, rows), px = new Uint32Array(id.data.buffer);
  for (let r = 0; r < rows; r++) {
    const o = (rows - 1 - r) * cols, s = r * cols;                 // row 0 = lowest frequency -> bottom
    for (let j = 0; j < cols; j++) px[o + j] = LUT[bin.charCodeAt(s + j)];
  }
  c.putImageData(id, 0, 0);
  K.img = off;
}

/* ---------- geometry ---------- */
function plot() { const r = cv.getBoundingClientRect(); return {x: ML, y: MT, w: r.width - ML - 6, h: r.height - MT - MB, W: r.width, H: r.height}; }
const xOf = (s, P) => P.x + (s - K.view[0]) / (K.view[1] - K.view[0]) * P.w;
const sOf = (x, P) => K.view[0] + (x - P.x) / P.w * (K.view[1] - K.view[0]);
const yOf = (f, P) => P.y + P.h * (1 - (f - K.m.freq_lo_hz) / (K.m.freq_hi_hz - K.m.freq_lo_hz));
const fOf = (y, P) => K.m.freq_lo_hz + (1 - (y - P.y) / P.h) * (K.m.freq_hi_hz - K.m.freq_lo_hz);
function nice(span, n) {
  const raw = span / n, p = Math.pow(10, Math.floor(Math.log10(raw))), f = raw / p;
  return (f < 1.5 ? 1 : f < 3.5 ? 2 : f < 7.5 ? 5 : 10) * p;
}

/* packet phases in samples relative to the start of the window: [{k, s0, s1, v?, down?}] per symbol */
function symbolsOf(m) {
  const out = [];
  if (m.packet_start == null || m.live) return out;
  const ns = m.symbol_samples;
  for (let i = 0; i < m.preamble_syms; i++) out.push({k: 'pre', s0: m.packet_start + i * ns, d: 1, v: 0});
  const sw = m.sync_word;
  for (let i = 0; i < 2; i++) out.push({k: 'sync', s0: m.sync_start + i * ns, d: 1, v: sw == null ? null : (i ? sw & 15 : (sw >> 4) & 15) << 3});
  [1, 1, 0.25].forEach((d, i) => out.push({k: 'sfd', s0: m.sfd_start + i * ns, d, down: true}));
  m.symbols.forEach((v, i) => out.push({k: i < m.header_syms ? 'hdr' : 'pay', s0: m.payload_start + i * ns, d: 1, v, idx: i}));
  return out;
}

/* ---------- drawing ---------- */
function redraw() { if (!K.raf) K.raf = requestAnimationFrame(draw); }
function draw() {
  K.raf = 0;
  const dpr = window.devicePixelRatio || 1, r = cv.getBoundingClientRect();
  if (cv.width !== Math.round(r.width * dpr) || cv.height !== Math.round(r.height * dpr)) { cv.width = Math.round(r.width * dpr); cv.height = Math.round(r.height * dpr); }
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.fillStyle = '#05070a'; ctx.fillRect(0, 0, r.width, r.height);
  const m = K.m;
  if (!m || !K.img) {
    ctx.fillStyle = '#8b97a8'; ctx.font = '13px system-ui'; ctx.textAlign = 'center';
    ctx.fillText('Pick a packet from the table (or «Live») to see its chirps', r.width / 2, r.height / 2); return;
  }
  const P = plot(), o = opt(), [a, b] = K.view, ns = m.symbol_samples, win = m.win_samples, hop = m.hop_samples;
  // spectrogram
  const c0 = clamp((a - win / 2) / hop, 0, m.cols), c1 = clamp((b - win / 2) / hop, 0, m.cols);
  if (c1 > c0) {
    ctx.imageSmoothingEnabled = true;
    ctx.save(); ctx.beginPath(); ctx.rect(P.x, P.y, P.w, P.h); ctx.clip();
    ctx.drawImage(K.img, c0, 0, c1 - c0, m.rows, xOf(c0 * hop + win / 2, P), P.y, (c1 - c0) * hop / (b - a) * P.w, P.h);
    ctx.restore();
  }
  ctx.save(); ctx.beginPath(); ctx.rect(P.x, P.y, P.w, P.h); ctx.clip();
  const syms = symbolsOf(m);
  // phase bands
  if (o.bands && syms.length) {
    const spans = [];
    syms.forEach(s => { const l = spans[spans.length - 1]; const e = s.s0 + s.d * ns; if (l && l.k === s.k) l.s1 = e; else spans.push({k: s.k, s0: s.s0, s1: e}); });
    ctx.font = '11px system-ui'; ctx.textAlign = 'left'; ctx.textBaseline = 'middle';
    spans.forEach(sp => {
      const x0 = xOf(sp.s0, P), x1 = xOf(sp.s1, P), col = BAND[sp.k][0];
      ctx.globalAlpha = .13; ctx.fillStyle = col; ctx.fillRect(x0, P.y, x1 - x0, P.h);
      ctx.globalAlpha = .9; ctx.fillRect(x0, P.y, x1 - x0, 3);
      ctx.globalAlpha = 1; ctx.fillStyle = col;
      if (x1 - x0 > 40) ctx.fillText(BAND[sp.k][1], Math.max(x0, P.x) + 4, P.y + 11);
    });
  }
  // symbol grid
  if (o.grid && syms.length) {
    ctx.strokeStyle = 'rgba(255,255,255,.22)'; ctx.lineWidth = 1; ctx.beginPath();
    for (const s of syms) { const x = Math.round(xOf(s.s0, P)) + .5; if (x >= P.x && x <= P.x + P.w) { ctx.moveTo(x, P.y); ctx.lineTo(x, P.y + P.h); } }
    const last = syms[syms.length - 1], xe = Math.round(xOf(last.s0 + last.d * ns, P)) + .5; ctx.moveTo(xe, P.y); ctx.lineTo(xe, P.y + P.h);
    ctx.stroke();
  }
  // symbol values
  if (o.vals && syms.length && ns / (b - a) * P.w > 20) {
    ctx.font = '600 11px ui-monospace,Consolas,monospace'; ctx.textAlign = 'center'; ctx.textBaseline = 'bottom';
    for (const s of syms) {
      if (s.v == null || s.d < 1) continue;
      const xc = xOf(s.s0 + ns / 2, P); if (xc < P.x || xc > P.x + P.w) continue;
      ctx.fillStyle = '#05070acc'; ctx.fillRect(xc - 14, P.y + P.h - 16, 28, 14);
      ctx.fillStyle = BAND[s.k][0]; ctx.fillText(String(s.v), xc, P.y + P.h - 3);
    }
  }
  // ideal chirp
  if (o.ideal && syms.length) {
    const N = 1 << m.sf, bw = m.bw, cfo = m.cfo_hz || 0;
    ctx.strokeStyle = '#ffffff'; ctx.lineWidth = 1.2; ctx.setLineDash([]); ctx.beginPath();
    const seg = (s0, f0, s1, f1) => { ctx.moveTo(xOf(s0, P), yOf(f0, P)); ctx.lineTo(xOf(s1, P), yOf(f1, P)); };
    for (const s of syms) {
      if (m.dechirp) {
        if (s.down || s.v == null) continue;
        const f = (((s.v / N) * bw + cfo) % bw + bw) % bw; seg(s.s0, f, s.s0 + ns, f);
      } else if (s.down) {
        seg(s.s0, bw / 2 + cfo, s.s0 + s.d * ns, bw / 2 + cfo - s.d * bw);
      } else if (s.v != null) {
        const f0 = s.v / N;
        seg(s.s0, f0 * bw - bw / 2 + cfo, s.s0 + (1 - f0) * ns, bw / 2 + cfo);
        if (f0 > 0) seg(s.s0 + (1 - f0) * ns, -bw / 2 + cfo, s.s0 + ns, f0 * bw - bw / 2 + cfo);
      }
    }
    ctx.stroke();
  }
  ctx.restore();
  // axes
  ctx.strokeStyle = '#2a3441'; ctx.strokeRect(P.x + .5, P.y + .5, P.w, P.h);
  ctx.fillStyle = '#8b97a8'; ctx.font = '11px system-ui';
  ctx.textAlign = 'right'; ctx.textBaseline = 'middle';
  const fstep = nice(m.freq_hi_hz - m.freq_lo_hz, 6);
  for (let f = Math.ceil(m.freq_lo_hz / fstep) * fstep; f <= m.freq_hi_hz + 1e-6; f += fstep) {
    const y = yOf(f, P); ctx.fillText((f / 1000).toFixed(fstep < 1000 ? 1 : 0) + ' k', P.x - 5, y);
    ctx.fillRect(P.x - 3, Math.round(y), 3, 1);
  }
  ctx.save(); ctx.translate(11, P.y + P.h / 2); ctx.rotate(-Math.PI / 2); ctx.textAlign = 'center'; ctx.fillText(m.dechirp ? 'tone frequency (kHz)' : 'frequency (kHz)', 0, 0); ctx.restore();
  const origin = m.packet_start != null && !m.live ? m.packet_start : 0, ms = s => (s - origin) / m.fs * 1000;
  const tstep = nice(ms(b) - ms(a), Math.max(3, P.w / 90));
  ctx.textAlign = 'center'; ctx.textBaseline = 'top';
  for (let t = Math.ceil(ms(a) / tstep) * tstep; t <= ms(b); t += tstep) {
    const x = xOf(origin + t / 1000 * m.fs, P); ctx.fillRect(Math.round(x), P.y + P.h, 1, 3); ctx.fillText(t.toFixed(tstep < 1 ? 1 : 0) + ' ms', x, P.y + P.h + 4);
  }
  // mouse crosshair
  if (K.mouse) {
    const {x, y} = K.mouse;
    if (x >= P.x && x <= P.x + P.w && y >= P.y && y <= P.y + P.h) {
      ctx.strokeStyle = 'rgba(255,255,255,.35)'; ctx.setLineDash([3, 3]); ctx.beginPath(); ctx.moveTo(x, P.y); ctx.lineTo(x, P.y + P.h); ctx.moveTo(P.x, y); ctx.lineTo(P.x + P.w, y); ctx.stroke(); ctx.setLineDash([]);
    }
  }
}

/* ---------- interaction ---------- */
function zoom(f, cx) {
  const [a, b] = K.view, N = K.m ? K.m.n_samples : 1, minSpan = K.m ? 3 * K.m.win_samples : 1;
  const c = cx == null ? (a + b) / 2 : cx;
  let na = c - (c - a) * f, nb = c + (b - c) * f;
  if (nb - na < minSpan) { na = c - minSpan / 2; nb = c + minSpan / 2; }
  if (nb - na > N) { na = 0; nb = N; }
  if (na < 0) { nb -= na; na = 0; }
  if (nb > N) { na -= nb - N; nb = N; }
  K.view = [Math.max(0, na), Math.min(N, nb)]; redraw();
}
$('kZoomIn').onclick = () => zoom(0.5);
$('kZoomOut').onclick = () => zoom(2);
$('kZoomReset').onclick = () => { if (K.m) { K.view = [0, K.m.n_samples]; redraw(); } };
cv.addEventListener('wheel', e => {
  if (!K.m) return; e.preventDefault();
  const r = cv.getBoundingClientRect(); zoom(e.deltaY < 0 ? 0.8 : 1.25, sOf(e.clientX - r.left, plot()));
}, {passive: false});
cv.addEventListener('mousedown', e => { K.drag = {x: e.clientX, v: K.view.slice()}; });
window.addEventListener('mouseup', () => { K.drag = null; });
cv.addEventListener('mouseleave', () => { K.mouse = null; tip.classList.add('hidden'); redraw(); });
cv.addEventListener('mousemove', e => {
  const r = cv.getBoundingClientRect(), x = e.clientX - r.left, y = e.clientY - r.top;
  K.mouse = {x, y};
  if (K.drag && K.m) {
    const P = plot(), span = K.drag.v[1] - K.drag.v[0], d = -(e.clientX - K.drag.x) / P.w * span;
    let a = K.drag.v[0] + d; a = clamp(a, 0, Math.max(0, K.m.n_samples - span)); K.view = [a, a + span];
  }
  showTip(x, y, e); redraw();
});
function showTip(x, y, e) {
  const m = K.m, P = m && plot();
  if (!m || x < P.x || x > P.x + P.w || y < P.y || y > P.y + P.h) { tip.classList.add('hidden'); return; }
  const s = sOf(x, P), f = fOf(y, P), ns = m.symbol_samples, N = 1 << m.sf;
  const origin = m.packet_start != null && !m.live ? m.packet_start : 0;
  let txt = `t = ${((s - origin) / m.fs * 1000).toFixed(2)} ms<br>${m.dechirp ? 'tone' : 'Δf'} = ${(f / 1000).toFixed(2)} kHz`;
  if (m.dechirp) txt += `<br>≈ symbol ${Math.round((((f - (m.cfo_hz || 0)) / m.bw) % 1 + 1) % 1 * N) % N}`;
  const sy = symbolsOf(m).find(q => s >= q.s0 && s < q.s0 + q.d * ns);
  if (sy) txt += `<br><b style="color:${BAND[sy.k][0]}">${BAND[sy.k][1]}</b>` + (sy.idx != null ? ` · symbol ${sy.idx} = <b>${sy.v}</b>` : sy.v != null ? ` · value ${sy.v}` : '');
  tip.innerHTML = txt; tip.classList.remove('hidden');
  const br = cv.parentElement.getBoundingClientRect();
  tip.style.left = Math.min(x + 14, br.width - tip.offsetWidth - 4) + 'px'; tip.style.top = Math.min(y + 14, br.height - tip.offsetHeight - 4) + 'px';
}
$('kPng').onclick = () => {
  if (!K.m) return;
  draw();
  cv.toBlob(b => { const a = document.createElement('a'); a.href = URL.createObjectURL(b); a.download = `lora-chirps-${K.m.id}${K.m.dechirp ? '-dechirp' : ''}.png`; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 2000); });
};
window.addEventListener('resize', redraw);
redraw();
})();
