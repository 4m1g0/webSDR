/* Transmit app UI. Nothing is sent when the page loads: a transmission starts only from the TRANSMIT button. */
(() => {
'use strict';
const $ = id => document.getElementById(id);
const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const S = {st: null, tab: 'gen', gate: null, gateErr: null, legOk: false, conducted: false, preset: null, busy: false, gateSeq: 0};

async function api(path, method, body) {
  const r = await fetch('api/' + path, {method: method || 'GET', headers: body ? {'Content-Type': 'application/json'} : {},
                                        body: body ? JSON.stringify(body) : undefined});
  let j = {};
  try { j = await r.json(); } catch (e) { /* not JSON */ }
  if (!r.ok) { const e = new Error(j.error || r.statusText); e.status = r.status; e.body = j; throw e; }
  return j;
}
const num = id => { const v = parseFloat(String($(id).value).replace(',', '.')); return Number.isFinite(v) ? v : NaN; };
const mhz = f => (f / 1e6).toFixed(6).replace(/0+$/, '').replace(/\.$/, '') + ' MHz';
const hms = t => t ? new Date(t * 1000).toLocaleTimeString('en-GB', {hour12: false}) : '—';
const stamp = t => t ? new Date(t * 1000).toLocaleString('en-GB', {hour12: false}) : '—';

// ------------------------------------------------------------------ request from the form
function request() {
  const common = {tx_gain: +$('gain').value, amp: $('amp').checked};
  const dur = $('cont').checked ? null : num('dur');
  if (dur !== null && !(dur > 0)) throw new Error('Duration must be a positive number of seconds');
  if (S.tab === 'lib') {
    if (!S.sel) throw new Error('Choose a capture in the library');
    const f = num('rFreq'), off = num('rOff') * 1e3, gap = num('rGap') / 1e3, n = num('rN');
    if (!(f > 0)) throw new Error('Enter the frequency in MHz');
    if (![off, gap].every(Number.isFinite)) throw new Error('Check the replay options');
    const mode = $('rMode').value;
    return {...common, function: 'replay', capture: S.sel, freq_hz: Math.round(f * 1e6), freq_offset_hz: off,
            repeats: mode === 'n' ? Math.max(1, Math.round(n) || 1) : 1, loop: mode === 'loop', gap_s: Math.max(0, gap),
            amplitude: +$('rAmp').value, duration_s: dur};
  }
  if (S.tab === 'file') {
    const f = num('ffreq'), r = num('frate');
    if (!(f > 0)) throw new Error('Enter the frequency in MHz');
    if (!(r > 0)) throw new Error('Enter the sample rate in MS/s');
    const path = $('path').value.trim(), up = $('upSel').value;
    if (!path && !up) throw new Error('Choose an uploaded file or give a path on the server');
    const q = {...common, function: 'file', freq_hz: Math.round(f * 1e6), sample_rate: Math.round(r * 1e6), file: path || up,
              loop: $('loop').checked, duration_s: dur};
    if ($('fmt').value !== 'auto') q.format = $('fmt').value;
    if (S.preset) q.preset = S.preset;
    return q;
  }
  const f = num('freq');
  if (!(f > 0)) throw new Error('Enter the frequency in MHz');
  const fn = $('fn').value;
  const q = {...common, function: fn, freq_hz: Math.round(f * 1e6), level_dbfs: +$('level').value, duration_s: dur};
  if (fn === 'tone') q.offset_hz = num('offset') * 1e3;
  if (fn === 'fm') {
    q.deviation_hz = num('dev') * 1e3; q.audio_hz = num('afreq');
    if ($('wav').value) q.wav = $('wav').value;
  }
  if (fn === 'sweep') { q.start_hz = num('sw0') * 1e3; q.stop_hz = num('sw1') * 1e3; q.period_s = num('swT'); }
  for (const k of Object.keys(q)) if (typeof q[k] === 'number' && !Number.isFinite(q[k])) throw new Error('Check the numeric fields');
  return q;
}
function ackNow() {
  const bandOk = S.gate && S.st && S.st.session_bands.includes(S.gate.band);
  return {legislation: S.legOk || !!bandOk, gnss_conducted: S.conducted};
}

// ------------------------------------------------------------------ confirmations (gate) panel
let gateTimer = null;
function scheduleGate() { clearTimeout(gateTimer); gateTimer = setTimeout(refreshGate, 250); }
async function refreshGate() {
  const seq = ++S.gateSeq;
  let q;
  try { q = request(); } catch (e) { S.gate = null; S.gateErr = e.message; renderGate(); return; }
  try {
    const g = await api('gate', 'POST', {...q, ack: ackNow()});
    if (seq !== S.gateSeq) return;
    S.gate = g; S.gateErr = null;
  } catch (e) { if (seq !== S.gateSeq) return; S.gate = null; S.gateErr = e.message; }
  renderGate();
}
function renderGate() {
  const g = S.gate, el = $('gateBody'), btn = $('txBtn');
  if (!g) {
    el.innerHTML = `<div class="muted">${esc(S.gateErr || 'Fill in the signal to see what is required.')}</div>`;
    btn.disabled = true; return;
  }
  const t = g.texts, set = new Set(g.missing), ack = ackNow();
  let h = `<div class="muted">${esc(mhz(g.lo_hz))}${g.hi_hz !== g.lo_hz ? ' – ' + esc(mhz(g.hi_hz)) : ''} · ` +
          (g.amateur ? `amateur band ${esc(g.amateur)}` : `band: ${esc(g.band)}`) + '</div>';
  if (g.required.includes('licence')) {
    h += `<div class="req"><label class="chk"><input type="checkbox" id="cLic" ${S.st.settings.licence ? 'checked' : ''}> ${esc(t.licence)}</label>` +
         `<span class="muted">Saved in the settings; asked only once.</span></div>`;
  }
  if (g.required.includes('legislation')) {
    const remembered = S.st.session_bands.includes(g.band);
    h += `<div class="req"><label class="chk"><input type="checkbox" id="cLeg" ${ack.legislation ? 'checked' : ''}> ${esc(t.legislation)}</label>` +
         `<span class="muted">${remembered ? 'Confirmed for this band in this session.' : 'Remembered for this band until the server stops.'}</span></div>`;
  }
  if (g.gnss.length) {
    h += `<div class="warn"><b>${esc(g.gnss.join(', '))}</b><br>${esc(g.warnings[0] || '')}</div>`;
    h += `<div class="req"><label class="chk"><input type="checkbox" id="cCond" ${S.conducted ? 'checked' : ''}> ${esc(t.gnss_conducted)}</label>` +
         `<span class="muted">Asked every time.</span></div>`;
  }
  if (g.notes && g.notes.length) h += g.notes.map(n => `<div class="muted">⚠ ${esc(n)}</div>`).join('');
  if (g.tx_rate) h += `<div class="muted">Range emitted: ${esc(mhz(g.lo_hz))} – ${esc(mhz(g.hi_hz))} (TX rate ${(g.tx_rate / 1e6).toFixed(3)} MS/s)</div>`;
  if (!set.size) h += '<div class="ok">✓ Confirmed: ready to transmit.</div>';
  el.innerHTML = h;
  const lic = $('cLic'), leg = $('cLeg'), cond = $('cCond');
  if (lic) lic.onchange = async () => { await api('settings', 'POST', {licence: lic.checked}); await poll(); refreshGate(); };
  if (leg) leg.onchange = () => { S.legOk = leg.checked; refreshGate(); };
  if (cond) cond.onchange = () => { S.conducted = cond.checked; refreshGate(); };
  btn.disabled = !g.allowed || S.busy || !!(S.st && S.st.running) || !S.st.slots.length;
}

// ------------------------------------------------------------------ start / stop
async function start() {
  const msg = $('msg'); msg.classList.add('hidden');
  let q;
  try { q = request(); } catch (e) { return showMsg(e.message); }
  q.ack = ackNow();
  q.device = $('devSel').value || undefined;
  S.busy = true; $('txBtn').disabled = true;
  try {
    await api('start', 'POST', q);
    S.conducted = false;                                  // the conducted-test confirmation is per transmission
  } catch (e) {
    if (e.status === 409 && e.body && e.body.busy && confirm(e.message + '\n\nStop that application and use the radio for transmitting?')) {
      try { await api('start', 'POST', {...q, take_over: true}); S.busy = false; return poll(); } catch (e2) { showMsg(e2.message); }
    } else showMsg(e.message);
  }
  S.busy = false;
  await poll(); refreshGate(); loadLog();
}
async function stop() {
  try { await api('stop', 'POST', {}); } catch (e) { showMsg('Stop failed: ' + e.message + ' (try again)'); }
  await poll(); loadLog();
}
function showMsg(t) { const m = $('msg'); m.textContent = t; m.classList.remove('hidden'); }

// ------------------------------------------------------------------ status
async function poll() {
  try {
    S.st = await api('status');
    $('dot').classList.add('on'); $('connText').textContent = 'Connected';
  } catch (e) { $('dot').classList.remove('on'); $('connText').textContent = 'Reconnecting…'; return; }
  render();
}
function render() {
  const st = S.st, tx = st.tx, air = !!(tx && tx.on_air);
  $('onair').classList.toggle('on', air);
  document.body.classList.toggle('air', air);
  $('devTag').classList.toggle('hidden', !st.demo);
  $('dataDir').textContent = st.data_dir;
  const banner = $('banner');
  if (!st.tool) { banner.textContent = 'hackrf_transfer was not found: install the hackrf package to transmit.'; banner.classList.remove('hidden'); }
  else if (!st.slots.length) { banner.textContent = 'No HackRF found. Plug in a HackRF One or Pro and use Rescan in the receivers panel.'; banner.classList.remove('hidden'); }
  else banner.classList.add('hidden');
  const sel = $('devSel'), cur = sel.value;
  sel.innerHTML = st.slots.map(s => `<option value="${esc(s.id)}">${esc(s.id)} · ${esc(s.name)} — ${s.state === 'busy' ? 'in use by ' + esc(s.owner) : s.state === 'mine' ? 'transmitting' : esc(s.state)}</option>`).join('') ||
                  '<option value="">(no HackRF)</option>';
  if (cur && st.slots.some(s => s.id === cur)) sel.value = cur;
  $('devNote').textContent = st.slots.length ? 'Only HackRF radios can transmit; the radio is used exclusively while on air.' : 'No HackRF available.';
  const line = $('statusLine'), live = $('live');
  if (tx) {
    line.innerHTML = `<b>${air ? 'Transmitting' : 'Starting'}</b> ${esc(tx.function)} on ${esc(mhz(tx.freq_hz))} · ${esc(tx.device)} · ${tx.elapsed_s.toFixed(0)} s`;
    let l = `Function <b>${esc(tx.function)}</b> · gain <b>${tx.params.tx_gain} dB</b> · amp <b>${tx.params.amp ? 'on' : 'off'}</b> · ${(tx.samples_sent / 1e6).toFixed(1)} MS sent`;
    if (tx.record) l += `<br>Demo: would send peak at <b>${tx.record.peak_offset_hz == null ? '—' : (tx.record.peak_offset_hz / 1e3).toFixed(1) + ' kHz'}</b> from the centre, <b>${tx.record.rms_dbfs == null ? '—' : tx.record.rms_dbfs + ' dBFS'}</b> RMS. Nothing is emitted.`;
    live.innerHTML = l; live.classList.remove('hidden');
  } else {
    const la = st.last;
    line.textContent = la ? `Idle. Last transmission #${la.id}: ${la.function} on ${mhz(la.freq_hz)} ended (${la.reason}${la.error ? ': ' + la.error : ''}).` : 'Idle: nothing is transmitting.';
    live.classList.add('hidden');
  }
  renderCapture();
  $('licence').checked = st.settings.licence;
  for (const [id, k] of [['limMb', 'capture_max_mb'], ['limS', 'capture_max_s']]) if (document.activeElement !== $(id)) $(id).value = st.settings[k];
  if (document.activeElement !== $('callsign')) $('callsign').value = st.settings.callsign;
  $('txBtn').disabled = !(S.gate && S.gate.allowed) || S.busy || !!st.running || !st.slots.length;
}

// ------------------------------------------------------------------ files & log
async function loadFiles() {
  try {
    const f = (await api('files')).files;
    const opts = f.map(x => `<option value="${esc(x.name)}">${esc(x.name)} (${(x.bytes / 1e6).toFixed(1)} MB)</option>`).join('');
    const iq = f.filter(x => !/\.wav$/i.test(x.name)), wv = f.filter(x => /\.wav$/i.test(x.name));
    const o = a => a.map(x => `<option value="${esc(x.name)}">${esc(x.name)} (${(x.bytes / 1e6).toFixed(1)} MB)</option>`).join('');
    const keep = $('upSel').value, keepW = $('wav').value;
    $('upSel').innerHTML = '<option value="">(none)</option>' + o(iq);
    $('wav').innerHTML = '<option value="">(test tone)</option>' + o(wv);
    $('upSel').value = keep; $('wav').value = keepW;
  } catch (e) { /* ignore */ }
}
async function upload(file) {
  const fd = new FormData(); fd.append('file', file, file.name);
  const r = await fetch('api/files', {method: 'POST', body: fd});
  const j = await r.json().catch(() => ({}));
  if (!r.ok) return showMsg(j.error || 'Upload failed');
  await loadFiles();
  if (!/\.wav$/i.test(j.name)) { $('upSel').value = j.name; $('path').value = ''; }
  scheduleGate();
}
async function loadLog() {
  try {
    const rows = (await api('log')).transmissions;
    $('nLog').textContent = rows.length;
    $('logTable').querySelector('tbody').innerHTML = rows.map(r =>
      `<tr><td>${r.id}</td><td>${esc(stamp(r.start))}</td><td>${esc(stamp(r.stop))}</td><td>${r.duration_s == null ? '—' : r.duration_s + ' s'}</td>` +
      `<td>${esc(mhz(r.frequency_hz))}</td><td>${esc(r.function)}</td><td class="p">${esc(JSON.stringify(r.parameters))}</td>` +
      `<td>${esc(r.stop_reason || '')}${r.error ? ': ' + esc(r.error) : ''}</td></tr>`).join('') ||
      '<tr><td colspan="8" class="muted">No transmissions yet.</td></tr>';
  } catch (e) { /* ignore */ }
}


// ------------------------------------------------------------------ capture
function renderCapture() {
  const st = S.st, cap = st.capture;
  const sel = $('capDev'), cur = sel.value;
  sel.innerHTML = st.capture_slots.map(s => `<option value="${esc(s.id)}">${esc(s.id)} · ${esc(s.name)} — ${s.state === 'busy' ? 'in use by ' + esc(s.owner) : esc(s.state)}</option>`).join('') || '<option value="">(no receiver)</option>';
  if (cur && st.capture_slots.some(s => s.id === cur)) sel.value = cur;
  $('capStart').disabled = !!cap || !!st.running || !st.capture_slots.length;
  $('capStop').disabled = !cap;
  $('capLimits').textContent = `Limit: ${st.settings.capture_max_mb} MB or ${st.settings.capture_max_s} s (Settings).`;
  if (cap) {
    $('capInfo').innerHTML = `<b>Recording</b> ${esc(mhz(cap.centre_hz))} at ${(cap.sample_rate / 1e3).toFixed(0)} kS/s from ${esc(cap.source)} · ${cap.elapsed_s.toFixed(1)} s · ${(cap.bytes / 1e6).toFixed(2)} MB · level ${cap.level_db} dBFS (peak ${cap.peak_db})`;
    $('capBar').style.width = Math.max(0, Math.min(100, (cap.level_db + 70) / 70 * 100)) + '%';
    const c = $('capSpec'), g = c.getContext('2d'), n = cap.spectrum.length;
    g.fillStyle = '#0b0f14'; g.fillRect(0, 0, c.width, c.height);
    g.strokeStyle = '#4cc2ff'; g.beginPath();
    cap.spectrum.forEach((v, i) => { const x = i / (n - 1) * c.width, y = c.height - v / 255 * c.height; i ? g.lineTo(x, y) : g.moveTo(x, y); });
    g.stroke();
  } else {
    if (!st.last_capture) $('capInfo').textContent = 'Not capturing. The radio is leased exclusively while recording and released afterwards.';
    $('capBar').style.width = '0';
  }
  const lc = st.last_capture;
  if (!cap && lc) {
    const m = lc.capture;
    $('capInfo').textContent = 'Not capturing.';
    $('capDone').textContent = m ? `Saved "${m.name}" (${(m.n_samples * 2 / 1e6).toFixed(2)} MB, ${m.duration_s.toFixed(2)} s) in the Library: ${lc.reason}.` : `Capture ended: ${lc.error || lc.reason}`;
    if (m && S.lastCapId !== m.id) { S.lastCapId = m.id; loadLib(); }
  } else if (cap) $('capDone').textContent = '';
}
async function capStart() {
  $('msg').classList.add('hidden');
  const f = num('capFreq'), r = num('capRate');
  if (!(f > 0) || !(r > 0)) return showMsg('Enter the frequency (MHz) and the sample rate (kS/s)');
  const q = {device: $('capDev').value, centre_hz: Math.round(f * 1e6), sample_rate: Math.round(r * 1e3), gain: $('capAuto').checked ? null : num('capGain'),
             duration_s: $('capCont').checked ? null : num('capDur'), name: $('capName').value, note: $('capNote').value};
  try { await api('capture/start', 'POST', q); }
  catch (e) {
    if (e.status === 409 && e.body && e.body.busy && confirm(e.message + '\n\nStop that application and use the receiver for the capture?')) {
      try { await api('capture/start', 'POST', {...q, take_over: true}); } catch (e2) { showMsg(e2.message); }
    } else showMsg(e.message);
  }
  S.lastCapId = null; poll();
}
async function capStop() { try { await api('capture/stop', 'POST', {}); } catch (e) { showMsg(e.message); } poll(); }

// ------------------------------------------------------------------ library
async function loadLib() {
  let r;
  try { r = await api('library'); } catch (e) { return; }
  S.lib = r.captures; $('nLib').textContent = r.captures.length; $('libDir').textContent = r.dir;
  $('libTable').querySelector('tbody').innerHTML = r.captures.map(c =>
    `<tr class="item${c.id === S.sel ? ' sel' : ''}" data-id="${esc(c.id)}"><td>${esc(c.name)}</td><td>${esc(mhz(c.centre_hz))}</td>` +
    `<td>${(c.sample_rate / 1e3).toFixed(0)} kS/s</td><td>${c.duration_s.toFixed(2)} s</td><td>${esc(c.source || '')}</td>` +
    `<td><button class="btn small" data-replay="${esc(c.id)}">Replay…</button></td></tr>`).join('') ||
    '<tr><td colspan="6" class="muted">Empty: capture a signal or import a file.</td></tr>';
  if (S.sel && !r.captures.some(c => c.id === S.sel)) { S.sel = null; $('libDetail').classList.add('hidden'); }
}
async function selectCap(id, replay) {
  S.sel = id; S.selA = S.selB = null;
  for (const tr of $('libTable').querySelectorAll('tr.item')) tr.classList.toggle('sel', tr.dataset.id === id);
  const c = (S.lib || []).find(x => x.id === id);
  if (!c) return;
  $('libDetail').classList.remove('hidden');
  $('dName').value = c.name; $('dNote').value = c.note || '';
  $('rFreq').value = (c.centre_hz / 1e6).toFixed(6);
  $('dDl').href = `api/library/${id}/download`; $('dDlJson').href = `api/library/${id}/download?what=meta`;
  const occ = c.occupied ? ` · occupied ${(c.occupied.width_hz / 1e3).toFixed(1)} kHz` : '';
  $('dMeta').textContent = `${mhz(c.centre_hz)} · ${(c.sample_rate / 1e3).toFixed(0)} kS/s · ${c.duration_s.toFixed(3)} s · ${c.n_samples} samples · gain ${c.gain == null ? 'auto/unknown' : c.gain} · ${c.source || '?'}${occ} · ${c.origin}`;
  try { S.pv = await api(`library/${id}/preview`); drawPreview(); } catch (e) { S.pv = null; showMsg(e.message); }
  scheduleGate();
}
function drawPreview() {
  const pv = S.pv; if (!pv) return;
  const c = $('pwr'), g = c.getContext('2d'), p = pv.power_db, W = c.width, H = c.height;
  g.fillStyle = '#0b0f14'; g.fillRect(0, 0, W, H);
  const lo = Math.min(...p), hi = Math.max(...p, lo + 10);
  g.strokeStyle = '#3ddc97'; g.beginPath();
  p.forEach((v, i) => { const x = i / (p.length - 1) * W, y = H - 4 - (v - lo) / (hi - lo) * (H - 8); i ? g.lineTo(x, y) : g.moveTo(x, y); });
  g.stroke();
  if (S.selA != null) {
    const a = S.selA / pv.duration_s * W, b = S.selB / pv.duration_s * W;
    g.fillStyle = '#4cc2ff33'; g.fillRect(Math.min(a, b), 0, Math.abs(b - a), H);
  }
  g.fillStyle = '#8b97a8'; g.font = '11px sans-serif'; g.fillText(`${pv.duration_s.toFixed(3)} s`, W - 60, 12);
  const sp = pv.spec, s = $('spg'), sg = s.getContext('2d');
  const bin = atob(sp.data), img = sg.createImageData(sp.cols, sp.rows);
  for (let i = 0; i < bin.length; i++) {
    const v = bin.charCodeAt(i) / 255, o = i * 4;
    img.data[o] = 255 * Math.min(1, v * 2); img.data[o + 1] = 255 * Math.max(0, Math.min(1, v * 2 - 0.5)); img.data[o + 2] = 255 * (0.35 + 0.65 * v * (1 - v) * 4 * (v < .6 ? 1 : 0)); img.data[o + 3] = 255;
  }
  const t = document.createElement('canvas'); t.width = sp.cols; t.height = sp.rows; t.getContext('2d').putImageData(img, 0, 0);
  sg.imageSmoothingEnabled = false; sg.drawImage(t, 0, 0, s.width, s.height);
  if (S.selA != null) { sg.fillStyle = '#4cc2ff22'; const a = S.selA / pv.duration_s * s.height, b = S.selB / pv.duration_s * s.height; sg.fillRect(0, Math.min(a, b), s.width, Math.abs(b - a)); }
}
function wirePreview() {
  const c = $('pwr');
  let drag = false;
  const t = e => { const r = c.getBoundingClientRect(); return Math.max(0, Math.min(1, (e.clientX - r.left) / r.width)) * S.pv.duration_s; };
  c.onmousedown = e => { if (!S.pv) return; drag = true; S.selA = S.selB = t(e); drawPreview(); };
  window.addEventListener('mousemove', e => { if (drag) { S.selB = t(e); setSel(); drawPreview(); } });
  window.addEventListener('mouseup', () => { drag = false; setSel(); });
  for (const id of ['selA', 'selB']) $(id).onchange = () => {
    const a = num('selA') / 1e3, b = num('selB') / 1e3;
    if (S.pv && Number.isFinite(a) && Number.isFinite(b)) { S.selA = a; S.selB = b; drawPreview(); }
  };
}
function setSel() {
  if (S.selA == null) return;
  $('selA').value = (Math.min(S.selA, S.selB) * 1e3).toFixed(1); $('selB').value = (Math.max(S.selA, S.selB) * 1e3).toFixed(1);
}
async function libAction(fn) { try { await fn(); } catch (e) { showMsg(e.message); } }
function wireLib() {
  wirePreview();
  $('libRefresh').onclick = loadLib;
  $('libTable').onclick = e => {
    const rb = e.target.closest('[data-replay]'), tr = e.target.closest('tr.item');
    if (tr) selectCap(tr.dataset.id, !!rb);
  };
  $('dSave').onclick = () => libAction(async () => { await api(`library/${S.sel}`, 'POST', {name: $('dName').value, note: $('dNote').value, centre_hz: num('rFreq') * 1e6}); await loadLib(); await selectCap(S.sel); });
  $('dDel').onclick = () => libAction(async () => { if (!confirm('Delete this capture?')) return; await api(`library/${S.sel}`, 'DELETE'); S.sel = null; $('libDetail').classList.add('hidden'); await loadLib(); });
  $('trimBtn').onclick = () => libAction(async () => {
    const a = num('selA'), b = num('selB');
    if (!(b > a)) throw new Error('Select a part of the preview first (drag on the power graph)');
    const r = await api(`library/${S.sel}/trim`, 'POST', {start_s: a / 1e3, end_s: b / 1e3});
    await loadLib(); await selectCap(r.id);
  });
  $('atFind').onclick = () => libAction(async () => {
    const r = await api(`library/${S.sel}/autotrim`, 'POST', {threshold_db: num('atThr'), margin_ms: num('atMar')});
    S.selA = r.start_s; S.selB = r.end_s; setSel(); drawPreview();
  });
  $('atSave').onclick = () => libAction(async () => {
    const r = await api(`library/${S.sel}/autotrim`, 'POST', {threshold_db: num('atThr'), margin_ms: num('atMar'), save: true});
    await loadLib(); await selectCap(r.capture.id);
  });
  $('impGo').onclick = () => libAction(async () => {
    const f = $('impFile').files[0];
    if (!f) throw new Error('Choose a file to import');
    const fd = new FormData(); fd.append('file', f, f.name);
    if ($('impSide').files[0]) fd.append('sidecar', $('impSide').files[0], 'sidecar.json');
    if ($('impFreq').value.trim()) fd.append('freq_hz', String(Math.round(num('impFreq') * 1e6)));
    if ($('impRate').value.trim()) fd.append('sample_rate', String(Math.round(num('impRate') * 1e3)));
    if ($('impFmt').value) fd.append('format', $('impFmt').value);
    if ($('impName').value.trim()) fd.append('name', $('impName').value);
    const r = await fetch('api/library/import', {method: 'POST', body: fd}), j = await r.json().catch(() => ({}));
    $('impMsg').textContent = r.ok ? `Imported "${j.name}".` : (j.error || 'Import failed');
    if (r.ok) { await loadLib(); selectCap(j.id); }
  });
  $('rAmp').addEventListener('input', () => { $('rAmpV').textContent = (+$('rAmp').value).toFixed(2) + '×'; });
  for (const id of ['rFreq', 'rOff', 'rMode', 'rN', 'rGap', 'rAmp']) $(id).addEventListener('input', scheduleGate);
  $('capStart').onclick = capStart; $('capStop').onclick = capStop;
  $('capAuto').onchange = () => { $('capGain').disabled = $('capAuto').checked; };
  $('capCont').onchange = () => { $('capDur').disabled = $('capCont').checked; };
}

// ------------------------------------------------------------------ wiring
function setTab(t) {
  S.tab = t;
  for (const b of $('tabs').children) b.classList.toggle('on', b.dataset.tab === t);
  for (const p of ['gen', 'file', 'cap', 'lib', 'log', 'help']) $('pane-' + p).classList.toggle('hidden', p !== t);
  document.body.classList.toggle('tab-cap', t === 'cap');
  if (t === 'log') loadLog();
  if (t === 'lib') loadLib();
  if (t === 'gen' || t === 'file' || t === 'lib') scheduleGate();
  $('txBtn').classList.toggle('hidden', !(t === 'gen' || t === 'file' || t === 'lib'));
}
function fnFields() {
  const fn = $('fn').value;
  for (const [cls, fns] of [['f-tone', ['tone']], ['f-fm', ['fm']], ['f-sweep', ['sweep']]])
    for (const e of document.querySelectorAll('.' + cls)) e.classList.toggle('hidden', !fns.includes(fn));
}
function init() {
  $('tabs').onclick = e => { const b = e.target.closest('button'); if (b) setTab(b.dataset.tab); };
  $('txBtn').onclick = start;
  $('stopBtn').onclick = stop;
  $('fn').onchange = () => { fnFields(); scheduleGate(); };
  fnFields();
  for (const id of ['freq', 'offset', 'dev', 'afreq', 'wav', 'sw0', 'sw1', 'swT', 'level', 'gain', 'amp', 'cont', 'dur',
                    'upSel', 'path', 'fmt', 'ffreq', 'frate', 'loop', 'devSel'])
    $(id).addEventListener('input', () => {
      if (id === 'ffreq' || id === 'frate') S.preset = null;       // editing the preset's values makes it a custom setup
      $('levelV').textContent = $('level').value + ' dBFS';
      $('gainV').textContent = $('gain').value + ' dB';
      $('dur').disabled = $('cont').checked;
      scheduleGate();
    });
  $('presetGnss').onclick = () => {
    const p = S.st && S.st.presets.gnss_l1;
    if (!p) return;
    S.preset = 'gnss_l1';
    $('ffreq').value = (p.freq_hz / 1e6).toFixed(3); $('frate').value = (p.sample_rate / 1e6).toFixed(1);
    $('gain').value = p.tx_gain; $('amp').checked = p.amp; $('loop').checked = p.loop; $('fmt').value = p.format;
    $('cont').checked = true; $('dur').disabled = true;
    $('gainV').textContent = p.tx_gain + ' dB';
    showMsg(p.warning);
    scheduleGate();
  };
  $('upFile').onchange = () => { if ($('upFile').files[0]) upload($('upFile').files[0]); $('upFile').value = ''; };
  $('licence').onchange = async () => { await api('settings', 'POST', {licence: $('licence').checked}); poll(); scheduleGate(); };
  for (const [id, key] of [['limMb', 'capture_max_mb'], ['limS', 'capture_max_s']])
    $(id).onchange = async () => { try { await api('settings', 'POST', {[key]: num(id)}); } catch (e) { showMsg(e.message); } poll(); };
  $('callsign').onchange = async () => { await api('settings', 'POST', {callsign: $('callsign').value}); poll(); };
  $('logRefresh').onclick = loadLog;
  wireLib();
  setTab('gen');
  const qf = parseFloat(new URLSearchParams(location.search).get('freq'));
  if (qf > 0) { $('freq').value = (qf / 1e6).toFixed(6); $('ffreq').value = (qf / 1e6).toFixed(6); }
  poll().then(() => { loadFiles(); loadLog(); loadLib(); refreshGate(); });
  setInterval(poll, 1000);
}
init();
})();
