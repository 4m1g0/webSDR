'use strict';
const $ = id => document.getElementById(id);
const MAXLOG = 300;
let ws = null, state = null, selBurst = null, detail = null, retry = 0;
const devices = new Map();      // key -> device record
const events = new Map();       // seq -> event (for repeats updates)
const unk = [];                 // unknown bursts
let model = '';
const freshUntil = new Map();

// ------------------------------------------------------------------ connection
function wsUrl() {
  const base = location.pathname.replace(/[^/]*$/, '');
  return (location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + base + 'ws';
}
function connect() {
  ws = new WebSocket(wsUrl()); ws.binaryType = 'arraybuffer';
  ws.onopen = () => {
    retry = 0; setConn(true);
    const qf = parseFloat(new URLSearchParams(location.search).get('freq'));   // deep link from the analyzer: ?freq=<Hz>
    if (qf > 0 && !window.__deepLinked) { window.__deepLinked = true; send({ type: 'freq', freq_hz: Math.round(qf) }); }
  };
  ws.onclose = () => { setConn(false); setTimeout(connect, Math.min(5000, 500 + 500 * retry++)); };
  ws.onmessage = ev => { if (typeof ev.data === 'string') onJson(JSON.parse(ev.data)); else onBin(ev.data); };
}
function send(o) { if (ws && ws.readyState === 1) ws.send(JSON.stringify(o)); }
function setConn(on) { $('dot').classList.toggle('on', on); $('connTxt').textContent = on ? 'connected' : 'reconnecting…'; }

function onJson(m) {
  switch (m.type) {
    case 'state': onState(m); break;
    case 'event': addEvent(m); break;
    case 'repeat': { const e = events.get(m.seq); if (e) { e.repeats = m.repeats; const c = e.row && e.row.querySelector('.rep'); if (c) c.textContent = m.repeats; } break; }
    case 'devices': for (const d of m.devices) { const old = devices.get(d.key); if (!old || old.last_seen !== d.last_seen) freshUntil.set(d.key, Date.now() + 2500); devices.set(d.key, d); } renderDevices(); break;
    case 'burst': addUnknown(m); break;
    case 'burst_detail': onDetail(m); break;
    case 'try': showTry(m); break;
    case 'cleared': $('log').tBodies[0].innerHTML = ''; unk.length = 0; devices.clear(); events.clear(); renderUnknown(); renderDevices(); $('evCount').textContent = '0'; break;
    case 'error': banner(m.message, true); break;
  }
}
function banner(t, err) { const b = $('banner'); if (!t) { b.classList.add('hidden'); return; } b.textContent = t; b.className = 'banner' + (err ? ' err' : ''); }

// ------------------------------------------------------------------ state / controls
function onState(s) {
  state = s;
  const hw = s.hardware, ch = s.channel, st = s.stats;
  $('kind').textContent = hw.kind === 'synthetic' ? 'demo' : (hw.name || hw.kind); $('kind').classList.toggle('demo', hw.kind === 'synthetic');
  banner(s.error, true);
  for (const o of $('rate').options) o.disabled = !!hw.rates && !hw.rates.includes(+o.value);     // --max-rate
  setIfIdle('rate', String(hw.sample_rate));
  const auto = hw.gain === null; $('gainAuto').checked = auto; $('gain').disabled = auto; $('gainV').textContent = auto ? 'auto' : hw.gain.toFixed(1) + ' dB';
  if (!auto && document.activeElement !== $('gain')) $('gain').value = hw.gain;
  if (document.activeElement !== $('freq')) $('freq').value = (ch.freq_hz / 1e6).toFixed(3);
  syncPreset(ch.freq_hz / 1e6);
  document.querySelectorAll('#modSeg button').forEach(b => b.classList.toggle('on', b.dataset.m === s.settings.mode));
  if (document.activeElement !== $('squelch')) { $('squelch').value = s.settings.squelch_db; $('squelchV').textContent = s.settings.squelch_db; }
  const lv = st.level_db; $('lvl').textContent = lv == null ? '—' : lv.toFixed(0) + ' dBFS';
  $('noise').textContent = st.noise_db == null ? '—' : st.noise_db.toFixed(0) + ' dBFS';
  $('lvlBar').style.width = lv == null ? '0' : Math.max(0, Math.min(100, (lv + 80) * 100 / 70)) + '%';
  $('bpm').textContent = st.bursts_per_min; $('nDec').textContent = st.decoded; $('nUnk').textContent = st.unknown; $('nDev').textContent = st.devices;
  $('chInfo').textContent = ch.fs_ch ? (ch.fs_ch / 1e3).toFixed(0) + ' kS/s' : '—';
}
function setIfIdle(id, v) { if (document.activeElement !== $(id)) $(id).value = v; }
function syncPreset(f) {
  const opts = [...$('preset').options].map(o => o.value);
  const key = opts.find(v => v !== 'custom' && Math.abs(parseFloat(v) - f) < 0.0005);
  $('preset').value = key || 'custom';
}
function tune(mhz) { if (isFinite(mhz) && mhz > 24 && mhz < 1766) send({ type: 'freq', freq_hz: Math.round(mhz * 1e6) }); }
$('preset').onchange = () => { const v = $('preset').value; if (v !== 'custom') { $('freq').value = parseFloat(v).toFixed(3); tune(parseFloat(v)); } };
$('freqSet').onclick = () => tune(parseFloat($('freq').value.replace(',', '.')));
$('freq').onkeydown = e => { if (e.key === 'Enter') $('freqSet').click(); };
$('rate').onchange = () => send({ type: 'hardware', sample_rate: parseInt($('rate').value) });
$('gainAuto').onchange = () => { send({ type: 'gain', gain: $('gainAuto').checked ? null : parseFloat($('gain').value) }); };
$('gain').oninput = () => { $('gainV').textContent = parseFloat($('gain').value).toFixed(1) + ' dB'; };
$('gain').onchange = () => send({ type: 'gain', gain: parseFloat($('gain').value) });
$('squelch').oninput = () => { $('squelchV').textContent = $('squelch').value; };
$('squelch').onchange = () => send({ type: 'squelch', db: parseFloat($('squelch').value) });
document.querySelectorAll('#modSeg button').forEach(b => b.onclick = () => send({ type: 'modulation', mode: b.dataset.m }));
$('clear').onclick = () => send({ type: 'clear' });
$('modelFilter').onchange = () => { model = $('modelFilter').value; renderDevices(); filterLog(); };

// ------------------------------------------------------------------ devices
const hhmmss = t => new Date(t * 1000).toTimeString().slice(0, 8);
function ago(t) { const s = Math.max(0, Date.now() / 1000 - t); return s < 90 ? Math.round(s) + ' s' : s < 5400 ? Math.round(s / 60) + ' min' : Math.round(s / 3600) + ' h'; }
function fmtVal(k, v) {
  if (k === 'temperature_C') return v.toFixed(1) + ' °C'; if (k === 'humidity') return v + ' %'; if (k === 'pressure_hPa') return v + ' hPa';
  if (k === 'battery_ok') return v ? 'battery OK' : 'battery low'; return k + '=' + v;
}
function summary(f) { return Object.entries(f).map(([k, v]) => fmtVal(k, v)).join(' · '); }
function updateModelFilter() {
  const sel = $('modelFilter'), cur = sel.value, ms = [...new Set([...devices.values()].map(d => d.model))].sort();
  if ([...sel.options].slice(1).map(o => o.value).join() !== ms.join()) {
    sel.innerHTML = '<option value="">all models</option>' + ms.map(m => `<option>${m}</option>`).join(''); sel.value = ms.includes(cur) ? cur : '';
  }
}
function renderDevices() {
  updateModelFilter();
  const box = $('devices'); const list = [...devices.values()].filter(d => !model || d.model === model).sort((a, b) => b.last_seen - a.last_seen);
  if (!list.length) { box.innerHTML = '<div class="muted">Waiting for sensor readings… (sensors transmit every 10-60 s)</div>'; return; }
  const seen = new Set();
  for (const d of list) {
    seen.add(d.key);
    let el = box.querySelector(`[data-k="${CSS.escape(d.key)}"]`);
    if (!el) { el = document.createElement('div'); el.className = 'dev'; el.dataset.k = d.key; el.innerHTML = '<div class="mdl"></div><div class="sub id"></div><div class="big"></div><div class="sub extra"></div><canvas></canvas><div class="sub foot"></div>'; box.appendChild(el); }
    const f = d.last || {};
    el.querySelector('.mdl').textContent = d.model;
    el.querySelector('.id').textContent = 'ID ' + d.id + (d.channel != null ? ' · channel ' + d.channel : '');
    let big = '';
    if (f.temperature_C != null) big += `<span class="temp">${f.temperature_C.toFixed(1)}°</span>`;
    if (f.humidity != null) big += `<span class="hum">${Math.round(f.humidity)}%</span>`;
    if (f.code) big += `<span class="code">${f.code}</span>`;
    el.querySelector('.big').innerHTML = big;
    const ex = [];
    if (f.battery_ok != null) ex.push(`<span class="badge ${f.battery_ok ? 'ok' : 'bad'}">${f.battery_ok ? 'battery OK' : 'battery low'}</span>`);
    if (f.pressure_hPa != null) ex.push(f.pressure_hPa + ' hPa');
    if (f.data) ex.push('data ' + f.data); if (f.tristate) ex.push('tri-state ' + f.tristate);
    const shown = new Set(['temperature_C', 'humidity', 'battery_ok', 'pressure_hPa', 'code', 'data', 'tristate', 'mic', 'test']);
    const more = Object.entries(f).filter(([k, v]) => !shown.has(k) && v !== null && v !== undefined && v !== '');
    for (const [k, v] of more.slice(0, 10)) ex.push(`<span class="kv">${k.replace(/_/g, ' ')} ${typeof v === 'number' && !Number.isInteger(v) ? +v.toFixed(2) : v}</span>`);
    if (more.length > 10) ex.push(`+${more.length - 10} more`);
    el.querySelector('.extra').innerHTML = ex.join(' ');
    el.querySelector('.foot').textContent = `${ago(d.last_seen)} ago · ${d.count} readings · ${d.repeats} frames · ${d.rssi_db} dBFS`;
    el.dataset.t = d.last_seen;
    el.classList.toggle('fresh', (freshUntil.get(d.key) || 0) > Date.now());
    spark(el.querySelector('canvas'), d.history);
    box.appendChild(el);                                    // keeps the most recent first
  }
  [...box.children].forEach(c => { if (c.dataset && c.dataset.k && !seen.has(c.dataset.k)) c.remove(); else if (!c.dataset.k) c.remove(); });
}
function spark(cv, hist) {
  const pts = (hist || []).filter(h => h[1] != null); const w = cv.clientWidth || 200, h = 34, r = devicePixelRatio || 1;
  cv.width = w * r; cv.height = h * r; const g = cv.getContext('2d'); g.scale(r, r); g.clearRect(0, 0, w, h);
  if (pts.length < 2) return;
  let lo = Math.min(...pts.map(p => p[1])), hi = Math.max(...pts.map(p => p[1])); if (hi - lo < 1) { hi += .5; lo -= .5; }
  g.strokeStyle = '#ffcf6b'; g.lineWidth = 1.5; g.beginPath();
  pts.forEach((p, i) => { const x = 2 + i * (w - 4) / (pts.length - 1), y = h - 3 - (p[1] - lo) / (hi - lo) * (h - 6); i ? g.lineTo(x, y) : g.moveTo(x, y); }); g.stroke();
}
setInterval(() => { document.querySelectorAll('#devices .dev').forEach(el => { const f = el.querySelector('.foot'); if (f && el.dataset.t) f.textContent = f.textContent.replace(/^[^·]*/, ago(+el.dataset.t) + ' ago '); el.classList.toggle('fresh', (freshUntil.get(el.dataset.k) || 0) > Date.now()); }); }, 1000);

// ------------------------------------------------------------------ event log
function addEvent(e) {
  events.set(e.seq, e);
  const tb = $('log').tBodies[0], tr = document.createElement('tr'); tr.className = 'ev'; tr.dataset.model = e.model; tr.dataset.seq = e.seq;
  tr.innerHTML = `<td>${hhmmss(e.t)}</td><td>${e.model}</td><td>${e.id}</td><td>${e.channel ?? ''}</td><td>${summary(e.fields)}</td><td>${e.rssi_db}</td><td>${e.snr_db}</td><td class="rep">${e.repeats}</td>`;
  tr.title = e.decoder + (e.raw ? ' · ' + e.raw : '');
  tr.onclick = () => { document.querySelectorAll('#log tr.sel').forEach(x => x.classList.remove('sel')); tr.classList.add('sel'); selectBurst(e.burst_id); };
  e.row = tr;
  if (model && e.model !== model) tr.classList.add('hidden');
  tb.insertBefore(tr, tb.firstChild);
  while (tb.rows.length > MAXLOG) { const last = tb.lastChild; events.delete(+last.dataset.seq); last.remove(); }
  $('evCount').textContent = tb.rows.length + ' events';
}
function filterLog() { document.querySelectorAll('#log tbody tr').forEach(tr => tr.classList.toggle('hidden', !!model && tr.dataset.model !== model)); }

// ------------------------------------------------------------------ unknown bursts + analyzer
function addUnknown(b) { unk.unshift(b); if (unk.length > 100) unk.pop(); renderUnknown(); }
function renderUnknown() {
  $('unkCount').textContent = unk.length;
  $('unkList').innerHTML = unk.map(b => `<div class="unkitem${b.id === selBurst ? ' sel' : ''}" data-id="${b.id}"><b>#${b.id}</b> ${hhmmss(b.t)} · ${b.n_pulses} pulses · ${b.duration_ms} ms<br><span class="muted">${b.mode.toUpperCase()} · SNR ${b.snr_db} dB · ${b.guess ? b.guess.modulation : '?'}${b.guess && b.guess.short ? ' ' + Math.round(b.guess.short) + '/' + Math.round(b.guess.long || 0) + ' µs' : ''}</span></div>`).join('');
  document.querySelectorAll('.unkitem').forEach(el => el.onclick = () => selectBurst(+el.dataset.id));
}
function selectBurst(id) { selBurst = id; renderUnknown(); $('tryOut').innerHTML = ''; send({ type: 'get_burst', id }); }
$('btnToTx').onclick = async () => {
  if (selBurst == null) return;
  const b = $('btnToTx'); b.disabled = true;
  try {
    const r = await fetch(`api/bursts/${selBurst}/send-to-tx`, { method: 'POST' });
    const j = await r.json();
    b.textContent = r.ok ? 'Saved in the Transmit library ✓' : (j.error || 'Failed');
  } catch (e) { b.textContent = 'Failed'; }
  setTimeout(() => { b.textContent = 'Send to Transmit library'; b.disabled = false; }, 3000);
};
$('btnTry').onclick = () => { if (selBurst != null) send({ type: 'get_burst', id: selBurst, try: true }); };
$('btnCopy').onclick = () => { if (detail && detail.guess) navigator.clipboard && navigator.clipboard.writeText(detail.guess.rows.map(r => r.hex).join('\n')); };
function onDetail(d) {
  if (d.id !== selBurst) return;
  detail = d; view = null;
  $('anaTitle').textContent = `burst #${d.id} · ${hhmmss(d.t)} · ${d.mode.toUpperCase()} · ${d.train ? d.train.n : 0} pulses · SNR ${d.snr_db} dB`;
  $('btnTry').disabled = false; $('btnCopy').disabled = false;
  for (const [id, ext] of [['lnkOok', 'ook'], ['lnkJson', 'json'], ['lnkCu8', 'cu8']]) { const a = $(id); a.href = `api/bursts/${d.id}.${ext}`; a.classList.toggle('disabled', ext === 'cu8' && !d.has_iq); }
  $('anaInfo').textContent = d.event && d.event.seq ? 'decoded: event #' + d.event.seq : 'not decoded';
  $('traceKind').textContent = d.trace_kind === 'freq_khz' ? 'instantaneous frequency (kHz)' : 'envelope (dBFS)';
  drawPulses(); drawHist(); showGuess(d.guess);
}
function showGuess(g) {
  if (!g) { $('guess').innerHTML = '—'; $('bits').textContent = '—'; return; }
  const f = v => v == null ? '—' : Math.round(v) + ' µs';
  $('guess').innerHTML = `Modulation: <b>${g.modulation}</b><br>` +
    (g.short != null ? `Short: <b>${f(g.short)}</b> · Long: <b>${f(g.long)}</b><br>` : '') + (g.bit_us != null ? `Bit time: <b>${f(g.bit_us)}</b><br>` : '') +
    `Reset/sync: ${f(g.reset)} · rows: ${g.rows.length}<br>Pulses: ${g.pulse_clusters.map(c => `${Math.round(c.center)} µs×${c.count}`).join(', ') || '—'}<br>Gaps: ${g.gap_clusters.map(c => `${Math.round(c.center)} µs×${c.count}`).join(', ') || '—'}`;
  $('bits').textContent = g.rows.length ? g.rows.map((r, i) => `[${i}] ${r.n} bits  ${r.hex}\n     ${r.bin}`).join('\n') : 'Could not extract bits with this hypothesis.';
}
function showTry(m) {
  if (m.id !== selBurst) return;
  $('tryOut').innerHTML = m.decoded.length ? m.decoded.map(r => `<div class="hit"><b>${r.decoder}</b> (${r.train}) → ${r.model} id ${r.id}${r.channel != null ? ' channel ' + r.channel : ''}: ${summary(r.fields)} · ${r.repeats} frame(s)</div>`).join('')
    : '<div class="muted">No decoder validates this burst (tried: all protocols × OOK/FSK × normal and inverted polarity). Use the estimated bits to study the protocol.</div>';
}

// ---- pulse train canvas with zoom/pan
let view = null;
function prep(cv, h) { const w = cv.clientWidth || 600, r = devicePixelRatio || 1; cv.width = w * r; cv.height = h * r; const g = cv.getContext('2d'); g.scale(r, r); return [g, w, h]; }
function drawPulses() {
  const cv = $('pulseCv'), [g, w, h] = prep(cv, 190); g.clearRect(0, 0, w, h);
  if (!detail || !detail.train) return;
  const tr = detail.train, tdur = tr.pulses.length ? tr.pulses.reduce((a, p, i) => a + p + Math.min(tr.gaps[i], 1e5), 0) : 1;
  // trace x scale: trace starts at the burst buffer start; pulse train starts at first pulse -> align through trace length
  const dt = detail.trace_dt_us || 1, trLen = detail.trace ? detail.trace.length * dt : tdur;
  if (!view) view = { t0: 0, t1: Math.max(trLen, tdur) };
  const sx = t => (t - view.t0) / (view.t1 - view.t0) * w;
  const topH = 105, padL = 38;
  g.fillStyle = '#0b0f14'; g.fillRect(0, 0, w, topH);
  if (detail.trace) {
    const tv = detail.trace; let lo = Math.min(...tv), hi = Math.max(...tv); if (hi - lo < 6) hi = lo + 6;
    const sy = v => topH - 6 - (v - lo) / (hi - lo) * (topH - 14);
    g.strokeStyle = '#4cc2ff'; g.lineWidth = 1; g.beginPath();
    tv.forEach((v, i) => { const x = sx(i * dt); i ? g.lineTo(x, sy(v)) : g.moveTo(x, sy(v)); }); g.stroke();
    g.strokeStyle = '#ffb84d'; g.setLineDash([4, 3]); g.beginPath(); g.moveTo(0, sy(detail.trace_thr)); g.lineTo(w, sy(detail.trace_thr)); g.stroke(); g.setLineDash([]);
    g.fillStyle = '#8b97a8'; g.font = '10px system-ui'; g.fillText(hi.toFixed(0), 2, 11); g.fillText(lo.toFixed(0), 2, topH - 3);
  }
  // digital pulses: first pulse start corresponds to guess offset (we place relative to the first pulse)
  const first = firstPulseOffset();
  g.fillStyle = '#0b0f14'; g.fillRect(0, topH + 4, w, h - topH - 4);
  const y1 = topH + 12, y0 = h - 26; let t = first;
  g.strokeStyle = '#3ddc97'; g.lineWidth = 1.5; g.beginPath(); g.moveTo(sx(first), y0);
  for (let i = 0; i < tr.pulses.length; i++) {
    const a = t, b = t + tr.pulses[i];
    g.lineTo(sx(a), y0); g.lineTo(sx(a), y1); g.lineTo(sx(b), y1); g.lineTo(sx(b), y0);
    t = b + Math.min(tr.gaps[i], 1e5);
  } g.stroke();
  // time ruler
  g.fillStyle = '#8b97a8'; g.font = '10px system-ui'; const span = view.t1 - view.t0, step = niceStep(span / 8);
  for (let x = Math.ceil(view.t0 / step) * step; x < view.t1; x += step) { const px = sx(x); g.fillRect(px, h - 16, 1, 5); g.fillText(fmtUs(x), px + 2, h - 3); }
}
function firstPulseOffset() { // offset in us of first pulse inside the trace (pre-roll of the burst buffer)
  if (!detail || !detail.trace) return 0;
  const tv = detail.trace, thr = detail.trace_thr, dt = detail.trace_dt_us;
  if (detail.trace_kind === 'freq_khz') return 0;
  for (let i = 0; i < tv.length; i++) if (tv[i] > thr) return i * dt;
  return 0;
}
function niceStep(x) { const p = Math.pow(10, Math.floor(Math.log10(x))), m = x / p; return (m < 2 ? 1 : m < 5 ? 2 : 5) * p; }
function fmtUs(t) { return t >= 1000 ? (t / 1000).toFixed(t % 1000 ? 1 : 0) + ' ms' : Math.round(t) + ' µs'; }
(function () {
  const cv = $('pulseCv'); let drag = null;
  cv.addEventListener('wheel', e => { if (!view) return; e.preventDefault(); const r = cv.getBoundingClientRect(), f = (e.clientX - r.left) / r.width, c = view.t0 + f * (view.t1 - view.t0), k = e.deltaY < 0 ? 0.8 : 1.25;
    view = { t0: c - (c - view.t0) * k, t1: c + (view.t1 - c) * k }; drawPulses(); }, { passive: false });
  cv.addEventListener('mousedown', e => { drag = { x: e.clientX, v: { ...view } }; cv.style.cursor = 'grabbing'; });
  window.addEventListener('mouseup', () => { drag = null; cv.style.cursor = 'grab'; });
  window.addEventListener('mousemove', e => { if (!drag || !view) return; const r = cv.getBoundingClientRect(), dx = (e.clientX - drag.x) / r.width * (drag.v.t1 - drag.v.t0); view = { t0: drag.v.t0 - dx, t1: drag.v.t1 - dx }; drawPulses(); });
  cv.addEventListener('dblclick', () => { view = null; drawPulses(); });
})();
function drawHist() {
  const cv = $('histCv'), [g, w, h] = prep(cv, 150); g.clearRect(0, 0, w, h);
  if (!detail) return;
  const hp = detail.hist_pulse || [], hg = detail.hist_gap || [], all = hp.concat(hg); if (!all.length) return;
  const xmax = Math.min(6000, Math.max(...all.map(a => a[0])) + 60), ymax = Math.max(...all.map(a => a[1]));
  const sx = x => 6 + x / xmax * (w - 12), sy = v => h - 16 - v / ymax * (h - 28);
  g.globalAlpha = .85;
  for (const [arr, col] of [[hp, '#3ddc97'], [hg, '#ffb84d']]) { g.fillStyle = col; for (const [x, n] of arr) g.fillRect(sx(x), sy(n), Math.max(2, (w - 12) * 20 / xmax), h - 16 - sy(n)); }
  g.globalAlpha = 1; g.fillStyle = '#8b97a8'; g.font = '10px system-ui';
  const step = niceStep(xmax / 6); for (let x = 0; x < xmax; x += step) { g.fillRect(sx(x), h - 16, 1, 4); g.fillText(x >= 1000 ? (x / 1000) + ' ms' : x, sx(x) + 2, h - 4); }
  g.fillStyle = '#3ddc97'; g.fillText('■ pulses', w - 110, 12); g.fillStyle = '#ffb84d'; g.fillText('■ gaps', w - 55, 12);
}
window.addEventListener('resize', () => { drawPulses(); drawHist(); });

// ------------------------------------------------------------------ spectrum + waterfall (small)
const spec = $('spec'), wf = $('wf'); let wfImg = null, lastS = null;
function turbo(v) { v = Math.max(0, Math.min(1, v)); const r = 255 * Math.max(0, Math.min(1, 1.5 - Math.abs(4 * v - 3))), g = 255 * Math.max(0, Math.min(1, 1.5 - Math.abs(4 * v - 2))), b = 255 * Math.max(0, Math.min(1, 1.5 - Math.abs(4 * v - 1))); return [r, g, b]; }
function onBin(buf) {
  const dv = new DataView(buf); if (dv.getUint8(0) !== 83) return;
  const center = dv.getFloat64(1, true), rate = dv.getFloat32(9, true), n = dv.getUint16(13, true), data = new Uint8Array(buf, 15, n);
  lastS = { center, rate, data }; drawSpec();
  $('specInfo').textContent = `centre ${(center / 1e6).toFixed(3)} MHz · width ${(rate / 1e3).toFixed(0)} kHz`;
}
function drawSpec() {
  const s = lastS; if (!s) return; const r = devicePixelRatio || 1, w = spec.clientWidth, h = 110;
  if (spec.width !== w * r) { spec.width = w * r; spec.height = h * r; wf.width = w * r; wf.height = 150 * r; wfImg = null; }
  const g = spec.getContext('2d'); g.setTransform(r, 0, 0, r, 0, 0); g.clearRect(0, 0, w, h);
  const n = s.data.length; g.strokeStyle = '#4cc2ff'; g.fillStyle = '#4cc2ff22'; g.beginPath(); g.moveTo(0, h);
  for (let i = 0; i < n; i++) { const x = i * w / n, y = h - Math.max(0, Math.min(1, (s.data[i] * 0.5 - 130 + 110) / 90)) * (h - 4); g.lineTo(x, y); }
  g.lineTo(w, h); g.fill(); g.beginPath(); for (let i = 0; i < n; i++) { const x = i * w / n, y = h - Math.max(0, Math.min(1, (s.data[i] * 0.5 - 130 + 110) / 90)) * (h - 4); i ? g.lineTo(x, y) : g.moveTo(x, y); } g.stroke();
  g.strokeStyle = '#ff5c5c66'; g.beginPath(); g.moveTo(w / 2, 0); g.lineTo(w / 2, h); g.stroke();
  const gw = wf.getContext('2d'); const W = wf.width, H = wf.height;
  if (!wfImg) { wfImg = gw.createImageData(W, H); }
  wfImg.data.copyWithin(W * 4, 0, W * 4 * (H - 1));
  for (let x = 0; x < W; x++) { const v = s.data[Math.min(n - 1, Math.floor(x * n / W))] * 0.5 - 130; const c = turbo((v + 110) / 80); const o = x * 4; wfImg.data[o] = c[0]; wfImg.data[o + 1] = c[1]; wfImg.data[o + 2] = c[2]; wfImg.data[o + 3] = 255; }
  gw.putImageData(wfImg, 0, 0);
}

connect();
