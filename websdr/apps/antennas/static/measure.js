/* Field test: a known transmitter, the antenna in several positions, and the patterns and gains of several antennas compared.
   Uses the helpers of antennas.js ($, api, esc, opt, tile, toast, tipAt, store...), loaded before. */
'use strict';
const M = { test: null, run: null, pos: null, ws: null, live: null, spec: null, busy: false, timer: null, sim: {}, slots: {}, same: true, devs: [], bestSnr: null };
const COLS = ['#338ced', '#e76624', '#00a888'];                // curves cross each other: only three hues stay apart for everybody
const f1 = (v, d = 1) => (Math.abs(v) < 0.05 ? 0 : v).toFixed(d).replace('-', '−');
const sg = (v) => (v > 0.05 ? '+' : '') + f1(v);
const run = () => M.test && M.test.runs.find((r) => r.id === M.run);
const nPts = (r) => Object.keys(r.points).length;

/* ---------------------------------------------------------------- list and settings */
async function showTests() {
  if (M.test) return renderTest();
  try {
    const [d, dev] = await Promise.all([api('api/tests'), api('../api/devices').catch(() => null)]);
    M.devs = dev ? dev.devices : []; M.info = d;
    if (d.open) return openTest(d.open);                       // the page was reloaded, or the phone slept
    renderHome();
  } catch (e) { toast(e.message, true); }
}
function renderHome() {
  const d = M.info;
  $('tView').classList.add('hidden'); $('tHome').classList.remove('hidden');
  $('tHome').innerHTML = `<div class="headrow"><h1>Field test</h1><span class="spacer"></span><button class="btn pri" data-t="new">New test</button></div>
    ${d.problem ? `<div class="warn">⚠ ${esc(d.problem)}</div>` : ''}
    <div class="card intro"><h2>Measure the pattern and the gain of real antennas</h2><ol>
      <li><b>Outdoors, in the open.</b> Leave a small transmitter at a fixed place: a LoRa node, a carrier generator, a handheld on a legal channel.</li>
      <li><b>First antenna: one you know</b>, such as a dipole (2.15 dBi). It is the reference that turns the rest into dBi. Without it you still get which one is better, and by how much.</li>
      <li>The page asks for one position after another; you turn the antenna and press a button (or let it go on by itself).</li>
      <li><b>Next antenna, everything else the same</b>: place, height, cable, gain and transmitter.</li></ol>
      <p class="muted">Do it from the phone: open this page there with the address of this computer. It does not measure the matching (SWR): a receiver alone cannot.</p></div>
    <div class="headrow"><h1>My tests</h1></div><div class="ants">${d.tests.map((t) => `<div class="card ant"><div class="nm">${esc(t.name)}</div>
      <div class="sub">${mhz(t.freq_hz, 7)} MHz · ${new Date(t.created * 1000).toLocaleDateString()}</div><div class="sub">${t.antennas.length ? esc(t.antennas.join(', ')) : 'no antennas yet'}</div>
      <div class="row"><button class="btn pri small" data-t="open" data-id="${esc(t.id)}">Open</button><button class="btn small del" data-t="del" data-id="${esc(t.id)}">Delete</button></div></div>`).join('') || '<div class="empty">None yet.</div>'}</div>`;
}
function settingsForm(t) {
  const d = t || { ...M.info.defaults, name: `Test ${new Date().toLocaleDateString()}`, freq_hz: (store.get('tfreq') || 868.3) * 1e6, ...(store.get('tset') || {}) }, lock = t && t.locked ? 'disabled' : '';
  const el = $('tForm').elements;
  $('tfTitle').textContent = t ? 'Settings of the test' : 'New test';
  $('tfLock').classList.toggle('hidden', !lock);
  el.positions.innerHTML = M.info.positions.map((n) => opt(n, n === 1 ? '1: only compare gains' : `${n}: every ${360 / n}°`, n === d.positions)).join('');
  el.name.value = d.name; el.mhz.value = +(d.freq_hz / 1e6).toFixed(6); el.mode.value = d.mode; el.khz.value = d.bw_hz / 1e3; el.distance_m.value = d.distance_m ?? ''; el.method.value = d.method;
  for (const k of ['mhz', 'mode', 'khz', 'positions', 'method']) el[k].disabled = !!lock;
  $('tForm').dataset.id = t ? t.id : '';
  showErr('tfErr', null); formHint(); $('tDlg').showModal();
}
function formHint() {
  const el = $('tForm').elements, f = el.mhz.valueAsNumber, m = f > 0 ? Math.max(10 * 299.792458 / f, 3) : 0, d = el.distance_m.valueAsNumber;
  $('tfHint').textContent = m ? `At least ${m.toFixed(m < 10 ? 1 : 0)} m at this frequency (10 wavelengths), more for large antennas.${d > 0 && d < m ? ' ⚠ This distance is too short.' : ''}` : '';
}
$('tForm').addEventListener('input', (e) => {
  const el = $('tForm').elements;
  if (e.target.name === 'mode') el.khz.value = e.target.value === 'bursts' ? 150 : 30;
  formHint();
});
$('tfCancel').onclick = () => $('tDlg').close();
$('tForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const el = $('tForm').elements, id = $('tForm').dataset.id, d = el.distance_m.value === '' ? null : el.distance_m.valueAsNumber;
  const b = { name: el.name.value, distance_m: d };
  if (!el.mhz.disabled) Object.assign(b, { freq_hz: Math.round(el.mhz.valueAsNumber * 1e6), mode: el.mode.value, bw_hz: el.khz.valueAsNumber * 1e3, positions: +el.positions.value, method: el.method.value });
  try {
    const t = await api('api/tests' + (id ? '/' + id : ''), b, id ? 'PUT' : 'POST');
    if (!el.mhz.disabled) { store.set('tfreq', el.mhz.valueAsNumber); store.set('tset', { mode: b.mode, bw_hz: b.bw_hz, positions: b.positions, method: b.method }); }
    $('tDlg').close();
    if (id) { M.test = t; renderTest(); } else openTest(t.id);
  } catch (x) { showErr('tfErr', x); }
});
$('tHome').addEventListener('click', async (e) => {
  const b = e.target.closest('[data-t]');
  if (!b) return;
  if (b.dataset.t === 'new') settingsForm(null);
  if (b.dataset.t === 'open') openTest(b.dataset.id);
  if (b.dataset.t === 'del' && confirm('Delete this test and its measurements?')) { try { await api('api/tests/' + b.dataset.id, undefined, 'DELETE'); } catch (x) { toast(x.message, true); } showTests(); }
});

/* ---------------------------------------------------------------- live receiver */
async function openTest(id) {
  try { M.test = await api('api/tests/' + id); } catch (e) { M.test = null; return toast(e.message, true); }
  const next = M.test.runs.find((r) => !r.results.complete) || M.test.runs[M.test.runs.length - 1];
  M.run = next ? next.id : null; M.pos = null; M.slots = {}; M.bestSnr = null;
  M.test.runs.slice(0, 3).forEach((r, i) => { M.slots[r.id] = i; });
  renderTest();
  try { await api(`api/tests/${id}/open`, {}); } catch (e) { toast(e.message, true); }
  connect();
}
function connect() {
  if (M.ws || !M.test) return;
  const u = new URL(url('ws'), location.href); u.protocol = u.protocol === 'https:' ? 'wss:' : 'ws:';
  const ws = M.ws = new WebSocket(u); ws.binaryType = 'arraybuffer';
  ws.onmessage = (e) => {
    if (typeof e.data !== 'string') { M.spec = e.data; return drawSpec(); }
    const m = JSON.parse(e.data);
    if (m.type === 'level') { M.live = m; drawLive(); }
    if (m.type === 'state') { M.state = m; const er = $('lvErr'); if (er) { er.textContent = m.running ? '' : m.error || 'The receiver is stopped.'; er.classList.toggle('hidden', m.running); $('lvAgain').classList.toggle('hidden', m.running); $('lvDemo').classList.toggle('hidden', !m.demo); } }
    if (m.type === 'error') toast(m.message, true);
  };
  ws.onclose = () => { if (M.ws === ws) { M.ws = null; if (M.test) setTimeout(connect, 1500); } };
}
async function leaveTest() {
  stopTimer(); M.test = null; M.live = M.spec = null;
  const w = M.ws; M.ws = null; if (w) w.close();
  try { await api('api/tests/close', {}); } catch { /* the server frees the receiver by itself after a minute */ }
}
function drawLive() {
  const l = M.live, box = $('lvDb');
  if (!l || !box) return;
  box.textContent = l.db == null ? 'no signal' : `${f1(l.db)} dB`;
  $('lvSnr').textContent = l.db == null ? 'nothing above the noise in the channel' : `${f1(l.snr_db, 0)} dB above the noise`;
  $('lvBar').style.width = `${Math.max(0, Math.min(100, (l.db ?? -100) + 100))}%`;
  $('lvClip').classList.toggle('hidden', !l.clipped);
  const p = $('gProg'); if (p && l.progress != null) p.style.width = `${l.progress * 100}%`;
}
function drawSpec() {
  const c = $('lvSpec'); if (!c || !M.spec || !M.test) return;
  const d = new DataView(M.spec); if (d.getUint8(0) !== 83) return;
  const f0 = d.getFloat64(1, true), fs = d.getFloat32(9, true), n = d.getUint16(13, true), v = new Uint8Array(M.spec, 15, n);
  const W = c.width = c.clientWidth * (devicePixelRatio || 1), H = c.height = 90 * (devicePixelRatio || 1), g = c.getContext('2d'), x = (f) => ((f - f0) / fs + 0.5) * W, t = M.test;
  g.fillStyle = '#4cc2ff30'; g.fillRect(x(t.freq_hz - t.bw_hz / 2), 0, Math.max(2, t.bw_hz / fs * W), H);
  g.strokeStyle = '#8b97a8'; g.lineWidth = devicePixelRatio || 1; g.beginPath();
  for (let i = 0; i < n; i++) g.lineTo(i / n * W, H - 2 - v[i] / 255 * (H - 4));
  g.stroke();
  M.axis = { f0, fs };
}

/* ---------------------------------------------------------------- test view */
function renderTest() {
  const t = M.test;
  $('tHome').classList.add('hidden'); $('tView').classList.remove('hidden');
  $('tHead').innerHTML = `<button class="btn" data-v="back">← Tests</button><h1>${esc(t.name)}</h1><span class="muted">${mhz(t.freq_hz, 7)} MHz · ${t.distance_m ? `${+t.distance_m.toFixed(1)} m · ` : ''}${t.positions} position${t.positions > 1 ? 's' : ''}</span><span class="spacer"></span><button class="btn small" data-v="set">Settings</button><a class="btn small" href="${esc(url(`api/tests/${t.id}/csv`))}" download>CSV</a>`;
  if (!$('lvDb')) {
    $('tLive').innerHTML = `<h2>Transmitter <span class="tag est hidden" id="lvDemo">demo: invented patterns</span><span class="spacer"></span><select id="lvRx" title="Receiver" aria-label="Receiver"></select></h2>
      <div class="lv"><div><div class="big" id="lvDb">…</div><div class="muted" id="lvSnr"></div></div><canvas id="lvSpec" title="Click on the signal to tune to it"></canvas></div><div class="lvbar"><i id="lvBar"></i></div>
      <div class="warn hidden" id="lvClip">⚠ Overloaded: lower the gain or move the transmitter away.</div><div class="err hidden" id="lvErr" role="alert"></div>
      <div class="row"><button class="btn small hidden" id="lvAgain" data-v="again">Start the receiver</button><label class="inl">Gain <input id="lvGain" type="number" min="0" max="80" step="1"> dB</label><button class="btn small" id="lvAuto" data-v="auto" title="Point your best antenna at the transmitter first">Set it for me</button><span class="muted" id="lvLock"></span></div>`;
  }
  $('lvRx').innerHTML = opt('auto', 'receiver: automatic') + M.devs.filter((d) => d.present).map((d) => opt(d.id, d.label || d.id)).join('');
  api('../api/apps').then((a) => { const x = a.find((y) => y.id === 'antennas'); if (x && $('lvRx')) $('lvRx').value = x.device_pref; }).catch(() => {});
  $('lvGain').value = t.gain; $('lvGain').disabled = $('lvAuto').disabled = t.locked;
  $('lvLock').textContent = t.locked ? 'fixed: changing it would spoil the comparison' : 'with the best antenna pointing at the transmitter, before starting';
  renderGuide(); renderResults();
}
function nextPos() {
  const r = run(), t = M.test; if (!r) return null;
  if (M.pos !== null) return M.pos;
  for (let i = 0; i < t.positions; i++) if (!r.points[i]) return i;
  return t.positions > 1 && !r.check && !r.skipCheck ? 'check' : null;
}
function compass(r, i) {                                      // from above; transmitter at the top (turning) or going around (walking)
  const t = M.test, step = 360 / t.positions, a = i === 'check' || i === null ? 0 : i * step, turn = t.method === 'turn', xy = (d, q) => [110 + q * Math.sin(d * Math.PI / 180), 110 - q * Math.cos(d * Math.PI / 180)];
  let h = '<svg viewBox="0 0 220 220" role="img" aria-label="Position seen from above"><circle class="gl" cx="110" cy="110" r="78"/>';
  for (let k = 0; k < t.positions; k++) { const [x, y] = xy(k * step, 78); h += `<circle cx="${x}" cy="${y}" r="${k === i ? 0 : 4}" fill="${r.points[k] ? 'var(--ok)' : 'var(--line)'}"/>`; }
  const [tx, ty] = turn ? [110, 12] : xy(a, 98), [px, py] = xy(a, 78);
  h += `<g transform="rotate(${turn ? a : 0} 110 110)"><path d="M110 150V48M98 62L110 44L122 62" class="feed" style="stroke-width:5"/><path d="M92 84H128M96 104H124M90 128H130" class="wire"/></g>`;
  if (turn) h += `<circle cx="${px}" cy="${py}" r="6" fill="var(--accent)"/>`;
  return h + `<circle cx="${tx}" cy="${ty}" r="8" fill="var(--warn)"/><text x="${tx + (tx > 180 ? -12 : 12)}" y="${ty + 4}" ${tx > 180 ? 'text-anchor="end"' : ''}>transmitter</text></svg>`;
}
function renderGuide() {
  const t = M.test, r = run(), i = nextPos(), g = $('tGuide');
  if (!r) {
    const used = new Set(t.runs.map((x) => x.antenna_id)), first = !t.runs.some((x) => x.reference_dbi !== null);
    g.innerHTML = `<h2>${t.runs.length ? 'Next antenna' : 'First antenna'}</h2><form id="gAdd" autocomplete="off" class="fgrid">
      <label>From my antennas <select name="aid">${opt('', 'not in the list')}${ANTS.filter((a) => !used.has(a.id)).map((a) => opt(a.id, a.name)).join('')}</select></label>
      <label>Name <input name="name" maxlength="60" value="${t.runs.length ? '' : 'Reference dipole'}"></label>
      <label class="wide ck"><input type="checkbox" name="ref" ${first ? 'checked' : ''}> I know its gain: use it as the reference <span class="inl"><input name="dbi" type="number" step="any" min="-30" max="40" value="2.15"> dBi</span></label>
      <div class="row wide"><button class="btn pri">Start with this antenna</button>${t.runs.length ? '<button type="button" class="btn" data-v="nope">Cancel</button>' : ''}</div></form>
      <p class="muted">Half-wave dipole 2.15 dBi, quarter wave over a good ground plane about 2 to 5 dBi. Hold every antenna with the same polarisation as the transmitter (usually vertical).</p>`;
    return;
  }
  const chips = t.positions > 1 ? `<div class="chips">${Array.from({ length: t.positions }, (_, k) => { const p = r.points[k]; return `<button class="chip${p ? ' ok' : ''}${k === i ? ' on' : ''}${p && (p.below || p.clipped) ? ' bad' : ''}" data-pos="${k}" title="${p ? `${f1(p.level_db)} dB${p.below ? ' or less: below the noise' : ''}${p.clipped ? ', overloaded' : ''}. Click to repeat` : 'not measured'}">${Math.round(k * 360 / t.positions * 10) / 10}°</button>`; }).join('')}</div>` : '';
  if (i === null) {
    g.innerHTML = `<h2>${esc(r.name)}</h2><p class="ask">✓ Done. ${t.runs.length < 2 ? 'Now put another antenna in the same place to compare it.' : ''}</p><div class="row"><button class="btn pri huge" data-v="next">Next antenna</button></div>${chips}`;
    return;
  }
  const a = i === 'check' ? 0 : Math.round(i * 360 / t.positions * 10) / 10, turn = t.method === 'turn';
  const ask = i === 'check' ? (turn ? 'Point the front at the transmitter again, as in the first position' : 'Go back with the transmitter to the front of the antenna')
    : a === 0 ? (turn ? 'Point the front of the antenna at the transmitter' : 'Put the transmitter in front of the antenna')
    : turn ? `Turn the antenna to ${a}°` : `Take the transmitter to ${a}°`;
  const why = i === 'check' ? 'It tells whether something changed meanwhile. The result can be used without it.' : a === 0 ? 'An omnidirectional antenna has no front: choose a mark on it.' : `${360 / t.positions}° more to the right (clockwise seen from above)${turn ? ', on the same spot' : `, at the same distance${t.distance_m ? ` (${+t.distance_m.toFixed(1)} m)` : ''}`}`;
  const auto = store.get('auto') === true, dl = store.get('delay') ?? 5;
  g.innerHTML = `<h2>${esc(r.name)} <small>${i === 'check' ? 'final check' : `position ${i + 1} of ${t.positions}`}</small></h2>
    <div class="guide">${compass(r, i)}<div><p class="ask">${ask}</p><p class="muted">${why}. Then step away from the antenna: your body changes the pattern.</p>
    <button class="btn pri huge" id="gGo" data-v="go">Measure</button><div class="lvbar"><i id="gProg"></i></div>
    <div class="row"><label class="inl">Wait <select id="gDelay">${[0, 3, 5, 10, 20].map((s) => opt(s, `${s} s`, s === dl)).join('')}</select> first</label><label class="inl"><input type="checkbox" id="gAuto" ${auto ? 'checked' : ''}> go on by itself</label>${i === 'check' ? '<button class="btn small" data-v="skip">Skip</button>' : ''}</div></div></div>${chips}`;
}

/* ---------------------------------------------------------------- measuring */
let AC = null;
function beep(freq, ms, at = 0) {
  try {
    AC = AC || new AudioContext(); const o = AC.createOscillator(), g = AC.createGain(), t = AC.currentTime + at;
    o.frequency.value = freq; g.gain.setValueAtTime(0.25, t); g.gain.exponentialRampToValueAtTime(0.001, t + ms / 1000);
    o.connect(g).connect(AC.destination); o.start(t); o.stop(t + ms / 1000);
  } catch { /* no sound */ }
}
function stopTimer() { clearTimeout(M.timer); M.timer = null; }
function goLabel() { const b = $('gGo'); if (b) b.textContent = M.busy ? 'Measuring… (cancel)' : M.left > 0 && M.timer ? `${M.left} s… (cancel)` : 'Measure'; }
function begin() {
  stopTimer(); M.left = store.get('delay') ?? 5;
  try { navigator.wakeLock?.request('screen').catch(() => {}); } catch { /* only on https */ }
  const tick = () => {
    if (M.left <= 0) { M.timer = null; return measureNow(); }
    if (M.left <= 3) beep(660, 90);
    M.timer = setTimeout(() => { M.left--; tick(); }, 1000); goLabel();
  };
  tick();
}
async function measureNow() {
  const t = M.test, r = run(), i = nextPos();
  if (!t || !r || i === null || M.busy) return;
  M.busy = true; beep(990, 250); goLabel();
  let ok = false;
  try {
    const n = await api(`api/tests/${t.id}/runs/${r.id}/measure`, { position: i });
    if (M.test && M.test.id === t.id) { M.test = n; M.pos = null; ok = true; if (M.slots[r.id] === undefined) showRun(r.id, true); }
    const p = i === 'check' ? n.runs.find((x) => x.id === r.id).check : n.runs.find((x) => x.id === r.id).points[i];
    beep(1320, 90); beep(1320, 90, 0.15);
    if (p.clipped) { ok = false; toast('Overloaded: this level is too low. Lower the gain in a new test, or move the transmitter away.', true); } else if (p.below) toast('Below the noise: only an upper limit is kept for this position.');
  } catch (e) { beep(220, 500); if (e.message !== 'cancelled') toast(e.message, true); }
  M.busy = false;
  if (!M.test) return;
  renderTest();
  if (ok && store.get('auto') === true && nextPos() !== null) begin();
}

/* ---------------------------------------------------------------- results */
function showRun(id, on) {
  if (!on) { delete M.slots[id]; return; }
  const used = new Set(Object.values(M.slots)), s = [0, 1, 2].find((k) => !used.has(k));
  if (s === undefined) { toast('Three patterns at a time: hide another one first.'); return; }
  M.slots[id] = s;
}
async function simulate(r) {                                  // the pattern of its design, if it came from the designer
  const a = ANTS.find((x) => x.id === r.antenna_id);
  if (!a || !a.design || M.sim[r.id] !== undefined) return;
  M.sim[r.id] = null;
  try {
    const d = await api('api/design', { type: a.design.type, freq_hz: M.test.freq_hz, params: a.design.params }), az = d.pattern.az, st = d.pattern.step;
    const at = (deg) => az[Math.round((((d.peak_az - deg) % 360 + 360) % 360) / st) % az.length];
    M.sim[r.id] = { y: Array.from({ length: 72 }, (_, k) => at(k * 5)), max: Math.max(...az), beam: d.beam_az, fb: d.front_back_db };
    if (M.test) renderResults();
  } catch { /* nothing to compare with */ }
}
function renderResults() {
  const t = M.test, any = t.runs.length > 0; $('tRes').classList.toggle('hidden', !any);
  if (!any) return;
  t.runs.forEach(simulate);
  const abs = t.reference !== null, base = t.runs.find((r) => r.id === t.compared_with);
  $('tTable').innerHTML = `<tr><th></th><th>Antenna</th><th class="n">${abs ? 'Gain' : 'Against ' + esc(base ? base.name : 'the first')}</th><th class="n">Beam (−3 dB)</th><th class="n">Front / back</th><th class="n">Variation</th><th class="n">Repeat</th><th></th></tr>` + t.runs.map((r) => {
    const x = r.results, s = M.slots[r.id], m = M.sim[r.id], c = x.complete && t.positions > 1, sim = (v) => (v == null ? '' : `<div class="muted">sim. ${v}</div>`);
    return `<tr><td><label class="key"><input type="checkbox" data-show="${esc(r.id)}" ${s !== undefined ? 'checked' : ''} ${c ? '' : 'disabled'} aria-label="Show in the chart">${s !== undefined ? `<i style="background:${COLS[s]}"></i>` : ''}</label></td>
      <td>${esc(r.name)}${r.reference_dbi !== null ? ` <span class="tag">${r.id === t.reference ? 'reference' : 'known'} ${f1(r.reference_dbi, 2)} dBi</span>` : ''}${x.complete ? '' : `<div class="muted">${nPts(r)} of ${t.positions} positions</div>`}</td>
      <td class="n"><b>${abs ? (x.gain_dbi == null ? '' : `${f1(x.gain_dbi)} dBi`) : x.relative_db == null ? '' : `${sg(x.relative_db)} dB`}</b>${abs && x.relative_db != null && r.id !== t.reference ? `<div class="muted">${sg(x.relative_db)} dB</div>` : ''}${m && x.complete ? sim(`${f1(m.max)} dBi`) : ''}</td>
      <td class="n">${x.omni ? 'all around' : x.beam_deg ? `${x.beam_deg}°` : c ? '?' : ''}${m && m.beam && c ? sim(`${m.beam}°`) : ''}</td><td class="n">${x.front_back_db == null ? (x.omni ? '–' : '') : `${x.front_back_min ? '> ' : ''}${f1(x.front_back_db, 0)} dB`}${m && m.fb && c ? sim(`${f1(m.fb, 0)} dB`) : ''}</td>
      <td class="n">${x.variation_db == null ? '' : `${f1(x.variation_db)} dB`}</td><td class="n">${x.drift_db == null ? '' : `${sg(x.drift_db)} dB`}</td>
      <td class="n">${r.id !== M.run ? `<button class="btn small" data-run="${esc(r.id)}">${x.complete ? 'Repeat…' : 'Continue'}</button> ` : ''}${x.gain_dbi != null && r.antenna_id && r.id !== t.reference ? `<button class="btn small" data-keep="${esc(r.id)}" title="Writes this gain in My antennas">Keep gain</button> ` : ''}<button class="btn small del" data-rm="${esc(r.id)}" aria-label="Delete ${esc(r.name)}">✕</button></td></tr>`;
  }).join('');
  $('tWarn').innerHTML = t.runs.flatMap((r) => r.results.warnings.map((w) => `<div class="warn">⚠ <b>${esc(r.name)}</b>: ${esc(w)}</div>`)).join('');
  const shown = t.runs.filter((r) => M.slots[r.id] !== undefined && r.results.complete && r.results.curve);
  $('tPolarCard').classList.toggle('hidden', !shown.length);
  if (shown.length) drawPolar(shown, abs);
}
function drawPolar(rs, abs) {
  const t = M.test, own = !M.same, W = 420, H = 390, cx = W / 2, cy = H / 2, RR = 160, depth = 30, ref = t.runs.find((r) => r.id === (t.reference || t.compared_with));
  const shift = (r) => (own ? -Math.max(...r.results.curve) : ref ? (abs ? ref.reference_dbi : 0) - ref.results.main_db : 0);
  const ser = rs.map((r) => ({ r, col: COLS[M.slots[r.id]], y: r.results.curve.map((v) => v + shift(r)), pts: r.results.points.map((p) => ({ ...p, v: p.level_db + shift(r) })) }));
  for (const s of ser) { const m = M.sim[s.r.id]; if (m) s.sim = m.y.map((v) => v - m.max + (own ? 0 : abs ? m.max : Math.max(...s.y))); }
  const top = Math.ceil(Math.max(...ser.flatMap((s) => s.y.concat(s.sim || []))) / 5 - 0.01) * 5, rad = (v) => Math.max(0, (v - top + depth) / depth) * RR, xy = (d, q) => [cx + q * Math.sin(d * Math.PI / 180), cy - q * Math.cos(d * Math.PI / 180)];
  const path = (y) => y.map((v, k) => { const [a, b] = xy(k * 5, rad(v)); return `${k ? 'L' : 'M'}${a.toFixed(1)} ${b.toFixed(1)}`; }).join('') + 'Z', unit = own || !abs ? 'dB' : 'dBi';
  let h = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Measured patterns, seen from above">`;
  for (let v = top; v > top - depth; v -= 5) h += `<circle class="gl" cx="${cx}" cy="${cy}" r="${rad(v)}"/>`;
  for (let a = 0; a < 360; a += 30) { const [x, y] = xy(a, RR), [u, w] = xy(a, RR + 17); h += `<line class="${a % 90 ? 'gl' : 'axis'}" x1="${cx}" y1="${cy}" x2="${x}" y2="${y}"/><text x="${u}" y="${w + 4}" text-anchor="middle">${a}°</text>`; }
  for (const s of ser) if (s.sim) h += `<path d="${path(s.sim)}" fill="none" stroke="${s.col}" stroke-width="1.5" stroke-dasharray="5 5" opacity=".75"/>`;
  for (const s of ser) h += `<path d="${path(s.y)}" fill="none" stroke="${s.col}" stroke-width="2" stroke-linejoin="round"/>` + s.pts.map((p) => { const [x, y] = xy(p.angle, rad(p.v)); return `<circle cx="${x}" cy="${y}" r="4.5" fill="${p.below ? 'var(--plot)' : s.col}" stroke="${p.below ? s.col : 'var(--plot)'}" stroke-width="2"/>`; }).join('');
  for (let v = top; v > top - depth; v -= 10) { const [x, y] = xy(15, rad(v)); h += `<text class="lbl" x="${x + 2}" y="${y - 2}">${String(v).replace('-', '−')}${v === top ? ' ' + unit : ''}</text>`; }
  $('tPolar').innerHTML = h + '<g class="hv"></g></svg>';
  const below = ser.some((s) => s.pts.some((p) => p.below));
  $('tLegend').innerHTML = ser.map((s) => `<span><i style="border-color:${s.col}"></i>${esc(s.r.name)}</span>`).join('') + (ser.some((s) => s.sim) ? '<span><i style="border-top-style:dashed"></i>simulated design</span>' : '') + (below ? '<span>○ below the noise: that level or less</span>' : '');
  const svg = $('tPolar').firstChild, hv = svg.querySelector('.hv');
  svg.onpointermove = (e) => {
    const q = svg.getBoundingClientRect(), x = (e.clientX - q.left) / q.width * W - cx, y = cy - (e.clientY - q.top) / q.height * H;
    if (Math.hypot(x, y) > RR + 25) { hv.innerHTML = ''; return tipOff(); }
    const k = Math.round(((Math.atan2(x, y) * 180 / Math.PI + 360) % 360) / 5) % 72, [ex, ey] = xy(k * 5, RR);
    hv.innerHTML = `<line class="cur" x1="${cx}" y1="${cy}" x2="${ex}" y2="${ey}"/>`;
    tipAt(e, [`${k * 5}° from the front`, ...ser.flatMap((s) => [`${s.r.name}: ${f1(s.y[k])} ${unit}`].concat(s.sim ? [`   simulated: ${s.sim[k] < -40 ? 'below −40' : f1(s.sim[k])} ${unit}`] : []))].join('\n'));
  };
  svg.onpointerleave = () => { hv.innerHTML = ''; tipOff(); };
}

/* ---------------------------------------------------------------- events */
const put = async (path, body, method) => { try { M.test = await api(path, body, method); renderTest(); return true; } catch (e) { toast(e.message, true); renderTest(); return false; } };
$('tView').addEventListener('click', async (e) => {
  const b = e.target.closest('button'), t = M.test;
  if (e.target.id === 'lvSpec' && M.axis && !t.locked) {
    const q = e.target.getBoundingClientRect(), f = M.axis.f0 + ((e.clientX - q.left) / q.width - 0.5) * M.axis.fs;
    return put('api/tests/' + t.id, { freq_hz: Math.round(f / 500) * 500 }, 'PUT');
  }
  if (!b || !t) return;
  const v = b.dataset.v;
  if (b.dataset.pos !== undefined && !M.busy) { stopTimer(); M.pos = +b.dataset.pos; renderGuide(); }
  if (b.dataset.run) { if (M.busy) return; stopTimer(); M.run = b.dataset.run; M.pos = null; renderTest(); }
  if (b.dataset.rm && !M.busy && confirm(`Delete the measurements of ${t.runs.find((r) => r.id === b.dataset.rm).name}?`)) { stopTimer(); delete M.slots[b.dataset.rm]; if (M.run === b.dataset.rm) M.run = null; put(`api/tests/${t.id}/runs/${b.dataset.rm}`, undefined, 'DELETE'); }
  if (b.dataset.keep) {
    const r = t.runs.find((x) => x.id === b.dataset.keep);
    try { await api('api/antennas/' + r.antenna_id, { gain_dbi: r.results.gain_dbi }, 'PUT'); await loadAnts(); toast(`Gain of ${r.name} saved: ${f1(r.results.gain_dbi)} dBi.`); } catch (x) { toast(x.message, true); }
  }
  if (v === 'back') { if (M.busy) await api('api/tests/cancel', {}).catch(() => {}); await leaveTest(); showTests(); }
  if (v === 'set') settingsForm(t);
  if (v === 'again') { try { await api(`api/tests/${t.id}/open`, {}); connect(); } catch (x) { toast(x.message, true); } }
  if (v === 'auto') { if (await put(`api/tests/${t.id}/autogain`, {})) toast(`Gain: ${M.test.gain} dB. Press again if the level was far off.`); }
  if (v === 'next' || v === 'nope') { M.pos = null; M.run = v === 'next' ? null : t.runs[t.runs.length - 1].id; renderGuide(); renderResults(); }
  if (v === 'skip') { stopTimer(); run().skipCheck = true; renderGuide(); }
  if (v === 'go') { if (M.busy) api('api/tests/cancel', {}).catch(() => {}); else if (M.timer) { stopTimer(); goLabel(); } else begin(); }
});
$('tView').addEventListener('change', async (e) => {
  const t = M.test, x = e.target;
  if (x.id === 'gDelay') store.set('delay', +x.value);
  if (x.id === 'gAuto') store.set('auto', x.checked);
  if (x.id === 'lvGain' && x.value !== '') put('api/tests/' + t.id, { gain: x.valueAsNumber }, 'PUT');
  if (x.id === 'lvRx') { try { await api('../api/apps/antennas/device', { device: x.value }); } catch (er) { toast(er.message, true); } }
  if (x.dataset.show) { showRun(x.dataset.show, x.checked); renderResults(); }
  if (x.name === 'aid') { const f = $('gAdd').elements, a = ANTS.find((y) => y.id === x.value); if (a) { f.name.value = a.name; f.ref.checked = false; } }
});
$('tView').addEventListener('submit', async (e) => {
  e.preventDefault();
  const f = e.target.elements;
  try {
    const d = await api(`api/tests/${M.test.id}/runs`, { name: f.name.value, antenna_id: f.aid.value || null, reference_dbi: f.ref.checked && f.dbi.value !== '' ? f.dbi.valueAsNumber : null });
    M.test = d.test; M.run = d.run; M.pos = null; showRunQuiet(d.run); renderTest();
  } catch (x) { toast(x.message, true); }
});
function showRunQuiet(id) { if (Object.keys(M.slots).length < 3) showRun(id, true); }
$('tScale').onchange = () => { M.same = $('tScale').value === 'same'; renderResults(); };
