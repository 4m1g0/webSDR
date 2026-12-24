'use strict';
/* WebSDR · Analyzer — spectrum sweep, sweep waterfall, activity map and signal table. Vanilla JS. */
(() => {
const $ = id => document.getElementById(id);
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
const TOKEN = new URLSearchParams(location.search).get('token');

const PRESETS = [
  {n: 'FM broadcast 87.5–108', a: 87.5, b: 108, bin: 10000},
  {n: 'Airband 118–137', a: 118, b: 137, bin: 10000},
  {n: '2 m amateur 144–146', a: 144, b: 146, bin: 2000},
  {n: 'PMR446 446.0–446.2', a: 446.0, b: 446.2, bin: 500},
  {n: '433 MHz ISM 433.05–434.79', a: 433.05, b: 434.79, bin: 1000},
  {n: '868 MHz ISM 863–870', a: 863, b: 870, bin: 5000},
  {n: 'TETRA 380–430', a: 380, b: 430, bin: 10000},
  {n: 'GSM 900 downlink 925–960', a: 925, b: 960, bin: 25000},
  {n: 'ADS-B 1085–1095', a: 1085, b: 1095, bin: 5000},
  {n: 'Demo 430–450', a: 430, b: 450, bin: 5000},
  {n: 'Whole tuner 24–1766', a: 24, b: 1766, bin: 100000},
  {n: 'Custom', a: null},
];

const S = {
  st: null, gain: null,
  start: 0, bin: 0, nbins: 0,          // geometry of the data buffers
  live: null, avg: null, peak: null, floor: null, heat: null,   // Float32/Uint8 per bin
  hist: [], histRows: 200,
  view: {f0: 0, f1: 0}, zoomed: false,
  sel: null, signals: [], selId: null, fresh: new Map(), newCount: 0,
  lo: -110, hi: -20, autoLo: -110, autoHi: -20,
  slots: new Map(), listen: null, audioOn: false, segments: [],
};
const RX_COLORS = ['#4cc2ff', '#3ddc97', '#ffb84d', '#c792ea', '#ff6b6b', '#7fdbca', '#f0e68c', '#9aa5ff'];
const rxColor = id => { if (!S.slots.has(id)) S.slots.set(id, RX_COLORS[S.slots.size % RX_COLORS.length]); return S.slots.get(id); };
let ws = null, wsOk = false, retry = 1000, dirty = true, wfDirty = true, applyTimer = 0;

/* ---------- colour map (turbo-like) ---------- */
const STOPS = [[0, 4, 6, 20], [.12, 28, 20, 110], [.3, 24, 98, 200], [.5, 30, 190, 160], [.68, 150, 220, 60], [.84, 250, 180, 40], [1, 255, 60, 40]];
function colorAt(t) {
  t = clamp(t, 0, 1);
  for (let i = 1; i < STOPS.length; i++) if (t <= STOPS[i][0]) {
    const a = STOPS[i - 1], b = STOPS[i], k = (t - a[0]) / (b[0] - a[0]);
    return [a[1] + (b[1] - a[1]) * k, a[2] + (b[2] - a[2]) * k, a[3] + (b[3] - a[3]) * k];
  }
  return [255, 60, 40];
}
let wfLo = -110, wfHi = -20;
let LUT = new Uint32Array(256);          // indexed by the wire byte v (dB = -130 + v/2)
function buildLut() {
  const span = Math.max(1, wfHi - wfLo);
  for (let v = 0; v < 256; v++) {
    const c = colorAt((-130 + v * 0.5 - wfLo) / span);
    LUT[v] = (255 << 24) | (c[2] << 16) | (c[1] << 8) | c[0];
  }
}

/* ---------- WebSocket ---------- */
function wsUrl() {
  const u = new URL('ws' + (TOKEN ? '?token=' + encodeURIComponent(TOKEN) : ''), location.href);
  u.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
  return u.href;
}
function send(o) { if (ws && ws.readyState === 1) ws.send(JSON.stringify(o)); }
function connect() {
  ws = new WebSocket(wsUrl());
  ws.binaryType = 'arraybuffer';
  ws.onopen = () => { wsOk = true; retry = 1000; setConn(); if (S.audioOn) send({type: 'audio', enabled: true}); };
  ws.onclose = () => { wsOk = false; setConn(); setTimeout(connect, retry); retry = Math.min(5000, retry * 1.5); };
  ws.onerror = () => {};
  ws.onmessage = ev => {
    if (typeof ev.data === 'string') { let m; try { m = JSON.parse(ev.data); } catch (e) { return; } onMsg(m); return; }
    const dv = new DataView(ev.data), t = dv.getUint8(0);
    if (t === 0x57) onW(dv, ev.data);
    else if (t === 0x50) onP(dv, ev.data);
    else if (t === 0x48) onAux(dv, ev.data, 'heat');
    else if (t === 0x4e) onAux(dv, ev.data, 'floor');
    else if (t === 0x41) onAudio(dv, ev.data);
  };
}
function setConn() {
  $('dot').classList.toggle('on', wsOk);
  $('connText').textContent = wsOk ? 'Connected' : 'Reconnecting…';
}
function onMsg(m) {
  switch (m.type) {
    case 'state': onState(m); break;
    case 'signals': S.signals = m.signals || []; renderTable(); dirty = true; break;
    case 'alert': onAlert(m.signal); break;
    case 'cleared': clearTraces(); break;
    case 'listen': onListen(m); break;
    case 'error': showErr(m.message); setTimeout(() => showErr(null), 5000); break;
  }
}
function showErr(t) { const e = $('errBox'); e.textContent = t || ''; e.classList.toggle('hidden', !t); }

/* ---------- state ---------- */
function fmtMHz(hz, d = 4) { return (hz / 1e6).toFixed(d); }
function parseMHz(s) { return parseFloat(String(s).trim().replace(',', '.')); }
function fmtBin(hz) { return hz >= 1000 ? (hz / 1000).toFixed(hz % 1000 ? 2 : 0) + ' kHz' : Math.round(hz) + ' Hz'; }
function active(el) { return document.activeElement === el; }

function onState(m) {
  S.st = m;
  const r = m.range, p = m.params, hw = m.hardware;
  if (!active($('fStart'))) $('fStart').value = fmtMHz(r.start_hz, 3);
  if (!active($('fStop'))) $('fStop').value = fmtMHz(r.stop_hz, 3);
  const rq = String(Math.round(r.requested_bin_hz));
  if (!active($('binSel'))) { if (![...$('binSel').options].some(o => o.value === rq)) $('binSel').add(new Option(fmtBin(+rq), rq)); $('binSel').value = rq; }
  for (const o of $('rateSel').options) o.disabled = !!hw.rates && !hw.rates.includes(+o.value);     // --max-rate
  if (!active($('rateSel'))) $('rateSel').value = String(p.sample_rate);
  if (!active($('dwell'))) $('dwell').value = p.dwell_ms;
  if (!active($('settle'))) $('settle').value = p.settle_ms;
  if (!active($('orderSel'))) $('orderSel').value = p.order;
  if (!active($('thr'))) $('thr').value = m.threshold_db;
  $('thrV').textContent = m.threshold_db.toFixed(1) + ' dB';
  const auto = p.gain == null;
  $('gainAuto').checked = auto; $('gain').disabled = auto;
  if (!auto && !active($('gain'))) $('gain').value = p.gain;
  $('gainV').textContent = auto ? 'auto' : p.gain.toFixed(1) + ' dB';
  const pp = PRESETS.findIndex(x => x.a != null && Math.abs(x.a * 1e6 - r.start_hz) < 1 && Math.abs(x.b * 1e6 - r.stop_hz) < 1);
  if (!active($('preset'))) $('preset').value = String(pp >= 0 ? pp : PRESETS.length - 1);
  $('runBtn').textContent = m.sweeping ? 'Pause' : 'Resume';
  $('runBtn').classList.toggle('primary', m.sweeping);
  const tag = $('devTag');
  tag.textContent = hw.kind === 'synthetic' ? 'demo' : hw.kind === 'rtl' ? 'RTL-SDR' : '—';
  tag.className = 'tag' + (hw.kind === 'synthetic' ? ' demo' : '');
  showErr(m.error);
  // speed
  const sps = m.sweeps_per_s || 0, live = m.mode && m.mode.kind === 'live';
  $('speed').textContent = !m.sweep_ms ? 'Waiting for the first sweep…'
    : live ? sps.toFixed(1) + ' lines/s'
    : sps >= 1 ? sps.toFixed(1) + ' sweeps/s' : (m.sweep_ms / 1000).toFixed(1) + ' s/sweep';
  $('speedInfo').textContent = m.sweep_ms ? live ? `${m.steps} receivers, no sweeping · ${m.bins} bins of ${fmtBin(r.bin_hz)} · FFT ${hw.fft_size} · 100 % duty` + (m.noise_floor_db != null ? ` · floor ${m.noise_floor_db.toFixed(0)} dB` : '') + (m.gaps ? ` · ${m.gaps} gaps` : '')
    : `${m.steps} steps · ${m.step_ms.toFixed(1)} ms/step · ${m.bins} bins of ${fmtBin(r.bin_hz)}`
    + ` · FFT ${hw.fft_size} · ${(m.usable_span_hz / 1e6).toFixed(2)} MHz usable/step` + (m.noise_floor_db != null ? ` · floor ${m.noise_floor_db.toFixed(0)} dB` : '')
    : `${m.steps} steps of ${(m.usable_span_hz / 1e6).toFixed(2)} MHz`;
  $('prog').style.width = (live ? 100 : 100 * (m.progress || 0)) + '%';
  $('learnTag').textContent = m.learning && m.sweeping ? 'learning the noise floor…' : '';
  renderRx(m);
  if (!S.zoomed || S.view.f1 <= S.view.f0) fullView();
  dirty = true;
}

/* ---------- data frames ---------- */
function geometry(start, bin, n) {
  if (S.start === start && S.bin === bin && S.nbins === n) return;
  S.start = start; S.bin = bin; S.nbins = n;
  S.live = new Float32Array(n).fill(-130); S.avg = null; S.peak = new Float32Array(n).fill(-130);
  S.floor = null; S.heat = null; S.hist = [];
  if (!S.zoomed) fullView(); else { S.zoomed = false; fullView(); }
  wfDirty = true; mapKey = '';
}
function clearTraces() {
  if (S.nbins) { S.avg = null; S.peak.fill(-130); S.hist = []; S.heat = null; S.floor = null; wfDirty = true; dirty = true; }
  S.fresh.clear(); S.newCount = 0; $('newBadge').classList.add('hidden');
}
function onW(dv, buf) {
  const start = dv.getFloat64(5, true), bin = dv.getFloat64(13, true), n = dv.getUint32(21, true);
  geometry(start, bin, n);
  const u8 = new Uint8Array(buf, 25, n), live = S.live;
  let avg = S.avg;
  if (!avg) avg = S.avg = new Float32Array(n);
  const first = avg[0] === 0 && avg[n >> 1] === 0;
  for (let i = 0; i < n; i++) {
    const v = -130 + u8[i] * 0.5;
    live[i] = v;
    avg[i] = first ? v : avg[i] + 0.15 * (v - avg[i]);
    if (v > S.peak[i]) S.peak[i] = v;
  }
  const row = new Uint8Array(u8);       // copy: the websocket buffer is reused by nobody, but keep rows independent
  S.hist.unshift(row);
  const cap = Math.max(10, Math.min(S.histRows, Math.floor(48e6 / n)));
  if (S.hist.length > cap) S.hist.length = cap;
  pushRow(row);
  dirty = true;
}
function onP(dv, buf) {
  const start = dv.getFloat64(5, true), bin = dv.getFloat64(13, true), n = dv.getUint32(21, true), first = dv.getUint32(25, true);
  geometry(start, bin, n);
  const u8 = new Uint8Array(buf, 29), live = S.live;
  for (let i = 0; i < u8.length && first + i < n; i++) live[first + i] = -130 + u8[i] * 0.5;
  dirty = true;
}
function onAux(dv, buf, what) {
  const start = dv.getFloat64(1, true), bin = dv.getFloat64(9, true), n = dv.getUint32(17, true);
  if (start !== S.start || n !== S.nbins) return;
  if (what === 'heat') S.heat = new Uint8Array(buf.slice(21, 21 + n));
  else S.floor = new Uint8Array(buf.slice(21, 21 + n));
  dirty = true;
}

/* ---------- view / geometry ---------- */
function fullView() {
  const r = S.st && S.st.range;
  const a = S.nbins ? S.start : r ? r.start_hz : 0, b = S.nbins ? S.start + (S.nbins - 1) * S.bin : r ? r.stop_hz : 1;
  S.view = {f0: a, f1: Math.max(b, a + 1)};
  S.zoomed = false;
  mapKey = ''; wfDirty = true; dirty = true;
}
const xOf = (f, w) => (f - S.view.f0) / (S.view.f1 - S.view.f0) * w;
const fOf = (x, w) => S.view.f0 + x / w * (S.view.f1 - S.view.f0);
let mapKey = '', pix0 = null, pix1 = null;
function pixMap(w) {            // for every pixel column the [b0,b1) bins it covers
  const key = [w, S.nbins, S.view.f0, S.view.f1, S.start, S.bin].join('|');
  if (key === mapKey) return;
  mapKey = key;
  pix0 = new Int32Array(w); pix1 = new Int32Array(w);
  const n = S.nbins;
  for (let x = 0; x < w; x++) {
    const g0 = (fOf(x, w) - S.start) / S.bin, g1 = (fOf(x + 1, w) - S.start) / S.bin;
    let a = Math.floor(g0 + 0.5), b = Math.floor(g1 + 0.5);
    if (b <= a) b = a + 1;
    pix0[x] = clamp(a, 0, n); pix1[x] = clamp(b, 0, n);
  }
}

/* ---------- canvases ---------- */
const cv = {spec: $('spec'), heat: $('heat'), axis: $('axis'), wf: $('wf'), rx: $('rx')};
const ctx = {spec: cv.spec.getContext('2d'), heat: cv.heat.getContext('2d'), axis: cv.axis.getContext('2d'), wf: cv.wf.getContext('2d'), rx: cv.rx.getContext('2d')};
function fit(c, w, h) { if (c.width !== w || c.height !== h) { c.width = w; c.height = h; return true; } return false; }
let wfRowBuf = null;
function sizeAll() {
  const w = Math.max(100, Math.floor($('analyzer').clientWidth));
  const sw = $('specwrap');
  fit(cv.spec, w, Math.floor(sw.clientHeight));
  fit(cv.heat, w, 16); fit(cv.axis, w, 24); fit(cv.rx, w, 8);
  if (fit(cv.wf, w, S.histRows)) { wfDirty = true; wfRowBuf = null; }
  dirty = true;
}

function niceStep(span, target) {
  const raw = span / target, p = Math.pow(10, Math.floor(Math.log10(raw))), f = raw / p;
  return (f < 1.5 ? 1 : f < 3.5 ? 2 : f < 7.5 ? 5 : 10) * p;
}
function fmtTick(f, step) {
  const mhz = f / 1e6;
  const d = step >= 1e6 ? 0 : step >= 1e5 ? 1 : step >= 1e4 ? 2 : step >= 1e3 ? 3 : step >= 100 ? 4 : 5;
  return mhz.toFixed(d);
}

function drawAxis() {
  const c = ctx.axis, w = cv.axis.width, h = cv.axis.height;
  c.clearRect(0, 0, w, h);
  c.fillStyle = '#9fb0c4'; c.font = '11px ui-monospace,Consolas,monospace'; c.textBaseline = 'middle';
  const span = S.view.f1 - S.view.f0, step = niceStep(span, w / 90);
  for (let f = Math.ceil(S.view.f0 / step) * step; f <= S.view.f1; f += step) {
    const x = Math.round(xOf(f, w)) + 0.5;
    c.strokeStyle = '#3a4756'; c.beginPath(); c.moveTo(x, 0); c.lineTo(x, 6); c.stroke();
    const t = fmtTick(f, step), tw = c.measureText(t).width;
    c.fillText(t, clamp(x - tw / 2, 2, w - tw - 2), 15);
  }
  c.fillStyle = '#5d6b7d'; c.textAlign = 'right'; c.fillText('MHz', w - 4, 5); c.textAlign = 'left';
}

function updateAutoRange() {
  if (!S.live || !S.nbins) return;
  const fl = S.st && S.st.noise_floor_db;
  let mx = -130;
  const a = clamp(Math.floor((S.view.f0 - S.start) / S.bin), 0, S.nbins - 1), b = clamp(Math.ceil((S.view.f1 - S.start) / S.bin), 1, S.nbins);
  const arr = S.peak;
  for (let i = a; i < b; i++) if (arr[i] > mx) mx = arr[i];
  const lo = (fl != null ? fl : -100) - 8, hi = Math.max(mx + 6, lo + 30);
  S.autoLo += 0.2 * (lo - S.autoLo); S.autoHi += 0.2 * (hi - S.autoHi);
  if ($('dbAuto').checked) {
    S.lo = Math.round(S.autoLo); S.hi = Math.round(S.autoHi);
    if (!active($('dbLo'))) $('dbLo').value = S.lo;
    if (!active($('dbHi'))) $('dbHi').value = S.hi;
  }
}

function trace(arr, w, h, color, fill) {
  const c = ctx.spec, span = S.hi - S.lo;
  c.beginPath();
  let started = false;
  for (let x = 0; x < w; x++) {
    let m = -999;
    for (let i = pix0[x], e = pix1[x]; i < e; i++) if (arr[i] > m) m = arr[i];
    if (m === -999) continue;
    const y = h - (m - S.lo) / span * h;
    if (!started) { c.moveTo(x, y); started = true; } else c.lineTo(x, y);
  }
  if (!started) return;
  c.strokeStyle = color; c.lineWidth = 1; c.stroke();
  if (fill) { c.lineTo(w, h); c.lineTo(0, h); c.closePath(); c.fillStyle = fill; c.fill(); }
}
function u8line(arr, w, h, color, off, dash) {
  const c = ctx.spec, span = S.hi - S.lo;
  c.beginPath(); c.setLineDash(dash || []);
  let started = false;
  for (let x = 0; x < w; x++) {
    const i = pix0[x]; if (i >= arr.length) continue;
    const y = h - (-130 + arr[i] * 0.5 + off - S.lo) / span * h;
    if (!started) { c.moveTo(x, y); started = true; } else c.lineTo(x, y);
  }
  c.strokeStyle = color; c.lineWidth = 1; c.stroke(); c.setLineDash([]);
}

function drawSpec() {
  const c = ctx.spec, w = cv.spec.width, h = cv.spec.height;
  c.fillStyle = '#090c10'; c.fillRect(0, 0, w, h);
  c.font = '10px ui-monospace,Consolas,monospace'; c.textBaseline = 'alphabetic';
  const span = S.hi - S.lo, dstep = niceStep(span, h / 40);
  for (let d = Math.ceil(S.lo / dstep) * dstep; d <= S.hi; d += dstep) {
    const y = Math.round(h - (d - S.lo) / span * h) + 0.5;
    c.strokeStyle = '#1a222d'; c.beginPath(); c.moveTo(0, y); c.lineTo(w, y); c.stroke();
    c.fillStyle = '#5d6b7d'; c.fillText(d + ' dB', 4, y - 2);
  }
  const fstep = niceStep(S.view.f1 - S.view.f0, w / 90);
  for (let f = Math.ceil(S.view.f0 / fstep) * fstep; f <= S.view.f1; f += fstep) {
    const x = Math.round(xOf(f, w)) + 0.5;
    c.strokeStyle = '#141b24'; c.beginPath(); c.moveTo(x, 0); c.lineTo(x, h); c.stroke();
  }
  if (!S.nbins) { c.fillStyle = '#5d6b7d'; c.font = '13px system-ui'; c.fillText('Waiting for data…', w / 2 - 60, h / 2); return; }
  pixMap(w);
  // active signals shading + progress of the running sweep
  for (const s of S.signals) {
    if (!s.active) continue;
    const x0 = xOf(s.freq_hz - s.bw_hz / 2, w), x1 = xOf(s.freq_hz + s.bw_hz / 2, w);
    if (x1 < 0 || x0 > w) continue;
    c.fillStyle = s.id === S.selId ? '#ffb84d33' : '#3ddc9718';
    c.fillRect(x0, 0, Math.max(2, x1 - x0), h);
  }
  if (S.floor) {
    u8line(S.floor, w, h, '#6d7b8d', 0);
    if (S.st) u8line(S.floor, w, h, '#ff9d4d', S.st.threshold_db, [5, 4]);
  }
  if ($('trPeak').checked && S.peak) trace(S.peak, w, h, '#ff8a5c');
  if ($('trAvg').checked && S.avg) trace(S.avg, w, h, '#3ddc97');
  if ($('trLive').checked) trace(S.live, w, h, '#4cc2ff', '#4cc2ff22');
  // signal markers
  for (const s of S.signals) {
    if (!s.active) continue;
    const x = xOf(s.freq_hz, w);
    if (x < 0 || x > w) continue;
    const y = clamp(h - (s.peak_db - S.lo) / span * h - 6, 8, h - 4);
    c.fillStyle = s.id === S.selId ? '#ffb84d' : '#e6ebf2';
    c.beginPath(); c.moveTo(x, y + 5); c.lineTo(x - 4, y - 2); c.lineTo(x + 4, y - 2); c.closePath(); c.fill();
  }
  if (S.sel != null) {
    const x = Math.round(xOf(S.sel, w)) + 0.5;
    c.strokeStyle = '#ffb84d'; c.beginPath(); c.moveTo(x, 0); c.lineTo(x, h); c.stroke();
  }
  // legend
  c.fillStyle = '#5d6b7d'; c.fillText('floor', w - 112, h - 6); c.fillStyle = '#ff9d4d'; c.fillText('threshold', w - 70, h - 6);
}

function drawHeat() {
  const c = ctx.heat, w = cv.heat.width, h = cv.heat.height;
  c.fillStyle = '#05070a'; c.fillRect(0, 0, w, h);
  if (!S.heat || !S.nbins) return;
  pixMap(w);
  const img = c.createImageData(w, 1), d = img.data;
  for (let x = 0; x < w; x++) {
    let m = 0;
    for (let i = pix0[x], e = pix1[x]; i < e; i++) if (S.heat[i] > m) m = S.heat[i];
    const t = m / 255, k = x * 4;
    d[k] = 255 * Math.min(1, t * 1.6); d[k + 1] = 190 * Math.pow(t, 1.2); d[k + 2] = 40 * (1 - t) + 30 * t * t; d[k + 3] = m ? 60 + 195 * t : 255;
    if (!m) { d[k] = 8; d[k + 1] = 10; d[k + 2] = 14; }
  }
  for (let y = 0; y < h; y++) c.putImageData(img, 0, y);
}

function drawRx() {
  const c = ctx.rx, w = cv.rx.width, h = cv.rx.height;
  c.fillStyle = '#05070a'; c.fillRect(0, 0, w, h);
  for (const g of S.segments) {
    const x0 = xOf(g.start_hz, w), x1 = xOf(g.stop_hz, w);
    if (x1 < 0 || x0 > w) continue;
    c.fillStyle = rxColor(g.slot);
    c.fillRect(x0, 0, Math.max(1, x1 - x0 - 1), h);
  }
}

/* waterfall: one canvas row per sweep, newest on top */
function paintRow(u8, w, out) {
  pixMap(w);
  for (let x = 0; x < w; x++) {
    let m = 0;
    for (let i = pix0[x], e = pix1[x]; i < e; i++) if (u8[i] > m) m = u8[i];
    out[x] = LUT[m];
  }
}
function pushRow(u8) {
  if (!S.nbins) return;
  const c = ctx.wf, w = cv.wf.width, h = cv.wf.height;
  if (wfDirty) return;                              // a full repaint is pending anyway
  c.drawImage(cv.wf, 0, 0, w, h - 1, 0, 1, w, h - 1);
  if (!wfRowBuf || wfRowBuf.width !== w) wfRowBuf = new ImageData(w, 1);
  paintRow(u8, w, new Uint32Array(wfRowBuf.data.buffer));
  c.putImageData(wfRowBuf, 0, 0);
}
function repaintWf() {
  const c = ctx.wf, w = cv.wf.width, h = cv.wf.height;
  c.fillStyle = '#05070a'; c.fillRect(0, 0, w, h);
  if (!S.nbins) return;
  buildLut();
  const img = new ImageData(w, h), px = new Uint32Array(img.data.buffer);
  const tmp = new Uint32Array(w);
  const rows = Math.min(h, S.hist.length);
  for (let y = 0; y < rows; y++) { paintRow(S.hist[y], w, tmp); px.set(tmp, y * w); }
  c.putImageData(img, 0, 0);
}

function frame() {
  requestAnimationFrame(frame);
  if (!dirty && !wfDirty) return;
  if (dirty) { dirty = false; updateAutoRange(); drawSpec(); drawHeat(); drawAxis(); drawRx(); }
  if (Math.abs(S.lo - wfLo) > 3 || Math.abs(S.hi - wfHi) > 3) { wfLo = S.lo; wfHi = S.hi; wfDirty = true; }
  if (wfDirty) { wfDirty = false; buildLut(); repaintWf(); }
}

/* ---------- interaction ---------- */
function nearestSignal(f, tolPx) {
  const w = cv.spec.width, tol = tolPx / w * (S.view.f1 - S.view.f0);
  let best = null, bd = 1e30;
  for (const s of S.signals) {
    const d = Math.max(0, Math.abs(s.freq_hz - f) - s.bw_hz / 2);
    if (d <= tol && d < bd) { bd = d; best = s; }
  }
  return best;
}
function select(f, id) {
  S.sel = f; S.selId = id == null ? null : id;
  $('selF').textContent = fmtMHz(f, 4) + ' MHz';
  const s = S.signals.find(x => x.id === S.selId);
  $('selInfo').textContent = s ? `${(s.bw_hz / 1000).toFixed(1)} kHz wide · peak ${s.peak_db.toFixed(0)} dB · SNR ${s.snr_db.toFixed(0)} dB · activity ${s.duty.toFixed(0)} %`
    : S.live && S.nbins ? `level ${S.live[clamp(Math.round((f - S.start) / S.bin), 0, S.nbins - 1)].toFixed(0)} dB` : '';
  suggestFor(f, s);
  $('centerBtn').disabled = false; $('followBtn').disabled = false;
  dirty = true; renderTable();
}
function esc(t) { return String(t == null ? '' : t).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c])); }
const APP_ICON = {fm: '📻', tetra: '📡', lora: '〰️', adsb: '✈️', aprs: '📍', ism: '🌡️', sat: '🛰️', ais: '🚢', dmr: '📟', sonde: '🎈'};
const APP_NAME = {fm: 'FM', tetra: 'TETRA', lora: 'LoRa', adsb: 'ADS-B', aprs: 'APRS', ism: '433 sensors', sat: 'Satellites', ais: 'AIS', dmr: 'DMR', sonde: 'Radiosondes'};
function modeFor(f) { const m = f / 1e6; return (m >= 87.5 && m <= 108) ? 'wfm' : (m >= 108 && m <= 137) ? 'am' : 'nfm'; }
// open the right app at this frequency (the shell forwards ?freq=&mode= to the app)
function openIn(app, f, mode) {
  if (window.parent && window.parent !== window) {        // inside the shell: it opens the tab without reloading the others
    window.parent.postMessage({type: 'websdr:open', app, freq: Math.round(f), mode: mode || null}, location.origin);
    return;
  }
  const tok = TOKEN ? '&token=' + encodeURIComponent(TOKEN) : '';
  const url = new URL('../?app=' + encodeURIComponent(app) + '&freq=' + Math.round(f) + (mode ? '&mode=' + mode : '') + tok, location.href).href;
  try { (window.parent && window.parent !== window ? window.parent : window).location.href = url; } catch (e) { location.href = url; }
}
const openable = sugs => (sugs || []).filter(s => s.app && s.score >= 0.25);
function optLabel(s) { return (APP_ICON[s.app] || '') + ' ' + (s.app === 'fm' && s.mode ? 'FM · ' + s.mode.toUpperCase() : APP_NAME[s.app] || s.app); }
function renderOpts(f, sugs) {
  const box = $('openOpts'), op = openable(sugs), tags = (sugs || []).filter(s => !s.app);
  let h = '';
  if (sugs && sugs.length) h += `<span class="tag" title="${esc(sugs[0].reason || '')}">${esc(sugs[0].label)}</span>`;
  op.forEach((s, i) => {
    h += `<button class="btn${i === 0 ? ' primary' : ''}" data-app="${s.app}" data-mode="${s.mode || ''}" title="${esc(s.label + ' — ' + (s.reason || ''))} (${Math.round(s.score * 100)} %)">${optLabel(s)}</button>`;
  });
  if (!op.length) h += `<button class="btn" data-app="fm" data-mode="${modeFor(f)}">${optLabel({app: 'fm', mode: modeFor(f)})}</button>`;
  if (tags.length && sugs[0].app) h += `<span class="tag">${esc(tags[0].label)}?</span>`;
  box.innerHTML = h;
  box.querySelectorAll('[data-app]').forEach(b => b.onclick = () => openIn(b.dataset.app, f, b.dataset.mode));
}
let suggestSeq = 0;
function suggestFor(f, s) {
  if (s && s.suggestions) { renderOpts(f, s.suggestions); return; }
  const seq = ++suggestSeq;
  renderOpts(f, []);
  fetch('api/suggest?freq=' + Math.round(f)).then(r => r.json()).then(j => { if (seq === suggestSeq && S.sel === f) renderOpts(f, j.suggestions); }).catch(() => {});
}
function zoomTo(f0, f1) {
  const lo = S.nbins ? S.start : S.st.range.start_hz, hi = S.nbins ? S.start + (S.nbins - 1) * S.bin : S.st.range.stop_hz;
  const minSpan = Math.max(S.bin * 20, 1000);
  let span = Math.max(minSpan, Math.min(f1 - f0, hi - lo)), c = (f0 + f1) / 2;
  f0 = clamp(c - span / 2, lo, hi - span); f1 = f0 + span;
  S.view = {f0, f1}; S.zoomed = span < (hi - lo) * 0.999;
  mapKey = ''; wfDirty = true; dirty = true;
}
let drag = null;
const anl = $('analyzer');
anl.addEventListener('wheel', e => {
  if (e.target.closest('.tools')) return;
  e.preventDefault();
  const r = cv.spec.getBoundingClientRect(), x = e.clientX - r.left, f = fOf(x, r.width);
  const k = e.deltaY < 0 ? 0.8 : 1.25;
  zoomTo(f - (f - S.view.f0) * k, f + (S.view.f1 - f) * k);
}, {passive: false});
anl.addEventListener('pointerdown', e => {
  if (e.target.closest('.tools')) return;
  anl.setPointerCapture(e.pointerId);
  drag = {x: e.clientX, v0: S.view.f0, v1: S.view.f1, moved: false};
});
anl.addEventListener('pointermove', e => {
  const r = cv.spec.getBoundingClientRect(), x = e.clientX - r.left, f = fOf(x, r.width);
  const hv = $('hover');
  if (x >= 0 && x <= r.width && S.nbins) {
    const i = clamp(Math.round((f - S.start) / S.bin), 0, S.nbins - 1);
    hv.style.display = 'block'; hv.textContent = fmtMHz(f, 4) + ' MHz · ' + S.live[i].toFixed(1) + ' dB';
  }
  if (!drag) return;
  const dx = e.clientX - drag.x;
  if (Math.abs(dx) > 4) drag.moved = true;
  if (drag.moved) {
    const df = -dx / r.width * (drag.v1 - drag.v0);
    const lo = S.start, hi = S.start + (S.nbins - 1) * S.bin;
    let a = clamp(drag.v0 + df, lo, hi - (drag.v1 - drag.v0));
    S.view = {f0: a, f1: a + (drag.v1 - drag.v0)}; mapKey = ''; wfDirty = true; dirty = true;
  }
});
anl.addEventListener('pointerleave', () => { $('hover').style.display = 'none'; });
anl.addEventListener('pointerup', e => {
  const d = drag; drag = null;
  if (!d || d.moved) return;
  const r = cv.spec.getBoundingClientRect(), f = fOf(e.clientX - r.left, r.width);
  const s = nearestSignal(f, 8);
  if (s) select(s.freq_hz, s.id); else select(S.nbins ? S.start + Math.round((f - S.start) / S.bin) * S.bin : f, null);
});
anl.addEventListener('dblclick', e => { if (!e.target.closest('.tools')) fullView(); });

/* ---------- toolbar ---------- */
PRESETS.forEach((p, i) => $('preset').add(new Option(p.n, String(i))));
$('preset').value = String(PRESETS.length - 1);
$('preset').onchange = () => {
  const p = PRESETS[+$('preset').value];
  if (p.a == null) return;
  $('fStart').value = fmtMHz(p.a * 1e6, 3); $('fStop').value = fmtMHz(p.b * 1e6, 3);
  $('binSel').value = String(p.bin);
  applyRange();
};
function applyRange() {
  const a = parseMHz($('fStart').value) * 1e6, b = parseMHz($('fStop').value) * 1e6, r = +$('binSel').value;
  if (!(a > 0 && b > a)) { showErr('Invalid range'); setTimeout(() => showErr(null), 3000); return; }
  S.zoomed = false;
  send({type: 'range', start_hz: a, stop_hz: b, bin_hz: r});
}
$('apply').onclick = applyRange;
['fStart', 'fStop'].forEach(id => $(id).addEventListener('keydown', e => { if (e.key === 'Enter') { applyRange(); e.target.blur(); } }));
$('binSel').onchange = applyRange;
$('rateSel').onchange = () => send({type: 'sweep', sample_rate: +$('rateSel').value});
function sendSweepParams() { send({type: 'sweep', dwell_ms: +$('dwell').value, settle_ms: +$('settle').value}); }
['dwell', 'settle'].forEach(id => $(id).addEventListener('change', sendSweepParams));
$('orderSel').onchange = () => send({type: 'sweep', order: $('orderSel').value});
$('gainAuto').onchange = () => send({type: 'sweep', gain: $('gainAuto').checked ? null : +$('gain').value});
$('gain').oninput = () => { $('gainV').textContent = (+$('gain').value).toFixed(1) + ' dB'; clearTimeout(applyTimer); applyTimer = setTimeout(() => send({type: 'sweep', gain: +$('gain').value}), 200); };
$('thr').oninput = () => { $('thrV').textContent = (+$('thr').value).toFixed(1) + ' dB'; clearTimeout(S.thrT); S.thrT = setTimeout(() => send({type: 'threshold', db: +$('thr').value}), 150); };
$('runBtn').onclick = () => send({type: S.st && S.st.sweeping ? 'pause' : 'resume'});
$('resetBtn').onclick = () => send({type: 'reset'});
$('peakClear').onclick = () => { if (S.peak) S.peak.fill(-130); dirty = true; };
['trLive', 'trAvg', 'trPeak'].forEach(id => $(id).onchange = () => { dirty = true; });
$('dbAuto').onchange = () => { dirty = true; wfDirty = true; };
['dbLo', 'dbHi'].forEach(id => $(id).onchange = () => { $('dbAuto').checked = false; S.lo = +$('dbLo').value; S.hi = +$('dbHi').value; dirty = true; wfDirty = true; });
$('histSel').onchange = () => { S.histRows = +$('histSel').value; sizeAll(); wfDirty = true; };
$('zoomFull').onclick = fullView;
$('zoomUse').onclick = () => {
  if (!S.nbins) return;
  $('fStart').value = fmtMHz(S.view.f0, 4); $('fStop').value = fmtMHz(S.view.f1, 4);
  const span = S.view.f1 - S.view.f0, want = span / 1500;
  const opts = [...$('binSel').options].map(o => +o.value).filter(v => v <= want);
  $('binSel').value = String(opts.length ? Math.max(...opts) : 250);
  applyRange();
};
$('centerBtn').onclick = () => { if (S.sel != null) { const sp = Math.max((S.view.f1 - S.view.f0) / 4, S.bin * 40); zoomTo(S.sel - sp / 2, S.sel + sp / 2); } };

/* ---------- receivers ---------- */
function renderRx(m) {
  const mode = m.mode || {}, devs = m.devices || [], live = mode.kind === 'live';
  S.segments = m.segments || [];
  const b = $('modeBadge');
  b.textContent = live ? 'continuous' : 'sweep'; b.classList.toggle('live', live);
  $('modeText').textContent = mode.text || '';
  const sp = m.speedup || {};
  if (live) { $('speedup').textContent = '100 % duty'; $('speedupInfo').textContent = sp.single_sweep_ms ? ` · a single receiver would take ${(sp.single_sweep_ms / 1000).toFixed(1)} s per sweep` : ''; }
  else if (sp.factor && devs.length > 1) { $('speedup').textContent = '×' + sp.factor.toFixed(1); $('speedupInfo').textContent = ` · single receiver: ${(sp.single_sweep_ms / 1000).toFixed(1)} s/sweep, now ${(m.sweep_ms / 1000).toFixed(1)} s`; }
  else { $('speedup').textContent = ''; $('speedupInfo').textContent = devs.length > 1 ? '' : 'one receiver'; }
  const lst = m.listen;
  const chips = devs.map(d => `<div class="rxchip" style="border-left-color:${rxColor(d.slot)}"><b>${d.slot}</b><span class="st">${d.role === 'primary' ? 'primary' : 'extra'} · ${stateEs(d.state)}</span>`
    + (d.start_hz != null ? `<span class="num">${fmtMHz(d.start_hz, 2)}–${fmtMHz(d.stop_hz, 2)} MHz</span>` : '') + '</div>');
  if (lst) chips.push(`<div class="rxchip listen" style="border-left-color:${rxColor(lst.slot)}"><b>${lst.slot}</b><span class="st">listening</span><span class="num">${fmtMHz(lst.freq_hz, 4)} MHz ${lst.mode.toUpperCase()}</span></div>`);
  $('rxStrip').innerHTML = chips.join('');
  const o = m.options || {};
  if (!active($('useAll'))) $('useAll').checked = o.use_all !== false;
  if (!active($('modeSel'))) $('modeSel').value = o.mode || 'auto';
  if (!active($('maxDev'))) $('maxDev').value = o.max_devices || 0;
  $('freeInfo').textContent = `${m.free_slots || 0} free in the system`
    + (m.calibration && m.calibration.age_s != null ? ` · calibrated ${Math.round(m.calibration.age_s)} s ago` : '');
  $('calTable').classList.toggle('hidden', devs.length < 2);
  if (!devs.some(d => document.activeElement && document.activeElement.dataset && document.activeElement.dataset.cal === d.slot)) {
    $('calBody').innerHTML = devs.map(d => `<tr><td><span class="st" style="background:${rxColor(d.slot)}"></span>${d.slot}</td>`
      + `<td class="num">${d.start_hz != null ? fmtMHz(d.start_hz, 2) + '–' + fmtMHz(d.stop_hz, 2) : '—'}</td><td>${stateEs(d.state)}</td>`
      + `<td class="num">${d.role === 'primary' ? 'reference' : (d.offset_auto_db >= 0 ? '+' : '') + d.offset_auto_db.toFixed(1) + ' dB'}</td>`
      + `<td>${d.role === 'primary' ? '—' : `<input type="number" step="0.5" data-cal="${d.slot}" placeholder="auto" value="${d.offset_manual == null ? '' : d.offset_manual}">`}</td>`
      + `<td class="num">${d.ppm_diff == null ? '—' : d.ppm_diff.toFixed(1)}</td><td class="num">${d.step_ms == null ? '—' : d.step_ms.toFixed(0)}</td></tr>`).join('');
  }
  const fc = $('followCard');
  fc.classList.toggle('hidden', !(lst || (m.free_slots > 0) || devs.length > 1 || S.listen));
}
function stateEs(s) { return {sweeping: 'sweeping', live: 'continuous', calibrating: 'calibrating', idle: 'idle'}[s] || s; }
$('calBody').addEventListener('change', e => {
  const i = e.target.closest('input[data-cal]'); if (!i) return;
  send({type: 'calibration', slot: i.dataset.cal, offset_db: i.value === '' ? null : +i.value});
});
$('useAll').onchange = () => send({type: 'devices', use_all: $('useAll').checked});
$('modeSel').onchange = () => send({type: 'devices', mode: $('modeSel').value});
$('maxDev').onchange = () => send({type: 'devices', max_devices: +$('maxDev').value});
$('calBtn').onclick = () => send({type: 'calibrate'});

/* ---------- follow companion ---------- */
function onListen(m) {
  S.listen = m.active ? m : null;
  const fc = $('followCard');
  $('autoFollow').checked = !!m.auto;
  if (m.active) {
    fc.classList.remove('hidden');
    $('fwFreq').textContent = fmtMHz(m.freq_hz, 4) + ' MHz';
    if (!active($('fwMode'))) $('fwMode').value = m.mode;
    const pct = clamp((m.level_db + 100) / 90, 0, 1) * 100;
    $('fwLvl').style.width = pct + '%'; $('fwDb').textContent = m.level_db.toFixed(0) + ' dB';
    if (m.squelch_db != null) { $('fwSq').style.left = clamp((m.squelch_db + 100) / 90, 0, 1) * 100 + '%'; $('fwSq').style.display = ''; } else $('fwSq').style.display = 'none';
    $('fwInfo').textContent = (m.open ? 'audio open' : 'squelch closed') + ' · ' + m.slot;
  } else {
    $('fwFreq').textContent = '—'; $('fwLvl').style.width = '0'; $('fwDb').textContent = '—';
    $('fwInfo').textContent = m.reason ? 'Listening stopped: ' + m.reason : '';
    if (m.squelch_db != null) { $('fwSqOn').checked = true; $('fwSqSl').value = m.squelch_db; }
  }
  if (!active($('fwSqSl'))) { const on = m.squelch_db != null; $('fwSqOn').checked = on; if (on) $('fwSqSl').value = m.squelch_db; $('fwSqV').textContent = on ? m.squelch_db + ' dB' : 'open'; }
  $('fwStop').disabled = !m.active;
}
$('followBtn').onclick = () => { if (S.sel != null) { startAudio(); const s = S.signals.find(x => x.id === S.selId); send({type: 'listen', freq_hz: S.sel, bandwidth_hz: s ? s.bw_hz : null, audio: true}); } };
$('fwStop').onclick = () => send({type: 'unlisten'});
$('fwMode').onchange = () => { const l = S.listen; if (l) send({type: 'listen', freq_hz: l.freq_hz, mode: $('fwMode').value}); };
$('autoFollow').onchange = () => { if ($('autoFollow').checked) startAudio(); send({type: 'follow', auto: $('autoFollow').checked}); };
function sendSq() { const on = $('fwSqOn').checked; $('fwSqV').textContent = on ? $('fwSqSl').value + ' dB' : 'open'; send({type: 'squelch', db: on ? +$('fwSqSl').value : null}); }
$('fwSqSl').oninput = () => { $('fwSqOn').checked = true; sendSq(); }; $('fwSqOn').onchange = sendSq;
let actxA = null, gainNode = null, nextT = 0;
function startAudio() {
  if (!actxA) {
    actxA = new (window.AudioContext || window.webkitAudioContext)({sampleRate: 48000});
    gainNode = actxA.createGain(); gainNode.gain.value = +$('fwVol').value; gainNode.connect(actxA.destination);
  }
  if (actxA.state === 'suspended') actxA.resume();
  S.audioOn = true; nextT = 0; send({type: 'audio', enabled: true}); $('fwAudio').textContent = 'Mute';
}
$('fwAudio').onclick = () => {
  if (S.audioOn) { S.audioOn = false; send({type: 'audio', enabled: false}); $('fwAudio').textContent = 'Enable audio'; if (actxA) actxA.suspend(); }
  else startAudio();
};
$('fwVol').oninput = () => { if (gainNode) gainNode.gain.value = +$('fwVol').value; };
function onAudio(dv, buf) {      // same scheduling as the FM app
  if (!S.audioOn || !actxA) return;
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

/* ---------- activity table ---------- */
function ago(t) {
  const d = Math.max(0, Date.now() / 1000 - t);
  return d < 90 ? Math.round(d) + ' s' : d < 5400 ? Math.round(d / 60) + ' min' : Math.round(d / 3600) + ' h';
}
function clock(t) { const d = new Date(t * 1000); return d.toTimeString().slice(0, 8); }
function whatCell(s) {
  const q = s.suggestions || [];
  if (!q.length) return '—';
  const alt = q.slice(1, 3).filter(x => x.score >= 0.25).map(x => x.label);
  return `<span title="${esc(q[0].reason || '')}">${esc(q[0].label)}</span>` + (alt.length ? ` <span class="alt" title="${esc(alt.join(' · '))}">+${alt.length}</span>` : '');
}
function rowButtons(s) {
  const op = openable(s.suggestions);
  if (!op.length) return `<button class="btn small" data-open="fm" data-mode="${modeFor(s.freq_hz)}" data-f="${s.freq_hz}">📻</button>`;
  const b = (x, cls) => `<button class="btn small${cls}" data-open="${x.app}" data-mode="${x.mode || ''}" data-f="${s.freq_hz}" title="${esc(x.label)}">${APP_ICON[x.app] || ''}</button>`;
  return b(op[0], ' primary') + op.slice(1, 3).map(x => b(x, '')).join('');
}
function renderTable() {
  let rows = S.signals.slice();
  if ($('onlyActive').checked) rows = rows.filter(s => s.active);
  const k = $('sortSel').value;
  rows.sort(k === 'power' ? (a, b) => b.peak_db - a.peak_db : k === 'freq' ? (a, b) => a.freq_hz - b.freq_hz
    : k === 'duty' ? (a, b) => b.duty - a.duty : (a, b) => b.last_seen - a.last_seen);
  $('sigCount').textContent = `${S.signals.length} signals · ${S.signals.filter(s => s.active).length} active`;
  $('sigEmpty').classList.toggle('hidden', S.signals.length > 0);
  const now = Date.now() / 1000;
  $('sigBody').innerHTML = rows.slice(0, 300).map(s => {
    const fresh = S.fresh.has(s.id) && now - S.fresh.get(s.id) < 60;
    return `<tr data-id="${s.id}" data-f="${s.freq_hz}" class="${s.active ? '' : 'off'}${s.id === S.selId ? ' sel' : ''}${fresh ? ' fresh' : ''}">`
      + `<td class="f">${fmtMHz(s.freq_hz, 4)}</td><td class="what">${whatCell(s)}</td><td>${s.bw_hz >= 1000 ? (s.bw_hz / 1000).toFixed(1) + ' kHz' : Math.round(s.bw_hz) + ' Hz'}</td>`
      + `<td>${s.peak_db.toFixed(0)} dB</td><td>${s.snr_db.toFixed(0)} dB</td>`
      + `<td><span class="bar" style="width:${Math.round(s.duty * 0.5)}px"></span>${s.duty.toFixed(0)} %</td><td>${s.hits}/${s.sweeps}</td>`
      + `<td><span class="st${s.active ? '' : ' off'}"></span>${s.active ? 'now' : ago(s.last_seen)}</td><td>${clock(s.first_seen)}</td>`
      + `<td><button class="btn small" data-follow="${s.freq_hz}" data-bw="${s.bw_hz}" title="Listen with a free receiver while sweeping">🎧</button> ${rowButtons(s)}</td></tr>`;
  }).join('');
}
$('sigBody').addEventListener('click', e => {
  const fb = e.target.closest('[data-follow]');
  if (fb) { startAudio(); send({type: 'listen', freq_hz: +fb.dataset.follow, bandwidth_hz: +fb.dataset.bw, audio: true}); return; }
  const b = e.target.closest('[data-open]');
  if (b) { openIn(b.dataset.open, +b.dataset.f, b.dataset.mode); return; }
  const tr = e.target.closest('tr'); if (!tr) return;
  const f = +tr.dataset.f;
  select(f, +tr.dataset.id);
  if (f < S.view.f0 || f > S.view.f1) { const sp = S.view.f1 - S.view.f0; zoomTo(f - sp / 2, f + sp / 2); }
});
['onlyActive', 'sortSel'].forEach(id => $(id).onchange = renderTable);
setInterval(() => { if (S.signals.length) renderTable(); }, 2000);

let actx = null;
function beep() {
  try {
    actx = actx || new (window.AudioContext || window.webkitAudioContext)();
    const o = actx.createOscillator(), g = actx.createGain();
    o.frequency.value = 880; g.gain.value = 0.05; o.connect(g); g.connect(actx.destination);
    o.start(); o.stop(actx.currentTime + 0.12);
  } catch (e) {}
}
function onAlert(s) {
  S.fresh.set(s.id, Date.now() / 1000);
  S.newCount++;
  const b = $('newBadge');
  b.textContent = S.newCount + (S.newCount === 1 ? ' new' : ' new'); b.classList.remove('hidden');
  b.classList.remove('pulse'); void b.offsetWidth; b.classList.add('pulse');
  if ($('beep').checked) beep();
}
$('newBadge').onclick = () => { S.newCount = 0; $('newBadge').classList.add('hidden'); };
$('newBadge').style.cursor = 'pointer'; $('newBadge').title = 'Click to clear the counter';

/* ---------- boot ---------- */
new ResizeObserver(sizeAll).observe($('analyzer'));
window.addEventListener('resize', sizeAll);
sizeAll(); buildLut(); connect(); requestAnimationFrame(frame);
})();
