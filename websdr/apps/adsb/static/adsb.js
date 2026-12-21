(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const LS_HOME = 'adsb.home', LS_OPTS = 'adsb.opts';
  const state = {ws: null, aircraft: new Map(), sel: null, home: null, sort: {k: 'seen', desc: false}, hw: null, lastState: null,
                 firstFit: false, emergencies: new Map(), opts: Object.assign({tiles: true, trails: 60}, JSON.parse(localStorage.getItem(LS_OPTS) || '{}'))};

  // ---------------------------------------------------------------- map
  const map = new WsdrMap($('map'), {center: [40.4, -3.7], zoom: 7, tiles: state.opts.tiles, home: null, rings: [50, 100, 150, 200, 300]});
  $('tilesOn').checked = state.opts.tiles;
  $('tilesOn').onchange = e => { state.opts.tiles = e.target.checked; map.setTiles(e.target.checked); saveOpts(); };
  map.on('select', id => select(id));
  map.on('click', () => select(null));
  function saveOpts() { localStorage.setItem(LS_OPTS, JSON.stringify(state.opts)); }

  const ALT_STOPS = [[0, '#ff6b6b'], [5000, '#ffb84d'], [15000, '#e8e84a'], [25000, '#3ddc97'], [35000, '#4cc2ff'], [45000, '#b388ff']];
  function altColor(alt) {
    if (alt == null) return '#8b97a8';
    if (alt <= 0) return ALT_STOPS[0][1];
    for (let i = 1; i < ALT_STOPS.length; i++) if (alt <= ALT_STOPS[i][0]) {
      const [a0, c0] = ALT_STOPS[i - 1], [a1, c1] = ALT_STOPS[i], f = (alt - a0) / (a1 - a0);
      return mix(c0, c1, f);
    }
    return ALT_STOPS[ALT_STOPS.length - 1][1];
  }
  function mix(c0, c1, f) {
    const p = c => [1, 3, 5].map(i => parseInt(c.substr(i, 2), 16));
    const a = p(c0), b = p(c1);
    return '#' + a.map((v, i) => Math.round(v + (b[i] - v) * f).toString(16).padStart(2, '0')).join('');
  }

  // ---------------------------------------------------------------- websocket
  let backoff = 500;
  function connect() {
    const url = (location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + location.pathname.replace(/[^/]*$/, '') + 'ws';
    const ws = new WebSocket(url);
    state.ws = ws;
    ws.onopen = () => {
      backoff = 500; setConn(true);
      const h = state.opts.home || JSON.parse(localStorage.getItem(LS_HOME) || 'null');
      if (h) send({type: 'home', lat: h[0], lon: h[1]});
      send({type: 'trails', length: +$('trails').value});
      send({type: 'fix', bits: +$('fix').value});
      if ($('rawOn').checked) send({type: 'raw', enabled: true});
    };
    ws.onclose = () => { setConn(false); setTimeout(connect, backoff); backoff = Math.min(backoff * 2, 5000); };
    ws.onmessage = ev => { try { onMsg(JSON.parse(ev.data)); } catch (e) { console.error(e); } };
  }
  function send(o) { if (state.ws && state.ws.readyState === 1) state.ws.send(JSON.stringify(o)); }
  function setConn(on) {
    $('dot').classList.toggle('on', on);
    $('connText').textContent = on ? 'Connected' : 'Reconnecting…';
  }

  function onMsg(m) {
    switch (m.type) {
      case 'state': onState(m); break;
      case 'aircraft': onAircraft(m); break;
      case 'alert': onAlert(m); break;
      case 'message': onRaw(m); break;
      case 'error': showErr(m.message); break;
    }
  }
  function showErr(t) { const b = $('errBox'); b.textContent = t; b.classList.toggle('hidden', !t); if (t) setTimeout(() => { if (b.textContent === t) b.classList.add('hidden'); }, 6000); }

  function onState(m) {
    state.lastState = m;
    const hw = m.hardware || {};
    $('devTag').textContent = hw.kind === 'synthetic' ? 'DEMO' : (hw.name || hw.kind || '');
    $('devTag').classList.toggle('demo', hw.kind === 'synthetic');
    if (m.error) { const b = $('errBox'); b.textContent = m.error; b.classList.remove('hidden'); }
    else if ($('errBox').textContent && !$('errBox').dataset.keep) $('errBox').classList.add('hidden');
    if (document.activeElement !== $('gain')) {
      $('gainAuto').checked = hw.gain == null;
      $('gain').disabled = hw.gain == null;
      if (hw.gain != null) { $('gain').value = hw.gain; $('gainV').textContent = hw.gain.toFixed(1) + ' dB'; } else $('gainV').textContent = 'auto';
    }
    if (document.activeElement !== $('ppm')) $('ppm').value = hw.ppm || 0;
    $('fix').value = String(m.fix_bits);
    const s = m.stats || {};
    $('stMsg').textContent = (s.msg_per_s ?? 0).toFixed(1);
    $('stAc').textContent = s.aircraft ?? 0;
    $('stPos').textContent = s.with_position ?? 0;
    $('stPpm').textContent = s.positions_per_min ?? 0;
    $('stRange').textContent = s.max_range_km ? s.max_range_km.toFixed(0) + ' km' : '—';
    $('stCorr').textContent = s.crc_corrected ?? 0;
    $('stGood').textContent = s.preambles_good ?? 0;
    $('stBad').textContent = s.preambles_bad ?? 0;
    $('stCpu').textContent = s.cpu_load != null ? (s.cpu_load * 100).toFixed(0) + ' %' : '—';
    $('stNoise').textContent = s.noise_dbfs != null ? s.noise_dbfs.toFixed(0) : '—';
    // home as seen by the server
    const h = m.home;
    if (JSON.stringify(h) !== JSON.stringify(state.home)) applyHome(h, false);
    drawDf(s.df || {});
    drawPolar(m.range, h);
    $('rangeInfo').textContent = h ? 'max ' + (s.max_range_km || 0).toFixed(0) + ' km' : 'set your position';
  }

  // ---------------------------------------------------------------- receiver position
  function applyHome(h, fromUser) {
    state.home = h;
    if (h) { map.setHome(h[0], h[1]); $('homeLat').value = h[0].toFixed(5); $('homeLon').value = h[1].toFixed(5); }
    else map.setHome(null);
    if (h && fromUser) { map.setView(h[0], h[1], Math.max(map.getView().zoom, 7)); state.firstFit = true; }
    if (h) localStorage.setItem(LS_HOME, JSON.stringify(h));
    if (h && !state.firstFit) { map.setView(h[0], h[1], 7); state.firstFit = true; }
  }
  function setHome(lat, lon) {
    if (!isFinite(lat) || !isFinite(lon) || Math.abs(lat) > 90 || Math.abs(lon) > 180) { showErr('Invalid position'); return; }
    send({type: 'home', lat, lon});
    applyHome([lat, lon], true);
  }
  const num = s => parseFloat(String(s).replace(',', '.'));
  $('homeSet').onclick = () => setHome(num($('homeLat').value), num($('homeLon').value));
  $('homeClear').onclick = () => { send({type: 'home', lat: null, lon: null}); localStorage.removeItem(LS_HOME); applyHome(null, false); };
  $('homeGeo').onclick = () => {
    if (!navigator.geolocation) { showErr('This browser has no geolocation'); return; }
    navigator.geolocation.getCurrentPosition(p => setHome(p.coords.latitude, p.coords.longitude),
      e => showErr('Could not get the location: ' + e.message), {timeout: 10000});
  };
  for (const id of ['homeLat', 'homeLon']) $(id).addEventListener('keydown', e => { if (e.key === 'Enter') $('homeSet').click(); });
  const saved = JSON.parse(localStorage.getItem(LS_HOME) || 'null');
  if (saved) { state.opts.home = saved; applyHome(saved, false); }

  // ---------------------------------------------------------------- hardware controls
  $('gainAuto').onchange = e => { $('gain').disabled = e.target.checked; send({type: 'hardware', gain: e.target.checked ? null : +$('gain').value}); };
  $('gain').oninput = e => { $('gainV').textContent = (+e.target.value).toFixed(1) + ' dB'; };
  $('gain').onchange = e => send({type: 'hardware', gain: +e.target.value});
  $('ppm').onchange = e => send({type: 'hardware', ppm: parseInt(e.target.value || '0', 10)});
  $('fix').onchange = e => send({type: 'fix', bits: +e.target.value});
  $('trails').value = String(state.opts.trails);
  $('trails').onchange = e => { state.opts.trails = +e.target.value; saveOpts(); send({type: 'trails', length: +e.target.value}); };
  $('clearBtn').onclick = () => { send({type: 'clear'}); state.aircraft.clear(); map.clear(); renderTable(); };
  $('rawOn').onchange = e => { send({type: 'raw', enabled: e.target.checked}); $('rawLog').classList.toggle('hidden', !e.target.checked); };

  // ---------------------------------------------------------------- aircraft
  function onAircraft(m) {
    const seen = new Set();
    for (const a of m.aircraft) {
      seen.add(a.hex);
      state.aircraft.set(a.hex, a);
    }
    for (const k of [...state.aircraft.keys()]) if (!seen.has(k)) { state.aircraft.delete(k); map.removeMarker(k); }
    updateMarkers();
    renderTable();
    renderSel();
    if (!state.firstFit) {
      const p = m.aircraft.find(a => a.lat != null);
      if (p) { map.setView(p.lat, p.lon, 7); state.firstFit = true; }
    }
  }
  function updateMarkers() {
    for (const a of state.aircraft.values()) {
      if (a.lat == null) { map.removeMarker(a.hex); continue; }
      const em = !!a.emergency && /^7[567]00$/.test(a.squawk || '');
      map.setMarker(a.hex, {lat: a.lat, lon: a.lon, kind: 'plane', heading: a.track, color: em ? '#ff2d2d' : altColor(a.alt_baro),
        label: a.flight || a.hex.toUpperCase(), trail: a.trail && a.trail.length > 1 ? a.trail : null, selected: a.hex === state.sel, dim: a.seen > 15});
    }
  }
  function select(id) {
    state.sel = id;
    updateMarkers(); renderTable(); renderSel();
    const a = id && state.aircraft.get(id);
    if (a && a.lat != null) { const v = map.getView(); map.setView(a.lat, a.lon, v.zoom); }
  }
  $('selClose').onclick = () => select(null);

  const fmt = (v, d = 0, u = '') => v == null ? '—' : (+v).toFixed(d) + u;
  function renderSel() {
    const a = state.sel && state.aircraft.get(state.sel);
    $('selEmpty').classList.toggle('hidden', !!a);
    $('selBody').classList.toggle('hidden', !a);
    $('selClose').classList.toggle('hidden', !a);
    if (!a) return;
    $('sCall').textContent = a.flight || '—';
    $('sHex').textContent = a.hex.toUpperCase() + (a.category ? ' · cat. ' + a.category : '');
    const sq = $('sSq'); sq.textContent = a.squawk ? 'SQ ' + a.squawk : ''; sq.classList.toggle('em', !!a.emergency);
    const rows = [['Altitude', a.alt_baro == null ? '—' : a.alt_baro.toLocaleString('en-GB') + ' ft'], ['Speed', fmt(a.gs, 0, ' kt')],
      ['Track', fmt(a.track, 0, '°')], ['Vertical rate', a.baro_rate == null ? '—' : a.baro_rate + ' ft/min'],
      ['Distance', fmt(a.distance_km, 1, ' km')], ['Bearing', fmt(a.bearing, 0, '°')],
      ['Position', a.lat == null ? '—' : a.lat.toFixed(4) + ', ' + a.lon.toFixed(4)], ['RSSI', fmt(a.rssi, 1, ' dBFS')],
      ['Messages', a.messages], ['Last seen', fmt(a.seen, 0, ' s')]];
    $('selKv').innerHTML = rows.map(r => `<span>${r[0]}</span><span>${r[1]}</span>`).join('');
    drawSpark($('altSpark'), a.alt_hist || []);
  }

  function drawSpark(cv, data) {
    const g = cv.getContext('2d'), w = cv.width, h = cv.height;
    g.clearRect(0, 0, w, h);
    if (data.length < 2) { g.fillStyle = '#8b97a8'; g.font = '11px system-ui'; g.fillText('no history yet', 8, h / 2); return; }
    const lo = Math.min(...data), hi = Math.max(...data), span = Math.max(hi - lo, 500), pad = 4;
    g.strokeStyle = '#4cc2ff'; g.lineWidth = 1.6; g.beginPath();
    data.forEach((v, i) => {
      const x = pad + i / (data.length - 1) * (w - 2 * pad), y = h - pad - (v - lo) / span * (h - 2 * pad);
      i ? g.lineTo(x, y) : g.moveTo(x, y);
    });
    g.stroke();
    g.fillStyle = '#8b97a8'; g.font = '10px ui-monospace,monospace'; g.textAlign = 'right';
    g.fillText(hi, w - 3, 10); g.fillText(lo, w - 3, h - 3);
  }

  // ---------------------------------------------------------------- table
  const COLS = ['flight', 'hex', 'squawk', 'alt_baro', 'gs', 'track', 'baro_rate', 'distance_km', 'bearing', 'rssi', 'messages', 'seen'];
  function filtered() {
    const q = $('q').value.trim().toUpperCase(), lo = $('altMin').value === '' ? null : +$('altMin').value, hi = $('altMax').value === '' ? null : +$('altMax').value;
    const onlyPos = $('onlyPos').checked;
    return [...state.aircraft.values()].filter(a => {
      if (q && !((a.flight || '').toUpperCase().includes(q) || a.hex.toUpperCase().includes(q))) return false;
      if (lo != null && (a.alt_baro == null || a.alt_baro < lo)) return false;
      if (hi != null && (a.alt_baro == null || a.alt_baro > hi)) return false;
      if (onlyPos && a.lat == null) return false;
      return true;
    });
  }
  function renderTable() {
    const list = filtered(), {k, desc} = state.sort;
    list.sort((a, b) => {
      const x = a[k], y = b[k];
      if (x == null && y == null) return 0;
      if (x == null) return 1;
      if (y == null) return -1;
      const c = typeof x === 'string' ? x.localeCompare(y) : x - y;
      return desc ? -c : c;
    });
    $('acEmpty').classList.toggle('hidden', list.length > 0 || state.aircraft.size > 0 && false);
    $('acEmpty').textContent = state.aircraft.size ? 'No aircraft match the filter' : 'Waiting for aircraft… (in demo mode they appear within a few seconds)';
    $('acEmpty').classList.toggle('hidden', list.length > 0);
    $('acBody').innerHTML = list.map(a => {
      const cls = (a.hex === state.sel ? 'sel ' : '') + (a.seen > 15 ? 'old ' : '') + (a.emergency ? 'em' : '');
      return `<tr data-id="${a.hex}" class="${cls}"><td class="call">${a.flight || '—'}</td><td>${a.hex.toUpperCase()}</td><td>${a.squawk || '—'}</td>` +
        `<td>${a.alt_baro == null ? '—' : a.alt_baro}</td><td>${fmt(a.gs)}</td><td>${fmt(a.track)}</td><td>${a.baro_rate == null ? '—' : a.baro_rate}</td>` +
        `<td>${fmt(a.distance_km, 1)}</td><td>${fmt(a.bearing)}</td><td>${fmt(a.rssi, 1)}</td><td>${a.messages}</td><td>${fmt(a.seen)}</td></tr>`;
    }).join('');
    document.querySelectorAll('#acTable th').forEach(th => {
      th.classList.toggle('sort', th.dataset.k === k); th.classList.toggle('desc', th.dataset.k === k && desc);
    });
  }
  $('acBody').addEventListener('click', e => { const tr = e.target.closest('tr'); if (tr) select(tr.dataset.id); });
  $('acTable').querySelector('thead').addEventListener('click', e => {
    const th = e.target.closest('th'); if (!th) return;
    const k = th.dataset.k;
    state.sort = state.sort.k === k ? {k, desc: !state.sort.desc} : {k, desc: false};
    renderTable();
  });
  for (const id of ['q', 'altMin', 'altMax', 'onlyPos']) $(id).addEventListener('input', renderTable);

  // ---------------------------------------------------------------- alerts
  function onAlert(m) {
    if (m.kind !== 'emergency') return;
    state.emergencies.set(m.hex, {text: `${m.reason}: ${m.flight || m.hex.toUpperCase()} (squawk ${m.squawk})`, t: Date.now()});
    renderEmerg();
    beep();
  }
  function renderEmerg() {
    const now = Date.now();
    for (const [k, v] of state.emergencies) if (now - v.t > 60000) state.emergencies.delete(k);
    const b = $('emBox');
    b.classList.toggle('hidden', state.emergencies.size === 0);
    b.textContent = '⚠ ' + [...state.emergencies.values()].map(v => v.text).join(' · ');
  }
  setInterval(renderEmerg, 5000);
  function beep() {
    try {
      const c = new (window.AudioContext || window.webkitAudioContext)(), o = c.createOscillator(), g = c.createGain();
      o.frequency.value = 880; g.gain.value = 0.05; o.connect(g); g.connect(c.destination); o.start(); o.stop(c.currentTime + 0.25);
    } catch (e) { /* autoplay blocked */ }
  }

  // ---------------------------------------------------------------- stats panels
  function drawDf(df) {
    const names = {'0': 'DF0 surveillance', '4': 'DF4 altitude', '5': 'DF5 squawk', '11': 'DF11 all-call', '16': 'DF16 ACAS', '17': 'DF17 ADS-B', '18': 'DF18 TIS-B', '20': 'DF20 Comm-B alt', '21': 'DF21 Comm-B id'};
    const ks = Object.keys(df), mx = Math.max(1, ...ks.map(k => df[k]));
    $('dfBars').innerHTML = ks.map(k => `<div><span>${names[k] || 'DF' + k}</span><i style="width:${(df[k] / mx * 100).toFixed(1)}%"></i><em>${df[k]}</em></div>`).join('') || '<span class="muted">no frames yet</span>';
  }
  function drawPolar(range, home) {
    const cv = $('polar'), g = cv.getContext('2d'), W = cv.width, H = cv.height, cx = W / 2, cy = H / 2, R = W / 2 - 22;
    g.clearRect(0, 0, W, H);
    const bins = (range && range.bins) || [], mx = Math.max(...bins, 0);
    const top = !home || mx <= 0 ? 100 : niceMax(mx);
    g.strokeStyle = '#2a3441'; g.fillStyle = '#6f7c8f'; g.font = '10px ui-monospace,monospace'; g.lineWidth = 1; g.textAlign = 'center';
    for (let i = 1; i <= 4; i++) { g.beginPath(); g.arc(cx, cy, R * i / 4, 0, 2 * Math.PI); g.stroke(); g.fillText(Math.round(top * i / 4) + '', cx + 3, cy - R * i / 4 + 10); }
    for (let a = 0; a < 360; a += 45) {
      const r = a * Math.PI / 180; g.beginPath(); g.moveTo(cx, cy); g.lineTo(cx + R * Math.sin(r), cy - R * Math.cos(r)); g.stroke();
    }
    g.fillStyle = '#8b97a8'; g.font = '11px system-ui';
    [['N', 0], ['E', 90], ['S', 180], ['W', 270]].forEach(([t, a]) => { const r = a * Math.PI / 180; g.fillText(t, cx + (R + 12) * Math.sin(r), cy - (R + 12) * Math.cos(r) + 4); });
    if (!home) { g.fillText('Set the receiver position', cx, cy + 4); return; }
    if (!bins.length || mx <= 0) return;
    const step = 2 * Math.PI / bins.length;
    g.fillStyle = '#4cc2ff44'; g.strokeStyle = '#4cc2ff'; g.lineWidth = 1.5;
    bins.forEach((d, i) => {
      if (d <= 0) return;
      const a0 = i * step - Math.PI / 2, a1 = (i + 1) * step - Math.PI / 2, rr = R * Math.min(d / top, 1);
      g.beginPath(); g.moveTo(cx, cy); g.arc(cx, cy, rr, a0, a1); g.closePath(); g.fill(); g.stroke();
    });
    g.fillStyle = '#8b97a8'; g.textAlign = 'left'; g.fillText('km', 4, 12);
  }
  function niceMax(v) { const p = Math.pow(10, Math.floor(Math.log10(v))); for (const m of [1, 2, 2.5, 5, 10]) if (v <= m * p) return m * p; return 10 * p; }

  const rawLines = [];
  function onRaw(m) {
    if (!$('rawOn').checked) return;
    rawLines.push(`*${m.raw};  DF${m.df} ${m.icao}`);
    if (rawLines.length > 60) rawLines.shift();
    const el = $('rawLog'); el.textContent = rawLines.join('\n'); el.scrollTop = el.scrollHeight;
  }

  connect();
})();
