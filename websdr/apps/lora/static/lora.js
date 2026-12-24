'use strict';
/* WebSDR · LoRa — spectrum, channel waterfall, symbols, SF detector and packets. Vanilla JS. */
(() => {
const $ = id => document.getElementById(id);
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
const TOKEN = new URLSearchParams(location.search).get('token');

const S = {
  hw: {center_hz: 868.1e6, sample_rate: 1024000, gain: null, ppm: 0, kind: '', name: ''},
  ch: {freq_hz: 868.1e6, bw: 125000, sf: 'auto', sync_word: null, fs_ch: 0, out_of_span: false},
  stats: {}, n: 0, sm: null, lo: -110, hi: -20, rangeInit: false,
  packets: [], byId: new Map(), sel: null, selSyms: null, selSpec: null,
};
let ws = null, wsOk = false, retry = 1000, chTimer = 0, dragging = false, hoverX = -1;

const PRESETS = [
  {n: 'EU868 · 868.1 (125k)', f: 868.1e6, bw: 125000}, {n: 'EU868 · 868.3 (125k)', f: 868.3e6, bw: 125000},
  {n: 'EU868 · 868.5 (125k)', f: 868.5e6, bw: 125000},
  {n: 'EU868 · 867.1', f: 867.1e6, bw: 125000}, {n: 'EU868 · 867.3', f: 867.3e6, bw: 125000},
  {n: 'EU868 · 867.5', f: 867.5e6, bw: 125000}, {n: 'EU868 · 867.7', f: 867.7e6, bw: 125000},
  {n: 'EU868 · 867.9', f: 867.9e6, bw: 125000},
  {n: 'EU868 RX2 · 869.525 (SF12)', f: 869.525e6, bw: 125000, sf: 12},
  {n: 'EU433 ISM · 433.175', f: 433.175e6, bw: 125000},
  ...[903.9, 904.1, 904.3, 904.5, 904.7, 904.9, 905.1, 905.3].map(f => ({n: 'US915 sub-band 2 · ' + f.toFixed(1), f: f * 1e6, bw: 125000})),
  {n: 'Meshtastic LongFast · 869.525 (250k SF11)', f: 869.525e6, bw: 250000, sf: 11},
  {n: 'Custom', f: null},
];
let GROUPS = [{id: 'EU868', name: 'EU863-870 · 8 channels', channels: []}];       // the rest comes from the server
const EU868 = [868.1e6, 868.3e6, 868.5e6, 867.1e6, 867.3e6, 867.5e6, 867.7e6, 867.9e6, 869.525e6];

/* ---------- WebSocket ---------- */
function wsUrl() {
  const u = new URL('ws' + (TOKEN ? '?token=' + encodeURIComponent(TOKEN) : ''), location.href);
  u.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
  return u.href;
}
window.loraSend = o => send(o);
function send(o) { if (ws && ws.readyState === 1) ws.send(JSON.stringify(o)); }
function connect() {
  ws = new WebSocket(wsUrl());
  ws.binaryType = 'arraybuffer';
  ws.onopen = () => {
    wsOk = true; retry = 1000; setConn();
    window.dispatchEvent(new CustomEvent('lora-open'));
    const qf = parseFloat(new URLSearchParams(location.search).get('freq'));   // deep link from the analyzer: ?freq=<Hz>
    if (qf > 0 && !window.__deepLinked) { window.__deepLinked = true; send({type: 'channel', freq_hz: qf}); }
  };
  ws.onclose = () => { wsOk = false; setConn(); setTimeout(connect, retry); retry = Math.min(5000, retry * 1.5); };
  ws.onerror = () => {};
  ws.onmessage = ev => {
    if (typeof ev.data === 'string') { let m; try { m = JSON.parse(ev.data); } catch (e) { return; } onMsg(m); return; }
    const dv = new DataView(ev.data), t = dv.getUint8(0);
    if (t === 0x53) onSpectrum(dv, ev.data);
    else if (t === 0x43) onC(dv, ev.data);
    else if (t === 0x44) onD(dv, ev.data);
  };
}
function setConn() {
  $('dot').classList.toggle('on', wsOk);
  $('connText').textContent = wsOk ? 'Connected' : 'Reconnecting…';
}
function onMsg(m) {
  window.dispatchEvent(new CustomEvent('lora-msg', {detail: m}));
  switch (m.type) {
    case 'state': onState(m); break;
    case 'packet': onPacket(m); break;
    case 'symbols': onSymbols(m); break;
    case 'capture': onCapture(m); break;
    case 'probe': onProbe(m); break;
    case 'chirps': window.dispatchEvent(new CustomEvent('lora-chirps', {detail: m})); break;
    case 'cleared': S.packets = []; S.byId.clear(); S.sel = null; renderTable(true); closeDrawer(); updateOcc(); break;
    case 'error': showErr(m.message, true); break;
  }
}
function showErr(t, transient) {
  const b = $('errBox');
  b.textContent = t || ''; b.classList.toggle('hidden', !t);
  if (t && transient) setTimeout(() => { if (b.textContent === t) b.classList.add('hidden'); }, 5000);
}

/* ---------- state ---------- */
const fmtMHz = (f, d = 3) => (f / 1e6).toFixed(d);
const parseNum = s => parseFloat(String(s).replace(',', '.'));
function onState(m) {
  Object.assign(S.hw, m.hardware);
  const prev = S.ch.bw;
  Object.assign(S.ch, m.channel);
  S.multi = m.multi || null;
  S.stats = m.stats || {};
  if (m.error) showErr(m.error); else if ($('errBox').dataset.keep !== '1') showErr('');
  if (prev !== S.ch.bw) clearC();
  fillControls();
  fillStats();
  updateChBox(); fillMulti();
}
function fillControls() {
  const act = document.activeElement;
  if (act !== $('freqIn')) $('freqIn').value = fmtMHz(S.ch.freq_hz, 4);
  document.querySelectorAll('#bwSeg button').forEach(b => b.classList.toggle('on', +b.dataset.bw === S.ch.bw));
  if (act !== $('sfSel')) $('sfSel').value = String(S.ch.sf);
  if (act !== $('syncIn')) $('syncIn').value = S.ch.sync_word == null ? '' : '0x' + S.ch.sync_word.toString(16).toUpperCase().padStart(2, '0');
  const pr = PRESETS.findIndex(p => p.f === Math.round(S.ch.freq_hz) && p.bw === S.ch.bw);
  if (act !== $('preset')) $('preset').value = S.multi ? (S.multi.plan ? 'g:' + S.multi.plan : String(PRESETS.length - 1)) : String(pr >= 0 ? pr : PRESETS.length - 1);
  document.querySelectorAll('#bwSeg button').forEach(b => { b.disabled = !!S.multi && b.dataset.bw !== '125000'; });
  $('freqIn').disabled = !!S.multi;
  if (act !== $('hwCenter')) $('hwCenter').value = fmtMHz(S.hw.center_hz, 4);
  for (const o of $('hwRate').options) o.disabled = !!S.hw.rates && !S.hw.rates.includes(+o.value);     // --max-rate
  if (act !== $('hwRate')) $('hwRate').value = String(S.hw.sample_rate);
  if (act !== $('hwPpm')) $('hwPpm').value = S.hw.ppm;
  const auto = S.hw.gain == null;
  $('gainAuto').checked = auto; $('gain').disabled = auto;
  if (!auto && act !== $('gain')) $('gain').value = S.hw.gain;
  $('gainV').textContent = auto ? 'auto' : (+S.hw.gain).toFixed(1);
  const t = $('devTag'); t.textContent = S.hw.kind === 'synthetic' ? 'demo' : (S.hw.name || S.hw.kind || '');
  t.classList.toggle('demo', S.hw.kind === 'synthetic');
  const ci = S.ch.out_of_span ? 'channel outside the captured spectrum' : (S.ch.fs_ch ? 'fs ' + (S.ch.fs_ch / 1000).toFixed(0) + ' kHz' : '');
  $('chInfo').textContent = ci;
}
function fillStats() {
  const st = S.stats, sc = st.sf_scores || {}, conf = st.sf_confidence || 0;
  const vals = [7, 8, 9, 10, 11, 12].map(sf => +sc[sf] || 0), mx = Math.max(...vals, 1e-9);
  const box = $('sfBars');
  if (!box.children.length) box.innerHTML = [7, 8, 9, 10, 11, 12].map(sf =>
    `<div class="sfbar" data-sf="${sf}"><span>SF${sf}</span><div class="tr"><i></i></div><b class="num"></b></div>`).join('');
  [7, 8, 9, 10, 11, 12].forEach((sf, i) => {
    const row = box.children[i];
    row.classList.toggle('best', st.best_sf === sf && conf > 0.15);
    row.querySelector('i').style.width = (vals[i] / mx * 100).toFixed(0) + '%';
    row.querySelector('b').textContent = sc[sf] == null ? '—' : vals[i].toFixed(1);
  });
  const bs = st.best_sf;
  $('bestSf').textContent = bs && conf > 0.15 ? 'SF' + bs : '—';
  $('sfConf').textContent = st.sf_confidence == null ? '—' : Math.round(conf * 100) + ' %';
  $('cfo').textContent = st.cfo_hz == null ? '—' : (st.cfo_hz / 1000).toFixed(2) + ' kHz';
  $('noise').textContent = st.noise_db == null ? '—' : st.noise_db.toFixed(1) + ' dB';
  $('actBar').style.width = (clamp(st.activity || 0, 0, 1) * 100) + '%';
  const sf = S.ch.sf !== 'auto' ? +S.ch.sf : (conf > 0.15 ? bs : null);
  $('dInfo').textContent = sf ? `SF${sf} · ${1 << sf} bins` : 'waiting for SF…';
}

/* ---------- colormap ---------- */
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

/* ---------- captured spectrum + waterfall ---------- */
const spec = $('spec'), sctx = spec.getContext('2d'), axis = $('axis'), actx = axis.getContext('2d');
const wf = $('wf'), wctx = wf.getContext('2d');
let rowImg = null, rowU32 = null;
const lowEdge = () => S.hw.center_hz - S.hw.sample_rate / 2;
const fToX = (f, w) => (f - lowEdge()) / S.hw.sample_rate * w;
const xToF = (x, w) => lowEdge() + clamp(x / w, 0, 1) * S.hw.sample_rate;

function onSpectrum(dv, buf) {
  const center = dv.getFloat64(1, true), sr = dv.getFloat32(9, true), n = dv.getUint16(13, true);
  if (!n || buf.byteLength < 15 + n) return;
  if (Math.abs(center - S.hw.center_hz) > 1 || Math.abs(sr - S.hw.sample_rate) > 1) {
    S.hw.center_hz = center; S.hw.sample_rate = sr; clearWf(); updateChBox(); fillMulti();
  }
  const v = new Uint8Array(buf, 15, n);
  if (n !== S.n) { S.n = n; S.sm = new Float32Array(n); S.first = true; prepWf(); }
  const db = new Float32Array(n);
  for (let i = 0; i < n; i++) db[i] = -130 + v[i] * 0.5;
  for (let i = 0; i < n; i++) S.sm[i] = S.first ? db[i] : S.sm[i] * 0.55 + db[i] * 0.45;
  S.first = false;
  autoRange(db);
  pushWfRow(v);
  drawSpec(); drawAxis();
}
function autoRange(db) {
  if (!$('dbAuto').checked) { S.lo = +$('dbLo').value; S.hi = +$('dbHi').value; return; }
  const s = Float32Array.from(db).sort();
  const floor = s[Math.floor(s.length * 0.1)], top = s[Math.floor(s.length * 0.995)];
  const lo = floor - 6, hi = Math.max(top + 8, lo + 45);
  if (!S.rangeInit) { S.lo = lo; S.hi = hi; S.rangeInit = true; } else { S.lo += (lo - S.lo) * 0.05; S.hi += (hi - S.hi) * 0.05; }
  if (document.activeElement !== $('dbLo')) $('dbLo').value = Math.round(S.lo);
  if (document.activeElement !== $('dbHi')) $('dbHi').value = Math.round(S.hi);
}
function prepWf() {
  const h = Math.max(1, $('wfwrap').clientHeight);
  wf.width = S.n || 1024; wf.height = h;
  wctx.fillStyle = '#05070a'; wctx.fillRect(0, 0, wf.width, wf.height);
  rowImg = wctx.createImageData(wf.width, 1); rowU32 = new Uint32Array(rowImg.data.buffer);
}
function clearWf() { S.rangeInit = false; if (wf.width) { wctx.fillStyle = '#05070a'; wctx.fillRect(0, 0, wf.width, wf.height); } }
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
function drawSpec() {
  const [w, h] = fitCanvas(spec, sctx), n = S.n;
  if (!n) return;
  const c = sctx;
  c.fillStyle = '#090c10'; c.fillRect(0, 0, w, h);
  const yOf = d => h - clamp((d - S.lo) / Math.max(10, S.hi - S.lo), 0, 1) * h;
  c.font = '10px ui-monospace,Consolas,monospace'; c.textBaseline = 'top';
  const dstep = (S.hi - S.lo) > 70 ? 20 : 10;
  for (let d = Math.ceil(S.lo / dstep) * dstep; d < S.hi; d += dstep) {
    const y = yOf(d); c.strokeStyle = '#18212b'; c.lineWidth = 1;
    c.beginPath(); c.moveTo(0, y + .5); c.lineTo(w, y + .5); c.stroke();
    c.fillStyle = '#586577'; c.fillText(d + ' dB', 4, y + 2);
  }
  const step = niceStep(S.hw.sample_rate, w, 90);
  for (let f = Math.ceil(lowEdge() / step) * step; f < lowEdge() + S.hw.sample_rate; f += step) {
    const x = Math.round(fToX(f, w)) + .5; c.strokeStyle = '#141c25';
    c.beginPath(); c.moveTo(x, 0); c.lineTo(x, h); c.stroke();
  }
  const X = i => i / (n - 1) * w;
  const g = c.createLinearGradient(0, 0, 0, h); g.addColorStop(0, '#4cc2ff66'); g.addColorStop(1, '#4cc2ff05');
  c.beginPath(); c.moveTo(0, h);
  for (let i = 0; i < n; i++) c.lineTo(X(i), yOf(S.sm[i]));
  c.lineTo(w, h); c.closePath(); c.fillStyle = g; c.fill();
  c.beginPath();
  for (let i = 0; i < n; i++) { const x = X(i), y = yOf(S.sm[i]); i ? c.lineTo(x, y) : c.moveTo(x, y); }
  c.strokeStyle = '#7fd6ff'; c.lineWidth = 1.2; c.stroke();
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
}
function updateChBox() {
  const el = $('chbox'), w = $('analyzer').clientWidth, sr = S.hw.sample_rate;
  const x0 = fToX(S.ch.freq_hz - S.ch.bw / 2, w), pw = Math.max(2, S.ch.bw / sr * w);
  el.style.display = (x0 + pw < 0 || x0 > w) ? 'none' : 'block';
  el.style.left = x0 + 'px'; el.style.width = pw + 'px';
}

/* ---------- all the channels of a plan at once ---------- */
function setMulti(plan) { send({type: 'multi', plan, direction: $('mDir').value}); }
function fillMulti() {
  const m = S.multi, w = $('analyzer').clientWidth, layer = $('chmulti');
  $('multiCard').classList.toggle('hidden', !m); $('allBtn').classList.toggle('on', !!m);
  $('allBtn').textContent = m ? 'Back to one channel' : 'All EU868 channels';
  if (!m) { layer.innerHTML = ''; $('mChans').innerHTML = ''; return; }
  if (document.activeElement !== $('mDir')) $('mDir').value = m.direction;
  $('mFollow').checked = m.follow;
  const now = Date.now() / 1000, box = $('mChans');
  if (box.children.length !== m.channels.length) box.innerHTML = m.channels.map(() => '<button class="mch"><b></b><span></span><i></i></button>').join('');
  if (layer.children.length !== m.channels.length) layer.innerHTML = m.channels.map(() => '<i></i>').join('');
  m.channels.forEach((c, i) => {
    const b = box.children[i], l = layer.children[i], rx = c.receiving_sf, cls = rx ? ' rx' : c.last && now - c.last.t < 3 ? ' fresh' : '';
    b.className = 'mch' + cls + (c.freq_hz === S.ch.freq_hz ? ' sel' : '') + (c.in_span ? '' : ' out'); b.dataset.f = c.freq_hz;
    b.children[0].textContent = fmtMHz(c.freq_hz, c.freq_hz % 1e5 ? 3 : 1);
    b.children[1].textContent = !c.in_span ? 'outside' : rx ? 'SF' + rx + ' …' : c.last ? `SF${c.last.sf} · ${c.last.snr_db.toFixed(0)} dB` : 'listening';
    b.children[2].textContent = c.frames;
    l.className = cls; l.style.left = fToX(c.freq_hz - S.ch.bw / 2, w) + 'px'; l.style.width = Math.max(2, S.ch.bw / S.hw.sample_rate * w) + 'px';
  });
}
$('mChans').onclick = e => { const b = e.target.closest('.mch'); if (b) send({type: 'focus', freq_hz: +b.dataset.f}); };
$('mFollow').onchange = () => send({type: 'focus', follow: $('mFollow').checked});
$('mDir').onchange = () => { $('mDir').blur(); if (S.multi) send({type: 'multi', plan: S.multi.plan, channels: S.multi.plan ? null : S.multi.channels.map(c => c.freq_hz), direction: $('mDir').value, follow: S.multi.follow}); };
$('allBtn').onclick = () => setMulti(S.multi ? null : 'EU868');

/* ---------- channel: changes from the UI ---------- */
function setChannel(f, bw, immediate) {
  if (f != null) { S.ch.freq_hz = Math.round(f); $('freqIn').value = fmtMHz(S.ch.freq_hz, 4); }
  if (bw != null) S.ch.bw = bw;
  updateChBox(); fillControls();
  const go = () => { chTimer = 0; send({type: 'channel', freq_hz: S.ch.freq_hz, bw: S.ch.bw}); };
  if (immediate) { clearTimeout(chTimer); go(); } else if (!chTimer) chTimer = setTimeout(go, 80);
}
const an = $('analyzer');
const xInAn = e => { const r = an.getBoundingClientRect(); return [e.clientX - r.left, r.width]; };
an.addEventListener('pointerdown', e => {
  if (e.target.closest('.tools')) return;
  const [x, w] = xInAn(e);
  if (S.multi) { send({type: 'focus', freq_hz: xToF(x, w)}); return; }          // the nearest of the channels
  dragging = true; an.setPointerCapture(e.pointerId);
  setChannel(Math.round(xToF(x, w) / 1000) * 1000);
});
an.addEventListener('pointermove', e => {
  const [x, w] = xInAn(e); hoverX = x;
  const h = $('hover'); h.style.display = 'block'; h.textContent = fmtMHz(xToF(x, w), 4) + ' MHz';
  if (dragging) setChannel(Math.round(xToF(x, w) / 1000) * 1000);
});
an.addEventListener('pointerup', e => { if (!dragging) return; dragging = false; setChannel(null, null, true); });
an.addEventListener('pointerleave', () => { hoverX = -1; $('hover').style.display = 'none'; });
an.addEventListener('wheel', e => {
  e.preventDefault();
  if (S.multi) return;
  setChannel(S.ch.freq_hz + (e.deltaY < 0 ? 1 : -1) * (e.shiftKey ? 25000 : 2500));
}, {passive: false});

function fillPresets() {
  const v = $('preset').value;
  $('preset').innerHTML = `<optgroup label="All channels at once">${GROUPS.map(g => `<option value="g:${g.id}">${g.name}</option>`).join('')}</optgroup>` +
    `<optgroup label="One channel">${PRESETS.map((p, i) => `<option value="${i}">${p.n}</option>`).join('')}</optgroup>`;
  if (v) $('preset').value = v;
}
fillPresets();
fetch('api/debug/presets' + (TOKEN ? '?token=' + encodeURIComponent(TOKEN) : '')).then(r => r.json()).then(p => { GROUPS = p.groups; fillPresets(); fillControls(); }).catch(() => {});
$('preset').onchange = () => {
  const v = $('preset').value;
  $('preset').blur();
  if (v.startsWith('g:')) { setMulti(v.slice(2)); return; }
  const p = PRESETS[+v];
  if (p.f == null) { if (S.multi) setMulti(null); $('freqIn').disabled = false; $('freqIn').focus(); $('freqIn').select(); return; }
  setChannel(p.f, p.bw, true);
  if (p.sf) send({type: 'sf', sf: p.sf});
};
$('freqIn').addEventListener('keydown', e => {
  if (e.key !== 'Enter') return;
  const f = parseNum($('freqIn').value) * 1e6;
  if (f > 1e6 && f < 2.2e9) setChannel(f, null, true);
  $('freqIn').blur();
});
document.querySelectorAll('#bwSeg button').forEach(b => b.onclick = () => setChannel(null, +b.dataset.bw, true));
$('sfSel').onchange = () => { $('sfSel').blur(); send({type: 'sf', sf: $('sfSel').value === 'auto' ? 'auto' : +$('sfSel').value}); };
$('syncIn').addEventListener('keydown', e => {
  if (e.key !== 'Enter') return;
  const t = $('syncIn').value.trim();
  let v = null;
  if (t) { v = /^0x/i.test(t) ? parseInt(t, 16) : /^[0-9a-f]{2}$/i.test(t) ? parseInt(t, 16) : parseInt(t, 10); }
  if (t && !(v >= 0 && v <= 255)) { showErr('Invalid sync word (0..255 or 0xNN)', true); return; }
  send({type: 'sync', sync_word: v}); $('syncIn').blur();
});
$('gainAuto').onchange = () => { $('gain').disabled = $('gainAuto').checked; send({type: 'hardware', gain: $('gainAuto').checked ? null : +$('gain').value}); };
$('gain').oninput = () => { $('gainV').textContent = (+$('gain').value).toFixed(1); };
$('gain').onchange = () => send({type: 'hardware', gain: +$('gain').value});
$('hwApply').onclick = () => {
  const m = {sample_rate: +$('hwRate').value, ppm: parseInt($('hwPpm').value) || 0};
  const c = parseNum($('hwCenter').value); if (c > 1) m.center_hz = c * 1e6;
  send({type: 'hardware', ...m});
};
$('wfClear').onclick = () => { clearWf(); clearC(); };
for (const id of ['dbLo', 'dbHi']) $(id).onchange = () => { $('dbAuto').checked = false; };

/* ---------- channel waterfall ('C'): scrolls downwards ---------- */
const cwf = $('cwf'), cctx = cwf.getContext('2d');
let cQueue = [], cBw = 0;
function initC() { cwf.width = 256; cwf.height = 300; cctx.fillStyle = '#05070a'; cctx.fillRect(0, 0, 256, 300); }
function clearC() { cQueue = []; initC(); }
initC();
let cLo = -100, cHi = -40, cRange = false;
function onC(dv, buf) {
  const fs = dv.getFloat32(1, true), n = dv.getUint16(5, true);
  if (buf.byteLength < 7 + n) return;
  if (cBw !== S.ch.bw) { cBw = S.ch.bw; }
  cQueue.push({fs, v: new Uint8Array(buf, 7, n)});
  if (cQueue.length > 400) cQueue.splice(0, cQueue.length - 400);
  $('cLo').textContent = '−' + (fs / 2000).toFixed(0) + ' kHz'; $('cHi').textContent = '+' + (fs / 2000).toFixed(0) + ' kHz';
}
function flushC() {
  const k = Math.min(cQueue.length, cwf.height);
  if (!k) return;
  const items = cQueue.splice(0, cQueue.length).slice(-k);
  // dynamic range: noise floor + margin
  const s = Array.from(items[items.length - 1].v).sort((a, b) => a - b);
  const fl = -130 + s[Math.floor(s.length * 0.5)] * 0.5, top = -130 + s[s.length - 1] * 0.5;
  const lo = fl - 6, hi = Math.max(top, fl + 30);
  if (!cRange) { cLo = lo; cHi = hi; cRange = true; } else { cLo += (lo - cLo) * 0.05; cHi += (hi - cHi) * 0.05; }
  const W = cwf.width, img = cctx.createImageData(W, k), u32 = new Uint32Array(img.data.buffer);
  items.forEach((it, r) => {
    const row = k - 1 - r, n = it.v.length;           // newest on top
    for (let x = 0; x < W; x++) {
      const t = ((-130 + it.v[Math.min(n - 1, (x * n / W) | 0)] * 0.5) - cLo) / Math.max(10, cHi - cLo);
      u32[row * W + x] = LUT[t <= 0 ? 0 : t >= 1 ? 255 : (t * 255) | 0];
    }
  });
  cctx.drawImage(cwf, 0, 0, W, cwf.height - k, 0, k, W, cwf.height - k);
  cctx.putImageData(img, 0, 0);
}

/* ---------- live symbol view ('D'): scrolls to the left ---------- */
const dwf = $('dwf'), dctx = dwf.getContext('2d');
let dQueue = [], dSf = 0;
function clearD() { dQueue = []; dwf.width = 480; dwf.height = 192; dctx.fillStyle = '#05070a'; dctx.fillRect(0, 0, 480, 192); }
clearD();
function onD(dv, buf) {
  const sf = dv.getUint8(1), n = dv.getUint16(2, true);
  if (buf.byteLength < 4 + n) return;
  if (sf !== dSf) { dSf = sf; clearD(); }
  dQueue.push(new Uint8Array(buf, 4, n));
  if (dQueue.length > 600) dQueue.splice(0, dQueue.length - 600);
}
function flushD() {
  const CW = 4, k = Math.min(dQueue.length, dwf.width / CW);
  if (!k) return;
  const items = dQueue.splice(0, dQueue.length).slice(-k);
  const H = dwf.height, KW = k * CW, img = dctx.createImageData(KW, H), u32 = new Uint32Array(img.data.buffer);
  items.forEach((v, c) => {
    const n = v.length;
    for (let y = 0; y < H; y++) {                       // bin 0 at the bottom; with many bins the group maximum is taken
      const b1 = Math.floor((H - 1 - y) * n / H), b2 = Math.max(b1 + 1, Math.floor((H - y) * n / H));
      let m = 0; for (let b = b1; b < b2; b++) if (v[b] > m) m = v[b];
      for (let q = 0; q < CW; q++) u32[y * KW + c * CW + q] = LUT[m];
    }
  });
  dctx.drawImage(dwf, KW, 0, dwf.width - KW, H, 0, 0, dwf.width - KW, H);
  dctx.putImageData(img, dwf.width - KW, 0);
}
function frame() { flushC(); flushD(); requestAnimationFrame(frame); }
requestAnimationFrame(frame);

/* ---------- packets ---------- */
const pad2 = n => String(n).padStart(2, '0');
const fmtTime = t => { const d = new Date(t * 1000); return `${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}.${String(d.getMilliseconds()).padStart(3, '0').slice(0, 1)}`; };
function lwSummary(lw) {
  if (!lw) return '';
  const pick = (re) => { const k = Object.keys(lw).find(k => re.test(k.toLowerCase().replace(/[^a-z]/g, ''))); return k ? lw[k] : undefined; };
  const parts = [], mt = pick(/^mtype$/), da = pick(/^devaddr/), fc = pick(/^fcnt$/), fp = pick(/^fport$/);
  if (mt !== undefined) parts.push(mt);
  if (da !== undefined) parts.push('DevAddr ' + da);
  if (fc !== undefined) parts.push('FCnt ' + fc);
  if (fp !== undefined) parts.push('FPort ' + fp);
  if (!parts.length) for (const [k, v] of Object.entries(lw)) if (typeof v !== 'object') parts.push(k + '=' + v);
  return 'LoRaWAN · ' + parts.join(' ');
}
function summary(p) {
  const d = p.decoded;
  if (!d) return '<span class="dim">not decoded</span>';
  if (!d.header_ok) return '<span class="dim">invalid header</span>';
  const lw = lwSummary(d.lorawan);
  const txt = d.payload_ascii && /^[\x20-\x7e]{3,}/.test(d.payload_ascii) ? d.payload_ascii : (d.payload_hex || '');
  return esc(lw || txt);
}
const esc = s => String(s).replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
const f1 = (v, d = 1) => v == null ? '—' : (+v).toFixed(d);
function rowHtml(p) {
  const d = p.decoded;
  const crc = !d || !d.header_ok ? '<span class="dim">—</span>' : d.crc_ok === true ? '<span class="ok">✓</span>' : d.crc_ok === false ? '<span class="bad">✗</span>' : '<span class="dim">no CRC</span>';
  return `<td>${fmtTime(p.t)}</td><td>${fmtMHz(p.freq_hz, 3)}${p.iq_inverted ? ' <span title="inverted IQ: from a gateway">↓</span>' : ''}</td><td>${p.bw / 1000}</td><td>${p.sf}</td><td>${f1(p.snr_db)} dB</td>` +
    `<td>${f1(p.rssi_dbfs)} dBFS</td><td>${f1(p.cfo_hz / 1000, 2)} kHz</td><td>${f1(p.airtime_ms)} ms</td><td>${d && d.header_ok ? d.length : '—'}</td><td>${crc}</td><td class="ct">${summary(p)}</td>`;
}
function onPacket(p) {
  const known = S.byId.has(p.id);
  S.byId.set(p.id, p);
  if (known) { const tr = $('pkBody').querySelector(`tr[data-id="${p.id}"]`); if (tr) tr.innerHTML = rowHtml(p); if (S.sel === p.id) fillDrawer(); return; }
  S.packets.push(p);
  window.dispatchEvent(new CustomEvent('lora-packet', {detail: {id: p.id}}));
  if (S.packets.length > 500) { const o = S.packets.shift(); S.byId.delete(o.id); }
  renderTable(false, p);
  updateOcc();
}
function renderTable(all, p) {
  const body = $('pkBody');
  if (all) body.innerHTML = '';
  if (p) {
    const tr = document.createElement('tr'); tr.dataset.id = p.id; tr.innerHTML = rowHtml(p);
    body.insertBefore(tr, body.firstChild);
    while (body.children.length > 500) body.lastChild.remove();
  }
  $('pkCount').textContent = S.packets.length + ' packets';
  $('pkEmpty').classList.toggle('hidden', S.packets.length > 0);
}
$('pkBody').addEventListener('click', e => { const tr = e.target.closest('tr'); if (tr) selectPacket(+tr.dataset.id); });
$('pkClear').onclick = () => send({type: 'clear'});

function selectPacket(id) {
  S.sel = id; S.selSyms = null; S.selSpec = null;
  document.querySelectorAll('#pkBody tr').forEach(t => t.classList.toggle('sel', +t.dataset.id === id));
  send({type: 'get_packet', id});
  window.dispatchEvent(new CustomEvent('lora-select', {detail: {id}}));
  fillDrawer(); drawSymPlot();
  $('drawer').classList.remove('hidden');
}
function closeDrawer() { S.sel = null; $('drawer').classList.add('hidden'); document.querySelectorAll('#pkBody tr.sel').forEach(t => t.classList.remove('sel')); drawSymPlot(); }
$('dClose').onclick = closeDrawer;
function onSymbols(m) {
  if (m.id !== S.sel) return;
  S.selSyms = m.symbols; S.selSpec = null;
  if (m.spectra_u8_b64) {
    const bin = atob(m.spectra_u8_b64), u = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) u[i] = bin.charCodeAt(i);
    S.selSpec = {n: m.n_syms, bins: m.nbins, u};
  }
  fillDrawer(); drawSymPlot();
}
const kv = o => '<table>' + Object.entries(o).map(([k, v]) => `<tr><td class="dim">${esc(k)}</td><td>${esc(v)}</td></tr>`).join('') + '</table>';
function fillDrawer() {
  const p = S.byId.get(S.sel);
  if (!p) return;
  const d = p.decoded || {};
  $('dTitle').textContent = `Packet #${p.id} · SF${p.sf} · ${fmtMHz(p.freq_hz, 4)} MHz`;
  const head = {Time: new Date(p.t * 1000).toLocaleString('en-GB'), 'Frequency': fmtMHz(p.freq_hz, 4) + ' MHz', BW: p.bw / 1000 + ' kHz', SF: p.sf,
    'SNR': f1(p.snr_db) + ' dB', 'RSSI': f1(p.rssi_dbfs) + ' dBFS', 'CFO': f1(p.cfo_hz, 0) + ' Hz', 'Preamble': p.preamble_syms + ' symbols',
    'Sync word': p.sync_word == null ? '—' : '0x' + p.sync_word.toString(16).toUpperCase().padStart(2, '0'), 'Duration': f1(p.duration_ms) + ' ms', 'Airtime': f1(p.airtime_ms) + ' ms'};
  const hdr = d.header_ok === undefined ? {Decoding: 'not available'} : {'Header': d.header_ok ? 'valid' : 'invalid', 'Length': d.length, 'CR': d.cr ? '4/' + (d.cr + 4) : '—',
    'CRC present': d.crc_present, 'CRC OK': d.crc_ok, 'Corrected bits': d.corrected};
  const lw = d.lorawan ? kv(d.lorawan) : '<span class="muted">Not a LoRaWAN frame (or it could not be parsed).</span>';
  const syms = S.selSyms || p.symbols || [];
  $('dBody').innerHTML = `<div><h4>Signal</h4>${kv(head)}</div><div><h4>PHY header</h4>${kv(hdr)}</div>` +
    `<div><h4>Payload (hex)</h4><pre>${esc(d.payload_hex || '—')}</pre><h4 style="margin-top:8px">Payload (ASCII)</h4><pre>${esc(d.payload_ascii || '—')}</pre></div>` +
    `<div><h4>LoRaWAN (no MIC check or decryption)</h4>${lw}</div>` +
    `<div><h4>Symbols (${syms.length}) <button class="btn small" id="symCopy">Copy</button></h4><textarea readonly id="symTxt">${syms.join(' ')}</textarea></div>` +
    `<div><h4>Per-symbol spectra</h4>${S.selSpec ? '<canvas id="heat"></canvas>' : '<span class="muted">No spectra for this packet.</span>'}</div>`;
  $('symCopy').onclick = () => copy(syms.join(' '));
  drawHeat();
}
function drawHeat() {
  const sp = S.selSpec, c = $('heat');
  if (!sp || !c) return;
  const img = new ImageData(sp.n, sp.bins), u32 = new Uint32Array(img.data.buffer);
  for (let s = 0; s < sp.n; s++) for (let b = 0; b < sp.bins; b++) u32[(sp.bins - 1 - b) * sp.n + s] = LUT[sp.u[s * sp.bins + b]];
  c.width = sp.n; c.height = sp.bins; c.getContext('2d').putImageData(img, 0, 0);
  c.style.imageRendering = 'pixelated';
}
function pktCsvRow(p) {
  const d = p.decoded || {};
  return [p.id, p.t, p.freq_hz, p.bw, p.sf, p.snr_db, p.rssi_dbfs, p.cfo_hz, p.airtime_ms, d.length, d.crc_ok, d.payload_hex, (p.symbols || []).join(' ')];
}
function copy(t) { if (navigator.clipboard) navigator.clipboard.writeText(t).catch(() => {}); }
$('dJson').onclick = () => { const p = S.byId.get(S.sel); if (p) copy(JSON.stringify(p, null, 2)); };
$('dCsv').onclick = () => {
  const p = S.byId.get(S.sel); if (!p) return;
  copy('id,time,freq_hz,bw,sf,snr_db,rssi_dbfs,cfo_hz,airtime_ms,length,crc_ok,payload_hex,symbols\n' + pktCsvRow(p).map(v => v == null ? '' : v).join(','));
};

/* ---------- symbols of the selected packet ---------- */
const symplot = $('symplot'), spx = symplot.getContext('2d'), hist = $('hist'), hx = hist.getContext('2d');
function drawSymPlot() {
  const p = S.byId.get(S.sel), syms = S.selSyms || (p && p.symbols) || [];
  let [w, h] = fitCanvas(symplot, spx);
  spx.fillStyle = '#05070a'; spx.fillRect(0, 0, w, h);
  const [w2, h2] = fitCanvas(hist, hx);
  hx.fillStyle = '#05070a'; hx.fillRect(0, 0, w2, h2);
  if (!p || !syms.length) { spx.fillStyle = '#586577'; spx.font = '11px system-ui'; spx.fillText('Select a packet', 10, h / 2); return; }
  const N = 1 << p.sf, X = i => 6 + i / Math.max(1, syms.length - 1) * (w - 12), Y = v => h - 6 - v / N * (h - 14);
  spx.strokeStyle = '#4cc2ff55'; spx.lineWidth = 1; spx.beginPath();
  syms.forEach((v, i) => i ? spx.lineTo(X(i), Y(v)) : spx.moveTo(X(i), Y(v))); spx.stroke();
  spx.fillStyle = '#ffb84d';
  syms.forEach((v, i) => { spx.beginPath(); spx.arc(X(i), Y(v), 2.2, 0, 7); spx.fill(); });
  const NB = 32, bins = new Array(NB).fill(0);
  syms.forEach(v => bins[Math.min(NB - 1, (v / N * NB) | 0)]++);
  const mx = Math.max(...bins, 1), bw = (w2 - 8) / NB;
  hx.fillStyle = '#4cc2ff';
  bins.forEach((c, i) => { const bh = c / mx * (h2 - 18); hx.fillRect(4 + i * bw, h2 - 4 - bh, Math.max(1, bw - 1), bh); });
}
window.addEventListener('resize', () => { updateChBox(); fillMulti(); drawSymPlot(); });

/* ---------- tools ---------- */
$('probeBtn').onclick = () => { $('probeMsg').textContent = 'analyzing…'; $('probeOut').innerHTML = ''; send({type: 'probe_bw'}); };
function onProbe(m) {
  $('probeMsg').textContent = '';
  const best = Math.max(...m.results.map(r => r.score));
  $('probeOut').innerHTML = m.results.map(r =>
    `<div class="${r.score === best && r.best_sf ? 'best' : ''}"><span>${r.bw / 1000} kHz</span><span>${r.best_sf ? 'SF' + r.best_sf : '—'}</span><span class="num">score ${f1(r.score)} · ${Math.round(r.confidence * 100)} %</span></div>`).join('');
}
let recing = false;
$('recBtn').onclick = () => {
  const s = parseFloat($('recSec').value) || 5;
  send({type: 'record', seconds: s}); recing = true; $('recBtn').disabled = true;
  $('recMsg').textContent = ' recording ' + s + ' s…';
};
function onCapture(m) {
  recing = false; $('recBtn').disabled = false; $('recMsg').textContent = '';
  const a = document.createElement('a'); a.className = 'btn small'; a.href = m.url; a.download = '';
  a.textContent = `⬇ capture ${m.id} · ${f1(m.seconds)} s · ${(m.bytes / 1048576).toFixed(1)} MB · ${fmtMHz(m.center_hz, 3)} MHz @ ${(m.sample_rate / 1e6).toFixed(3)} MS/s`;
  $('recList').prepend(a);
}
function airtime(sf, bw, pl, cr, pre, crc, hdr) {
  const ts = (1 << sf) / bw * 1000, de = ts > 16 ? 1 : 0, ih = hdr ? 0 : 1;
  const n = 8 + Math.max(Math.ceil((8 * pl - 4 * sf + 28 + (crc ? 16 : 0) - 20 * ih) / (4 * (sf - 2 * de))) * (cr + 4), 0);
  return {ms: (pre + 4.25 + n) * ts, bits: 8 * pl};
}
function calc() {
  const r = airtime(+$('aSf').value, +$('aBw').value, +$('aLen').value || 0, +$('aCr').value, +$('aPre').value || 8, $('aCrc').checked, $('aHdr').checked);
  $('aOut').textContent = f1(r.ms, 1) + ' ms';
  $('aRate').textContent = r.bits ? f1(r.bits / (r.ms / 1000), 0) + ' bit/s' : '—';
}
['aSf', 'aBw', 'aLen', 'aCr', 'aPre', 'aCrc', 'aHdr'].forEach(id => $(id).addEventListener('input', calc));
calc();
function updateOcc() {
  const now = Date.now() / 1000, last = S.packets.filter(p => now - p.t <= 60);
  const air = last.reduce((a, p) => a + (p.airtime_ms || 0), 0) / 1000;
  const duty = air / 60 * 100;
  $('duty').textContent = f1(duty, 2) + ' %'; $('rate').textContent = last.length;
  $('dutyBar').style.width = clamp(duty * 10, 0, 100) + '%';       // scale: 10 % = full bar
  const by = new Map();
  for (const p of S.packets) if (now - p.t <= 300) by.set(Math.round(p.freq_hz / 1000), (by.get(Math.round(p.freq_hz / 1000)) || 0) + (p.airtime_ms || 0) / 1000);
  const rows = [...by.entries()].sort((a, b) => b[1] - a[1]).slice(0, 6);
  $('occ').innerHTML = rows.map(([k, s]) => { const pc = s / 300 * 100; return `<div><span>${fmtMHz(k * 1000, 3)}${EU868.includes(k * 1000) ? '' : ' *'}</span><span class="tr"><i style="width:${clamp(pc * 10, 1, 100)}%"></i></span><span class="num">${f1(pc, 2)} %</span></div>`; }).join('');
}
setInterval(updateOcc, 2000);

fillStats(); fillControls(); drawSymPlot(); connect();
})();
