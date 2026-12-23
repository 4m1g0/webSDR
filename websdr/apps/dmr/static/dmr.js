'use strict';
// DMR page.  Protocol: see app.py.  Everything that comes off the air goes through esc().
const $ = id => document.getElementById(id);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const QS = new URLSearchParams(location.search), TOKEN = QS.get('token');
const withToken = u => TOKEN ? u + (u.includes('?') ? '&' : '?') + 'token=' + encodeURIComponent(TOKEN) : u;
const hms = t => new Date(t * 1000).toLocaleTimeString([], {hour12: false});
const dur = s => s < 60 ? s.toFixed(1) + ' s' : Math.floor(s / 60) + ':' + String(Math.floor(s % 60)).padStart(2, '0');
const mhz = f => (f / 1e6).toFixed(5);
const pct = v => v == null ? '—' : (v * 100).toFixed(v < 0.1 ? 1 : 0) + ' %';
const store = {get: k => { try { return localStorage.getItem('dmr.' + k); } catch (e) { return null; } },
               set: (k, v) => { try { localStorage.setItem('dmr.' + k, v); } catch (e) { /* private window */ } }};
const RASTER = 6250, MAX_CALLS = 1000, MAX_ROWS = 300;

const S = {ws: null, state: null, calls: new Map(), events: new Map(), msgs: new Map(), open: null, spec: null, listening: false, first: true,
           wait: 500, dirty: new Set(), asked: false};

// ------------------------------------------------------------------ connection
function send(m) { if (S.ws && S.ws.readyState === 1) S.ws.send(JSON.stringify(m)); }
function connect() {
  const ws = S.ws = new WebSocket(new URL(withToken('ws'), location.href).href.replace(/^http/, 'ws'));
  ws.binaryType = 'arraybuffer';
  ws.onopen = () => {
    S.wait = 500; S.first = true;
    send({type: 'listen', slot: +$('slotSel').value});
    if (S.listening) send({type: 'audio', enabled: true});
  };
  ws.onmessage = e => typeof e.data === 'string' ? onJson(JSON.parse(e.data)) : onBinary(e.data);
  ws.onclose = () => {
    $('connDot').classList.remove('on'); $('connTxt').textContent = 'reconnecting…';
    S.state = null; mark('state', 'slots');
    setTimeout(connect, S.wait); S.wait = Math.min(8000, S.wait * 2);
  };
}
function onJson(m) {
  switch (m.type) {
    case 'state': return onState(m);
    case 'history':
      S.calls.clear(); S.events.clear(); S.msgs.clear();
      for (const c of [...m.calls, ...m.active]) S.calls.set(c.id, c);
      for (const e of m.events) S.events.set(e.id, e);
      for (const x of m.messages) S.msgs.set(x.id, x);
      return mark('calls', 'events', 'msgs');
    case 'call':
      S.calls.set(m.call.id, m.call); trim(S.calls, MAX_CALLS);
      if (S.state) {
        const s = S.state.slots[m.call.slot - 1];
        if (m.event !== 'end') s.call = m.call; else if (s.call && s.call.id === m.call.id) s.call = null;
      }
      return mark('calls', 'slots');
    case 'event': S.events.delete(m.id); S.events.set(m.id, m); trim(S.events, 500); return mark('events');
    case 'message': S.msgs.set(m.id, m); trim(S.msgs, 500); return mark('msgs');
    case 'cleared': S.calls.clear(); S.events.clear(); S.msgs.clear(); return mark('calls', 'events', 'msgs');
    case 'error': return note(m.message);
  }
}
function trim(map, n) { while (map.size > n) map.delete(map.keys().next().value); }
let noteTimer = 0;
function note(t) { $('note').textContent = t; $('note').classList.remove('hidden'); clearTimeout(noteTimer); noteTimer = setTimeout(() => $('note').classList.add('hidden'), 6000); }
function onState(m) {
  S.state = m;
  if (S.first && m.running) {                       // ?freq= always; the remembered channel only when nobody else is listening
    S.first = false;
    const want = S.asked ? 0 : +(QS.get('freq') || (m.clients <= 1 && store.get('freq')) || 0);
    S.asked = true;
    if (want > 1e6 && want !== m.channel.freq_hz) tune(want);
  }
  mark('state', 'slots');
}

// ------------------------------------------------------------------ rendering, at most once per frame
function mark(...what) { if (!S.dirty.size) requestAnimationFrame(render); what.forEach(w => S.dirty.add(w)); }
function render() {
  const d = new Set(S.dirty); S.dirty.clear();
  if (d.has('state')) renderState();
  if (d.has('slots')) renderSlots();
  if (d.has('calls')) renderCalls();
  if (d.has('msgs')) renderMsgs();
  if (d.has('events')) renderEvents();
  if (d.has('spec')) drawSpec();
}
function renderState() {
  const m = S.state;
  if (!m) { $('syncDot').classList.remove('on'); return; }
  const g = m.signal, hw = m.hardware;
  $('connDot').classList.toggle('on', m.running);
  $('connTxt').textContent = m.running ? hw.name || 'receiving' : 'receiver stopped';
  $('demo').classList.toggle('hidden', !m.demo);
  $('err').classList.toggle('hidden', !m.error); $('errTxt').textContent = m.error || '';
  if (document.activeElement !== $('freq')) $('freq').value = mhz(m.channel.freq_hz);
  const auto = hw.gain == null;
  $('gainAuto').checked = auto; $('gain').disabled = auto;
  if (!auto && document.activeElement !== $('gain')) $('gain').value = hw.gain;
  $('gainV').textContent = auto ? 'auto' : Number(hw.gain).toFixed(1) + ' dB';
  $('syncDot').classList.toggle('on', g.locked);
  $('syncTxt').textContent = g.locked ? g.mode + (g.inverted ? ', inverted' : '') : 'no sync';
  $('sigBar').style.width = Math.max(0, Math.min(100, ((g.level_db ?? -130) + 80) / 70 * 100)) + '%';
  $('lvl').textContent = g.level_db == null ? '—' : g.level_db.toFixed(0);
  $('offs').textContent = g.offset_hz == null ? '—' : (g.offset_hz > 0 ? '+' : '') + g.offset_hz;
  $('cc').textContent = g.cc ?? '—'; $('ber').textContent = pct(g.ber); $('mer').textContent = g.mer_db == null ? '—' : g.mer_db.toFixed(0) + ' dB';
  const v = m.voice.available;
  $('audioBtn').disabled = !v; $('slotSel').disabled = !v; $('vol').disabled = !v;
  $('audioBtn').title = v ? 'Hear the calls that are not encrypted' : m.voice.reason;
  $('voiceNote').classList.toggle('hidden', v);
  $('voiceNote').textContent = v ? '' : '🔇 ' + m.voice.reason;
  const s = m.site, st = m.stats;
  $('site').textContent = (s ? `Site ${s.site}, network ${s.net} (${s.model}) · ` : '') + `${st.bursts} bursts, ${st.crc_ok} checks passed, ${st.crc_bad} failed`;
}
const DOING = {idle: 'idle', data: 'data packet', control: 'control signalling', voice: 'voice', '': 'no signal'};
const dest = c => c.dst == null ? '—' : (c.group ? 'TG ' : '') + (c.dst === 16777215 ? 'everyone' : c.dst);
function flags(c) {
  return (c.emergency ? '<span class="flag sos">EMERGENCY</span>' : '') + (c.encrypted ? `<span class="flag enc">🔒 encrypted${c.alg ? ' ' + esc(c.alg) : ''}</span>` : '') +
    (c.broadcast ? '<span class="flag">broadcast</span>' : '');
}
function renderSlots() {
  $('slots').innerHTML = [0, 1].map(i => {
    const s = S.state ? S.state.slots[i] : {slot: i + 1, doing: '', call: null}, c = s.call;
    if (!c) return `<div class="slot s${i + 1}"><div class="top"><b>SLOT ${i + 1}</b><span>${esc(DOING[s.doing] ?? s.doing)}</span></div><div class="who muted">—</div></div>`;
    return `<div class="slot s${i + 1} talk"><div class="top"><b>SLOT ${i + 1}</b><span>${c.group === false ? 'private call' : c.group ? 'group call' : 'call'}</span><span class="dur">${dur(c.duration)}</span></div>
      <div class="who" title="${esc(c.alias)}">${c.alias ? esc(c.alias) : c.src == null ? 'identifying…' : esc(c.src)}</div>
      <div class="to">${c.src == null ? '' : `${esc(c.src)} → <b>${esc(dest(c))}</b>`}${c.gps ? ` <span class="muted">· ${c.gps.lat.toFixed(4)}, ${c.gps.lon.toFixed(4)}</span>` : ''}</div>
      <div class="flags">${flags(c)}${c.late_entry ? '<span class="flag">joined late</span>' : ''}</div></div>`;
  }).join('');
}
function renderCalls() {
  const f = $('filter').value.trim().toLowerCase(), slot = +$('fSlot').value;
  const all = [...S.calls.values()].sort((a, b) => b.t_start - a.t_start || b.id - a.id);
  const list = all.filter(c => (!slot || c.slot === slot) &&
    (!f || `${c.src} ${dest(c)} ${c.alias || ''} ${c.encrypted ? 'encrypted' : ''} ${c.emergency ? 'emergency' : ''}`.toLowerCase().includes(f)));
  $('nCalls').textContent = list.length === all.length ? all.length : `${list.length} of ${all.length}`;
  $('noCalls').classList.toggle('hidden', !!list.length);
  $('noCalls').textContent = all.length ? 'No call matches the filter.' : 'No calls heard yet. Tune to a DMR channel: click a signal in the spectrum or type its frequency.';
  $('rows').innerHTML = list.slice(0, MAX_ROWS).map(c =>
    `<tr class="c${c.end ? '' : ' live'}" data-id="${c.id}"><td>${hms(c.t_start)}</td><td class="ts${c.slot}">${c.slot}</td><td>${esc(dest(c))}</td><td>${esc(c.src ?? '—')}</td>
     <td title="${esc(c.alias)}">${esc(c.alias)}</td><td>${dur(c.duration)}</td><td>${c.emergency ? '<span title="Emergency">🆘</span>' : ''}${c.encrypted ? '<span title="Encrypted">🔒</span>' : ''}</td>
     <td>${c.level_db == null ? '—' : c.level_db.toFixed(0) + ' dB'}</td><td>${pct(c.ber)}</td></tr>` + (S.open === c.id ? more(c) : '')).join('');
}
function more(c) {
  const kv = [['Channel', mhz(c.freq_hz) + ' MHz'], ['Mode', c.mode], ['Colour code', c.cc], ['Type', c.group == null ? 'unknown' : c.group ? 'group call' : 'private call'],
    ['Encrypted', c.encrypted == null ? 'unknown' : c.encrypted ? `yes${c.alg ? ', ' + c.alg : ''}${c.key_id != null ? ', key ' + c.key_id : ''}` : 'no'],
    ['Late entry', c.late_entry ? 'yes' : 'no'], ['Offset', c.offset_hz + ' Hz'], ['Decoded audio', c.audio_s ? dur(c.audio_s) : 'none'], ['End', c.end || 'in progress']];
  if (c.gps) kv.push(['Position', `${c.gps.lat.toFixed(5)}, ${c.gps.lon.toFixed(5)}${c.gps.error_m ? ' (±' + c.gps.error_m + ' m)' : ''}`]);
  if (c.lc) kv.push(['Unreadable link control', c.lc]);
  return `<tr class="more"><td colspan="9">${kv.map(([k, v]) => `<span>${k} <b>${esc(v)}</b></span>`).join('')}</td></tr>`;
}
function renderMsgs() {
  $('nMsg').textContent = S.msgs.size;
  $('msgs').innerHTML = [...S.msgs.values()].reverse().map(m =>
    `<div class="msg"><small>${hms(m.t)} · slot ${m.slot} · ${esc(m.src)} → ${esc(dest(m))}${m.n > 1 ? ' · ×' + m.n : ''}</small><p>${esc(m.text)}</p><small>${esc(m.format)}</small></div>`).join('') ||
    '<div class="pad muted">No text messages yet. They appear here when they are sent in the clear in a known format.</div>';
}
function renderEvents() {
  $('nEv').textContent = S.events.size;
  if ($('events').classList.contains('hidden')) return;
  $('events').innerHTML = [...S.events.values()].reverse().slice(0, 200).map(e =>
    `<div class="ln"><span class="tm">${hms(e.t_last)}</span><span class="ts${e.slot}">S${e.slot}</span><b>${esc(e.name)}</b>${e.n > 1 ? `<i>×${e.n}</i> ` : ''}${esc(e.text)}</div>`).join('') ||
    '<div class="pad muted">Control messages, data packets and unknown signalling are listed here.</div>';
}

// ------------------------------------------------------------------ spectrum
const cv = $('spec'), cx = cv.getContext('2d');
let avg = null;
function onBinary(buf) {
  const dv = new DataView(buf), kind = dv.getUint8(0);
  if (kind === 0x41) return play(buf, dv);
  if (kind !== 0x53) return;
  const f0 = dv.getFloat64(1, true), fs = dv.getFloat32(9, true), n = dv.getUint16(13, true), v = new Uint8Array(buf, 15, n);
  if (!avg || S.spec.f0 !== f0 || avg.length !== n) avg = Float32Array.from(v);
  else for (let i = 0; i < n; i++) avg[i] += 0.4 * (v[i] - avg[i]);
  S.spec = {f0, fs, n};
  mark('spec');
}
function drawSpec() {
  const dpr = window.devicePixelRatio || 1, w = cv.clientWidth, h = cv.clientHeight;
  if (!w || !h || !S.spec) return;
  if (cv.width !== Math.round(w * dpr) || cv.height !== Math.round(h * dpr)) { cv.width = Math.round(w * dpr); cv.height = Math.round(h * dpr); }
  cx.setTransform(dpr, 0, 0, dpr, 0, 0); cx.clearRect(0, 0, w, h);
  const {f0, fs, n} = S.spec, lo = f0 - fs / 2, X = f => (f - lo) / fs * w, H = h - 16;
  const sorted = Float32Array.from(avg).sort(), floor = sorted[n >> 1] - 12, span = Math.max(60, sorted[n - 1] - floor + 10);
  cx.font = '10px ui-monospace,monospace'; cx.textAlign = 'center';
  for (let f = Math.ceil(lo / 1e5) * 1e5; f < lo + fs; f += 1e5) {
    cx.fillStyle = '#ffffff12'; cx.fillRect(X(f), 0, 1, H);
    if (X(f) > 22 && X(f) < w - 22) { cx.fillStyle = '#8b97a8'; cx.fillText((f / 1e6).toFixed(1), X(f), h - 4); }
  }
  const ch = S.state && S.state.channel.freq_hz;
  if (ch) {
    const locked = S.state.signal.locked, a = X(ch - 6250), b = Math.max(6, X(ch + 6250) - a);
    cx.fillStyle = locked ? '#3ddc9740' : '#4cc2ff40'; cx.fillRect(a, 0, b, H);
    cx.fillStyle = locked ? '#3ddc97' : '#4cc2ff'; cx.fillRect(X(ch) - .5, 0, 1, H);
  }
  cx.beginPath();
  for (let i = 0; i < n; i++) { const y = H - (avg[i] - floor) / span * H; i ? cx.lineTo(i / n * w, y) : cx.moveTo(0, y); }
  cx.strokeStyle = '#7fd3ff'; cx.lineWidth = 1; cx.stroke();
  cx.lineTo(w, H); cx.lineTo(0, H); cx.fillStyle = '#4cc2ff18'; cx.fill();
}
const freqAt = e => { const r = cv.getBoundingClientRect(); return Math.round((S.spec.f0 + ((e.clientX - r.left) / r.width - .5) * S.spec.fs) / RASTER) * RASTER; };
cv.addEventListener('click', e => { if (S.spec) tune(freqAt(e)); });
cv.addEventListener('pointermove', e => {
  if (!S.spec) return;
  const t = $('tip'), r = cv.getBoundingClientRect(); t.classList.remove('hidden'); t.textContent = mhz(freqAt(e)) + ' MHz';
  t.style.left = Math.min(r.width - t.offsetWidth - 4, e.clientX - r.left + 10) + 'px';
});
cv.addEventListener('pointerleave', () => $('tip').classList.add('hidden'));
new ResizeObserver(() => mark('spec')).observe(cv);

// ------------------------------------------------------------------ audio
let actx = null, vol = null, nextT = 0;
function play(buf, dv) {
  if (!actx || !S.listening) return;
  const rate = dv.getUint32(1, true), pcm = new Int16Array(buf.slice(6));
  const ab = actx.createBuffer(1, pcm.length, rate), d = ab.getChannelData(0);
  for (let i = 0; i < pcm.length; i++) d[i] = pcm[i] / 32768;
  const src = actx.createBufferSource(); src.buffer = ab; src.connect(vol);
  if (nextT < actx.currentTime) nextT = actx.currentTime + 0.2;
  if (nextT > actx.currentTime + 2) return;                       // a stalled tab: do not build up delay
  src.start(nextT); nextT += pcm.length / rate;
}
$('audioBtn').onclick = () => {
  if (!actx) { actx = new (window.AudioContext || window.webkitAudioContext)(); vol = actx.createGain(); vol.gain.value = +$('vol').value; vol.connect(actx.destination); }
  actx.resume();
  S.listening = !S.listening; nextT = 0;
  $('audioBtn').classList.toggle('on', S.listening); $('audioBtn').textContent = S.listening ? '🔊 Listening' : '🔈 Listen';
  send({type: 'audio', enabled: S.listening});
};
$('slotSel').value = store.get('slot') || '0';
$('slotSel').onchange = () => { store.set('slot', $('slotSel').value); send({type: 'listen', slot: +$('slotSel').value}); };
$('vol').oninput = () => { if (vol) vol.gain.value = +$('vol').value; };

// ------------------------------------------------------------------ controls
function tune(f) { store.set('freq', f); send({type: 'channel', freq_hz: f}); }
$('freq').onchange = () => {
  let f = parseFloat($('freq').value.replace(',', '.')); if (f < 1e5) f *= 1e6;
  if (f >= 1e6 && f <= 6e9) { tune(Math.round(f)); } else { note('Type the channel frequency in MHz, for example 446.10625'); if (S.state) $('freq').value = mhz(S.state.channel.freq_hz); }
};
$('freq').onkeydown = e => { if (e.key === 'Enter') $('freq').blur(); };
$('down').onclick = () => S.state && tune(S.state.channel.freq_hz - 12500);
$('up').onclick = () => S.state && tune(S.state.channel.freq_hz + 12500);
const setGain = () => send({type: 'hardware', gain: $('gainAuto').checked ? null : +$('gain').value});
$('gainAuto').onchange = () => { $('gain').disabled = $('gainAuto').checked; setGain(); };
$('gain').onchange = setGain;
$('gain').oninput = () => { $('gainV').textContent = (+$('gain').value).toFixed(1) + ' dB'; };
$('resume').onclick = () => send({type: 'resume'});
$('clear').onclick = () => { if (confirm('Empty the call history, messages and event log for every viewer?')) send({type: 'clear'}); };
$('csv').href = withToken('api/calls?format=csv');
$('filter').oninput = $('fSlot').onchange = () => mark('calls');
$('rows').onclick = e => { const r = e.target.closest('tr.c'); if (r) { S.open = S.open === +r.dataset.id ? null : +r.dataset.id; mark('calls'); } };
function tab(ev) {
  $('tabEv').classList.toggle('on', ev); $('tabMsg').classList.toggle('on', !ev);
  $('events').classList.toggle('hidden', !ev); $('msgs').classList.toggle('hidden', ev); mark('events');
}
$('tabEv').onclick = () => tab(true); $('tabMsg').onclick = () => tab(false);

mark('state', 'slots', 'calls', 'msgs', 'events');
connect();
