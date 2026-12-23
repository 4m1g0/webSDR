/* APRS app UI: map (shared WsdrMap), stations, packet log, messages, weather, audio spectrum. */
(() => {
'use strict';
const $ = id => document.getElementById(id);
const PRESETS = [
  {n: 'Europe 144.800', f: 144.800}, {n: 'North America 144.390', f: 144.390}, {n: 'Brazil 145.570', f: 145.570},
  {n: 'Australia 145.175', f: 145.175}, {n: 'Japan 144.640', f: 144.640}, {n: 'ISS digipeater 145.825', f: 145.825},
  {n: 'Custom', f: null},
];
const GROUPS = [['position', 'Position'], ['mic-e', 'Mic-E'], ['weather', 'Weather'], ['message', 'Message'], ['object', 'Object'],
                ['status', 'Status'], ['telemetry', 'Telemetry'], ['other', 'Other']];
const MAX_LOG = 400;

const S = {
  ws: null, state: null, stations: new Map(), packets: [], messages: [], sel: null, sort: {k: 'last_heard', asc: false},
  hidden: new Set(), tab: 'stations', autoFit: true, home: null, audio: false, mapDirty: false, fitted: false,
};

// ------------------------------------------------------------------ helpers
const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const grp = t => ({'mic-e': 'mic-e', position: 'position', weather: 'weather', message: 'message', object: 'object', item: 'object',
                   status: 'status', telemetry: 'telemetry'}[t] || 'other');
const hms = t => new Date(t * 1000).toLocaleTimeString('en-GB', {hour12: false});
function rel(t) {
  const d = Math.max(0, Date.now() / 1000 - t);
  if (d < 90) return Math.round(d) + ' s';
  if (d < 5400) return Math.round(d / 60) + ' min';
  return (d / 3600).toFixed(1) + ' h';
}
const fmtNum = (v, d = 0) => v == null ? '—' : Number(v).toFixed(d);
function symBadge(st) {
  const sym = st.symbol || '';
  if (!sym) return '<span class="sym" style="background:#2a3441;color:#8b97a8">·</span>';
  const alt = sym[0] !== '/';
  const ch = st.overlay && alt ? st.overlay : sym[1];
  return `<span class="sym${alt ? ' alt' : ''}" title="${esc(st.symbol_name || '')}">${esc(ch)}</span>`;
}

// ------------------------------------------------------------------ connection
function connect() {
  const base = location.pathname.replace(/[^/]*$/, '');
  const ws = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + base + 'ws');
  ws.binaryType = 'arraybuffer';
  S.ws = ws;
  ws.onopen = () => {
    $('dot').classList.add('on'); $('connText').textContent = 'Connected';
    if (S.home) send({type: 'home', lat: S.home[0], lon: S.home[1]});
    const qf = parseFloat(new URLSearchParams(location.search).get('freq'));   // deep link from the analyzer: ?freq=<Hz>
    if (qf > 0 && !window.__deepLinked) { window.__deepLinked = true; send({type: 'channel', freq_hz: qf}); }
    if (S.audio) send({type: 'audio', enabled: true});
  };
  ws.onclose = () => {
    $('dot').classList.remove('on'); $('connText').textContent = 'Reconnecting…';
    setTimeout(connect, 1500);
  };
  ws.onmessage = ev => {
    if (typeof ev.data === 'string') onJson(JSON.parse(ev.data)); else onBinary(ev.data);
  };
}
function send(o) { if (S.ws && S.ws.readyState === 1) S.ws.send(JSON.stringify(o)); }

function onJson(m) {
  switch (m.type) {
    case 'state': onState(m); break;
    case 'history':
      S.packets = []; $('log').innerHTML = '';
      for (const p of m.packets) addPacket(p, true);
      S.messages = m.messages || [];
      setStations(m.stations);
      renderMessages();
      break;
    case 'packet': addPacket(m, false); break;
    case 'stations': setStations(m.stations); break;
    case 'cleared':
      S.packets = []; S.messages = []; S.stations.clear(); $('log').innerHTML = ''; S.sel = null; S.mapDirty = true;
      renderAll();
      break;
    case 'error': banner(m.message, true); setTimeout(() => banner(null), 5000); break;
  }
}

function banner(text, err) {
  const b = $('banner');
  if (!text) { b.classList.add('hidden'); return; }
  b.textContent = text; b.className = 'banner' + (err ? ' err' : '');
}

function onState(m) {
  S.state = m;
  const hw = m.hardware, ch = m.channel, st = m.stats || {};
  const tag = $('devTag');
  tag.textContent = hw.kind === 'synthetic' ? 'demo' : (hw.name || hw.kind);
  tag.className = 'tag' + (hw.kind === 'synthetic' ? ' demo' : '');
  if (m.error) banner(m.error, true);
  else if (ch.out_of_span) banner('The channel is outside the captured band: change the channel or the centre frequency.', false);
  else banner(null);
  if (document.activeElement !== $('freqIn')) $('freqIn').value = (ch.freq_hz / 1e6).toFixed(4).replace(/0+$/, '').replace(/\.$/, '.0');
  const pi = PRESETS.findIndex(p => p.f != null && Math.abs(p.f * 1e6 - ch.freq_hz) < 1);
  $('preset').value = pi >= 0 ? pi : PRESETS.length - 1;
  if (document.activeElement !== $('bwSel')) {
    const bw = String(Math.round(ch.bw));
    if (![...$('bwSel').options].some(o => o.value === bw)) $('bwSel').add(new Option((ch.bw / 1000) + ' kHz', bw));
    $('bwSel').value = bw;
  }
  const auto = hw.gain == null;
  $('gainAuto').checked = auto; $('gain').disabled = auto;
  if (!auto && document.activeElement !== $('gain')) $('gain').value = hw.gain;
  $('gainV').textContent = auto ? 'auto' : Number(hw.gain).toFixed(1);
  const lv = st.level_db == null ? -130 : st.level_db;
  $('sigBar').style.width = Math.max(0, Math.min(100, (lv + 90) / 80 * 100)) + '%';
  $('sigTxt').textContent = fmtNum(st.level_db, 1) + ' dBFS';
  $('noiseTxt').textContent = st.noise_db == null ? '—' : st.noise_db.toFixed(1);
  $('afcTxt').textContent = st.afc_hz == null ? '0' : st.afc_hz;
  $('carDot').classList.toggle('on', !!st.carrier);
  $('audBar').style.width = Math.max(0, Math.min(100, ((st.audio_db == null ? -90 : st.audio_db) + 60) / 60 * 100)) + '%';
  $('stDec').textContent = st.decoded || 0; $('stFail').textContent = st.failed || 0; $('stRate').textContent = st.packets_per_min || 0;
  $('stVar').textContent = st.by_variant ? Object.entries(st.by_variant).map(([k, v]) => k + ' ' + v).join(' · ') : '—';
  const h = m.home;
  if (h && (!S.home || S.home[0] !== h.lat || S.home[1] !== h.lon)) setHome(h.lat, h.lon, false);
}

// ------------------------------------------------------------------ packets / stations
function addPacket(p, quiet) {
  S.packets.push(p);
  if (S.packets.length > 1000) S.packets.shift();
  if (p.ptype === 'message' && !quiet) {
    const a = p.aprs.message || {};
    S.messages.push({id: p.id, t: p.t, from: p.src, to: a.to, kind: a.kind, text: a.text, msgno: a.id});
    renderMessages();
  }
  appendLog(p, quiet);
}

function logMatches(p) {
  if (S.hidden.has(grp(p.ptype))) return false;
  const f = $('logFilter').value.trim().toLowerCase();
  return !f || p.raw.toLowerCase().includes(f);
}
function logLine(p) {
  const d = document.createElement('div');
  d.className = 'ln t-' + grp(p.ptype);
  d.dataset.id = p.id; d.dataset.src = p.src;
  d.title = 'Variant ' + p.variant + ' · ' + p.ptype;
  d.innerHTML = `<span class="tm">${hms(p.t)}</span>${esc(p.raw)}`;
  return d;
}
function appendLog(p, quiet) {
  if ($('logPause').checked || !logMatches(p)) return;
  const log = $('log');
  const stick = log.scrollTop + log.clientHeight >= log.scrollHeight - 30;
  const d = logLine(p);
  if (!quiet) d.classList.add('new');
  log.appendChild(d);
  while (log.childElementCount > MAX_LOG) log.removeChild(log.firstChild);
  if (stick) log.scrollTop = log.scrollHeight;
}
function rebuildLog() {
  const log = $('log'); log.innerHTML = '';
  for (const p of S.packets.slice(-MAX_LOG * 3)) if (logMatches(p)) log.appendChild(logLine(p));
  while (log.childElementCount > MAX_LOG) log.removeChild(log.firstChild);
  log.scrollTop = log.scrollHeight;
}

function setStations(list) {
  const seen = new Set();
  for (const s of list) { S.stations.set(s.call, s); seen.add(s.call); }
  for (const k of [...S.stations.keys()]) if (!seen.has(k)) S.stations.delete(k);
  S.mapDirty = true;
  renderTable(); renderWx(); renderDetail(); renderMessages();
  $('nSt').textContent = S.stations.size;
}

// ------------------------------------------------------------------ station table
function renderTable() {
  const f = $('stFilter').value.trim().toLowerCase();
  const {k, asc} = S.sort;
  let rows = [...S.stations.values()];
  if (f) rows = rows.filter(s => (s.call + ' ' + (s.comment || '') + ' ' + (s.symbol_name || '') + ' ' + (s.type || '')).toLowerCase().includes(f));
  const val = s => k === 'symbol' ? (s.symbol_name || '') : (s[k] == null ? (asc ? Infinity : -Infinity) : s[k]);
  rows.sort((a, b) => { const x = val(a), y = val(b); return (x < y ? -1 : x > y ? 1 : 0) * (asc ? 1 : -1); });
  const tb = $('stTable').tBodies[0];
  tb.innerHTML = rows.map(s => {
    const fl = (s.digi ? '<b>D</b>' : '') + (s.igate ? '<b>I</b>' : '') + (s.weather ? '<b>W</b>' : '') + (s.object ? '<b>O</b>' : '');
    return `<tr class="st${S.sel === s.call ? ' sel' : ''}" data-call="${esc(s.call)}"><td title="${esc(s.comment || '')}">${esc(s.call)}<span class="fl">${fl}</span></td>` +
      `<td>${symBadge(s)}</td><td>${rel(s.last_heard)}</td><td>${s.packets}</td><td>${s.distance_km == null ? '—' : s.distance_km + ' km'}</td>` +
      `<td>${s.speed_kmh == null ? '—' : Math.round(s.speed_kmh)}</td><td>${esc(s.type || '')}</td></tr>`;
  }).join('');
  for (const th of $('stTable').tHead.rows[0].cells) {
    th.classList.toggle('sorted', th.dataset.k === k);
    th.classList.toggle('asc', th.dataset.k === k && asc);
  }
}

// ------------------------------------------------------------------ messages
function renderMessages() {
  const msgs = S.messages;
  $('nMsg').textContent = msgs.filter(m => m.kind === 'message' || m.kind === 'bulletin').length;
  const acks = new Set(), rejs = new Set();
  for (const m of msgs) {
    if (m.kind === 'ack') acks.add(m.to + '<' + m.from + '#' + m.msgno);        // ack comes from the addressee
    if (m.kind === 'rej') rejs.add(m.to + '<' + m.from + '#' + m.msgno);
  }
  const conv = new Map(), dup = new Map();
  for (const m of msgs) {
    if (m.kind === 'ack' || m.kind === 'rej') continue;
    const key = m.kind === 'bulletin' ? 'Bulletins' : [m.from, m.to].sort().join(' ⇄ ');
    if (!conv.has(key)) conv.set(key, {key, first: m.from, items: []});
    const dk = key + '|' + m.from + '|' + m.msgno + '|' + m.text;        // retransmissions of the same message count once
    if (m.msgno && dup.has(dk)) { const d = dup.get(dk); d.n = (d.n || 1) + 1; d.t = m.t; continue; }
    const c = Object.assign({}, m); dup.set(dk, c);
    conv.get(key).items.push(c);
  }
  const html = [...conv.values()].map(c => {
    const bub = c.items.map(m => {
      const k = m.from + '<' + m.to + '#' + m.msgno;
      const st = m.msgno ? (acks.has(k) ? '<span class="ok" title="Acknowledged (ack)">✓</span>' : rejs.has(k) ? '<span class="ok" style="color:var(--bad)" title="Rejected">✗</span>' : '') : '';
      return `<div class="bub${m.from === c.first ? '' : ' r'}"><small>${esc(m.from)} → ${esc(m.to)} · ${hms(m.t)}${m.msgno ? ' · #' + esc(m.msgno) : ''}</small>${esc(m.text)}${st}${m.n > 1 ? `<span class="muted"> ×${m.n}</span>` : ''}</div>`;
    }).join('');
    return `<div class="conv"><h4>${esc(c.key)}</h4>${bub}</div>`;
  }).join('');
  $('msgList').innerHTML = html || '<div class="muted">No messages heard yet.</div>';
}

// ------------------------------------------------------------------ weather
const wDir = d => ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW'][Math.round(d / 45) % 8];
function renderWx() {
  const list = [...S.stations.values()].filter(s => s.weather).sort((a, b) => b.weather.t - a.weather.t);
  $('nWx').textContent = list.length;
  $('wxList').innerHTML = list.map(s => {
    const w = s.weather;
    return `<div class="wx" data-call="${esc(s.call)}"><div class="n">${esc(s.call)} <span class="muted">${rel(w.t)}</span></div>` +
      `<div class="big">${w.temp_c == null ? '—' : w.temp_c.toFixed(1) + ' °C'}</div>` +
      `<div class="muted">Humidity ${w.humidity ?? '—'} % · ${w.pressure_hpa ?? '—'} hPa</div>` +
      `<div class="muted">Wind ${w.wind_dir != null ? wDir(w.wind_dir) + ' (' + w.wind_dir + '°) ' : ''}${w.wind_speed_kmh ?? '—'} km/h${w.gust_kmh != null ? ' · gust ' + w.gust_kmh : ''}</div>` +
      `<div class="muted">Rain 1 h ${w.rain_1h_mm ?? '—'} mm · 24 h ${w.rain_24h_mm ?? '—'} mm</div></div>`;
  }).join('') || '<div class="muted">No weather stations heard yet.</div>';
}

// ------------------------------------------------------------------ detail
function renderDetail() {
  const s = S.sel && S.stations.get(S.sel);
  const el = $('detail');
  if (!s) { el.innerHTML = '<div class="muted">Select a station on the map, in the table or in the log.</div>'; return; }
  const kv = [
    ['Symbol', (s.symbol ? symBadge(s) + ' ' + esc(s.symbol_name || '') : '—')],
    ['Last heard', rel(s.last_heard) + ' (first heard ' + rel(s.first_heard) + ' ago)'],
    ['Packets', s.packets],
    ['Position', s.lat == null ? '—' : s.lat.toFixed(5) + ', ' + s.lon.toFixed(5)],
    ['Distance', s.distance_km == null ? 'set your position' : s.distance_km + ' km, bearing ' + s.bearing + '° ' + wDir(s.bearing)],
    ['Course / speed', s.course == null && s.speed_kmh == null ? '—' : fmtNum(s.course) + '° · ' + fmtNum(s.speed_kmh, 1) + ' km/h'],
    ['Altitude', s.altitude_m == null ? '—' : s.altitude_m + ' m'],
    ['Destination / path', esc(s.dst || '') + ' · ' + esc(s.path || '(direct)')],
    ['Type', esc(s.type || '') + (s.object ? ' (object of ' + esc(s.owner || '?') + (s.killed ? ', killed' : '') + ')' : '')],
    ['Roles', [s.digi ? 'digipeater' : '', s.igate ? 'igate' : '', s.weather ? 'weather' : ''].filter(Boolean).join(', ') || '—'],
  ];
  if (s.phg) kv.push(['PHG', s.phg.power_w + ' W, ' + s.phg.height_m + ' m, ' + s.phg.gain_dbi + ' dBi, ' + (s.phg.directivity_deg == null ? 'omni' : s.phg.directivity_deg + '°')]);
  if (s.range_km) kv.push(['Range', s.range_km + ' km']);
  if (s.mice_message) kv.push(['Mic-E', esc(s.mice_message)]);
  if (s.status) kv.push(['Status', esc(s.status)]);
  if (s.telemetry) kv.push(['Telemetry', '#' + esc(s.telemetry.seq) + ' ' + s.telemetry.analog.join(', ') + (s.telemetry.digital ? ' · ' + s.telemetry.digital : '')]);
  kv.push(['Comment', esc(s.comment || '—')]);
  const recent = S.packets.filter(p => p.src === s.call).slice(-8).reverse();
  el.innerHTML = `<div class="detail"><h3>${esc(s.call)}</h3><div class="kv">${kv.map(([k, v]) => `<div>${k}</div><div>${v}</div>`).join('')}</div>` +
    `<h4 style="margin:12px 0 4px">Latest packets</h4><div class="log" style="max-height:220px">${recent.map(p => `<div class="ln t-${grp(p.ptype)}"><span class="tm">${hms(p.t)}</span>${esc(p.raw)}</div>`).join('') || '—'}</div></div>`;
}

function select(call, focus) {
  S.sel = call;
  S.mapDirty = true;
  renderTable(); renderDetail();
  const s = S.stations.get(call);
  if (focus && s && s.lat != null && map) map.setView(s.lat, s.lon, Math.max(map.getView().zoom, 10));
  if (focus) setTab('detail');
}

// ------------------------------------------------------------------ map
let map = null;
function initMap() {
  if (!window.WsdrMap) {
    const m = $('mapMsg'); m.textContent = 'Could not load the map component (../static/map.js).'; m.classList.remove('hidden');
    return;
  }
  map = new WsdrMap($('map'), {center: [40.4, -3.7], zoom: 6, tiles: WsdrMap.tilesPref(), home: S.home, rings: [25, 50, 100]});
  WsdrMap.bindTiles(map, $('optTiles'));
  WsdrMap.bindPick(map, $('homePick'), at => setHome(at.lat, at.lon));
  map.on('select', id => { if (id === '__home') return; select(id, false); setTab('detail'); });
  const stop = () => { S.autoFit = false; };
  $('map').addEventListener('pointerdown', stop); $('map').addEventListener('wheel', stop, {passive: true});
  if (S.home) map.setView(S.home[0], S.home[1], 8);
}
function colorOf(s) {
  if (s.object) return '#c792ea';
  if (s.weather) return '#4fd8d0';
  if (s.digi) return '#3ddc97';
  if ((s.speed_kmh || 0) > 3) return '#ffb84d';
  return '#4cc2ff';
}
function syncMap() {
  if (!map || !S.mapDirty) return;
  S.mapDirty = false;
  const live = new Set();
  const tracks = $('optTracks').checked, labels = $('optLabels').checked;
  const now = Date.now() / 1000;
  for (const s of S.stations.values()) {
    if (s.lat == null) continue;
    live.add(s.call);
    map.setMarker(s.call, {
      lat: s.lat, lon: s.lon, kind: 'symbol', symbol: s.symbol || '/.', color: colorOf(s), label: labels ? s.call : '',
      trail: tracks && s.track && s.track.length > 1 ? s.track.map(p => [p[1], p[2]]) : null,
      selected: S.sel === s.call, dim: !!s.killed || now - s.last_heard > 1800,
    });
  }
  for (const id of [...map.markers.keys()]) if (!live.has(id)) map.removeMarker(id);
  if (S.autoFit && !S.fitted && live.size >= 3) {          // first overview once a few stations have a position
    map.fitMarkers(); S.fitted = true;
    const v = map.getView(); if (v.zoom > 11) map.setView(v.lat, v.lon, 11);
  }
}

// ------------------------------------------------------------------ home position
function setHome(lat, lon, announce) {
  const ok = Number.isFinite(lat) && Number.isFinite(lon);
  S.home = ok ? [lat, lon] : null;
  $('homeLat').value = ok ? lat.toFixed(5) : ''; $('homeLon').value = ok ? lon.toFixed(5) : '';
  if (ok) localStorage.setItem('aprs.home', JSON.stringify(S.home)); else localStorage.removeItem('aprs.home');
  if (map) map.setHome(ok ? lat : null, ok ? lon : null);
  if (announce !== false) send(ok ? {type: 'home', lat, lon} : {type: 'home', lat: null, lon: null});
}
function homeFromInputs() {
  const lat = parseFloat($('homeLat').value.replace(',', '.')), lon = parseFloat($('homeLon').value.replace(',', '.'));
  if (Number.isFinite(lat) && Number.isFinite(lon) && Math.abs(lat) <= 90 && Math.abs(lon) <= 180) {
    setHome(lat, lon);
    if (map) map.setView(lat, lon, Math.max(map.getView().zoom, 8));
  }
}

// ------------------------------------------------------------------ binary: audio + spectrum
let actx = null, gainNode = null, nextT = 0;
function ensureAudio() {
  if (!actx) {
    const AC = window.AudioContext || window.webkitAudioContext;
    try { actx = new AC({sampleRate: 48000}); } catch (e) { actx = new AC(); }
    gainNode = actx.createGain(); gainNode.gain.value = parseFloat($('vol').value); gainNode.connect(actx.destination);
  }
  if (actx.state === 'suspended') actx.resume();
}
function playFrame(buf) {
  if (!actx) return;
  const dv = new DataView(buf);
  const rate = dv.getUint32(1, true), ch = dv.getUint8(5);
  const pcm = new Int16Array(buf, 6, (buf.byteLength - 6) >> 1);
  const n = Math.floor(pcm.length / ch);
  const ab = actx.createBuffer(ch, n, rate);
  for (let c = 0; c < ch; c++) { const d = ab.getChannelData(c); for (let i = 0; i < n; i++) d[i] = pcm[i * ch + c] / 32768; }
  const src = actx.createBufferSource(); src.buffer = ab; src.connect(gainNode);
  const t = Math.max(actx.currentTime + 0.12, nextT);
  src.start(t); nextT = t + n / rate;
}
const cv = $('spec'), cx = cv.getContext('2d');
const STOPS = [[0, [8, 10, 30]], [0.25, [40, 30, 120]], [0.5, [30, 140, 160]], [0.75, [120, 210, 90]], [0.9, [250, 230, 60]], [1, [255, 255, 255]]];
function cmap(t) {
  t = Math.max(0, Math.min(1, t));
  for (let i = 1; i < STOPS.length; i++) if (t <= STOPS[i][0]) {
    const [t0, a] = STOPS[i - 1], [t1, b] = STOPS[i], u = (t - t0) / (t1 - t0);
    return [a[0] + (b[0] - a[0]) * u, a[1] + (b[1] - a[1]) * u, a[2] + (b[2] - a[2]) * u];
  }
  return STOPS[STOPS.length - 1][1];
}
let specPx = [0, 0];
function fitSpec() {
  const r = cv.getBoundingClientRect(), dpr = Math.min(2, window.devicePixelRatio || 1);
  const w = Math.max(50, Math.round(r.width * dpr)), h = Math.max(30, Math.round(r.height * dpr));
  if (cv.width !== w || cv.height !== h) { cv.width = w; cv.height = h; cx.fillStyle = '#0b0f14'; cx.fillRect(0, 0, w, h); }
  specPx = [w, h];
}
function drawSpec(buf) {
  fitSpec();
  const dv = new DataView(buf);
  const nb = dv.getUint16(5, true), line = new Uint8Array(buf, 7, nb);
  const [w, h] = specPx, step = 2;
  cx.drawImage(cv, -step, 0);
  const img = cx.createImageData(step, h);
  for (let y = 0; y < h; y++) {
    const v = line[Math.min(nb - 1, Math.floor((h - 1 - y) / h * nb))];
    const c = cmap(((-130 + v * 0.5) + 80) / 60);
    for (let x = 0; x < step; x++) { const o = (y * step + x) * 4; img.data[o] = c[0]; img.data[o + 1] = c[1]; img.data[o + 2] = c[2]; img.data[o + 3] = 255; }
  }
  cx.putImageData(img, w - step, 0);
}
function onBinary(buf) {
  const t = new Uint8Array(buf, 0, 1)[0];
  if (t === 65) playFrame(buf); else if (t === 83) drawSpec(buf);
}

// ------------------------------------------------------------------ UI wiring
function setTab(t) {
  S.tab = t;
  for (const b of $('tabs').children) b.classList.toggle('on', b.dataset.tab === t);
  for (const p of document.querySelectorAll('.pane')) p.classList.toggle('hidden', p.id !== 'pane-' + t);
}
function renderAll() { renderTable(); renderMessages(); renderWx(); renderDetail(); $('nSt').textContent = S.stations.size; }

function applyFreq() {
  const v = parseFloat($('freqIn').value.replace(',', '.'));
  if (Number.isFinite(v) && v > 1 && v < 2200) send({type: 'channel', freq_hz: Math.round(v * 1e6)});
}

function init() {
  $('preset').innerHTML = PRESETS.map((p, i) => `<option value="${i}">${p.n}</option>`).join('');
  $('preset').onchange = () => { const p = PRESETS[+$('preset').value]; if (p.f != null) send({type: 'channel', freq_hz: Math.round(p.f * 1e6)}); else $('freqIn').focus(); };
  $('freqIn').addEventListener('keydown', e => { if (e.key === 'Enter') { applyFreq(); $('freqIn').blur(); } });
  $('freqIn').addEventListener('change', applyFreq);
  $('bwSel').onchange = () => send({type: 'channel', bw: +$('bwSel').value});
  $('gainAuto').onchange = () => { $('gain').disabled = $('gainAuto').checked; send({type: 'hardware', gain: $('gainAuto').checked ? null : +$('gain').value}); };
  $('gain').oninput = () => { $('gainV').textContent = (+$('gain').value).toFixed(1); };
  $('gain').onchange = () => send({type: 'hardware', gain: +$('gain').value});
  $('audioBtn').onclick = () => {
    S.audio = !S.audio;
    if (S.audio) { ensureAudio(); nextT = 0; }
    $('audioBtn').classList.toggle('on', S.audio); $('audioBtn').textContent = S.audio ? '🔊 Listening' : '🔈 Listen';
    send({type: 'audio', enabled: S.audio});
  };
  $('vol').oninput = () => { if (gainNode) gainNode.gain.value = +$('vol').value; };
  $('homeLat').onchange = $('homeLon').onchange = homeFromInputs;
  $('homeClr').onclick = () => setHome(NaN, NaN);
  $('homeGeo').onclick = () => {
    if (!navigator.geolocation) { banner('The browser does not offer geolocation.', true); return; }
    navigator.geolocation.getCurrentPosition(p => { setHome(p.coords.latitude, p.coords.longitude); if (map) map.setView(p.coords.latitude, p.coords.longitude, 9); },
      e => { banner('Could not get the location: ' + e.message, true); setTimeout(() => banner(null), 4000); }, {timeout: 8000});
  };
  $('clearBtn').onclick = () => { if (confirm('Clear packets, stations and messages?')) send({type: 'clear'}); };
  $('fitBtn').onclick = () => { if (map) map.fitMarkers(); };
  $('optTracks').onchange = $('optLabels').onchange = () => { S.mapDirty = true; syncMap(); };
  $('chips').innerHTML = GROUPS.map(([k, n]) => `<span class="chip on t-${k}" data-k="${k}">${n}</span>`).join('');
  $('chips').onclick = e => {
    const c = e.target.closest('.chip'); if (!c) return;
    c.classList.toggle('on'); if (c.classList.contains('on')) S.hidden.delete(c.dataset.k); else S.hidden.add(c.dataset.k);
    rebuildLog();
  };
  $('logFilter').oninput = rebuildLog;
  $('logPause').onchange = () => { if (!$('logPause').checked) rebuildLog(); };
  $('log').onclick = e => { const l = e.target.closest('.ln'); if (l && l.dataset.src) select(l.dataset.src, true); };
  $('tabs').onclick = e => { const b = e.target.closest('button'); if (b) setTab(b.dataset.tab); };
  $('stFilter').oninput = renderTable;
  $('stTable').tHead.onclick = e => {
    const th = e.target.closest('th'); if (!th) return;
    S.sort = S.sort.k === th.dataset.k ? {k: th.dataset.k, asc: !S.sort.asc} : {k: th.dataset.k, asc: th.dataset.k === 'call' || th.dataset.k === 'symbol'};
    renderTable();
  };
  $('stTable').tBodies[0].onclick = e => { const r = e.target.closest('tr.st'); if (r) select(r.dataset.call, true); };
  $('wxList').onclick = e => { const c = e.target.closest('.wx'); if (c) select(c.dataset.call, true); };
  try { const h = JSON.parse(localStorage.getItem('aprs.home') || 'null'); if (h && h.length === 2) S.home = h; } catch (e) { /* ignore */ }
  if (S.home) { $('homeLat').value = S.home[0].toFixed(5); $('homeLon').value = S.home[1].toFixed(5); }
  initMap();
  window.addEventListener('resize', fitSpec);
  fitSpec();
  setInterval(() => { renderTable(); renderWx(); renderDetail(); }, 5000);
  const loop = () => { syncMap(); requestAnimationFrame(loop); };
  loop();
  connect();
}
init();
})();
