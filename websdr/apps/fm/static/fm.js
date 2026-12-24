'use strict';
/* WebSDR · FM Radio — spectrum + waterfall, tuning, WebAudio. Vanilla JS. */
(() => {
const $ = id => document.getElementById(id);
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
const TOKEN = new URLSearchParams(location.search).get('token');

/* ---------- state ---------- */
const S = {
  hw: {center_hz: 100e6, sample_rate: 2400000, gain: null, ppm: 0, kind: '', name: ''},
  vfo: {freq_hz: 100e6, mode: 'wfm', bandwidth_hz: 200000, squelch_db: null, deemph_us: 50},
  level: -120, stereo: false, rdsLock: false, rds: null,
  n: 0, sm: null, pk: null, lo: -110, hi: -20, rangeInit: false,
  audioOn: false, muted: false,
};
let ws = null, wsOk = false, retry = 1000, lastTune = 0, dragging = false;

const MODES = {
  wfm: {bw: [100000, 150000, 200000, 250000], def: 200000},
  nfm: {bw: [6250, 8500, 12500, 16000, 25000], def: 12500},
  am:  {bw: [5000, 6000, 8000, 10000, 15000], def: 10000},
  usb: {bw: [1800, 2100, 2400, 2700, 3000], def: 2400},
  lsb: {bw: [1800, 2100, 2400, 2700, 3000], def: 2400},
};
const isSsb = m => m === 'usb' || m === 'lsb';

/* ---------- WebSocket ---------- */
function wsUrl() {
  const u = new URL('ws' + (TOKEN ? '?token=' + encodeURIComponent(TOKEN) : ''), location.href);
  u.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
  return u.href;
}
function send(o) { if (ws && ws.readyState === 1) ws.send(JSON.stringify(o)); }
let deepLinked = false;
function connect() {
  ws = new WebSocket(wsUrl());
  ws.binaryType = 'arraybuffer';
  ws.onopen = () => {
    wsOk = true; retry = 1000; setConn(); send({type: 'audio', enabled: S.audioOn && !S.muted});
    const qp = new URLSearchParams(location.search), qf = parseFloat(qp.get('freq')), qm = qp.get('mode');
    if (qf > 0 && !deepLinked) {           // deep link from another app: ?freq=<Hz>&mode=wfm|nfm|am|usb|lsb
      deepLinked = true;
      if (qm && MODES[qm]) send({type: 'mode', mode: qm, bandwidth_hz: MODES[qm].def});
      send({type: 'tune', freq_hz: qf});
    }
  };
  ws.onclose = () => { wsOk = false; setConn(); setTimeout(connect, retry); retry = Math.min(5000, retry * 1.5); };
  ws.onerror = () => {};
  ws.onmessage = ev => {
    if (typeof ev.data === 'string') { try { const m = JSON.parse(ev.data); if (m.type === 'rds') onRds(m); else onState(m); } catch (e) {} return; }
    const dv = new DataView(ev.data), t = dv.getUint8(0);
    if (t === 0x53) onSpectrum(dv, ev.data); else if (t === 0x41) onAudio(dv, ev.data);
  };
}
function setConn() {
  $('dot').classList.toggle('on', wsOk);
  $('connText').textContent = wsOk ? 'Connected' : 'Reconnecting…';
}

/* ---------- state messages ---------- */
function onState(m) {
  if (m.type !== 'state') return;
  if (m.hardware) {
    const h = m.hardware;
    if (h.center_hz !== S.hw.center_hz || h.sample_rate !== S.hw.sample_rate) clearWf();
    Object.assign(S.hw, h);
    S.combined = m.combined || null;
    fillHw();
  }
  if (m.vfo) {
    const keepFreq = dragging || Date.now() - lastTune < 400;
    const f = S.vfo.freq_hz;
    Object.assign(S.vfo, m.vfo);
    if (keepFreq) S.vfo.freq_hz = f;
    fillVfo();
  }
  if (m.signal) { S.level = m.signal.level_db; S.stereo = !!m.signal.stereo; S.rdsLock = !!m.signal.rds; fillSignal(); }
  const eb = $('errBox');
  eb.classList.toggle('hidden', !m.error);
  if (m.error) eb.textContent = String(m.error);
  if (window.FMR) FMR.onState(m);
}

/* ---------- spectrum ---------- */
const spec = $('spec'), sctx = spec.getContext('2d');
const wf = $('wf'), wctx = wf.getContext('2d', {willReadFrequently: false});
const axis = $('axis'), actx = axis.getContext('2d');
let rowImg = null, rowU32 = null;
let hoverX = -1;

// "turbo"-style LUT (dark blue → cyan → green → yellow → red)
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

function onSpectrum(dv, buf) {
  const center = dv.getFloat64(1, true), sr = dv.getFloat32(9, true), n = dv.getUint16(13, true);
  if (!n || buf.byteLength < 15 + n) return;
  if (Math.abs(center - S.hw.center_hz) > 1 || Math.abs(sr - S.hw.sample_rate) > 1) {
    S.hw.center_hz = center; S.hw.sample_rate = sr; clearWf(); updateVfoBox();
  }
  const v = new Uint8Array(buf, 15, n);
  if (n !== S.n) { S.n = n; S.sm = new Float32Array(n); S.pk = new Float32Array(n).fill(-200); S.first = true; prepWf(); }
  const db = new Float32Array(n);
  for (let i = 0; i < n; i++) db[i] = -130 + v[i] * 0.5;
  const past = window.FMR && FMR.past();           // rewind mode: the spectrum plot shows the playhead row, FMR paints the waterfall
  if (!past) {
    for (let i = 0; i < n; i++) S.sm[i] = S.first ? db[i] : S.sm[i] * 0.55 + db[i] * 0.45;
    S.first = false;
    for (let i = 0; i < n; i++) S.pk[i] = Math.max(S.pk[i] - 0.25, S.sm[i]);
  }
  autoRange(db);
  if (window.FMR) FMR.onLiveRow(v);
  if (!past) pushWfRow(v);
  drawSpec();
  drawAxis();
}

function autoRange(db) {
  if (!$('dbAuto').checked) { S.lo = +$('dbLo').value; S.hi = +$('dbHi').value; return; }
  const s = Float32Array.from(db).sort();
  const floor = s[Math.floor(s.length * 0.1)], top = s[Math.floor(s.length * 0.995)];
  const lo = floor - 6, hi = Math.max(top + 8, lo + 45);
  if (!S.rangeInit) { S.lo = lo; S.hi = hi; S.rangeInit = true; }
  else { S.lo += (lo - S.lo) * 0.05; S.hi += (hi - S.hi) * 0.05; }
  if (document.activeElement !== $('dbLo')) $('dbLo').value = Math.round(S.lo);
  if (document.activeElement !== $('dbHi')) $('dbHi').value = Math.round(S.hi);
}

/* waterfall: drawImage scrolls, only the new row is painted */
function prepWf() {
  const h = Math.max(1, $('wfwrap').clientHeight);
  const old = (wf.width > 1 && wf.height > 1) ? wf : null;
  let tmp = null;
  if (old) { tmp = document.createElement('canvas'); tmp.width = wf.width; tmp.height = wf.height; tmp.getContext('2d').drawImage(wf, 0, 0); }
  wf.width = S.n || 1024; wf.height = h;
  wctx.fillStyle = '#05070a'; wctx.fillRect(0, 0, wf.width, wf.height);
  if (tmp && tmp.width === wf.width) wctx.drawImage(tmp, 0, 0);
  rowImg = wctx.createImageData(wf.width, 1); rowU32 = new Uint32Array(rowImg.data.buffer);
}
function clearWf() { S.rangeInit = false; if (wf.width) { wctx.fillStyle = '#05070a'; wctx.fillRect(0, 0, wf.width, wf.height); } if (S.pk) S.pk.fill(-200); }
function pushWfRow(v) {
  if (!rowU32 || rowU32.length !== v.length) prepWf();
  const lo = S.lo, span = Math.max(10, S.hi - S.lo);
  for (let i = 0; i < v.length; i++) {
    const t = ((-130 + v[i] * 0.5) - lo) / span;
    rowU32[i] = LUT[t <= 0 ? 0 : t >= 1 ? 255 : (t * 255) | 0];
  }
  wctx.drawImage(wf, 0, 0, wf.width, wf.height - 1, 0, 1, wf.width, wf.height - 1);
  wctx.putImageData(rowImg, 0, 0);
}

function fitCanvas(c, ctx) {
  const dpr = window.devicePixelRatio || 1, r = c.getBoundingClientRect();
  const w = Math.max(1, Math.round(r.width * dpr)), h = Math.max(1, Math.round(r.height * dpr));
  if (c.width !== w || c.height !== h) { c.width = w; c.height = h; }
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  return [r.width, r.height];
}

function niceStep(span, w, minPx) {
  const target = span / Math.max(1, w / minPx);
  for (const s of [1e3, 2e3, 5e3, 1e4, 2e4, 5e4, 1e5, 2e5, 5e5, 1e6, 2e6, 5e6, 1e7]) if (s >= target) return s;
  return 1e7;
}
const lowEdge = () => S.hw.center_hz - S.hw.sample_rate / 2;
const fToX = (f, w) => (f - lowEdge()) / S.hw.sample_rate * w;
const xToF = (x, w) => lowEdge() + clamp(x / w, 0, 1) * S.hw.sample_rate;
const fmtMHz = (f, d) => (f / 1e6).toFixed(d);

function drawSpec() {
  const [w, h] = fitCanvas(spec, sctx), n = S.n;
  if (!n) return;
  const c = sctx;
  c.clearRect(0, 0, w, h);
  c.fillStyle = '#090c10'; c.fillRect(0, 0, w, h);
  const yOf = d => h - clamp((d - S.lo) / Math.max(10, S.hi - S.lo), 0, 1) * h;
  c.font = '10px ui-monospace,Consolas,monospace'; c.textBaseline = 'top';
  // horizontal grid
  const dstep = (S.hi - S.lo) > 70 ? 20 : 10;
  for (let d = Math.ceil(S.lo / dstep) * dstep; d < S.hi; d += dstep) {
    const y = yOf(d); c.strokeStyle = '#18212b'; c.lineWidth = 1;
    c.beginPath(); c.moveTo(0, y + .5); c.lineTo(w, y + .5); c.stroke();
    c.fillStyle = '#586577'; c.fillText(d + ' dB', 4, y + 2);
  }
  // vertical grid
  const step = niceStep(S.hw.sample_rate, w, 90);
  for (let f = Math.ceil(lowEdge() / step) * step; f < lowEdge() + S.hw.sample_rate; f += step) {
    const x = Math.round(fToX(f, w)) + .5; c.strokeStyle = '#141c25';
    c.beginPath(); c.moveTo(x, 0); c.lineTo(x, h); c.stroke();
  }
  // fill + line
  const X = i => i / (n - 1) * w;
  const g = c.createLinearGradient(0, 0, 0, h); g.addColorStop(0, '#4cc2ff66'); g.addColorStop(1, '#4cc2ff05');
  c.beginPath(); c.moveTo(0, h);
  for (let i = 0; i < n; i++) c.lineTo(X(i), yOf(S.sm[i]));
  c.lineTo(w, h); c.closePath(); c.fillStyle = g; c.fill();
  c.beginPath();
  for (let i = 0; i < n; i++) { const x = X(i), y = yOf(S.sm[i]); i ? c.lineTo(x, y) : c.moveTo(x, y); }
  c.strokeStyle = '#7fd6ff'; c.lineWidth = 1.2; c.stroke();
  if ($('peak').checked) {
    c.beginPath();
    for (let i = 0; i < n; i++) { const x = X(i), y = yOf(S.pk[i]); i ? c.lineTo(x, y) : c.moveTo(x, y); }
    c.strokeStyle = '#ffb84d99'; c.lineWidth = 1; c.stroke();
  }
  // mouse cursor
  if (hoverX >= 0) { c.strokeStyle = '#ffffff30'; c.beginPath(); c.moveTo(hoverX + .5, 0); c.lineTo(hoverX + .5, h); c.stroke(); }
}

function drawAxis() {
  const [w, h] = fitCanvas(axis, actx), c = actx;
  c.clearRect(0, 0, w, h);
  c.font = '11px ui-monospace,Consolas,monospace'; c.textBaseline = 'middle'; c.textAlign = 'center';
  const step = niceStep(S.hw.sample_rate, w, 90), dec = step >= 1e6 ? 0 : step >= 1e5 ? 1 : step >= 1e4 ? 2 : 3;
  for (let f = Math.ceil(lowEdge() / step) * step; f < lowEdge() + S.hw.sample_rate; f += step) {
    const x = fToX(f, w);
    c.strokeStyle = '#3a4656'; c.beginPath(); c.moveTo(Math.round(x) + .5, 0); c.lineTo(Math.round(x) + .5, 6); c.stroke();
    if (x > 24 && x < w - 24) { c.fillStyle = '#9fb0c4'; c.fillText(fmtMHz(f, dec), x, 15); }
  }
  c.textAlign = 'left';
}

function updateVfoBox() {
  const el = $('vfo'), w = $('analyzer').clientWidth, sr = S.hw.sample_rate;
  const bw = S.vfo.bandwidth_hz, ssb = isSsb(S.vfo.mode);
  const lo = ssb ? (S.vfo.mode === 'usb' ? S.vfo.freq_hz : S.vfo.freq_hz - bw) : S.vfo.freq_hz - bw / 2;   // SSB: the dial frequency is the box edge
  const x0 = fToX(lo, w), pw = Math.max(2, bw / sr * w);
  el.style.display = (x0 + pw < 0 || x0 > w) ? 'none' : 'block';
  el.style.left = x0 + 'px'; el.style.width = pw + 'px';
  el.firstChild.style.left = ssb ? (S.vfo.mode === 'usb' ? '0%' : '100%') : '50%';
}

/* ---------- tuning ---------- */
const stepHz = () => +$('step').value;
const snap = f => { const s = stepHz(); return Math.round(f / s) * s; };
let tuneTimer = 0, pending = null;
function tune(f, immediate) {
  f = Math.round(clamp(f, 1e5, 1.8e9));
  const edge = S.hw.sample_rate * 0.45, past = window.FMR && FMR.past();
  if (past) f = clamp(f, S.hw.center_hz - edge, S.hw.center_hz + edge);   // the past cannot be retuned: stay inside the recorded span
  S.vfo.freq_hz = f; lastTune = Date.now();
  if (!past && Math.abs(f - S.hw.center_hz) > edge) {          // outside the captured band: move the hardware
    S.hw.center_hz = f - Math.round(S.hw.sample_rate * 0.1);
    send({type: 'hardware', center_hz: S.hw.center_hz}); clearWf(); fillHw();
  }
  fillVfo();
  pending = f;
  if (immediate) flushTune(); else if (!tuneTimer) tuneTimer = setTimeout(flushTune, 50);
}
function flushTune() { tuneTimer = 0; if (pending != null) { send({type: 'tune', freq_hz: pending}); pending = null; } }

function renderDigits() {
  const f = Math.round(S.vfo.freq_hz);
  const box = $('digits'); let html = '', lead = true;
  if (isSsb(S.vfo.mode)) {                     // SSB: kHz with 1 Hz resolution (7 digits of kHz, 3 of Hz)
    const t = String(f).padStart(10, '0');
    for (let i = 0; i < 10; i++) {
      if (i === 7) html += '<span class="sep">.</span>';
      if (t[i] !== '0' || i >= 6) lead = false;
      html += `<span class="d${lead ? ' z' : ''}" data-p="${Math.pow(10, 9 - i)}">${t[i]}</span>`;
    }
    box.innerHTML = html + '<span class="u">kHz</span>';
    return;
  }
  const s = String(f).padStart(9, '0');
  for (let i = 0; i < 9; i++) {
    if (i === 3 || i === 6) html += '<span class="sep">.</span>';
    if (s[i] !== '0' || i >= 3) lead = false;
    html += `<span class="d${lead ? ' z' : ''}" data-p="${Math.pow(10, 8 - i)}">${s[i]}</span>`;
  }
  box.innerHTML = html + '<span class="u">MHz</span>';
}
$('digits').addEventListener('wheel', e => {
  const d = e.target.closest('.d'); if (!d) return; e.preventDefault();
  tune(S.vfo.freq_hz + (e.deltaY < 0 ? 1 : -1) * +d.dataset.p);
}, {passive: false});
$('digits').addEventListener('click', e => {
  const d = e.target.closest('.d'); if (!d) return;
  const r = d.getBoundingClientRect();
  tune(S.vfo.freq_hz + (e.clientY < r.top + r.height / 2 ? 1 : -1) * +d.dataset.p);
});
$('freqIn').addEventListener('keydown', e => {
  if (e.key !== 'Enter') return;
  const v = parseFloat(e.target.value.replace(',', '.'));
  if (isFinite(v)) {
    const ssb = isSsb(S.vfo.mode);               // SSB: a bare number above 3000 is kHz, below it MHz
    tune(v * (v > 3e6 ? 1 : v > 3000 ? (ssb ? 1e3 : 1) : 1e6), true); e.target.value = ''; e.target.blur();
  }
});
$('stepUp').onclick = () => tune(S.vfo.freq_hz + stepHz(), true);
$('stepDn').onclick = () => tune(S.vfo.freq_hz - stepHz(), true);
document.addEventListener('keydown', e => {
  if (/INPUT|SELECT|TEXTAREA/.test(document.activeElement.tagName)) return;
  if (e.key === 'ArrowRight') { tune(S.vfo.freq_hz + stepHz(), true); e.preventDefault(); }
  if (e.key === 'ArrowLeft') { tune(S.vfo.freq_hz - stepHz(), true); e.preventDefault(); }
});

// mouse over the analyzer
const an = $('analyzer');
function xInAn(e) { const r = an.getBoundingClientRect(); return [e.clientX - r.left, r.width]; }
an.addEventListener('pointerdown', e => {
  if (e.target.closest('.tools')) return;
  dragging = true; an.setPointerCapture(e.pointerId);
  const [x, w] = xInAn(e); tune(snap(xToF(x, w)));
});
an.addEventListener('pointermove', e => {
  const [x, w] = xInAn(e);
  if (dragging) tune(snap(xToF(x, w)));
  hoverX = e.target.closest('.tools') ? -1 : x;
  const hv = $('hover');
  if (hoverX >= 0 && S.sm) {
    const i = clamp(Math.round(x / w * (S.n - 1)), 0, S.n - 1);
    hv.style.display = 'block';
    hv.textContent = fmtMHz(xToF(x, w), 3) + ' MHz · ' + S.sm[i].toFixed(0) + ' dB';
  } else hv.style.display = 'none';
});
an.addEventListener('pointerup', () => { dragging = false; flushTune(); });
an.addEventListener('pointercancel', () => { dragging = false; });
an.addEventListener('pointerleave', () => { hoverX = -1; $('hover').style.display = 'none'; });
an.addEventListener('dblclick', e => {
  if (e.target.closest('.tools') || (window.FMR && FMR.past())) return;
  const [x, w] = xInAn(e), f = snap(xToF(x, w));
  S.hw.center_hz = f; send({type: 'hardware', center_hz: f}); clearWf(); fillHw();
});
an.addEventListener('wheel', e => {
  e.preventDefault();
  const fine = (isSsb(S.vfo.mode) ? Math.max(10, stepHz() / 10) : Math.max(1000, stepHz() / 10)) * (e.shiftKey ? 10 : 1);
  tune(S.vfo.freq_hz + (e.deltaY < 0 ? 1 : -1) * fine);
}, {passive: false});

/* ---------- controls ---------- */
function fillVfo() {
  const v = S.vfo;
  renderDigits(); updateVfoBox();
  document.querySelectorAll('#modes button').forEach(b => b.classList.toggle('on', b.dataset.mode === v.mode));
  const m = MODES[v.mode] || MODES.wfm, bw = $('bw');
  if (bw.dataset.mode !== v.mode) {
    bw.dataset.mode = v.mode;
    bw.innerHTML = m.bw.map(b => `<option value="${b}">${b >= 1000 ? (b / 1000).toString() + ' kHz' : b + ' Hz'}</option>`).join('');
  }
  let best = m.bw[0]; for (const b of m.bw) if (Math.abs(b - v.bandwidth_hz) < Math.abs(best - v.bandwidth_hz)) best = b;
  bw.value = best;
  if (document.activeElement !== $('sq')) {
    $('sq').value = v.squelch_db == null ? -120 : v.squelch_db;
    $('sqv').textContent = v.squelch_db == null ? 'off' : v.squelch_db + ' dB';
  }
  $('deemph').value = String(v.deemph_us);
  renderRds();
}
function fillSignal() {
  $('lvl').textContent = S.level > -119 ? S.level.toFixed(0) + ' dB' : '—';
  const p = clamp((S.level + 100) / 80, 0, 1) * 100, bar = $('smeterBar'), pk = $('smeterPk');
  bar.style.width = p + '%';
  const cur = parseFloat(pk.style.left) || 0; pk.style.left = Math.max(p, cur - 0.8) + '%';
  $('stereo').classList.toggle('on', S.stereo);
  const dot = $('rdsDot'); dot.classList.toggle('on', S.rdsLock && S.vfo.mode === 'wfm');
  dot.title = S.rdsLock && S.vfo.mode === 'wfm' ? 'RDS locked' : 'RDS: not locked';
}
function fillHw() {
  const h = S.hw;
  if (document.activeElement !== $('hwCenter')) $('hwCenter').value = (h.center_hz / 1e6).toFixed(3);
  for (const o of $('hwRate').options) o.disabled = !!h.rates && !h.rates.includes(+o.value);     // --max-rate
  if (document.activeElement !== $('hwRate')) $('hwRate').value = String(Math.round(h.sample_rate));
  if (document.activeElement !== $('hwPpm')) $('hwPpm').value = h.ppm || 0;
  const auto = h.gain == null || h.gain === 'auto';
  if (document.activeElement !== $('gainAuto')) $('gainAuto').checked = auto;
  $('gain').disabled = $('gainAuto').checked;
  if (!auto && document.activeElement !== $('gain')) $('gain').value = h.gain;
  $('gainV').textContent = $('gainAuto').checked ? 'auto' : (+$('gain').value).toFixed(1) + ' dB';
  const demo = /synth|demo/i.test(h.kind || '');
  const tag = $('devTag'); tag.textContent = demo ? 'Demo' : (h.name || h.kind || ''); tag.classList.toggle('demo', demo);
  $('hwInfo').textContent = `Visible band: ${fmtMHz(lowEdge(), 3)} – ${fmtMHz(lowEdge() + h.sample_rate, 3)} MHz` + (S.combined ? ` · joined: ${S.combined.join(' + ')}` : '');
}
$('gainAuto').onchange = () => { $('gain').disabled = $('gainAuto').checked; fillHw(); };
$('gain').oninput = () => { $('gainV').textContent = (+$('gain').value).toFixed(1) + ' dB'; };
$('hwApply').onclick = () => {
  const c = parseFloat($('hwCenter').value.replace(',', '.'));
  const m = {type: 'hardware', sample_rate: +$('hwRate').value, gain: $('gainAuto').checked ? null : +$('gain').value, ppm: +$('hwPpm').value || 0};
  if (isFinite(c)) m.center_hz = Math.round(c * 1e6);
  send(m); document.activeElement.blur();
};
document.querySelectorAll('#modes button').forEach(b => b.onclick = () => {
  const mode = b.dataset.mode; S.vfo.mode = mode; S.vfo.bandwidth_hz = MODES[mode].def;
  if (isSsb(mode) && stepHz() > 1000) $('step').value = '100';        // SSB: 100 Hz steps by default
  if (!isSsb(mode) && stepHz() < 1000) $('step').value = mode === 'wfm' ? '100000' : '12500';
  send({type: 'mode', mode, bandwidth_hz: MODES[mode].def}); fillVfo();
});
$('bw').onchange = () => { S.vfo.bandwidth_hz = +$('bw').value; send({type: 'mode', mode: S.vfo.mode, bandwidth_hz: S.vfo.bandwidth_hz}); updateVfoBox(); };
$('sq').oninput = () => {
  const v = +$('sq').value; $('sqv').textContent = v <= -120 ? 'off' : v + ' dB';
  send({type: 'squelch', db: v <= -120 ? null : v});
};
$('deemph').onchange = () => send({type: 'deemph', us: +$('deemph').value});
['dbLo', 'dbHi'].forEach(id => $(id).onchange = () => { $('dbAuto').checked = false; });
$('dbAuto').onchange = () => { S.rangeInit = false; };
$('wfClear').onclick = clearWf;
new ResizeObserver(() => { prepWf(); drawSpec(); drawAxis(); updateVfoBox(); }).observe($('wfwrap'));
new ResizeObserver(() => { drawSpec(); drawAxis(); updateVfoBox(); }).observe($('specwrap'));

/* ---------- RDS ---------- */
const rdsOk = () => S.rds && S.vfo.mode === 'wfm' && Math.abs((S.rds.freq_hz || 0) - S.vfo.freq_hz) < 5000;
function rdsPs() { return rdsOk() && S.rds.ps ? S.rds.ps.trim() : ''; }
function onRds(m) {
  if (m.reset) { S.rds = null; renderRds(); return; }
  if (Math.abs((m.freq_hz || 0) - S.vfo.freq_hz) > 5000) return;
  S.rds = m; renderRds();
  if (m.ps) {                                   // bookmarks at this frequency remember the station name
    let ch = false;
    for (const b of bms) if (b.mode === 'wfm' && Math.abs(b.freq_hz - m.freq_hz) < 2000 && b.ps !== m.ps) { b.ps = m.ps; ch = true; }
    if (ch) saveBm();
  }
}
let rdsRtShown = null;
function renderRds() {
  const wfm = S.vfo.mode === 'wfm', r = rdsOk() ? S.rds : null;
  $('rdsCard').classList.toggle('hidden', !wfm);
  const ps = r && r.ps ? r.ps : null;
  const el = $('rdsPs'); el.textContent = ps || '—'; el.classList.toggle('none', !ps);
  $('rdsPi').textContent = r && r.pi ? 'PI ' + r.pi : '';
  $('rdsPty').textContent = r && r.pty_name && r.pty ? r.pty_name : '';
  $('rdsTp').classList.toggle('on', !!(r && r.tp));
  $('rdsTa').classList.toggle('on', !!(r && r.ta));
  const ms = $('rdsMs'); ms.textContent = r && r.ms ? (r.ms === 'music' ? 'Music' : 'Speech') : '';
  ms.classList.toggle('hidden', !(r && r.ms));
  let ck = '';
  if (r && r.clock) { const m = /^\d{4}-(\d\d)-(\d\d)T(\d\d:\d\d)/.exec(r.clock); if (m) ck = m[2] + '/' + m[1] + ' ' + m[3]; }
  $('rdsClock').textContent = ck;
  const rt = r && r.rt ? r.rt : '';
  if (rt !== rdsRtShown) { rdsRtShown = rt; setMarquee($('rdsRt'), $('rdsRtTxt'), rt || '—'); }
  const vl = $('vfoLbl'); if (vl) vl.textContent = ps ? ps.trim() : '';
  fillSignal();
}
function setMarquee(box, span, text) {
  box.classList.remove('scroll'); span.textContent = text; span.title = text;
  requestAnimationFrame(() => {
    if (span.scrollWidth > box.clientWidth + 2) {
      span.textContent = text + '\u2003•\u2003' + text + '\u2003•\u2003';
      box.style.setProperty('--dur', Math.max(8, text.length * 0.28) + 's');
      box.classList.add('scroll');
    }
  });
}

/* ---------- bookmarks ---------- */
const BM_KEY = 'websdr.fm.bookmarks';
let bms = []; try { bms = JSON.parse(localStorage.getItem(BM_KEY) || '[]'); } catch (e) {}
function saveBm() { try { localStorage.setItem(BM_KEY, JSON.stringify(bms)); } catch (e) {} renderBm(); }
const bmCustom = b => b.custom !== undefined ? b.custom : !/^FM \d/.test(b.name);
const bmLabel = b => (!bmCustom(b) && b.ps && b.ps.trim()) ? b.ps.trim() : b.name;
function renderBm() {
  const ul = $('bmList'); ul.innerHTML = '';
  $('bmEmpty').classList.toggle('hidden', bms.length > 0);
  bms.forEach((b, i) => {
    const li = document.createElement('li');
    li.innerHTML = '<span class="nm"></span><span class="fq"></span><span class="md"></span><button class="x" title="Remove">×</button>';
    li.querySelector('.nm').textContent = bmLabel(b);
    li.querySelector('.fq').textContent = isSsb(b.mode) ? (b.freq_hz / 1e3).toFixed(3) + ' k' : fmtMHz(b.freq_hz, 3);
    li.querySelector('.md').textContent = b.mode.toUpperCase();
    li.onclick = () => {
      S.vfo.mode = b.mode; S.vfo.bandwidth_hz = b.bandwidth_hz;
      send({type: 'mode', mode: b.mode, bandwidth_hz: b.bandwidth_hz}); tune(b.freq_hz, true);
    };
    li.querySelector('.x').onclick = e => { e.stopPropagation(); bms.splice(i, 1); saveBm(); };
    ul.appendChild(li);
  });
}
$('bmAdd').onclick = () => {
  const ps = rdsPs(), fallback = 'FM ' + fmtMHz(S.vfo.freq_hz, 1), def = ps || fallback;
  const name = prompt('Bookmark name:', def);
  if (name === null) return;
  const nm = name.trim() || def;
  bms.push({name: nm, freq_hz: S.vfo.freq_hz, mode: S.vfo.mode, bandwidth_hz: S.vfo.bandwidth_hz,
            ps: ps || undefined, custom: nm !== def && nm !== fallback});
  bms.sort((a, b) => a.freq_hz - b.freq_hz); saveBm();
};

/* ---------- audio ---------- */
let actxA = null, gainNode = null, nextT = 0;
function ensureAudio() {
  if (!actxA) {
    actxA = new (window.AudioContext || window.webkitAudioContext)({sampleRate: 48000});
    gainNode = actxA.createGain(); gainNode.gain.value = +$('vol').value; gainNode.connect(actxA.destination);
  }
  if (actxA.state === 'suspended') actxA.resume();
}
function audioUi() {
  const on = S.audioOn;
  $('audioBtn').classList.toggle('hidden', on);
  $('muteBtn').classList.toggle('hidden', !on);
  $('muteBtn').classList.toggle('on', S.muted);
  $('muteBtn').textContent = S.muted ? '🔈' : '🔇';
  $('audioHint').classList.add('hidden');
}
$('audioBtn').onclick = () => { ensureAudio(); S.audioOn = true; S.muted = false; nextT = 0; send({type: 'audio', enabled: true}); audioUi(); };
$('muteBtn').onclick = () => {
  S.muted = !S.muted; send({type: 'audio', enabled: !S.muted}); nextT = 0;
  if (actxA) S.muted ? actxA.suspend() : actxA.resume(); audioUi();
};
$('vol').oninput = () => { if (gainNode) gainNode.gain.value = +$('vol').value; };
function onAudio(dv, buf) {
  if (!S.audioOn || S.muted || !actxA) return;
  const rate = dv.getUint32(1, true), ch = dv.getUint8(5), n = ((buf.byteLength - 6) >> 1) / ch | 0;
  if (!n) return;
  const pcm = new Int16Array(buf.slice(6, 6 + n * ch * 2));
  const ab = actxA.createBuffer(ch, n, rate);
  for (let c = 0; c < ch; c++) { const d = ab.getChannelData(c); for (let i = 0; i < n; i++) d[i] = pcm[i * ch + c] / 32768; }
  const src = actxA.createBufferSource(); src.buffer = ab; src.connect(gainNode);
  const now = actxA.currentTime;
  if (nextT < now + 0.02 || nextT > now + 0.8) nextT = now + 0.12;
  src.start(nextT); nextT += ab.duration;
}
setTimeout(() => { if (!S.audioOn) $('audioHint').classList.remove('hidden'); }, 1500);

/* ---------- startup ---------- */
renderBm(); fillVfo(); fillHw(); fillSignal(); audioUi(); setConn();
$('audioHint').classList.add('hidden');
prepWf(); connect();

/* hooks for rewind.js */
window.FM = {S, send, tune, flushTune, snap, xToF, fToX, fitCanvas, LUT, clamp, wf, wctx, prepWf, drawSpec, drawAxis, updateVfoBox, isSsb,
             setDragging: v => { dragging = v; }, token: TOKEN};
if (window.FMR_INIT) window.FMR_INIT();
})();
