/* Scanner UI: live state over a websocket, log over the REST API. Plain JS, no libraries. */
'use strict';
const $ = (id) => document.getElementById(id);
const TOKEN = new URLSearchParams(location.search).get('token');
const tokq = TOKEN ? '?token=' + encodeURIComponent(TOKEN) : '';
const S = {cfg: null, presets: [], estimate: null, state: null, ws: null, feed: [], rows: new Map(), page: 0, per: 50, total: 0, spec: null, audio: null, nextT: 0,
           openId: null, audioEl: null, bands: [], editing: false, logDirty: false};
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const mhz = (hz) => (hz / 1e6).toFixed(4);
const api = async (path, opt) => {
  const r = await fetch('api/' + path + (TOKEN && !path.includes('?') ? tokq : (TOKEN ? '&token=' + encodeURIComponent(TOKEN) : '')), opt);
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || r.statusText);
  return j;
};
const post = (p, body) => api(p, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body || {})});
const fmtDur = (s) => s >= 60 ? Math.floor(s / 60) + 'm ' + Math.round(s % 60) + 's' : s.toFixed(1) + ' s';
const pad2 = (n) => String(n).padStart(2, '0');
let bannerTimer = null;
function banner(msg, ms) {
  const b = $('banner'); b.textContent = msg || ''; b.classList.toggle('hidden', !msg);
  clearTimeout(bannerTimer); if (msg && ms) bannerTimer = setTimeout(() => banner(''), ms);
}
const presetById = (id) => S.presets.find((p) => p.id === id);
const bandName = (id) => id === 'tetra' ? 'TETRA' : id === 'dmr' ? 'DMR' : id === 'custom' ? 'Custom' : (presetById(id) || {}).short || id || '';
const bandOf = (r) => (r.extra || {}).band || (r.source === 'tetra' ? 'tetra' : '');

/* ---------------------------------------------------------------- websocket */
function connect() {
  const u = new URL('ws' + tokq, location.href);
  u.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
  const ws = S.ws = new WebSocket(u);
  ws.binaryType = 'arraybuffer';
  ws.onopen = () => $('dot').classList.add('on');
  ws.onclose = () => { $('dot').classList.remove('on'); setTimeout(connect, 2000); };
  ws.onmessage = (e) => {
    if (typeof e.data !== 'string') {
      const dv = new DataView(e.data), t = dv.getUint8(0);
      if (t === 83) onSpectrum(dv, e.data); else if (t === 65) onAudio(dv, e.data);
      return;
    }
    const m = JSON.parse(e.data);
    if (m.type === 'state') onState(m);
    else if (m.type === 'config') onConfig(m);
    else if (m.type === 'tx_end') addFeed(m.row, true);
    else if (m.type === 'row') updateRow(m.row);
    else if (m.type === 'error') banner(m.message, 6000);
  };
}
const send = (o) => S.ws && S.ws.readyState === 1 && S.ws.send(JSON.stringify(o));
function onConfig(m) {
  S.cfg = m.config; S.presets = m.presets; S.estimate = m.estimate;
  $('demoTag').classList.toggle('hidden', !m.demo);
  renderBands(); renderStatus(); fillSettings();
}

/* ---------------------------------------------------------------- quick scan bands */
const customCount = () => S.cfg ? S.cfg.ranges.length + S.cfg.channels.length : 0;
function activeNames() {
  const on = (S.cfg && S.cfg.presets) || {};
  const n = S.presets.filter((p) => on[p.id]).map((p) => p.short);
  if (customCount()) n.push('custom');
  return n;
}
function renderBands() {
  if (!S.cfg) return;
  const on = S.cfg.presets || {};
  let h = S.presets.map((p) => {
    const slow = p.cycle_s > 4;
    return `<button class="band${on[p.id] ? ' on' : ''}${slow ? ' slow' : ''}" data-band="${esc(p.id)}" aria-pressed="${!!on[p.id]}" ` +
      `title="${esc(p.label)}: ${p.count} channels, ${p.mode.toUpperCase()}, ${mhz(p.start_hz)}–${mhz(p.stop_hz)} MHz. ${esc(p.note)}. One pass on its own: about ${p.cycle_s} s">` +
      `${esc(p.short)} <i>${p.count}</i></button>`;
  }).join('');
  const cc = customCount();
  h += `<button class="band add${cc ? ' custom' : ''}" data-go="settings" title="Add your own frequencies and ranges">${cc ? `Custom <i>${cc}</i>` : '＋ Custom'}</button>`;
  $('bands').innerHTML = h;
  const e = S.estimate, names = activeNames();
  $('bandsInfo').textContent = !names.length ? 'Nothing selected: pick a band above to start scanning.' :
    (e ? `${e.channels} channels in ${e.windows} tuner window${e.windows === 1 ? '' : 's'} · about ${e.cycle_s} s per cycle` +
      (e.cycle_s > 10 ? ' — slow: short calls may be missed; switch off what you do not need' : '') : '');
}
async function toggleBand(id) {
  const p = {...(S.cfg.presets || {})};
  if (p[id]) delete p[id]; else {
    p[id] = true;
    if (id === 'cb_am') delete p.cb_fm; else if (id === 'cb_fm') delete p.cb_am;        // the same 40 channels: one mode at a time
  }
  const old = S.cfg.presets;
  S.cfg.presets = p; renderBands();                                                      // instant feedback
  try {
    const j = await post('config', {presets: p});
    S.cfg = j.config; S.estimate = j.estimate; S.presets = j.presets || S.presets;
    renderBands(); renderStatus();
    if (!(S.state && S.state.running) && activeNames().length) await api('start', {method: 'POST'});
  } catch (e) { S.cfg.presets = old; renderBands(); banner(e.message, 5000); }
}
$('bands').onclick = (e) => {
  const b = e.target.closest('button');
  if (!b) return;
  if (b.dataset.go) selectTab(b.dataset.go); else if (b.dataset.band) toggleBand(b.dataset.band);
};

/* ---------------------------------------------------------------- state */
function onState(m) {
  S.state = m;
  const e = m.engine;
  banner(m.error && !m.running ? m.error + (m.user_stopped ? '' : ' - is another application using the receiver?') : (e && e.error) || '');
  const run = $('btnRun');
  run.textContent = m.running ? 'Stop' : 'Start';
  run.classList.toggle('stop', !!m.running);
  const paused = !!(e && e.paused), ss = e ? e.sessions : [];
  $('btnHold').disabled = !m.running; $('btnHold').textContent = paused ? 'Resume' : 'Hold';
  $('btnSkip').disabled = !ss.length; $('btnLock').disabled = !ss.length && !(e && e.scan && e.scan.center_hz);
  if (e) {
    const rx = e.units.map((u) => `${u.slot}${u.busy ? ' (busy)' : ''}${u.dead ? ' (lost)' : ''}`).join(' · ');
    $('rxChip').textContent = e.units.length + (e.units.length === 1 ? ' receiver' : ' receivers');
    $('rxChip').title = rx + '\n' + e.units.map((u) => `${u.slot}: ${u.retunes} retunes, ${u.overruns} overruns`).join('\n');
  } else { $('rxChip').textContent = m.running ? '…' : (m.free_receivers === 0 ? 'no free receiver' : 'stopped'); $('rxChip').title = ''; }
  renderStt(m.stt);
  renderStatus(); renderNow(m);
}
function renderStt(t) {
  const pr = t.progress || {};
  const text = {ready: 'ready', loading: 'loading…', downloading: 'downloading…', installing: 'installing…', offline: 'offline', error: 'problem', idle: 'ready',
                disabled: 'off'}[t.state] || t.state;
  const dl = t.state === 'downloading' && pr.total > 0;
  const chip = $('sttChip');
  chip.textContent = `Whisper ${t.model || ''} · ${dl ? Math.round(100 * pr.done / pr.total) + '%' : text}` + (t.queued ? ` · ${t.queued} queued` : '');
  chip.className = 'pill' + (t.state === 'offline' || t.state === 'error' ? ' bad' : t.state === 'ready' ? ' ok' : dl ? ' warn' : '');
  chip.title = (t.last_error || pr.message || 'Speech to text') + (t.rtf != null ? `\n${t.rtf}× real time` : '') + (t.dropped ? `\n${t.dropped} skipped (queue full)` : '');
  const help = $('sttHelp'), bar = $('sttBar');
  bar.hidden = !dl;
  if (dl) $('sttBarFill').style.width = `${Math.min(100, 100 * pr.done / pr.total).toFixed(1)}%`;
  help.innerHTML = (dl ? `Downloading ${esc(pr.file)}: ${(pr.done / 1e6).toFixed(0)} / ${(pr.total / 1e6).toFixed(0)} MB` + (pr.speed ? ` (${(pr.speed / 1e6).toFixed(1)} MB/s)` : '') : esc(pr.message || '')) +
    (t.state === 'offline' || t.state === 'error' ? '<br><b>' + esc(t.last_error || pr.message) + '</b>' : '') + `<br>Models are stored in <code>${esc(t.models_dir || '')}</code>`;
  const sel = $('stt_model');
  if (!sel.options.length && t.models) {
    for (const mo of t.models) sel.add(new Option(`${mo.id} (~${mo.download_mb} MB)`, mo.id));
    sel.dataset.info = JSON.stringify(t.models);
    if (sel.dataset.want) sttSetModel(sel.dataset.want);
  }
  sttModelNote();
}
function sttModelNote() {
  const sel = $('stt_model'), note = $('sttModelNote');
  if (!sel.dataset.info) return;
  const mo = JSON.parse(sel.dataset.info).find((x) => x.id === sel.value);
  note.textContent = mo ? `${mo.note}. Downloaded automatically on first use (~${mo.download_mb} MB).` : '';
}
function sttSetModel(v) {
  const sel = $('stt_model');
  sel.dataset.want = v;
  if (!sel.options.length) return;
  if (![...sel.options].some((o) => o.value === v)) sel.add(new Option(v, v));
  sel.value = v; sttModelNote();
}
$('stt_model').addEventListener('change', sttModelNote);
$('sttChip').onclick = () => { selectTab('settings'); $('advanced').open = true; };

function curSession() { const e = S.state && S.state.engine; return e && e.sessions.length ? e.sessions[e.sessions.length - 1] : null; }
function renderStatus() {
  const st = S.state, el = $('status');
  el.classList.remove('live');
  if (!st) { el.textContent = 'Connecting…'; return; }
  const e = st.engine, s = curSession();
  if (!st.running || !e) {
    el.innerHTML = st.error ? esc(st.error) : st.user_stopped ? 'Stopped. Pick the bands you want and press <b>Start</b>.' : 'Waiting for a receiver…';
    return;
  }
  if (s) { el.classList.add('live'); el.innerHTML = `Listening on <b>${mhz(s.freq_hz)} MHz</b>${s.label ? ' · ' + esc(s.label) : ''} · ${esc(s.mode.toUpperCase())}`; return; }
  const names = activeNames(), est = S.estimate;
  if (e.paused) { el.innerHTML = `On hold at <b>${e.scan.center_hz ? mhz(e.scan.center_hz) + ' MHz' : '–'}</b> · press Resume to carry on`; return; }
  if (!names.length) { el.textContent = 'Nothing to scan: pick a band below.'; return; }
  el.innerHTML = e.mode === 'discover' ? 'Discovery sweep of your custom ranges' :
    `Scanning <b>${esc(names.slice(0, 4).join(' + '))}${names.length > 4 ? ` + ${names.length - 4} more` : ''}</b>` +
    (est ? ` · ${est.channels} channels · ${est.cycle_s} s per cycle` : '');
}
function renderNow(m) {
  const e = m.engine, ss = e ? e.sessions : [], big = $('bigFreq');
  const state = $('nowState');
  if (!m.running || !e) {
    big.textContent = '–'; big.classList.remove('listen'); $('nowLabel').innerHTML = '&nbsp;'; $('nowMeta').innerHTML = '&nbsp;'; $('nowMeter').style.width = '0';
    state.textContent = m.user_stopped ? 'stopped' : ''; state.className = 'nowstate'; return;
  }
  if (ss.length) {
    const s = ss[ss.length - 1];
    big.textContent = mhz(s.freq_hz) + ' MHz'; big.classList.add('listen');
    state.textContent = s.state === 'hang' ? '● hang' : '● recording'; state.className = 'nowstate ' + (s.state === 'hang' ? 'hang' : 'rec');
    $('nowLabel').textContent = s.label || s.mode.toUpperCase();
    $('nowMeta').textContent = `${s.mode.toUpperCase()} · ${fmtDur(s.elapsed)} · level ${s.level_db ?? '–'} dB · SNR ${s.snr_db} dB` + (ss.length > 1 ? ` · +${ss.length - 1} more` : '') + (s.priority ? ' · priority' : '');
    $('nowMeter').style.width = Math.max(0, Math.min(100, (s.snr_db || 0) * 3)) + '%';
  } else {
    const c = e.scan.center_hz;
    big.textContent = c ? mhz(c) + ' MHz' : '–'; big.classList.remove('listen');
    state.textContent = e.paused ? 'on hold' : 'scanning'; state.className = 'nowstate';
    $('nowLabel').textContent = e.paused ? 'On hold' : 'Waiting for a transmission…';
    $('nowMeta').textContent = e.mode === 'discover' ? 'discovery sweep' : `window ${e.scan.window + 1}/${e.scan.windows} · ${e.counters.tx} recorded · ${e.counters.hits} hits · ${e.counters.discarded} discarded`;
    $('nowMeter').style.width = Math.max(0, Math.min(100, (e.scan.snr_max || 0) * 3)) + '%';
  }
  renderLock(e);
}
$('btnRun').onclick = async () => { const r = S.state && S.state.running; await api(r ? 'stop' : 'start', {method: 'POST'}).catch((x) => banner(x.message, 6000)); };
$('btnHold').onclick = () => send({type: S.state && S.state.engine && S.state.engine.paused ? 'resume' : 'pause'});
$('btnSkip').onclick = () => send({type: 'skip'});
$('btnLock').onclick = () => {
  const s = curSession(), e = S.state && S.state.engine, f = s ? s.freq_hz : (e && e.scan.center_hz);
  if (!f) return;
  if (confirm(`Never stop on ${mhz(f)} MHz again?`)) { send({type: 'lockout', freq_hz: f, on: true}); if (s) send({type: 'skip'}); }
};

/* ---------------------------------------------------------------- spectrum */
function onSpectrum(dv, buf) {
  const center = dv.getFloat64(1, true), bin = dv.getFloat64(9, true), n = dv.getUint32(17, true);
  S.spec = {center, bin, n, v: new Uint8Array(buf, 21, n)};
  drawSpec();
}
function drawSpec() {
  const sp = S.spec, cv = $('spec');
  if (!sp) return;
  const ctx = cv.getContext('2d'), W = cv.width, H = cv.height;
  ctx.fillStyle = '#090c10'; ctx.fillRect(0, 0, W, H);
  const lo = sp.center - sp.bin * sp.n / 2, hi = sp.center + sp.bin * sp.n / 2;
  $('specLo').textContent = mhz(lo); $('specMid').textContent = mhz(sp.center) + ' MHz'; $('specHi').textContent = mhz(hi);
  ctx.strokeStyle = '#1b2430'; ctx.lineWidth = 1;
  for (let i = 1; i < 4; i++) { const y = H * i / 4; ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(W, y); ctx.stroke(); }
  const e = S.state && S.state.engine;
  for (const s of (e ? e.sessions : [])) { const x = (s.freq_hz - lo) / (hi - lo) * W; ctx.fillStyle = '#3ddc9755'; ctx.fillRect(x - 3, 0, 6, H); }
  ctx.beginPath();
  for (let i = 0; i < sp.n; i++) {
    const x = i / (sp.n - 1) * W, y = H - Math.max(0, Math.min(1, (sp.v[i] * 0.5 - 130 + 120) / 100)) * H;
    i ? ctx.lineTo(x, y) : ctx.moveTo(x, y);
  }
  ctx.strokeStyle = '#4cc2ff'; ctx.lineWidth = 1.2; ctx.stroke();
}

/* ---------------------------------------------------------------- live audio */
function onAudio(dv, buf) {
  if (!$('monitor').checked) return;
  if (!S.audio) S.audio = new (window.AudioContext || window.webkitAudioContext)();
  const a = S.audio;
  if (a.state === 'suspended') a.resume();
  const rate = dv.getUint32(1, true), n = (buf.byteLength - 6) >> 1;
  if (!n) return;
  const pcm = new Int16Array(buf.slice(6, 6 + n * 2));
  const ab = a.createBuffer(1, n, rate), d = ab.getChannelData(0);
  for (let i = 0; i < n; i++) d[i] = pcm[i] / 32768;
  const src = a.createBufferSource(); src.buffer = ab; src.connect(a.destination);
  const t = Math.max(a.currentTime + 0.08, S.nextT); src.start(t); S.nextT = t + ab.duration;
}
$('monitor').onchange = () => { send({type: 'monitor', on: $('monitor').checked}); if ($('monitor').checked && S.audio) S.audio.resume(); S.nextT = 0; };

/* ---------------------------------------------------------------- transmissions (feed and log share the renderer) */
function badges(r) {
  const m = {pending: ['transcribing…', 'warn'], filtered: ['filtered', 'warn'], no_speech: ['no speech', ''], unavailable: ['waiting for model', 'warn'],
             dropped: ['skipped (busy)', 'warn'], error: ['error', 'bad']}[r.stt_status];
  let h = m ? `<span class="badge ${m[1]}" title="${esc(r.stt_reason)}">${m[0]}</span>` : '';
  if (r.confidence != null && r.text) h += `<span class="badge ${r.confidence < 0.5 ? 'warn' : ''}" title="mean token probability">${(r.confidence * 100).toFixed(0)}%</span>`;
  return h;
}
function rowDate(t) {
  const d = new Date(t * 1000), n = new Date();
  return d.toDateString() === n.toDateString() ? 'today' : `${d.getDate()} ${d.toLocaleString('en', {month: 'short'})}`;
}
function rowHtml(r) {
  const band = bandOf(r), d = new Date(r.t_start * 1000);
  const title = r.label || bandName(band) || r.mode.toUpperCase();
  const sub = [bandName(band) !== title ? bandName(band) : '', r.ctcss_hz ? 'CTCSS ' + r.ctcss_hz + ' Hz' : ''].filter(Boolean).join(' · ');
  const txt = r.text ? esc(r.text) : (r.stt_status === 'pending' ? 'transcribing…' : esc(r.stt_reason || '(no text)'));
  return `<div class="tx${S.openId === r.id ? ' open' : ''}" data-id="${r.id}" tabindex="0">` +
    `<div class="when">${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}<small>${rowDate(r.t_start)}</small></div>` +
    `<div class="who"><b>${esc(title)}</b>${sub ? `<small>${esc(sub)}</small>` : ''}</div>` +
    `<div class="fq">${r.freq_hz ? mhz(r.freq_hz) : '–'}<small>${esc(r.mode.toUpperCase())} · ${fmtDur(r.duration_s)}${r.snr_db != null ? ' · ' + r.snr_db + ' dB' : ''}</small></div>` +
    `<div class="txt${r.text ? '' : ' empty'}">${txt}${badges(r)}</div>` +
    `<div class="act">${r.path ? '<button class="btn small" data-act="play" title="Play (or click the row)">▶</button>' : ''}` +
    `${r.source === 'scan' ? '<button class="btn small" data-act="lock" title="Never stop on this frequency">🔒</button>' : ''}` +
    `<button class="btn small" data-act="retry" title="Transcribe again">↻</button><button class="btn small bad" data-act="del" title="Delete">✕</button></div></div>`;
}
function playerEl() {
  if (!S.audioEl) {
    const a = document.createElement('audio'); a.controls = true; a.preload = 'none'; S.audioEl = a;
    a.onended = () => { S.openId = null; a.remove(); document.querySelectorAll('.tx.open').forEach((x) => x.classList.remove('open')); };
  }
  return S.audioEl;
}
function attachPlayer(container) {                                      // one <audio> element survives the re-renders
  const a = S.audioEl;
  if (!a || S.openId == null) return;
  const row = container.querySelector(`.tx[data-id="${S.openId}"]`);
  if (row) { row.classList.add('open'); row.appendChild(a); }
}
function openRow(id, forcePlay) {
  const r = S.rows.get(id);
  if (!r || !r.path) return;
  const a = playerEl();
  if (S.openId === id && !forcePlay) { if (a.paused) a.play().catch(() => {}); else { a.pause(); a.remove(); S.openId = null; document.querySelectorAll('.tx.open').forEach((x) => x.classList.remove('open')); } return; }
  S.openId = id; a.src = `api/audio/${id}.wav${tokq}`;
  document.querySelectorAll('.tx.open').forEach((x) => x.classList.remove('open'));
  const visible = [...document.querySelectorAll(`.tx[data-id="${id}"]`)].find((x) => x.offsetParent !== null);
  if (visible) { visible.classList.add('open'); visible.appendChild(a); }
  a.play().catch(() => {});
}
function feedMatch(r) {
  const hideEmpty = $('feedHideEmpty').checked;
  if (hideEmpty && (r.stt_status === 'no_speech' || r.stt_status === 'filtered')) return false;
  const t = +($('stt_min_conf').value || 0);
  if (hideEmpty && t > 0 && r.text && r.confidence != null && r.confidence < t) return false;
  const b = $('feedBand').value;
  if (b && bandOf(r) !== b) return false;
  const norm = (s) => s.toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, '');
  const q = norm($('feedQ').value.trim());
  if (q) { const h = norm((r.text || '') + ' ' + (r.label || '')); if (!q.split(/\s+/).every((w) => h.includes(w))) return false; }
  return true;
}
function renderFeed(newId) {
  const rows = S.feed.filter(feedMatch);
  $('feed').innerHTML = rows.map(rowHtml).join('');
  $('feedEmpty').classList.toggle('hidden', rows.length > 0);
  $('feedEmpty').textContent = S.feed.length ? 'No transmission matches the filters.' : 'Nothing recorded yet. The scanner stops on every transmission it finds, records it and writes down what was said.';
  attachPlayer($('feed'));
  if (newId) { const el = $('feed').querySelector(`[data-id="${newId}"]`); if (el) el.classList.add('new'); }
  fillBandSelects();
}
function fillBandSelects() {
  const ids = [...new Set(S.feed.map(bandOf).filter(Boolean).concat(S.bands.map((b) => b.value)))];
  const opts = ids.map((id) => `<option value="${esc(id)}">${esc(bandName(id))}</option>`).join('');
  for (const sel of [$('feedBand'), $('logBand')]) {
    if (sel.dataset.sig !== opts) { const cur = sel.value; sel.innerHTML = '<option value="">All bands</option>' + opts; sel.dataset.sig = opts; sel.value = cur; }
  }
}
function addFeed(r, fresh) {
  S.rows.set(r.id, r);
  if (!S.feed.find((x) => x.id === r.id)) { S.feed.unshift(r); S.feed.length = Math.min(S.feed.length, 100); }
  renderFeed(fresh ? r.id : null);
  if (fresh && $('feedAuto').checked && r.path && feedMatch(r) && (!S.audioEl || S.audioEl.paused)) openRow(r.id, true);
  if (!$('tab-log').classList.contains('hidden') && S.page === 0 && !S.logDirty) loadLog();
}
function updateRow(r) {
  S.rows.set(r.id, r);
  const i = S.feed.findIndex((x) => x.id === r.id);
  if (i >= 0) S.feed[i] = r;
  else if (r.source === 'tetra' || r.source === 'dmr') { S.feed.push(r); S.feed.sort((a, b) => b.t_start - a.t_start); S.feed.length = Math.min(S.feed.length, 100); }   // TETRA rows are created by the TETRA tab
  if (i >= 0 || r.source === 'tetra' || r.source === 'dmr') renderFeed();
  document.querySelectorAll(`#logRows [data-id="${r.id}"]`).forEach((el) => { const t = document.createElement('div'); t.innerHTML = rowHtml(r); el.replaceWith(t.firstChild); });
  attachPlayer($('logRows'));
}
async function rowAction(e) {
  const tx = e.target.closest('.tx');
  if (!tx || e.target.closest('audio')) return;
  const id = +tx.dataset.id, b = e.target.closest('button[data-act]');
  if (!b || b.dataset.act === 'play') { openRow(id); return; }
  if (b.dataset.act === 'del') {
    if (!confirm('Delete this transmission and its audio?')) return;
    await api('log/' + id, {method: 'DELETE'}).catch((x) => banner(x.message, 5000));
    S.feed = S.feed.filter((r) => r.id !== id);
    if (S.openId === id) { S.openId = null; playerEl().pause(); playerEl().remove(); }
    renderFeed(); loadLog();
  } else if (b.dataset.act === 'retry') await post('transcribe', {ids: [id]}).catch((x) => banner(x.message, 5000));
  else if (b.dataset.act === 'lock') {
    const r = S.rows.get(id);
    if (r && confirm(`Never stop on ${mhz(r.freq_hz)} MHz again?`)) { send({type: 'lockout', freq_hz: r.freq_hz, on: true}); banner(`${mhz(r.freq_hz)} MHz locked out`, 3000); }
  }
}
$('feed').onclick = rowAction; $('logRows').onclick = rowAction;
document.addEventListener('keydown', (e) => {
  if ((e.key === 'Enter' || e.key === ' ') && e.target.classList && e.target.classList.contains('tx')) { e.preventDefault(); openRow(+e.target.dataset.id); }
});
for (const id of ['feedHideEmpty', 'feedBand']) $(id).onchange = () => renderFeed();
$('feedQ').oninput = () => renderFeed();

/* ---------------------------------------------------------------- log */
function filters() {
  const f = new FormData($('filt')), q = new URLSearchParams();
  for (const [k, v] of f.entries()) { if (v !== '' && v !== 'on') q.set(k, v); }
  if ($('filt').with_text.checked) q.set('with_text', '1');
  return q;
}
async function loadLog() {
  const q = filters(); q.set('limit', S.per); q.set('offset', S.page * S.per);
  const j = await api('log?' + q.toString()).catch((x) => (banner(x.message, 5000), null));
  if (!j) return;
  S.total = j.total; S.bands = j.bands || [];
  j.rows.forEach((r) => S.rows.set(r.id, r));
  $('logRows').innerHTML = j.rows.map(rowHtml).join('') || '<div class="empty">No recordings match.</div>';
  attachPlayer($('logRows'));
  $('logCount').textContent = `${j.total} transmissions · page ${S.page + 1}/${Math.max(1, Math.ceil(j.total / S.per))}`;
  $('prev').disabled = S.page === 0; $('next').disabled = (S.page + 1) * S.per >= j.total;
  const eq = filters(); const tq = TOKEN ? '&token=' + encodeURIComponent(TOKEN) : '';
  $('expCsv').href = 'api/export.csv?' + eq.toString() + tq; $('expJson').href = 'api/export.json?' + eq.toString() + tq;
  fillBandSelects();
}
$('filt').onsubmit = (e) => { e.preventDefault(); S.page = 0; S.logDirty = false; loadLog(); };
$('filt').oninput = () => { S.logDirty = true; };
$('logBand').onchange = () => { S.page = 0; S.logDirty = false; loadLog(); };
$('filtClear').onclick = () => { $('filt').reset(); S.page = 0; S.logDirty = false; loadLog(); };
$('prev').onclick = () => { S.page = Math.max(0, S.page - 1); loadLog(); };
$('next').onclick = () => { S.page++; loadLog(); };
$('filtDelete').onclick = async () => {
  const flt = Object.fromEntries(filters().entries()); delete flt.with_text;
  if (!Object.keys(flt).length) { alert('Set a search text, band or day first (deleting everything is not offered here).'); return; }
  if (!confirm(`Delete ${S.total} transmissions and their audio files?`)) return;
  const r = await post('log/delete', {filter: flt}).catch((x) => (banner(x.message, 5000), null));
  if (r) { S.feed = []; renderFeed(); loadLog(); }
};
$('btnRetry').onclick = async () => { const r = await post('transcribe', {pending: true}).catch((x) => (banner(x.message, 5000), null)); if (r) banner(r.queued + ' queued', 2500); };

/* ---------------------------------------------------------------- tabs */
function selectTab(name) {
  document.querySelectorAll('.tab').forEach((x) => x.classList.toggle('sel', x.dataset.tab === name));
  document.querySelectorAll('.tabp').forEach((p) => p.classList.toggle('hidden', p.id !== 'tab-' + name));
  if (name === 'log') loadLog(); else if (name === 'settings') { S.editing = false; fillSettings(); }
  history.replaceState(null, '', name === 'scan' ? location.pathname + location.search : '#' + name);
}
document.querySelectorAll('.tab').forEach((b) => b.onclick = () => selectTab(b.dataset.tab));

/* ---------------------------------------------------------------- settings: custom entries + advanced */
const fld = {};
['scan_mode', 'allow_wfm', 'open_db', 'close_db', 'drop_db', 'hang_s', 'min_tx_s', 'max_tx_s', 'priority_period_s', 'temp_lockout_s', 'ctcss', 'sample_rate', 'max_extra', 'gain',
 'keep_running', 'wav_rate'].forEach((k) => fld[k] = $(k));
const MODES = ['nfm', 'am', 'wfm', 'usb', 'lsb'];
const DEF_BW = {nfm: 12.5, am: 10, wfm: 200, usb: 2.4, lsb: 2.4};
function entryRow(e) {
  const m = MODES.map((x) => `<option${e.mode === x ? ' selected' : ''}>${x}</option>`).join('');
  const single = e.stop_hz == null || e.stop_hz === e.start_hz;
  return `<tr><td><input type="text" data-k="label" value="${esc(e.label)}" placeholder="name"></td>` +
    `<td><input type="text" class="mhz" data-k="start_hz" value="${e.start_hz ? mhz(e.start_hz) : ''}" inputmode="decimal" placeholder="MHz"></td>` +
    `<td><input type="text" class="mhz" data-k="stop_hz" value="${single ? '' : mhz(e.stop_hz)}" inputmode="decimal" placeholder="single"></td>` +
    `<td><input type="number" data-k="step_hz" value="${e.step_hz / 1000}" step="0.5"${single ? ' disabled' : ''}></td>` +
    `<td><select data-k="mode">${m}</select></td><td><input type="number" data-k="bw_hz" value="${e.bw_hz / 1000}" step="0.5"></td>` +
    `<td><input type="checkbox" data-k="priority"${e.priority ? ' checked' : ''}></td><td><input type="checkbox" data-k="lockout"${e.lockout ? ' checked' : ''}></td>` +
    `<td><button class="btn small bad" data-del title="Remove">✕</button></td></tr>`;
}
function entriesFromCfg(c) {
  return [...c.ranges.map((r) => ({...r, lockout: r.lockout || r.enabled === false})), ...c.channels.map((x) => ({...x, start_hz: x.freq_hz, stop_hz: null, step_hz: 12500}))];
}
function readEntries() {
  const ranges = [], channels = [];
  for (const tr of $('entries').tBodies[0].rows) {
    const g = (k) => tr.querySelector(`[data-k="${k}"]`);
    const hz = (k) => { const v = parseFloat(String(g(k).value).replace(',', '.')); return isFinite(v) ? Math.round(v * 1e6) : null; };
    const start = hz('start_hz'), stop = hz('stop_hz');
    if (start == null) continue;
    const common = {label: g('label').value.trim(), mode: g('mode').value, bw_hz: Math.round((parseFloat(g('bw_hz').value) || DEF_BW[g('mode').value]) * 1000),
                    priority: g('priority').checked, lockout: g('lockout').checked};
    if (stop == null || stop === start) channels.push({freq_hz: start, ...common});
    else ranges.push({start_hz: start, stop_hz: stop, step_hz: Math.round((parseFloat(g('step_hz').value) || 12.5) * 1000), enabled: true, ...common});
  }
  return {ranges, channels};
}
function fillEntries() {
  const list = entriesFromCfg(S.cfg);
  $('entries').tBodies[0].innerHTML = list.map(entryRow).join('');
  $('entriesEmpty').classList.toggle('hidden', list.length > 0);
  $('entries').classList.toggle('hidden', !list.length);
}
function fillSettings() {
  const c = S.cfg;
  if (!c || S.editing) return;
  for (const [k, el] of Object.entries(fld)) {
    const v = c[k];
    if (el.type === 'checkbox') el.checked = !!v; else el.value = v == null ? '' : v;
  }
  const sel = (el, v) => { if (![...el.options].some((o) => o.value === v)) el.add(new Option(v, v)); el.value = v; };
  $('stt_enabled').checked = c.stt.enabled; sttSetModel(c.stt.model); sel($('stt_language'), c.stt.language);
  $('stt_prompt').value = c.stt.prompt || ''; $('stt_min_conf').value = c.stt.min_conf; $('stt_queue').value = c.stt.queue; $('stt_allow_download').checked = c.stt.allow_download;
  $('ret_days').value = c.retention.days; $('ret_gb').value = c.retention.max_gb;
  fillEntries();
  if (S.state && S.state.engine) renderLock(S.state.engine);
  const e = S.estimate; $('entryEst').textContent = e ? `Currently ${e.channels} channels, about ${e.cycle_s} s per cycle.` : '';
}
function renderLock(e) {
  const c = S.cfg ? S.cfg.lockout : [];
  $('lockout').innerHTML = c.map((f) => `<span class="chip">${mhz(f)}<button data-unlock="${f}" title="Remove">✕</button></span>`).join('') +
    (e.temp_lockout.length ? `<span class="muted">temporarily: ${e.temp_lockout.map(mhz).join(', ')}</span>` : '') || '<span class="muted">none</span>';
}
async function saveSettings() {
  const ent = readEntries();
  const upd = {
    scan_mode: fld.scan_mode.value, allow_wfm: fld.allow_wfm.checked, ctcss: fld.ctcss.checked, keep_running: fld.keep_running.checked,
    open_db: +fld.open_db.value, close_db: +fld.close_db.value, drop_db: +fld.drop_db.value, hang_s: +fld.hang_s.value,
    min_tx_s: +fld.min_tx_s.value, max_tx_s: +fld.max_tx_s.value, priority_period_s: +fld.priority_period_s.value, temp_lockout_s: +fld.temp_lockout_s.value,
    sample_rate: +fld.sample_rate.value, max_extra: +fld.max_extra.value, gain: fld.gain.value.trim() === '' ? null : +fld.gain.value, wav_rate: +fld.wav_rate.value,
    ranges: ent.ranges, channels: ent.channels,
    stt: {enabled: $('stt_enabled').checked, model: $('stt_model').value, prompt: $('stt_prompt').value, language: $('stt_language').value,
          min_conf: +$('stt_min_conf').value, queue: +$('stt_queue').value, allow_download: $('stt_allow_download').checked},
    retention: {days: +$('ret_days').value, max_gb: +$('ret_gb').value},
  };
  try {
    const j = await post('config', upd);
    S.cfg = j.config; S.estimate = j.estimate; S.editing = false; fillSettings(); renderBands(); renderStatus();
    $('saveMsg').textContent = 'Saved'; setTimeout(() => $('saveMsg').textContent = '', 2500);
  } catch (e) { $('saveMsg').textContent = ''; banner(e.message, 6000); }
}
const unsaved = () => { S.editing = true; $('saveMsg').textContent = 'unsaved changes'; };
$('save').onclick = saveSettings;
$('tab-settings').addEventListener('input', unsaved);
$('addEntry').onclick = () => {
  $('entries').classList.remove('hidden'); $('entriesEmpty').classList.add('hidden');
  const t = document.createElement('tbody');
  t.innerHTML = entryRow({label: '', start_hz: 0, stop_hz: null, step_hz: 12500, mode: 'nfm', bw_hz: 12500, priority: false, lockout: false});
  $('entries').tBodies[0].appendChild(t.firstChild); unsaved();
  $('entries').tBodies[0].lastChild.querySelector('[data-k="start_hz"]').focus();
};
$('entries').onclick = (e) => {
  if (!e.target.closest('[data-del]')) return;
  e.target.closest('tr').remove(); unsaved();
  $('entriesEmpty').classList.toggle('hidden', $('entries').tBodies[0].rows.length > 0);
};
$('entries').addEventListener('input', (e) => {                                  // mode -> default bandwidth; "To" empty -> no step
  const tr = e.target.closest('tr'); if (!tr) return;
  if (e.target.dataset.k === 'mode') tr.querySelector('[data-k="bw_hz"]').value = DEF_BW[e.target.value];
  if (e.target.dataset.k === 'stop_hz') tr.querySelector('[data-k="step_hz"]').disabled = e.target.value.trim() === '';
});
$('lockAdd').onclick = () => { const f = Math.round(parseFloat($('lockIn').value.replace(',', '.')) * 1e6); if (f) { send({type: 'lockout', freq_hz: f, on: true}); $('lockIn').value = ''; } };
$('lockout').onclick = (e) => { const b = e.target.closest('[data-unlock]'); if (b) send({type: 'lockout', freq_hz: +b.dataset.unlock, on: false}); };
$('purge').onclick = async () => { await saveSettings(); const r = await post('purge').catch((x) => (banner(x.message, 5000), null)); if (r) $('saveMsg').textContent = r.removed + ' rows removed'; };
$('stt_prompt_reset').addEventListener('click', () => { api('stt').then((d) => { $('stt_prompt').value = d.default_prompt; unsaved(); }); });

/* ---- import / export of the list */
$('expList').onclick = () => {
  const ent = readEntries();
  const out = {format: 'scanner-list', version: 1, presets: S.cfg.presets, ranges: ent.ranges, channels: ent.channels, lockout: S.cfg.lockout};
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([JSON.stringify(out, null, 1)], {type: 'application/json'}));
  a.download = 'scanner-list.json'; a.click(); URL.revokeObjectURL(a.href);
};
$('impList').onchange = async (e) => {
  const f = e.target.files[0]; e.target.value = '';
  if (!f) return;
  try {
    const d = JSON.parse(await f.text());
    const upd = {}; for (const k of ['presets', 'ranges', 'channels', 'lockout']) if (k in d) upd[k] = d[k];
    if (!Object.keys(upd).length) throw new Error('no presets / ranges / channels in that file');
    const j = await post('config', upd);
    S.cfg = j.config; S.estimate = j.estimate; S.editing = false; fillSettings(); renderBands(); renderStatus();
    $('saveMsg').textContent = 'List imported'; setTimeout(() => $('saveMsg').textContent = '', 2500);
  } catch (x) { banner('Import failed: ' + x.message, 6000); }
};

/* ---------------------------------------------------------------- boot */
(async () => {
  try { onConfig(await api('config')); } catch (e) { banner(e.message); }
  try { const j = await api('log?limit=40'); S.bands = j.bands || []; S.feed = j.rows; j.rows.forEach((r) => S.rows.set(r.id, r)); renderFeed(); } catch (e) { /* empty log */ }
  connect();
  const name = location.hash.slice(1);
  if (['log', 'settings'].includes(name)) selectTab(name);
  if (name === 'advanced') { selectTab('settings'); $('advanced').open = true; }
})();
