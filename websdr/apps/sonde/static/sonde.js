/* Radiosondes UI: map with track, burst and estimated landing, list, detail, profile, spectrum, frame log. */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const Q = new URLSearchParams(location.search), TOKEN = Q.get('token');
  const url = path => path + (TOKEN ? '?token=' + encodeURIComponent(TOKEN) : '');
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const load = (k, d) => { try { return JSON.parse(localStorage.getItem(k)) ?? d; } catch (e) { return d; } };
  const save = (k, v) => { try { v == null ? localStorage.removeItem(k) : localStorage.setItem(k, JSON.stringify(v)); } catch (e) { /* private mode */ } };
  const UP = '#4cc2ff', DOWN = '#ffb84d', EST = '#d58cff', OK = '#3ddc97', MUTE = '#8b97a8', GRID = '#1d2530';
  const MAX_POINTS = 6000, MAX_LOG = 300, OLD = 60;                    // OLD: s without frames before a sonde is drawn faded
  const sondes = new Map(), tracks = new Map(), log = [];              // tracks: serial -> [[t, lat, lon, alt, speed, course, climb, temp, rh, p]]
  let ws = null, st = null, sel = null, home = null, fitted = false, placed = false, linked = false, errTimer = 0, dirty = true;
  const num = (v, d = 0, unit = '') => v == null ? '—' : Number(v).toFixed(d) + unit;
  const mhz = f => (f / 1e6).toFixed(3);
  const utc = t => new Date(t * 1000).toISOString().slice(11, 19);
  const span = s => s < 90 ? Math.round(s) + ' s' : s < 5400 ? Math.round(s / 60) + ' min' : (s / 3600).toFixed(1) + ' h';
  const compass = d => ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW'][Math.round(d / 45) % 8];

  // ---------------------------------------------------------------- map
  const opts = Object.assign({labels: true, follow: false}, load('sonde.opts', {}));
  const map = new WsdrMap($('map'), {center: [40.4, -3.7], zoom: 6, tiles: WsdrMap.tilesPref(), rings: [50, 100, 200, 300]});
  WsdrMap.bindTiles(map, $('tilesOn'));
  const icon = map._icon.bind(map);
  map._icon = (g, m) => {
    if (!['balloon', 'burst', 'landing'].includes(m.kind)) return icon(g, m);
    if (m.selected) { g.strokeStyle = '#fff'; g.lineWidth = 1.5; g.beginPath(); g.arc(0, 0, 14, 0, 2 * Math.PI); g.stroke(); }
    g.fillStyle = m.color; g.strokeStyle = '#0b0f14'; g.lineWidth = 1.2; g.beginPath();
    if (m.kind === 'balloon') {
      g.ellipse(0, -2, 6.5, 8, 0, 0, 2 * Math.PI); g.fill(); g.stroke();
      g.strokeStyle = m.color; g.beginPath(); g.moveTo(0, 6); g.lineTo(0, 11); g.stroke(); g.fillRect(-2, 10, 4, 3);
      return 11;
    }
    g.strokeStyle = m.color; g.lineWidth = 2.5;
    if (m.kind === 'burst') { g.moveTo(-5, -5); g.lineTo(5, 5); g.moveTo(5, -5); g.lineTo(-5, 5); }
    else { g.moveTo(0, -7); g.lineTo(7, 0); g.lineTo(0, 7); g.lineTo(-7, 0); g.closePath(); }
    g.stroke();
    return 9;
  };
  const serialOf = id => String(id).replace(/^[bl]\|/, '');
  map.on('select', id => { if (id !== '__home') select(serialOf(id)); });
  $('fitBtn').onclick = () => { map.fitMarkers(70); fitted = true; };
  for (const ev of ['pointerdown', 'wheel']) $('map').addEventListener(ev, () => { fitted = true; if (opts.follow) setOpt('follow', false); }, {passive: true});
  function setOpt(k, v) { opts[k] = v; $(k + 'On').checked = v; save('sonde.opts', opts); dirty = true; }
  for (const k of ['labels', 'follow']) { $(k + 'On').checked = opts[k]; $(k + 'On').onchange = e => setOpt(k, e.target.checked); }

  function drawMap() {
    const live = new Set(), paths = new Set();
    const mark = (id, m) => { live.add(id); map.setMarker(id, m); }, path = (id, p) => { paths.add(id); map.setPath(id, p); };
    for (const s of sondes.values()) {
      if (s.lat == null) continue;
      const on = s.serial === sel, dim = s.age > OLD, tr = tracks.get(s.serial) || [], alpha = dim ? 0.35 : on ? 0.95 : 0.6, w = on ? 3 : 2;
      const cut = s.burst ? tr.findIndex(p => p[0] >= s.burst.t) : -1, at = p => [p[1], p[2]];
      path('u|' + s.serial, {points: (cut < 0 ? tr : tr.slice(0, cut + 1)).map(at), color: UP, width: w, alpha});
      if (cut >= 0) path('d|' + s.serial, {points: tr.slice(cut).map(at), color: DOWN, width: w, alpha});
      mark(s.serial, {lat: s.lat, lon: s.lon, kind: 'balloon', color: s.phase === 'descent' ? DOWN : s.phase === 'landed' ? OK : UP, selected: on, dim,
        label: opts.labels ? `${s.serial} ${num(s.alt / 1000, 1)} km` : ''});
      if (s.burst) mark('b|' + s.serial, {lat: s.burst.lat, lon: s.burst.lon, kind: 'burst', color: '#ff6b6b', dim, label: on && opts.labels ? `Burst ${num(s.burst.alt / 1000, 1)} km` : ''});
      if (s.landing) {
        mark('l|' + s.serial, {lat: s.landing.lat, lon: s.landing.lon, kind: 'landing', color: EST, dim, label: on && opts.labels ? 'Landing (estimate)' : ''});
        path('l|' + s.serial, {points: [[s.lat, s.lon], [s.landing.lat, s.landing.lon]], color: EST, width: 1.5, alpha: on ? 0.8 : 0.4, dash: [6, 5]});
      }
    }
    for (const id of [...map.markers.keys()]) if (!live.has(id)) map.removeMarker(id);
    map.removePathsWhere(id => !paths.has(id));
    const s = sondes.get(sel);
    if (opts.follow && s && s.lat != null) map.setView(s.lat, s.lon);
    else if (!fitted && live.size && (!placed || [...map.markers.values()].some(m => { const [x, y] = map.project(m.lat, m.lon); return x < 10 || y < 10 || x > map.w - 10 || y > map.h - 10; }))) {
      placed = true; map.fitMarkers(80);                                  // keeps everything in view until the user moves the map
      const v = map.getView(); if (v.zoom > 9) map.setView(v.lat, v.lon, 9);
    }
  }

  // ---------------------------------------------------------------- connection
  function connect() {
    const u = new URL(url('ws'), location.href); u.protocol = u.protocol.replace('http', 'ws');
    ws = new WebSocket(u); ws.binaryType = 'arraybuffer';
    ws.onopen = () => {
      $('dot').classList.add('on'); $('connText').textContent = 'Connected';
      log.length = 0; tracks.clear(); $('log').textContent = '';                  // the server sends its backlog again
      if (home) send({type: 'home', ...home});
      const f = parseFloat(Q.get('freq'));                                       // deep link ?freq=<Hz>, once
      if (f > 0 && !linked) { linked = true; send({type: 'manual', freq_hz: f}); }
    };
    ws.onclose = () => { $('dot').classList.remove('on'); $('connText').textContent = 'Reconnecting…'; setTimeout(connect, 1500); };
    ws.onmessage = ev => { if (typeof ev.data === 'string') onJson(JSON.parse(ev.data)); else onSpectrum(ev.data); };
  }
  const send = o => { if (ws && ws.readyState === 1) ws.send(JSON.stringify(o)); };

  function onJson(m) {
    if (m.type === 'state') onState(m);
    else if (m.type === 'sondes') {
      sondes.clear();
      for (const s of m.sondes) sondes.set(s.serial, s);
      for (const k of [...tracks.keys()]) if (!sondes.has(k)) tracks.delete(k);
      if (!sondes.has(sel)) sel = null;
      if (!sel && m.sondes.length) sel = (m.sondes.find(s => s.age < OLD && s.lat != null) || m.sondes[0]).serial;
      dirty = true;
    } else if (m.type === 'track') { tracks.set(m.serial, m.points); dirty = true; }
    else if (m.type === 'frame') onFrame(m);
    else if (m.type === 'cleared') { sondes.clear(); tracks.clear(); log.length = 0; $('log').textContent = ''; sel = null; dirty = true; }
    else if (m.type === 'error') {
      showError(m.message); clearTimeout(errTimer);
      errTimer = setTimeout(() => { errTimer = 0; showError(st && st.error); }, 5000);
    }
  }
  function showError(text) { $('errText').textContent = text || ''; $('errBox').classList.toggle('hidden', !text); }

  function onState(m) {
    st = m;
    const hw = m.hardware, demo = hw.kind === 'synthetic';
    $('devTag').textContent = demo ? 'demo' : hw.name || hw.kind; $('devTag').classList.toggle('demo', demo);
    if (!errTimer) showError(m.error);
    $('resumeBtn').classList.toggle('hidden', m.running);
    for (const b of $('sections').children) b.classList.toggle('on', m.sections[b.dataset.s] === hw.center_hz);
    if (document.activeElement !== $('freqIn')) $('freqIn').value = m.manual_hz ? mhz(m.manual_hz) : '';
    $('freqClear').classList.toggle('hidden', !m.manual_hz);
    $('autoOn').checked = m.auto;
    const auto = hw.gain == null;
    $('gainAuto').checked = auto; $('gain').disabled = auto;
    if (document.activeElement !== $('gain')) { if (!auto) $('gain').value = hw.gain; $('gainV').textContent = auto ? 'auto' : num(hw.gain, 1); }
    if (document.activeElement !== $('ppm')) $('ppm').value = hw.ppm;
    const lo = hw.center_hz - hw.sample_rate / 2, hi = hw.center_hz + hw.sample_rate / 2;
    const note = !m.running ? '' : hi < m.band[0] || lo > m.band[1] ? 'The receiver is tuned outside 400-406 MHz: automatic search has nothing to look at. Choose a part of the band.'
      : m.manual_hz && (m.manual_hz < lo || m.manual_hz > hi) ? 'The fixed frequency is outside the captured band.'
      : !m.auto && !m.manual_hz ? 'Nothing is being decoded: turn the automatic search on or click a signal in the spectrum.' : '';
    $('noteBox').textContent = note; $('noteBox').classList.toggle('hidden', !note);
    const h = m.home;
    if (h && (!home || h.lat !== home.lat || h.lon !== home.lon || h.alt !== home.alt)) setHome(h, false);
    $('chans').innerHTML = m.channels.map(c => `<span class="chan${c.type ? ' ok' : ''}">${mhz(c.freq)} · ${c.type ? esc(c.serial || c.type) : 'trying'}` +
      `${c.snr_db == null ? '' : ' · ' + num(c.snr_db) + ' dB'}${c.manual ? ' · fixed' : ''}</span>`).join('') ||
      `<span class="muted">${m.running ? 'No candidate signals in this part of the band.' : 'Receiver stopped.'}</span>`;
  }

  // ---------------------------------------------------------------- frames and log
  function onFrame(m) {
    if (m.point && !m.old) {
      let tr = tracks.get(m.serial);
      if (!tr || tr.length && (m.point[0] < tr[tr.length - 1][0] || m.point[0] - tr[tr.length - 1][0] > 7200)) tracks.set(m.serial, tr = []);        // another flight
      tr.push(m.point);
      if (tr.length > MAX_POINTS) tracks.set(m.serial, tr.filter((p, i) => i > MAX_POINTS / 2 || i % 2 === 0));
      dirty = true;
    }
    log.push(m);
    if (log.length > MAX_LOG) log.shift();
    if (!$('logPause').checked && shown(m)) addLine(m);
  }
  const shown = m => !$('logSel').checked || m.serial === sel;
  function addLine(m) {
    const box = $('log'), d = document.createElement('div'), stick = box.scrollTop < 20;
    d.dataset.serial = m.serial;
    const bits = [m.lat == null ? 'no position' : `${num(m.lat, 4)}, ${num(m.lon, 4)}  ${num(m.alt)} m`, m.climb == null ? '' : num(m.climb, 1, ' m/s'),
      m.temp == null ? '' : num(m.temp, 1, ' °C'), m.humidity == null ? '' : num(m.humidity, 0, ' %'), m.pressure == null ? '' : num(m.pressure, 1, ' hPa'),
      m.sats == null ? '' : m.sats + ' sats'].filter(Boolean);
    d.innerHTML = `<span class="tm">${new Date(m.rx * 1000).toLocaleTimeString('en-GB')}</span> <b>${esc(m.serial)}</b> ${esc(m.subtype || m.kind)}` +
      `${m.frame == null ? '' : ' #' + esc(m.frame)}  ${esc(bits.join('  '))}${m.ecc < 0 ? ' <span class="bad">damaged</span>' : m.ecc > 0 ? ` <span class="tm">${esc(m.ecc)} fixed</span>` : ''}`;
    box.prepend(d);
    if (box.childElementCount > MAX_LOG) box.lastChild.remove();
    if (stick) box.scrollTop = 0;
  }
  function rebuildLog() { $('log').textContent = ''; log.filter(shown).forEach(addLine); }
  $('log').onclick = e => { const d = e.target.closest('[data-serial]'); if (d) select(d.dataset.serial); };
  $('logSel').onchange = rebuildLog;
  $('logPause').onchange = () => { if (!$('logPause').checked) rebuildLog(); };

  // ---------------------------------------------------------------- list and detail
  function select(serial) {
    if (!sondes.has(serial)) return;
    sel = serial; dirty = true;
    if ($('logSel').checked) rebuildLog();
  }
  $('list').onclick = e => {
    const b = e.target.closest('.item'); if (!b) return;
    select(b.dataset.serial);
    const s = sondes.get(sel); if (s && s.lat != null) { fitted = true; map.setView(s.lat, s.lon); }
  };
  const PHASE = {unknown: 'heard', ground: 'on the ground', ascent: 'ascent', descent: 'descent', landed: 'landed'};
  const badge = s => `<span class="phase ${esc(s.phase)}">${PHASE[s.phase] || esc(s.phase)}</span>`;
  function drawList() {
    const rows = [...sondes.values()].sort((a, b) => (a.age > OLD) - (b.age > OLD) || (a.serial < b.serial ? -1 : 1));
    const html = rows.map(s => `<button class="item${s.serial === sel ? ' sel' : ''}${s.age > OLD ? ' old' : ''}" data-serial="${esc(s.serial)}">` +
      `<span><b>${esc(s.serial)}</b>${badge(s)}</span><span class="r">${s.alt == null ? 'no position' : num(s.alt) + ' m'}</span>` +
      `<span class="muted">${esc(s.subtype || s.type)} · ${mhz(s.freq)} MHz</span>` +
      `<span class="muted r">${s.distance_km == null ? '' : num(s.distance_km, 0, ' km ') + compass(s.bearing) + ' · '}${span(s.age)} ago</span></button>`).join('') ||
      '<div class="muted">No sondes yet. Launches are usually around 23:00 and 11:00 UTC.</div>';
    const box = $('list');
    if (box.dataset.html !== html) {
      const focus = document.activeElement && document.activeElement.dataset.serial, top = box.scrollTop;
      box.innerHTML = box.dataset.html = html; box.scrollTop = top;
      if (focus) for (const b of box.children) if (b.dataset.serial === focus) b.focus();
    }
  }
  function drawDetail() {
    const s = sondes.get(sel), box = $('detail');
    if (!s) { box.innerHTML = '<div class="muted">Select a sonde to see its details.</div>'; return; }
    const kv = [], add = (k, v) => { if (v != null && v !== '') kv.push(`<div>${k}</div><div>${v}</div>`); };
    const pt = p => `${num(p.lat, 4)}, ${num(p.lon, 4)}`;
    if (s.lat != null) add('Position', `${num(s.lat, 5)}, ${num(s.lon, 5)}`);
    if (s.speed != null) add('Wind drift', `${num(s.speed * 3.6)} km/h${s.course == null ? '' : ` towards ${num(s.course)}° ${compass(s.course)}`}`);
    if (s.distance_km != null) add('From here', `${num(s.distance_km, 1)} km, bearing ${num(s.bearing)}° ${compass(s.bearing)}, elevation ${num(s.elevation, 1)}°`);
    if (s.pressure != null) add('Pressure', num(s.pressure, 1, ' hPa'));
    if (s.launch) add('Launch', `${utc(s.launch.t)} UTC, ${pt(s.launch)}`);
    if (s.burst) add('Burst', `${num(s.burst.alt)} m, ${utc(s.burst.t)} UTC`);
    else if (s.max_alt != null) add('Highest', num(s.max_alt, 0, ' m'));
    if (s.t != null) add('Sonde time', new Date(s.t * 1000).toISOString().slice(0, 19).replace('T', ' ') + ' UTC');
    add('Signal', `${mhz(s.freq)} MHz, ${num(s.level_db)} dBFS${s.snr_db == null ? '' : `, ${num(s.snr_db)} dB over the noise`}`);
    add('Frames', `${s.frames}${s.frame == null ? '' : `, last #${esc(s.frame)}`}, ${span(s.age)} ago`);
    if (s.sats != null) add('Satellites', esc(s.sats));
    if (s.battery != null) add('Battery', num(s.battery, 1, ' V'));
    if (s.burst_timer != null) add('Shuts down in', span(s.burst_timer));
    if (s.tx_freq != null) add('Set to', mhz(s.tx_freq) + ' MHz');
    if (s.firmware != null) add('Firmware', esc(s.firmware));
    if (s.xdata) add('Extra sensor', esc(s.xdata));
    if (s.encrypted) add('Note', 'encrypted: no position or measurements');
    const l = s.landing, link = `https://www.openstreetmap.org/?mlat=${+s.lat}&mlon=${+s.lon}#map=14/${+s.lat}/${+s.lon}`;
    const est = l ? `<div class="est"><b>Estimated landing</b>${l.if_now ? ' if it burst now' : ''}: ${pt(l)}, in ${span(l.in_s)}` +
      `<div class="muted">Fall through the wind seen on the way up, ${l.measured ? 'measured' : 'assumed'} ${num(l.sink, 1)} m/s near the ground at ${num(l.ground_alt)} m. ` +
      'It can be off by many kilometres.</div></div>' : '';
    const file = x => `<a class="btn small" href="${esc(url('api/track/' + encodeURIComponent(s.serial) + '.' + x))}" download>${x.toUpperCase()}</a>`;
    const html = `<div class="selhead"><b>${esc(s.serial)}</b><span class="muted">${esc(s.subtype || s.type)}</span>${badge(s)}</div>` +
      `<div class="big"><div><b>${num(s.alt, 0, ' m')}</b><span>altitude</span></div><div><b>${s.rate == null ? '—' : (s.rate > 0 ? '+' : '') + num(s.rate, 1, ' m/s')}</b><span>climb rate</span></div>` +
      `<div><b>${num(s.temp, 1, ' °C')}</b><span>${s.humidity == null ? 'temperature' : `temp., ${num(s.humidity)} % RH`}</span></div></div>` +
      `<div class="kv">${kv.join('')}</div>${est}` +
      (s.lat == null ? '' : `<div class="row" style="margin-top:8px">${['csv', 'gpx', 'kml'].map(file).join('')}<a class="btn small" href="${esc(link)}" target="_blank" rel="noopener noreferrer">Open in OpenStreetMap</a></div>`);
    if (box.dataset.html !== html) box.innerHTML = box.dataset.html = html;
  }

  // ---------------------------------------------------------------- canvases
  function fit(cv) {
    const r = cv.getBoundingClientRect(), k = Math.min(2, window.devicePixelRatio || 1), w = Math.max(40, r.width), h = Math.max(40, r.height);
    if (cv.width !== Math.round(w * k) || cv.height !== Math.round(h * k)) { cv.width = Math.round(w * k); cv.height = Math.round(h * k); }
    const g = cv.getContext('2d'); g.setTransform(k, 0, 0, k, 0, 0); g.clearRect(0, 0, w, h); g.font = '11px system-ui,sans-serif';
    return [g, w, h];
  }
  function ticks(lo, hi, n) {
    const raw = (hi - lo) / n || 1, p = 10 ** Math.floor(Math.log10(raw)), step = [1, 2, 5, 10].map(m => m * p).find(s => s >= raw), out = [];
    for (let v = Math.ceil(lo / step) * step; v <= hi + step * 1e-6; v += step) out.push(v);
    return out;
  }
  // Three panels: altitude over time, temperature and humidity over altitude (same vertical axis)
  let hover = null;
  function drawProfile() {
    const [g, w, h] = fit($('prof')), tr = tracks.get(sel) || [];
    if (tr.length < 2) { g.fillStyle = MUTE; g.fillText(sel ? 'No positions from this sonde yet' : 'No sonde selected', 12, 22); $('profInfo').textContent = ''; return; }
    const s = sondes.get(sel) || {}, bt = s.burst ? s.burst.t : Infinity;
    let top = 1; for (const p of tr) top = Math.max(top, p[3]);
    top *= 1.05;
    const X0 = 34, Y0 = 20, Y1 = h - 20, gap = 12, pw = (w - X0 - 8 - 2 * gap) / 3, y = a => Y1 - a / top * (Y1 - Y0);
    const t0 = tr[0][0], t1 = Math.max(tr[tr.length - 1][0], t0 + 60);
    const range = i => { let a = Infinity, b = -Infinity; for (const p of tr) if (p[i] != null) { a = Math.min(a, p[i]); b = Math.max(b, p[i]); } return a <= b ? [a - 3, b + 3] : null; };
    const panels = [{name: 'Time, min', get: p => (p[0] - t0) / 60, r: [0, (t1 - t0) / 60]}, {name: 'Temp., °C', get: p => p[7], r: range(7)}, {name: 'Humidity, %', get: p => p[8], r: range(8) && [0, 100]}];
    g.textAlign = 'right';
    for (const a of ticks(0, top, 5)) {
      g.strokeStyle = GRID; g.beginPath(); g.moveTo(X0, y(a)); g.lineTo(w - 8, y(a)); g.stroke();
      g.fillStyle = MUTE; g.fillText(top > 3000 ? a / 1000 : Math.round(a), X0 - 5, y(a) + 4);
    }
    g.textAlign = 'left'; g.fillText(top > 3000 ? 'km' : 'm', 6, 13);
    const near = hover && hover.x > X0 ? pick(hover) : null;
    function pick(at) {
      const k = Math.min(2, Math.floor((at.x - X0) / (pw + gap)));
      const d = k === 0 ? p => Math.abs(p[0] - (t0 + (at.x - X0) / pw * (t1 - t0))) : p => Math.abs(y(p[3]) - at.y);
      return tr.reduce((a, b) => d(b) < d(a) ? b : a);
    }
    panels.forEach((c, i) => {
      const x0 = X0 + i * (pw + gap);
      g.fillStyle = MUTE; g.textAlign = 'left'; g.fillText(c.name, x0 + 2, 13);
      g.strokeStyle = '#2a3441'; g.strokeRect(x0, Y0, pw, Y1 - Y0);
      if (!c.r) { g.fillText('not received', x0 + 8, Y0 + 18); return; }
      const x = v => x0 + (v - c.r[0]) / (c.r[1] - c.r[0]) * pw;
      g.textAlign = 'center';
      for (const v of ticks(c.r[0], c.r[1], Math.max(2, Math.floor(pw / 38)))) {
        g.strokeStyle = GRID; g.beginPath(); g.moveTo(x(v), Y0); g.lineTo(x(v), Y1); g.stroke();
        if (x(v) > x0 + 6 && x(v) < x0 + pw - 6) { g.fillStyle = MUTE; g.fillText(+v.toFixed(2), x(v), h - 6); }
      }
      for (const [part, color] of [[tr.filter(p => p[0] >= bt), DOWN], [tr.filter(p => p[0] <= bt), UP]]) {
        g.strokeStyle = color; g.lineWidth = 2; g.lineJoin = 'round'; g.beginPath();
        let pen = false;
        for (const p of part) { const v = c.get(p); if (v == null) continue; pen ? g.lineTo(x(v), y(p[3])) : g.moveTo(x(v), y(p[3])); pen = true; }
        g.stroke(); g.lineWidth = 1;
      }
      if (near && c.get(near) != null) { g.fillStyle = '#fff'; g.beginPath(); g.arc(x(c.get(near)), y(near[3]), 3.5, 0, 7); g.fill(); }
    });
    $('profInfo').textContent = near ? `${utc(near[0])} UTC · ${num(near[3])} m · ${num(near[7], 1, ' °C')} · ${num(near[8], 0, ' %')}` : 'blue ascent, orange descent';
  }
  $('prof').onpointermove = e => { hover = {x: e.offsetX, y: e.offsetY}; drawProfile(); };
  $('prof').onpointerleave = () => { hover = null; drawProfile(); };

  let spec = null, floor = -110, ceil = -60, cursor = null;
  const PAD = 18;
  function onSpectrum(buf) {
    const dv = new DataView(buf); if (dv.getUint8(0) !== 83) return;
    spec = {f0: dv.getFloat64(1, true), fs: dv.getFloat32(9, true), bins: new Uint8Array(buf, 15, dv.getUint16(13, true))};
    drawSpectrum();
  }
  function drawSpectrum() {
    const [g, w, h] = fit($('spec'));
    if (!spec) { g.fillStyle = MUTE; g.fillText('Waiting for the receiver…', 12, 22); return; }
    const n = spec.bins.length, lo = spec.f0 - spec.fs / 2, x = f => (f - lo) / spec.fs * w, sorted = Uint8Array.from(spec.bins).sort();
    const med = -130 + sorted[n >> 1] * 0.5, max = -130 + sorted[n - 1] * 0.5;
    floor += (med - 8 - floor) * 0.1; ceil += (Math.max(max + 12, med + 30) - ceil) * 0.1;
    const y = db => Math.max(0, (h - PAD) * (1 - (db - floor) / (ceil - floor)));
    if (st) { g.fillStyle = '#4cc2ff0c'; g.fillRect(x(st.band[0]), 0, x(st.band[1]) - x(st.band[0]), h - PAD); }
    g.textAlign = 'center';
    for (const f of ticks(lo / 1e6, lo / 1e6 + spec.fs / 1e6, Math.max(3, Math.floor(w / 90)))) {
      g.strokeStyle = GRID; g.beginPath(); g.moveTo(x(f * 1e6), 0); g.lineTo(x(f * 1e6), h - PAD); g.stroke();
      if (x(f * 1e6) > 20 && x(f * 1e6) < w - 20) { g.fillStyle = MUTE; g.fillText(f.toFixed(1), x(f * 1e6), h - 5); }
    }
    for (const c of st ? st.carriers : []) { g.fillStyle = '#ffb84d33'; g.fillRect(x(c.freq) - 4, 0, 8, h - PAD); }
    g.strokeStyle = UP; g.lineWidth = 1.2; g.beginPath();
    for (let i = 0; i < n; i++) { const a = (i + 0.5) / n * w, b = Math.min(h - PAD, y(-130 + spec.bins[i] * 0.5)); i ? g.lineTo(a, b) : g.moveTo(a, b); }
    g.stroke();
    let last = -1e9, row = 0;
    for (const c of st ? [...st.channels].sort((a, b) => a.freq - b.freq) : []) {
      const a = x(c.freq), text = c.type ? c.serial || c.type : 'trying'; if (a < 0 || a > w) continue;
      row = a - last < 90 ? (row + 1) % 3 : 0; last = a;
      g.strokeStyle = g.fillStyle = c.type ? OK : DOWN;
      if (c.manual) { g.setLineDash([3, 3]); g.beginPath(); g.moveTo(a, 0); g.lineTo(a, h - PAD); g.stroke(); g.setLineDash([]); }
      g.textAlign = a > w - 90 ? 'right' : 'left'; g.fillText(text, a + (a > w - 90 ? -7 : 7), 12 + row * 13);
    }
    if (cursor != null) {
      g.strokeStyle = '#ffffff66'; g.beginPath(); g.moveTo(cursor, 0); g.lineTo(cursor, h - PAD); g.stroke();
      $('specInfo').textContent = mhz(lo + cursor / w * spec.fs) + ' MHz, click to follow';
    }
  }
  $('spec').onpointermove = e => { cursor = e.offsetX; };
  $('spec').onpointerleave = () => { cursor = null; $('specInfo').textContent = 'click a signal to follow it'; };
  $('spec').onclick = e => {
    if (!spec) return;
    const w = $('spec').getBoundingClientRect().width, hz = spec.fs / w, f = spec.f0 - spec.fs / 2 + e.offsetX * hz;
    const near = [...(st ? st.carriers : [])].sort((a, b) => Math.abs(a.freq - f) - Math.abs(b.freq - f))[0];       // snap to a detected carrier
    send({type: 'manual', freq_hz: near && Math.abs(near.freq - f) < Math.max(8e3, 6 * hz) ? near.freq : Math.round(f / 1e3) * 1e3});
  };

  // ---------------------------------------------------------------- controls
  $('sections').onclick = e => { const b = e.target.closest('button'); if (b) send({type: 'section', name: b.dataset.s}); };
  $('freqIn').onchange = () => {
    const text = $('freqIn').value.trim().replace(',', '.'), f = parseFloat(text);
    if (!text) send({type: 'manual', freq_hz: null});
    else if (f > 0) send({type: 'manual', freq_hz: Math.round(f * 1e6)});
  };
  $('freqIn').onkeydown = e => { if (e.key === 'Enter') $('freqIn').blur(); };
  $('freqClear').onclick = () => send({type: 'manual', freq_hz: null});
  $('autoOn').onchange = e => send({type: 'auto', enabled: e.target.checked});
  $('gainAuto').onchange = e => send({type: 'hardware', gain: e.target.checked ? null : +$('gain').value});
  $('gain').oninput = () => { $('gainV').textContent = num($('gain').value, 1); };
  $('gain').onchange = () => { send({type: 'hardware', gain: +$('gain').value}); $('gain').blur(); };
  $('ppm').onchange = () => { const v = parseInt($('ppm').value, 10); if (Number.isFinite(v)) send({type: 'hardware', ppm: v}); };
  $('resumeBtn').onclick = () => send({type: 'resume'});
  $('clearBtn').onclick = () => { if (confirm('Forget all sondes, tracks and frames?')) send({type: 'clear'}); };

  function setHome(h, tell = true) {
    home = h; save('sonde.home', h);
    $('homeLat').value = h ? h.lat : ''; $('homeLon').value = h ? h.lon : ''; $('homeAlt').value = h ? h.alt : '';
    map.setHome(h ? h.lat : null, h ? h.lon : null);
    if (tell) send({type: 'home', ...(h || {lat: null, lon: null})});
  }
  const val = id => parseFloat($(id).value.replace(',', '.'));
  const altitude = () => Number.isFinite(val('homeAlt')) ? val('homeAlt') : 0;
  function typed() {
    const lat = val('homeLat'), lon = val('homeLon');
    if (Math.abs(lat) <= 90 && Math.abs(lon) <= 180) { setHome({lat, lon, alt: altitude()}); return; }
    onJson({type: 'error', message: 'Type a latitude and a longitude in degrees.'});
  }
  $('homeSet').onclick = typed;
  for (const id of ['homeLat', 'homeLon', 'homeAlt']) $(id).onkeydown = e => { if (e.key === 'Enter') typed(); };
  $('homeClear').onclick = () => setHome(null);
  $('homeGeo').onclick = () => {
    const bad = t => onJson({type: 'error', message: t});
    if (!navigator.geolocation) { bad('This browser does not offer geolocation.'); return; }
    navigator.geolocation.getCurrentPosition(p => setHome({lat: +p.coords.latitude.toFixed(5), lon: +p.coords.longitude.toFixed(5), alt: Math.round(p.coords.altitude ?? altitude())}),
      e => bad('Could not get the location: ' + e.message), {timeout: 8000});
  };
  WsdrMap.bindPick(map, $('homePick'), at => setHome({lat: at.lat, lon: at.lon, alt: altitude()}));

  const h0 = load('sonde.home', null);
  if (h0 && Number.isFinite(h0.lat) && Number.isFinite(h0.lon)) setHome({lat: h0.lat, lon: h0.lon, alt: +h0.alt || 0}, false);
  function render() { if (dirty) { dirty = false; drawMap(); drawList(); drawDetail(); drawProfile(); } }
  new ResizeObserver(() => { drawProfile(); drawSpectrum(); }).observe($('prof'));
  setInterval(render, 250);
  drawList(); drawDetail(); drawProfile(); drawSpectrum();
  connect();
})();
