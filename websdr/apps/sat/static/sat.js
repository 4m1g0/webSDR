'use strict';
/* Satellites app UI. Protocol: see websdr/apps/sat/app.py (module docstring). Plain JS, no libraries. */
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s == null ? '' : s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const LS_OBS = 'sat.observer', LS_CFG = 'sat.cfg';
const load = (k, d) => { try { return JSON.parse(localStorage.getItem(k)) ?? d; } catch (e) { return d; } };
const DEF_CFG = { sats: {}, min_el: 10, auto: { armed: false, min_el: 25, record_audio: true, record_iq: false, preempt: true } };
const S = { ws: null, state: null, passes: [], sel: null, detail: null, live: null, gallery: [], t0: 0, now0: 0, speed: 1,
  saved: localStorage.getItem(LS_CFG) !== null, 
  cfg: load(LS_CFG, JSON.parse(JSON.stringify(DEF_CFG))),
  obs: load(LS_OBS, null), map: null, canvas: { w: 0, h: 0 }, retry: 0 };
const TOKEN = new URLSearchParams(location.search).get('token');

/* ------------------------------------------------------------------ time (server clock; accelerated in demo) */
const serverNow = () => S.now0 + (performance.now() - S.t0) / 1000 * S.speed;
const fmtTime = (t) => { const d = new Date(t * 1000), n = new Date(serverNow() * 1000);
  const day = d.toDateString() === n.toDateString() ? '' : d.toLocaleDateString([], { weekday: 'short' }) + ' ';
  return day + d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }); };
const fmtDur = (s) => { s = Math.max(0, Math.round(s)); return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0'); };
const fmtIn = (s) => { const a = Math.abs(s), h = Math.floor(a / 3600), m = Math.floor(a % 3600 / 60), x = Math.floor(a % 60);
  return (s < 0 ? '-' : '') + (h ? h + 'h ' : '') + (h || m ? m + 'm ' : '') + (h ? '' : x + 's'); };
const mhz = (f) => (f / 1e6).toFixed(4);

let trackTimer = 0;
function loadTracksSoon() { clearTimeout(trackTimer); trackTimer = setTimeout(loadTracks, 400); }

/* ------------------------------------------------------------------ websocket */
function wsUrl() { const u = new URL('ws', location.href); u.protocol = u.protocol === 'https:' ? 'wss:' : 'ws:';
  if (TOKEN) u.searchParams.set('token', TOKEN); return u.toString(); }
function send(o) { if (S.ws && S.ws.readyState === 1) S.ws.send(JSON.stringify(o)); }
function connect() {
  const ws = new WebSocket(wsUrl()); ws.binaryType = 'arraybuffer'; S.ws = ws;
  ws.onopen = () => { S.retry = 0; $('dot').classList.add('on'); $('connText').textContent = 'Connected'; sendConfig(); };
  ws.onclose = () => { $('dot').classList.remove('on'); $('connText').textContent = 'Disconnected, retrying…';
    setTimeout(connect, Math.min(8000, 800 * (++S.retry))); };
  ws.onmessage = (e) => (typeof e.data === 'string' ? onJson(JSON.parse(e.data)) : onBinary(e.data));
}
function sendConfig() {
  const c = S.cfg;
  const m = { type: 'config' };
  if (S.saved) Object.assign(m, { sats: c.sats, min_el: c.min_el, auto: c.auto });   // until the user changes something, the server's values stand
  if (S.obs) m.observer = S.obs;              // never sent when unset: a position already held by the server is kept
  send(m);
}
function saveCfg() { S.saved = true; localStorage.setItem(LS_CFG, JSON.stringify(S.cfg)); sendConfig(); }
function banner(msg, err) { const b = $('banner'); b.textContent = msg || ''; b.classList.toggle('hidden', !msg); b.classList.toggle('err', !!err); }

function onJson(m) {
  switch (m.type) {
    case 'state': onState(m); break;
    case 'passes': S.passes = m.passes; loadTracksSoon(); $('passNote').textContent = m.error ? ' · ' + m.error : ''; renderPasses(); break;
    case 'live': S.live = m; drawLive(); break;
    case 'detail': S.detail = m; renderDetail(); break;
    case 'image_start': startImage(m); break;
    case 'decoder_status': $('decStatus').textContent = m.text || ''; break;
    case 'image_done': break;
    case 'gallery': S.gallery = m.entries; renderGallery(); break;
    case 'stopped': $('decStatus').textContent = m.reason || ''; break;
    case 'error': banner(m.message, true); setTimeout(() => banner(''), 8000); break;
  }
}

function onState(m) {
  const satsChanged = !S.state || JSON.stringify((m.sats || []).map((x) => [x.catnr, x.enabled])) !== JSON.stringify((S.state.sats || []).map((x) => [x.catnr, x.enabled]));
  S.state = m;
  if (satsChanged) loadTracksSoon(); S.t0 = performance.now(); S.now0 = m.clock.now; S.speed = m.clock.speed || 1;
  const tag = $('clockTag'); tag.classList.toggle('hidden', !m.clock.demo);
  if (m.clock.demo) tag.textContent = 'demo · clock ×' + m.clock.speed;
  const r = m.receiver || {};
  if (m.clock.demo && !S.demoArmed) { S.demoArmed = true; if (!S.cfg.auto.armed) { S.cfg.auto.armed = true; bindOpts(); sendConfig(); } }
  $('stopBtn').disabled = !r.running; $('listenBtn').disabled = !!r.running;
  $('sigBar').style.width = r.running ? Math.max(0, Math.min(100, (r.level_db + 70) / 60 * 100)) + '%' : '0';
  $('rxTxt').textContent = r.running
    ? `${r.label} · ${r.decoder.toUpperCase()}${r.auto ? ' (scheduled)' : ''} · ${mhz(r.target_hz || r.freq_hz)} MHz · ${r.retunes} retunes`
    : (m.error ? '⚠ ' + m.error : 'idle (no receiver held)');
  if (r.running && r.status) $('decStatus').textContent = r.status;
  const t = m.tle, n = Object.values(t.sats).filter(Boolean).length;
  const ages = Object.values(t.sats).filter(Boolean).map((x) => x.age_h);
  $('tleTxt').textContent = n ? `${n} sets, ${ages.length ? Math.round(Math.min(...ages)) : '?'} h old` + (t.last_error ? ' · offline/failed: using cache' : '') : (t.last_error ? 'no data: ' + t.last_error : 'no data yet');
  $('tleTxt').title = t.last_error || ('cache: ' + t.cache);
  if (m.error && !r.running) banner(m.error, true); else if (!m.error) banner('');
  if (!S.saved && m.config) { S.cfg.min_el = m.config.min_el; Object.assign(S.cfg.auto, m.config.auto); bindOpts(); }
  if (!S.sel && r.running && r.catnr != null) { const q = S.passes.find((x) => x.catnr === r.catnr && x.aos - 60 <= serverNow() && serverNow() <= x.los + 60); if (q) selectPass(q.key); }
  if (!S.obs && m.observer) { setObs(m.observer, false); if (S.map) S.map.setView(m.observer.lat, m.observer.lon, 4); }
  demoHint(); buildDecoders(); renderSats(); renderPasses(); renderDetail(true);
}

function demoHint() {
  const h = $('demoHint'); if (!S.state || !S.state.clock.demo) return h.classList.add('hidden');
  const now = serverNow(), r = S.state.receiver || {};
  const next = S.passes.filter((p) => catOf(p.catnr) && catOf(p.catnr).demo && p.los > now).sort((a, b) => a.aos - b.aos)[0];
  let t;
  if (r.running) t = `Demo: receiving ${r.label}. The image builds up line by line in the live preview and is saved to the gallery when the pass ends.`;
  else if (next) t = `Demo: a synthetic ${next.label} pass starts ${next.aos > now ? 'in ' + fmtIn((next.aos - now) / S.speed) : 'now'} (demo clock ×${S.speed}). It is received automatically (scheduler armed); the image appears in the live preview and the gallery. You can also select the pass and press “Listen now”.`;
  else t = 'Demo: preparing synthetic passes over the demo position…';
  h.textContent = t; h.classList.remove('hidden');
}
setInterval(() => { try { demoHint(); } catch (e) {} }, 1000);

/* ------------------------------------------------------------------ observer */
function setObs(o, push) {
  S.obs = o; if (o) localStorage.setItem(LS_OBS, JSON.stringify(o)); else localStorage.removeItem(LS_OBS);
  $('obsLat').value = o ? o.lat : ''; $('obsLon').value = o ? o.lon : ''; $('obsAlt').value = o ? o.alt : '';
  if (S.map) S.map.setHome(o ? o.lat : null, o ? o.lon : null);
  $('passEmpty').classList.toggle('hidden', !!o && S.passes.length > 0);
  if (push !== false) sendConfig();
}
function readObs() {
  const lat = parseFloat($('obsLat').value.replace(',', '.')), lon = parseFloat($('obsLon').value.replace(',', '.'));
  const alt = parseFloat(($('obsAlt').value || '0').replace(',', '.')) || 0;
  if (!isFinite(lat) || !isFinite(lon) || Math.abs(lat) > 90 || Math.abs(lon) > 180) return;
  setObs({ lat: +lat.toFixed(5), lon: +lon.toFixed(5), alt: Math.round(alt) });
  if (S.map) S.map.setView(lat, lon, 4);
}
for (const id of ['obsLat', 'obsLon', 'obsAlt']) $(id).addEventListener('change', readObs);
$('obsClr').onclick = () => { setObs(null, false); send({ type: 'config', observer: null }); S.passes = []; renderPasses(); };
$('obsGeo').onclick = () => {
  if (!navigator.geolocation) return banner('This browser has no geolocation support: type the coordinates.', true);
  navigator.geolocation.getCurrentPosition((p) => {
    setObs({ lat: +p.coords.latitude.toFixed(5), lon: +p.coords.longitude.toFixed(5), alt: Math.round(p.coords.altitude || 0) });
    if (S.map) S.map.setView(p.coords.latitude, p.coords.longitude, 4);
  }, (e) => banner('Geolocation failed (' + e.message + '). Type the coordinates instead.', true), { timeout: 10000, maximumAge: 600000 });
};

/* ------------------------------------------------------------------ scheduler / options */
function bindOpts() {
  const a = S.cfg.auto;
  $('autoOn').checked = !!a.armed; $('autoEl').value = a.min_el; $('optAudio').checked = !!a.record_audio;
  $('optIq').checked = !!a.record_iq; $('optPre').checked = a.preempt !== false; $('listEl').value = S.cfg.min_el;
  const upd = () => { a.armed = $('autoOn').checked; a.min_el = +$('autoEl').value || 0; a.record_audio = $('optAudio').checked;
    a.record_iq = $('optIq').checked; a.preempt = $('optPre').checked; S.cfg.min_el = +$('listEl').value || 0; saveCfg(); };
  for (const id of ['autoOn', 'autoEl', 'optAudio', 'optIq', 'optPre', 'listEl']) $(id).onchange = upd;
}

/* ------------------------------------------------------------------ TLE */
$('tleRef').onclick = () => { send({ type: 'tle_refresh' }); $('tleTxt').textContent = 'updating…'; };
$('tlePaste').onclick = () => $('tleDlg').showModal();
$('tleFile').onchange = async (e) => { const f = e.target.files[0]; if (f) $('tleText').value = await f.text(); };
$('tleOk').onclick = () => { const t = $('tleText').value.trim(); if (t) send({ type: 'tle_text', text: t }); };

/* ------------------------------------------------------------------ passes table */
function catOf(catnr) { return (S.state ? S.state.sats : []).find((s) => s.catnr === catnr); }
function renderPasses() {
  const tb = document.querySelector('#passTbl tbody'); tb.innerHTML = '';
  const now = serverNow(), obs = !!S.obs;
  const list = S.passes.filter((p) => p.los > now);
  $('passEmpty').classList.toggle('hidden', obs && list.length > 0);
  $('passEmpty').textContent = !obs ? 'Enter your position to list passes.' : (S.state && Object.values(S.state.tle.sats).every((x) => !x) ? 'No orbital data yet: use Update or paste TLEs.' : 'No passes in the next 48 h with the current filters.');
  for (const p of list) {
    const tr = document.createElement('tr');
    const live = p.aos <= now && now <= p.los;
    tr.className = (p.viable === false ? 'low ' : '') + (live ? 'now ' : '') + (S.sel === p.key ? 'sel' : '');
    const dec = p.status === 'decommissioned' ? ' <span class="badge warn" title="' + esc(p.status_text) + '">may be silent</span>' : '';
    tr.innerHTML = `<td>${esc(p.label)}${dec}${p.warn ? ' <span class="badge warn" title="' + esc(p.warn) + '">old TLE</span>' : ''}</td>` +
      `<td class="num">${fmtTime(p.aos)}</td><td class="num">${fmtTime(p.los)}</td><td class="num">${fmtDur(p.duration)}</td>` +
      `<td class="num">${p.max_el.toFixed(0)}°</td><td class="num">${mhz(p.freq_hz)} · ${esc(p.decoder.toUpperCase())}</td>` +
      `<td>${p.auto ? '<span class="badge rec" title="Will be recorded">⏺ auto</span>' : ''}</td>`;
    tr.title = p.note + (p.warn ? '\n' + p.warn : '');
    tr.onclick = () => selectPass(p.key);
    tb.appendChild(tr);
  }
  const nx = list.find((p) => p.aos > now) || list[0];
  $('nextTxt').textContent = nx ? ` · next: ${nx.label} ${nx.aos > now ? 'in ' + fmtIn(nx.aos - now) : 'now'}` : '';
}
function selectPass(key) { S.sel = key; S.detail = null; send({ type: 'select', key }); renderPasses(); }

/* ------------------------------------------------------------------ sky plot + doppler + map */
function selPass() { return S.passes.find((p) => p.key === S.sel) || null; }
function activeCat() {
  const r = S.state && S.state.receiver;
  if (r && r.running && r.catnr != null) return r.catnr;
  const p = selPass(); if (p) return p.catnr;
  return null;
}
function renderDetail(soft) {
  const p = selPass(), d = S.detail && S.detail.key === S.sel ? S.detail : null;
  $('selTitle').textContent = p ? `${p.label} · max ${p.max_el.toFixed(0)}°` : 'Sky view';
  $('selSub').textContent = p ? `${fmtTime(p.aos)} → ${fmtTime(p.los)}` : '';
  $('antNote').textContent = p ? p.note + (p.status === 'decommissioned' ? ' ' + p.status_text + '.' : '') : '';
  if (d && !soft) updateTrack(d);
  drawSky(); drawDopp();
}
/* ------------------------------------------------------------------ ground tracks on the map */
const TRACK_COLORS = ['#c792ea', '#6ad1a0', '#f78c6c', '#82aaff', '#ffcb6b', '#ff8fa3', '#7fdbca', '#d4a5ff'];
function satColor(catnr) {
  const list = (S.state && S.state.sats ? S.state.sats : []).map((x) => x.catnr).sort((a, b) => a - b);
  const i = list.indexOf(catnr); return TRACK_COLORS[(i < 0 ? catnr : i) % TRACK_COLORS.length];
}
function hhmm(t) { return new Date(t * 1000).toTimeString().slice(0, 5); }
function loadTracks() {
  if (!S.map) return;
  const u = new URL('api/tracks?minutes=' + (S.trackMin || 100), location.href); if (TOKEN) u.searchParams.set('token', TOKEN);
  fetch(u).then((r) => r.json()).then((d) => { S.tracks = d; drawTracks(); }).catch(() => {});
}
/* Where each satellite has been (dim, dashed) and will go (solid); the stretches above YOUR horizon are drawn thick and
   labelled with the time they start, so you can see where and when it will pass over you. */
function drawTracks() {
  if (!S.map || !S.tracks) return;
  S.map.removePathsWhere((id) => id.startsWith('trk'));
  for (const id of [...S.map.markers.keys()]) if (id.startsWith('aos')) S.map.removeMarker(id);
  const now = S.tracks.now, sel = activeCat();
  for (const tr of S.tracks.tracks) {
    const col = satColor(tr.catnr), me = tr.catnr === sel, past = [], fut = [];
    for (const q of tr.points) (q[3] <= now ? past : fut).push(q);
    if (past.length) S.map.setPath('trkP' + tr.catnr, { points: past, color: col, width: 1.2, alpha: 0.35, dash: [3, 5] });
    let run = [], vis = null, n = 0;
    const flush = () => {
      if (run.length > 1 || (run.length === 1 && vis !== null)) {
        const pts = run.length === 1 ? [run[0], run[0]] : run;
        S.map.setPath('trkF' + tr.catnr + '_' + (n++), vis
          ? { points: pts, color: col, width: me ? 4 : 3, alpha: 0.95 }
          : { points: pts, color: col, width: me ? 2 : 1.4, alpha: me ? 0.7 : 0.5, dash: [7, 6] });
        if (vis && S.obs) S.map.setMarker('aos' + tr.catnr + '_' + n, { lat: pts[0][0], lon: pts[0][1], kind: 'dot', color: col, label: tr.label + ' ' + hhmm(pts[0][3]) });
      }
    };
    for (const q of fut) {
      const v = !!q[2];
      if (vis !== null && v !== vis) { run.push(q); flush(); run = [q]; vis = v; continue; }   // share the boundary point: no gap
      vis = v; run.push(q);
    }
    flush();
  }
  const d = S.detail && S.detail.key === S.sel ? S.detail : null;
  if (d) S.map.setPath('trkSel', { points: d.track, color: '#ffb84d', width: 4.5, alpha: 0.9 });
}
function fitPoints(pts) {
  if (!S.map || !pts.length) return;
  let la0 = 90, la1 = -90, lo0 = 180, lo1 = -180;
  for (const q of pts) { la0 = Math.min(la0, q[0]); la1 = Math.max(la1, q[0]); lo0 = Math.min(lo0, q[1]); lo1 = Math.max(lo1, q[1]); }
  const w = Math.max(200, S.map.w || 600), h = Math.max(150, S.map.h || 400);
  const zx = Math.log2(w / 256 * 360 / Math.max(5, (lo1 - lo0) * 1.3)), zy = Math.log2(h / 256 * 170 / Math.max(5, (la1 - la0) * 1.4));
  S.map.setView((la0 + la1) / 2, (lo0 + lo1) / 2, Math.max(2, Math.min(7, Math.floor(Math.min(zx, zy) - 0.6))));
}
function updateTrack(d) {
  if (!S.map) return;
  drawTracks();
  fitPoints(d.track);
}
function drawSky() {
  const c = $('sky'), g = c.getContext('2d'), W = c.width, cx = W / 2, R = W / 2 - 22;
  g.clearRect(0, 0, W, W); g.lineWidth = 1; g.strokeStyle = '#2a3441'; g.fillStyle = '#8b97a8'; g.font = '11px system-ui';
  for (const el of [0, 30, 60]) { g.beginPath(); g.arc(cx, cx, R * (90 - el) / 90, 0, 7); g.stroke(); if (el) g.fillText(el + '°', cx + 3, cx - R * (90 - el) / 90 - 2); }
  g.beginPath(); g.moveTo(cx - R, cx); g.lineTo(cx + R, cx); g.moveTo(cx, cx - R); g.lineTo(cx, cx + R); g.stroke();
  g.textAlign = 'center'; g.textBaseline = 'middle'; g.fillStyle = '#e6ebf2';
  g.fillText('N', cx, cx - R - 11); g.fillText('S', cx, cx + R + 11); g.fillText('E', cx + R + 11, cx); g.fillText('W', cx - R - 11, cx);
  const xy = (az, el) => { const r = R * (90 - Math.max(0, el)) / 90, a = az * Math.PI / 180; return [cx + r * Math.sin(a), cx - r * Math.cos(a)]; };
  const d = S.detail && S.detail.key === S.sel ? S.detail : null;
  if (d) {
    g.strokeStyle = '#ffb84d'; g.lineWidth = 2; g.beginPath();
    d.sky.forEach((q, i) => { const [x, y] = xy(q[0], q[1]); if (i) g.lineTo(x, y); else g.moveTo(x, y); }); g.stroke();
    const a = xy(d.sky[0][0], d.sky[0][1]); g.fillStyle = '#3ddc97'; g.beginPath(); g.arc(a[0], a[1], 4, 0, 7); g.fill();
    const e = xy(d.sky[d.sky.length - 1][0], d.sky[d.sky.length - 1][1]); g.fillStyle = '#ff6b6b'; g.beginPath(); g.arc(e[0], e[1], 4, 0, 7); g.fill();
  }
  if (S.live && S.obs) for (const s of S.live.sats) {
    if (s.el == null || s.el < 0) continue;
    const [x, y] = xy(s.az, s.el), me = s.catnr === activeCat();
    g.fillStyle = me ? '#4cc2ff' : '#8b97a8'; g.beginPath(); g.arc(x, y, me ? 6 : 4, 0, 7); g.fill();
    g.textAlign = 'left'; g.fillStyle = '#e6ebf2'; g.fillText(s.label, x + 8, y);
  }
}
function drawDopp() {
  const c = $('dopp'), g = c.getContext('2d'), W = c.width, H = c.height; g.clearRect(0, 0, W, H);
  const d = S.detail && S.detail.key === S.sel ? S.detail : null; if (!d) return;
  const v = d.doppler.map((q) => q[1]), mx = Math.max(500, ...v.map(Math.abs));
  g.strokeStyle = '#2a3441'; g.beginPath(); g.moveTo(0, H / 2); g.lineTo(W, H / 2); g.stroke();
  g.strokeStyle = '#4cc2ff'; g.lineWidth = 2; g.beginPath();
  v.forEach((y, i) => { const px = 4 + (W - 8) * i / (v.length - 1), py = H / 2 - y / mx * (H / 2 - 6); if (i) g.lineTo(px, py); else g.moveTo(px, py); }); g.stroke();
  g.fillStyle = '#8b97a8'; g.font = '10px system-ui'; g.fillText('+' + (mx / 1000).toFixed(1) + ' kHz', 4, 10); g.fillText('−' + (mx / 1000).toFixed(1) + ' kHz', 4, H - 3);
  const p = selPass(); if (p) { const f = (serverNow() - p.aos) / (p.los - p.aos); if (f >= 0 && f <= 1) { g.strokeStyle = '#ffb84d'; g.lineWidth = 1; const x = 4 + (W - 8) * f; g.beginPath(); g.moveTo(x, 0); g.lineTo(x, H); g.stroke(); } }
}
function drawLive() {
  if (!S.live) return;
  const id = activeCat(), s = S.live.sats.find((x) => x.catnr === id);
  const r = S.state && S.state.receiver;
  if (r && r.running && r.az != null) {
    $('lvAz').textContent = r.az.toFixed(0) + '°'; $('lvEl').textContent = r.el.toFixed(1) + '°'; $('lvRng').textContent = r.range_km.toFixed(0) + ' km';
    $('lvDop').textContent = (r.doppler_hz >= 0 ? '+' : '') + r.doppler_hz.toFixed(0) + ' Hz'; $('lvFreq').textContent = mhz(r.target_hz) + ' MHz (nominal ' + mhz(r.freq_hz) + ')';
  } else if (s && s.az != null) {
    $('lvAz').textContent = s.az.toFixed(0) + '°'; $('lvEl').textContent = s.el.toFixed(1) + '°'; $('lvRng').textContent = s.range_km.toFixed(0) + ' km';
    $('lvDop').textContent = (s.doppler_hz >= 0 ? '+' : '') + s.doppler_hz.toFixed(0) + ' Hz';
    $('lvFreq').textContent = s.el > 0 ? mhz(s.freq_hz + s.doppler_hz) + ' MHz' : 'below the horizon';
  } else for (const k of ['lvAz', 'lvEl', 'lvRng', 'lvDop', 'lvFreq']) $(k).textContent = '—';
  drawSky(); drawDopp(); renderPasses();
  if (S.map) for (const x of S.live.sats) S.map.setMarker('sat' + x.catnr, { lat: x.lat, lon: x.lon, kind: 'dot', color: x.catnr === id ? '#4cc2ff' : satColor(x.catnr), label: x.label, selected: x.catnr === id });
}

/* ------------------------------------------------------------------ live image */
function ensureCanvas(w, h) {
  const c = $('live'); if (c.width !== w || c.height < h) {
    const old = c.width === w && c.height > 0 ? c.getContext('2d').getImageData(0, 0, c.width, c.height) : null;
    c.width = w; c.height = Math.max(h, 1); if (old) c.getContext('2d').putImageData(old, 0, 0);
  }
  c.style.display = 'block'; $('liveEmpty').classList.add('hidden');
}
function startImage(m) {
  const c = $('live'); c.width = m.width; c.height = m.height || 64; c.getContext('2d').fillStyle = '#14181e';
  c.getContext('2d').fillRect(0, 0, c.width, c.height); c.style.display = 'block'; $('liveEmpty').classList.add('hidden');
  $('decStatus').textContent = (m.mode || '') + (m.forced ? ' (forced)' : '') + ' receiving';
}
function onBinary(buf) {
  const v = new DataView(buf), t = v.getUint8(0);
  if (t === 0x52) {            // 'R' rows
    const y0 = v.getUint16(1, true), w = v.getUint16(3, true), n = v.getUint8(5);
    ensureCanvas(w, y0 + n + (y0 + n > $('live').height ? 256 : 0));
    const c = $('live'), g = c.getContext('2d'), img = g.createImageData(w, n), src = new Uint8Array(buf, 6);
    for (let i = 0, j = 0; i < w * n; i++, j += 3) { img.data[i * 4] = src[j]; img.data[i * 4 + 1] = src[j + 1]; img.data[i * 4 + 2] = src[j + 2]; img.data[i * 4 + 3] = 255; }
    g.putImageData(img, 0, y0);
  } else if (t === 0x50) {     // 'P' png snapshot
    createImageBitmap(new Blob([buf.slice(1)], { type: 'image/png' })).then((bm) => { ensureCanvas(bm.width, bm.height); $('live').getContext('2d').drawImage(bm, 0, 0); });
  }
}

/* ------------------------------------------------------------------ reception controls */
function buildDecoders() {
  const s = $('decSel'), cur = s.value; if (s.dataset.built) return; s.dataset.built = '1';
  const names = { sstv: 'SSTV (ISS, amateur)', apt: 'NOAA APT', lrpt: 'Meteor LRPT' }, av = S.state.decoders;
  s.innerHTML = Object.keys(names).map((k) => `<option value="${k}" ${av[k] ? '' : 'disabled'}>${names[k]}${av[k] ? '' : ' (not installed)'}</option>`).join('');
  $('modeSel').innerHTML = '<option value="auto">Mode: auto (VIS)</option>' + S.state.modes.map((m) => `<option>${m}</option>`).join('');
  s.value = cur || 'sstv';
}
$('modeSel').onchange = () => send({ type: 'sstv_mode', mode: $('modeSel').value });
$('listenBtn').onclick = () => {
  const p = selPass(); if (!p) return banner('Select a pass in the list first (or use "Receive frequency").', true);
  send({ type: 'start', catnr: p.catnr, decoder: p.decoder, pass_key: p.key, mode: $('modeSel').value === 'auto' ? null : $('modeSel').value });
};
$('freqBtn').onclick = () => {
  const f = parseFloat($('freqIn').value.replace(',', '.')) * 1e6; if (!isFinite(f)) return banner('Enter a frequency in MHz.', true);
  send({ type: 'start', freq_hz: f, decoder: $('decSel').value, mode: $('modeSel').value === 'auto' ? null : $('modeSel').value });
};
$('stopBtn').onclick = () => send({ type: 'stop' });

/* ------------------------------------------------------------------ satellites list */
function renderSats() {
  if (!S.state) return; const box = $('satList');
  if (box.contains(document.activeElement) && document.activeElement.tagName === 'INPUT') return;
  box.innerHTML = '';
  for (const s of S.state.sats) {
    const d = document.createElement('div'); d.className = 'sat' + (s.status === 'decommissioned' ? ' dec' : '');
    const opts = Object.keys(S.state.decoders).map((k) => `<option value="${k}" ${k === s.decoder ? 'selected' : ''}>${k.toUpperCase()}</option>`).join('');
    d.innerHTML = `<div class="row"><label class="chk"><input type="checkbox" data-k="enabled" ${s.enabled ? 'checked' : ''}><span class="nm">${esc(s.label)}</span></label>` +
      `<span class="badge">${esc(s.catnr)}</span><span style="flex:1"></span><input type="text" data-k="freq" size="9" value="${mhz(s.freq_hz)}" class="freqin" style="width:86px;font-size:12px"><span class="muted">MHz</span>` +
      `<select data-k="decoder">${opts}</select></div><div class="nt">${esc(s.note)}${s.decoder_available ? '' : ' <b>Decoder not installed.</b>'}</div>`;
    const set = (patch) => { S.cfg.sats[s.catnr] = Object.assign(S.cfg.sats[s.catnr] || {}, patch); saveCfg(); };
    d.querySelector('[data-k=enabled]').onchange = (e) => set({ enabled: e.target.checked });
    d.querySelector('[data-k=decoder]').onchange = (e) => set({ decoder: e.target.value });
    d.querySelector('[data-k=freq]').onchange = (e) => { const f = parseFloat(e.target.value.replace(',', '.')) * 1e6; if (isFinite(f)) set({ freq_hz: f }); };
    box.appendChild(d);
  }
}

/* ------------------------------------------------------------------ gallery */
function renderGallery() {
  const g = $('gallery'); g.innerHTML = ''; $('galCount').textContent = S.gallery.length ? S.gallery.length + ' images' : '';
  if (!S.gallery.length) g.innerHTML = '<div class="empty" style="grid-column:1/-1">Decoded images are saved in ~/.local/share/websdr/sat/</div>';
  for (const e of S.gallery) {
    const f = document.createElement('figure'), t = new Date(e.time * 1000);
    f.innerHTML = `<img src="api/gallery/${encodeURIComponent(e.files[0])}" alt=""><figcaption>${esc(e.satellite)} · ${esc(e.mode)}<br>${t.toLocaleString([], { dateStyle: 'short', timeStyle: 'short' })}${e.complete ? '' : ' · partial'}${e.demo ? ' · demo' : ''}</figcaption>`;
    f.onclick = () => openViewer(e); g.appendChild(f);
  }
}
function openViewer(e) {
  $('vTitle').textContent = `${e.satellite} · ${e.mode}`; $('vImg').src = 'api/gallery/' + encodeURIComponent(e.files[0]);
  $('vDl').href = 'api/gallery/' + encodeURIComponent(e.files[0]); $('vDl').download = e.files[0];
  const p = e.pass; $('vMeta').textContent = `${new Date(e.time * 1000).toLocaleString()} · ${mhz(e.freq_hz)} MHz · ${e.width}×${e.height}` + (p ? ` · pass max ${p.max_el}°` : '') + (e.complete ? '' : ' · incomplete') + (e.demo ? ' · synthetic demo signal' : '');
  $('vExtra').innerHTML = e.files.slice(1).map((f) => `<a class="btn small" href="api/gallery/${encodeURIComponent(f)}" target="_blank">${esc(f.replace(e.id + '-', '').replace('.png', ''))}</a>`).join('') +
    (e.recordings || []).map((f) => `<a class="btn small" href="api/recordings/${encodeURIComponent(f)}" download>${esc(f.split('.').pop())}</a>`).join('');
  $('vDel').onclick = async () => { if (!confirm('Delete this image' + ((e.recordings || []).length ? ' and its recordings' : '') + '?')) return;
    await fetch('api/gallery/' + encodeURIComponent(e.id), { method: 'DELETE' }); $('imgDlg').close(); };
  $('imgDlg').showModal();
}
$('vClose').onclick = () => $('imgDlg').close();

/* ------------------------------------------------------------------ init */
function initMap() {
  try {
    S.map = new WsdrMap($('map'), { center: S.obs ? [S.obs.lat, S.obs.lon] : [40.4, -3.7], zoom: S.obs ? 5 : 4, tiles: WsdrMap.tilesPref(), home: S.obs ? [S.obs.lat, S.obs.lon] : null });
    WsdrMap.bindTiles(S.map, $('tilesOn'));
    WsdrMap.bindPick(S.map, $('obsPick'), (at) => setObs({ lat: at.lat, lon: at.lon, alt: S.obs ? S.obs.alt : 0 }));
  } catch (e) { $('mapMsg').textContent = 'Map unavailable'; $('mapMsg').classList.remove('hidden'); }
}
bindOpts(); initMap(); setObs(S.obs, false); connect();
setInterval(() => { renderPasses(); drawDopp(); }, 1000);
setInterval(loadTracks, 30000);
