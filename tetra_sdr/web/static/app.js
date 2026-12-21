'use strict';
/* TETRA monitor front-end. Protocol: see docs/web-spec.md */

const TOKEN = new URLSearchParams(location.search).get('token');
const WINDOW_S = 300;            // timeline window
const $ = (id) => document.getElementById(id);

const S = {
  ws: null, retry: 0, state: null, stateAt: 0, skew: 0,
  ctx: null, gain: null, nextTime: 0, sources: [], gen: 0,
  cards: {}, sel: {},            // channel id -> card refs / selected segment for WAV link
  feed: [],
};

/* ---------- helpers ---------- */
const serverNow = () => Date.now() / 1000 + S.skew;
const pad = (n) => String(n).padStart(2, '0');
const fmtClock = (t) => { const d = new Date(t * 1000); return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`; };
const fmtDur = (s) => s >= 60 ? `${Math.floor(s / 60)} min ${Math.round(s % 60)} s` : `${Math.round(s)} s`;
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const qs = (o) => { if (TOKEN) o.token = TOKEN; return new URLSearchParams(o).toString(); };
const num = (v) => (v === null || v === undefined) ? '—' : v;

/* ---------- websocket ---------- */
function connect() {
  const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
  // relative URL: works at "/" and when mounted under "/tetra/"
  const u = new URL('ws' + (TOKEN ? '?' + qs({}) : ''), location.href);
  u.protocol = proto;
  const ws = new WebSocket(u.href);
  ws.binaryType = 'arraybuffer';
  S.ws = ws;
  ws.onopen = () => { S.retry = 0; setConn(true); };
  ws.onclose = () => {
    setConn(false); flushAudio();
    const wait = Math.min(10000, 500 * 2 ** S.retry++);
    setTimeout(connect, wait);
  };
  ws.onerror = () => ws.close();
  ws.onmessage = (e) => {
    if (typeof e.data !== 'string') return onAudio(e.data);
    const m = JSON.parse(e.data);
    if (m.type === 'state') onState(m);
    else if (m.type === 'event') onEvent(m);
    else if (m.type === 'flush') { S.gen = Math.max(S.gen, m.gen); flushAudio(); }
  };
}
const send = (o) => { if (S.ws && S.ws.readyState === 1) S.ws.send(JSON.stringify(o)); };

function setConn(on) {
  $('connDot').classList.toggle('on', on);
  $('connText').textContent = on ? 'Connected' : 'Reconnecting…';
}

/* ---------- audio ---------- */
function enableAudio() {
  if (!S.ctx) {
    S.ctx = new (window.AudioContext || window.webkitAudioContext)();
    S.gain = S.ctx.createGain();
    S.gain.gain.value = +$('vol').value;
    S.gain.connect(S.ctx.destination);
  }
  S.ctx.resume();
  updateAudioUi();
}

function flushAudio() {
  for (const s of S.sources) { try { s.onended = null; s.stop(); } catch (_) { /* already stopped */ } }
  S.sources = [];
  S.nextTime = 0;
}

function onAudio(buf) {
  const dv = new DataView(buf);
  if (dv.getUint8(0) !== 1) return;
  const gen = dv.getUint32(1, true);
  const idlen = dv.getUint8(13);
  const off = 14 + idlen;
  if (gen < S.gen) return;                       // stale chunk
  if (gen > S.gen) { S.gen = gen; flushAudio(); }
  if (!S.ctx || S.ctx.state !== 'running') return;
  const n = (buf.byteLength - off) >> 1;
  if (n <= 0) return;
  const pcm = new Int16Array(buf.slice(off, off + n * 2));
  const ab = S.ctx.createBuffer(1, n, 8000);
  const ch = ab.getChannelData(0);
  for (let i = 0; i < n; i++) ch[i] = pcm[i] / 32768;
  const src = S.ctx.createBufferSource();
  src.buffer = ab;
  src.connect(S.gain);
  const t = Math.max(S.ctx.currentTime + 0.12, S.nextTime);
  src.start(t);
  S.nextTime = t + ab.duration;
  S.sources.push(src);
  src.onended = () => { const i = S.sources.indexOf(src); if (i >= 0) S.sources.splice(i, 1); };
}

function updateAudioUi() {
  const on = S.ctx && S.ctx.state === 'running';
  const b = $('audioBtn');
  b.textContent = on ? '🔊 Audio on' : '🔊 Enable audio';
  b.classList.toggle('primary', !on);
  b.classList.toggle('pulse', !on);
  b.classList.toggle('on', !!on);
  const playing = S.state && S.state.player && S.state.player.channel;
  $('audioHint').classList.toggle('hidden', on || !playing);
}

/* ---------- state ---------- */
function onState(m) {
  S.state = m; S.stateAt = Date.now() / 1000;
  S.skew = m.now - S.stateAt;
  renderNet(m.net);
  renderChannels(m);
  renderPlayer(m);
  renderCalls(m.calls || []);
  updateAudioUi();
}

function renderNet(n) {
  const chip = (label, val, cls = '') => `<span class="chip ${cls}">${label} <b>${esc(val)}</b></span>`;
  const tot = n.bursts_ok + n.bursts_bad;
  const q = tot ? Math.round(100 * n.bursts_ok / tot) : null;
  const qcls = q === null ? '' : q >= 90 ? 'good' : q >= 60 ? 'warn' : 'bad';
  const fe = Math.abs(n.freq_error_hz || 0);
  const fcls = fe < 1500 ? 'good' : fe < 3000 ? 'warn' : 'bad';
  let h = chip('Status', n.synced ? 'synced' : 'searching…', n.synced ? 'good' : 'warn');
  h += chip('Mode', n.mode || '?');
  if (n.mcc !== null && n.mcc !== undefined) h += chip('MCC/MNC', `${n.mcc}/${num(n.mnc)}`);
  if (n.cc !== null && n.cc !== undefined) h += chip('CC', n.cc);
  if (n.la !== null && n.la !== undefined) h += chip('LA', n.la);
  if (n.encryption !== null && n.encryption !== undefined) h += chip('Cell encryption', n.encryption ? 'yes' : 'no', n.encryption ? 'bad' : 'good');
  h += chip('Quality', q === null ? '—' : q + ' %', qcls);
  h += chip('Freq. error', `${Math.round(n.freq_error_hz || 0)} Hz`, fcls);
  h += chip('Voice slots', n.traffic_slots);
  if (n.source) h += chip('Source', n.source);
  $('net').innerHTML = h;
  $('carrier').textContent = n.carrier || (n.freq_hz ? (n.freq_hz / 1e6).toFixed(4) + ' MHz' : '—');
}

/* ---------- channel cards ---------- */
function makeCard(id) {
  const el = document.createElement('div');
  el.className = 'card';
  el.innerHTML = `
    <div class="card-h"><span class="led"></span><span class="cname"></span><span class="who"></span><span class="badges"></span></div>
    <div class="card-b">
      <button class="btn primary small listen">▶ Listen</button>
      <button class="btn small golive">⏭ Go live</button>
      <a class="dl hidden" target="_blank" rel="noopener">⬇ WAV of segment</a>
    </div>
    <canvas class="tl" width="900" height="54"></canvas>`;
  const c = { el, cv: el.querySelector('canvas'), led: el.querySelector('.led'), name: el.querySelector('.cname'),
              who: el.querySelector('.who'), badges: el.querySelector('.badges'), dl: el.querySelector('.dl') };
  el.querySelector('.listen').onclick = () => { enableAudio(); send({ type: 'select', channel: id, from: 'backlog' }); };
  el.querySelector('.golive').onclick = () => { enableAudio(); send({ type: 'select', channel: id, from: 'live' }); };
  c.cv.onclick = (e) => timelineClick(id, e);
  return c;
}

function renderChannels(m) {
  const box = $('channels');
  const ids = m.channels.map((c) => c.id);
  if (ids.length && box.querySelector('.empty')) box.innerHTML = '';
  for (const ch of m.channels) {
    if (!S.cards[ch.id]) { S.cards[ch.id] = makeCard(ch.id); }
  }
  // keep DOM order = server order
  ids.forEach((id, i) => { if (box.children[i] !== S.cards[id].el) box.insertBefore(S.cards[id].el, box.children[i] || null); });
  $('chanCount').textContent = ids.length ? `(${ids.length})` : '';
  const playing = m.player && m.player.channel;
  for (const ch of m.channels) {
    const c = S.cards[ch.id];
    c.el.classList.toggle('active', !!ch.active);
    c.el.classList.toggle('playing', playing === ch.id);
    c.name.textContent = ch.label || ch.id;
    const call = ch.call;
    let who = '';
    if (call && (call.group || call.talker)) {
      who = `${call.group ? 'Group <b>' + esc(call.group) + '</b>' : ''}${call.group && call.talker ? ' · ' : ''}${call.talker ? 'talker <b>' + esc(call.talker) + '</b>' : ''}`;
    } else if (ch.active) who = 'Unidentified call';
    else who = '<span style="opacity:.6">silent</span>';
    c.who.innerHTML = who;
    let b = '';
    if (call && call.encrypted) b += '<span class="badge enc">🔒 encrypted</span> ';
    if (playing === ch.id) b += '<span class="badge live">▶ listening</span> ';
    if (ch.unheard >= 0.5) b += `<span class="badge unheard">${fmtDur(ch.unheard)} unheard</span>`;
    c.badges.innerHTML = b;
    updateDl(ch.id);
  }
}

/* ---------- timelines ---------- */
function segColor(s) { return s.encrypted ? '#ff6b6b' : s.ok ? '#3ddc97' : '#ffb84d'; }

function drawTimeline(ch) {
  const c = S.cards[ch.id];
  if (!c) return;
  const cv = c.cv, w = cv.clientWidth, h = 54, dpr = window.devicePixelRatio || 1;
  if (cv.width !== Math.round(w * dpr)) { cv.width = Math.round(w * dpr); cv.height = h * dpr; }
  const g = cv.getContext('2d');
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.clearRect(0, 0, w, h);
  const now = serverNow(), t0 = now - WINDOW_S;
  const X = (t) => (t - t0) / WINDOW_S * w;
  g.strokeStyle = '#243040'; g.fillStyle = '#5d6a7c'; g.font = '10px system-ui'; g.lineWidth = 1;
  for (let s = 60; s < WINDOW_S; s += 60) {                      // minute grid
    const x = X(now - s) | 0; g.beginPath(); g.moveTo(x + .5, 0); g.lineTo(x + .5, h); g.stroke();
    g.fillText(`-${s / 60} min`, x + 3, h - 4);
  }
  const sel = S.sel[ch.id];
  for (const s of ch.segments) {
    const x1 = Math.max(0, X(s.start)), x2 = Math.min(w, Math.max(X(s.end), X(s.start) + 2));
    if (x2 < 0 || x1 > w) continue;
    const col = segColor(s);
    g.fillStyle = col + (s.ok && !s.encrypted ? 'cc' : '55');
    g.fillRect(x1, 10, x2 - x1, h - 22);
    if (!s.ok || s.encrypted) {                                   // hatch = not audible
      g.save(); g.beginPath(); g.rect(x1, 10, x2 - x1, h - 22); g.clip();
      g.strokeStyle = col; g.lineWidth = 1;
      for (let x = x1 - h; x < x2 + h; x += 6) { g.beginPath(); g.moveTo(x, h - 12); g.lineTo(x + h - 22, 10); g.stroke(); }
      g.restore();
    }
    if (sel && sel.sid === s.sid) { g.strokeStyle = '#fff'; g.lineWidth = 1.5; g.strokeRect(x1, 10, x2 - x1, h - 22); }
  }
  g.fillStyle = '#4cc2ff'; g.fillRect(w - 2, 0, 2, h);          // "now" edge
  const p = S.state.player;
  let cur = ch.cursor;
  if (p && p.channel === ch.id) {                                 // extrapolate playhead between states
    cur = p.cursor + (p.playing && !p.paused ? Math.min(1.2, Date.now() / 1000 - S.stateAt) : 0);
  }
  if (cur && cur > t0 && cur <= now + 1) {
    const x = X(cur);
    g.fillStyle = (p && p.channel === ch.id) ? '#7c5cff' : '#8b97a8';
    g.fillRect(x - 1, 0, 2, h);
    g.beginPath(); g.moveTo(x - 5, 0); g.lineTo(x + 5, 0); g.lineTo(x, 7); g.fill();
  }
}

function timelineClick(id, e) {
  const ch = S.state && S.state.channels.find((c) => c.id === id);
  if (!ch) return;
  const r = e.currentTarget.getBoundingClientRect();
  const t = serverNow() - WINDOW_S + (e.clientX - r.left) / r.width * WINDOW_S;
  const seg = ch.segments.find((s) => t >= s.start - 1 && t <= s.end + 1);
  S.sel[id] = seg || null;
  updateDl(id);
  enableAudio();
  send({ type: 'seek', channel: id, t });
  send({ type: 'select', channel: id, from: 'backlog' });
}

function updateDl(id) {
  const c = S.cards[id], s = S.sel[id];
  if (!c) return;
  if (s && s.ok && !s.encrypted) {
    c.dl.href = 'api/wav?' + qs({ channel: id, start: s.start, end: s.end });
    c.dl.textContent = `⬇ WAV ${fmtClock(s.start)} (${fmtDur(s.end - s.start)})`;
    c.dl.classList.remove('hidden');
  } else c.dl.classList.add('hidden');
}

/* ---------- player ---------- */
function renderPlayer(m) {
  const p = m.player || {};
  const ch = p.channel && m.channels.find((c) => c.id === p.channel);
  $('plTitle').textContent = ch ? `${p.paused ? '⏸' : '▶'} ${ch.label || ch.id}` : 'Not playing';
  const sub = $('plSub');
  if (!ch) { sub.textContent = 'Pick a channel and press “Listen”'; sub.classList.remove('behind'); }
  else if (p.behind < 1.5) { sub.textContent = p.playing ? 'Live' : 'Live · waiting for audio…'; sub.classList.remove('behind'); }
  else { sub.textContent = `${fmtDur(p.behind)} behind live`; sub.classList.add('behind'); }
  $('bPause').textContent = p.paused ? '▶ Resume' : '⏸ Pause';
  for (const id of ['bBack30', 'bBack10', 'bPause', 'bLive', 'bStop']) $(id).disabled = !ch;
  if (document.activeElement !== $('autoSec')) $('autoSec').value = p.auto_silence || 5;
  $('autoOn').checked = !!p.auto;
}

/* ---------- calls & feed ---------- */
function renderCalls(calls) {
  // the server already sends the calls newest first
  const rows = calls.slice(0, 15).map((c) => `<tr>
    <td>${fmtClock(c.t)}</td><td>${c.tn ? 'TS' + c.tn : '—'}</td>
    <td>${num(c.group)}</td><td>${num(c.talker || c.caller)}${c.encrypted ? ' 🔒' : ''}</td>
    <td class="st-${c.state}">${c.state === 'active' ? '● active' : 'ended'}</td></tr>`).join('');
  $('calls').querySelector('tbody').innerHTML = rows || '<tr><td colspan="5" style="color:var(--mute)">No calls yet</td></tr>';
}

function onEvent(m) {
  S.feed.unshift(m);
  if (S.feed.length > 200) S.feed.pop();
  const ul = $('feed');
  const li = document.createElement('li');
  li.className = m.kind;
  li.innerHTML = `<span class="t">${fmtClock(m.t)}</span><span class="k">${esc(m.kind)}</span><span>${esc(m.text)}</span>`;
  ul.insertBefore(li, ul.firstChild);
  while (ul.children.length > 200) ul.removeChild(ul.lastChild);
}

/* ---------- wiring ---------- */
$('audioBtn').onclick = enableAudio;
// Browsers only allow sound after a gesture on the page: try right away (works if the site is already trusted) and
// otherwise turn the audio on with the very first click / key press / touch anywhere, so nothing specific has to be pressed.
function autoEnableAudio() {
  try { enableAudio(); } catch (e) { /* not allowed yet */ }
  const arm = () => {
    enableAudio();
    if (S.ctx && S.ctx.state === 'running') for (const ev of ['pointerdown', 'keydown', 'touchstart']) removeEventListener(ev, arm, true);
  };
  for (const ev of ['pointerdown', 'keydown', 'touchstart']) addEventListener(ev, arm, true);
}
autoEnableAudio();
$('bBack10').onclick = () => send({ type: 'back', seconds: 10 });
$('bBack30').onclick = () => send({ type: 'back', seconds: 30 });
$('bLive').onclick = () => send({ type: 'live' });
$('bStop').onclick = () => send({ type: 'stop' });
$('bPause').onclick = () => send({ type: 'pause', paused: !(S.state && S.state.player && S.state.player.paused) });
$('bHeard').onclick = () => send({ type: 'mark_heard', channel: null });
$('vol').oninput = (e) => { if (S.gain) S.gain.gain.value = +e.target.value; };
const sendAuto = () => send({ type: 'auto', enabled: $('autoOn').checked, silence: Math.max(1, +$('autoSec').value || 5) });
$('autoOn').onchange = sendAuto;
$('autoSec').onchange = sendAuto;

setInterval(() => { if (S.state) S.state.channels.forEach(drawTimeline); }, 250);
setInterval(updateAudioUi, 1000);
connect();


/* ---------- start / stop panel (driven by api/status) ---------- */
const radio = { running: null, timer: 0 };

async function api(path, body) {
  const r = await fetch(path + (TOKEN ? '?' + qs({}) : ''), body === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  if (!r.ok) throw new Error(`${r.status} ${await r.text()}`);
  return r.json();
}

function showRadio(st) {
  radio.running = !!st.running;
  $('startPanel').classList.toggle('hidden', radio.running);
  $('stopRadio').classList.toggle('hidden', !radio.running);
  document.querySelector('main').classList.toggle('hidden', !radio.running);
  document.getElementById('player').classList.toggle('hidden', !radio.running);
  $('audioBtn').classList.toggle('hidden', !radio.running);
  if (radio.running && st.freq_mhz) $('carrier').textContent = `${st.freq_mhz.toFixed(3)} MHz`;
}

async function pollRadio() {
  try { showRadio(await api('api/status')); }
  catch (e) { /* standalone servers without api/status: behave as before (always running) */ if (radio.running === null) showRadio({ running: true }); }
}

async function startRadio() {
  const g = $('stGain').value;
  const f = parseFloat($('stFreq').value);
  if (!(f >= 30 && f <= 2000)) { $('stMsg').textContent = 'Enter the channel frequency (MHz).'; return; }
  $('stMsg').textContent = 'Starting…';
  try {
    showRadio(await api('api/start', {
      freq_mhz: f,
      gain: g === '' ? null : parseFloat(g),
      ppm: parseInt($('stPpm').value, 10) || 0,
    }));
    try { localStorage.setItem('tetra.freq', String(f)); } catch (e) {}
    $('stMsg').textContent = '';
  } catch (e) { $('stMsg').textContent = 'Could not start: ' + e.message; }
}

try { const last = localStorage.getItem('tetra.freq'); if (last) $('stFreq').value = last; } catch (e) {}   // last frequency used
{ const q = parseFloat(new URLSearchParams(location.search).get('freq')); if (q > 0) $('stFreq').value = (q / 1e6).toFixed(4); }   // deep link from the analyzer: ?freq=<Hz>
$('stGo').onclick = () => startRadio();
$('stopRadio').onclick = async () => {
  try { showRadio(await api('api/stop', {})); } catch (e) { alert('Could not stop: ' + e.message); }
};
pollRadio();
radio.timer = setInterval(pollRadio, 3000);
