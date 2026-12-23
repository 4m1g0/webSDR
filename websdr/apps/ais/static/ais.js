(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const TOKEN = new URLSearchParams(location.search).get('token');
  const url = path => path + (TOKEN ? '?token=' + encodeURIComponent(TOKEN) : '');
  const esc = s => String(s).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const load = (k, d) => { try { return JSON.parse(localStorage.getItem(k)) ?? d; } catch (e) { return d; } };
  const save = (k, v) => { try { v == null ? localStorage.removeItem(k) : localStorage.setItem(k, JSON.stringify(v)); } catch (e) { /* private mode */ } };
  const LS_HOME = 'ais.home', MAX_TRAIL = 200, MAX_ROWS = 500, MAX_LOG = 200;
  const vessels = new Map(), log = [];
  let ws = null, sel = null, home = null, clock = 0, fitted = false, sort = {k: 'seen', desc: true}, lastState = null, errTimer = 0;
  const now = () => Date.now() / 1000 + clock;                         // server time
  const opts = Object.assign({labels: true, trails: true}, load('ais.opts', {}));
  for (const a of ['csvLink', 'jsonLink', 'nmeaLink']) $(a).href = url($(a).getAttribute('href'));

  // ---------------------------------------------------------------- kinds and colours
  const GROUPS = [['Passenger', '#4cc2ff'], ['Cargo', '#3ddc97'], ['Tanker', '#ff8a70'], ['Fishing', '#ffb84d'], ['High speed', '#e8e84a'],
    ['Sail / pleasure', '#d58cff'], ['Tug, pilot, special', '#5fd4d0'], ['Other / unknown', '#9aa7b8']];
  const KINDS = {base: ['Base station', '#c9d4e3'], aton: ['Aid to navigation', '#c9d4e3'], aircraft: ['SAR aircraft', '#ff9f43'],
    sart: ['AIS-SART', '#ff2d2d'], mob: ['Man overboard', '#ff2d2d'], epirb: ['EPIRB', '#ff2d2d'], craft: ['Auxiliary craft', '#9aa7b8'],
    handheld: ['Handheld VHF', '#9aa7b8'], group: ['Ship group', '#9aa7b8']};
  const ALARM = {sart: 1, mob: 1, epirb: 1};
  function group(t) {
    if (t == null) return 7;
    const d = Math.floor(t / 10);
    return d === 6 ? 0 : d === 7 ? 1 : d === 8 ? 2 : t === 30 ? 3 : d === 4 || d === 2 ? 4 : t === 36 || t === 37 ? 5 : t >= 31 && t < 60 ? 6 : 7;
  }
  const color = v => KINDS[v.kind] ? KINDS[v.kind][1] : GROUPS[group(v.ship_type)][1];
  const what = v => v.aid_type_text || (KINDS[v.kind] ? KINDS[v.kind][0] : v.ship_type_text) || '';
  const title = v => v.name || String(v.mmsi).padStart(9, '0');
  const limit = v => v.class === 'B' || v.kind === 'aton' ? 400 : 200;   // s without news before it is drawn faded
  $('legend').innerHTML = GROUPS.map(g => `<span><i style="background:${g[1]}"></i>${g[0]}</span>`).join('') +
    '<span class="muted">· diamond = no heading · faded = no recent message</span>';

  // ---------------------------------------------------------------- map (ship symbols added to the shared one)
  const map = new WsdrMap($('map'), {center: [36.0, -5.45], zoom: 6, tiles: WsdrMap.tilesPref(), rings: [10, 20, 50, 100, 200]});
  WsdrMap.bindTiles(map, $('tilesOn'));
  const icon = map._icon.bind(map);
  map._icon = (g, m) => {
    if (m.kind !== 'ship' && m.kind !== 'mark' && m.kind !== 'alarm') return icon(g, m);
    if (m.selected) { g.strokeStyle = '#fff'; g.lineWidth = 1.5; g.beginPath(); g.arc(0, 0, 14, 0, 2 * Math.PI); g.stroke(); }
    g.fillStyle = m.color; g.strokeStyle = '#0b0f14'; g.lineWidth = 1.2;
    g.beginPath();
    if (m.kind === 'alarm') {
      g.arc(0, 0, 9, 0, 2 * Math.PI); g.fill(); g.stroke();
      g.strokeStyle = '#fff'; g.lineWidth = 2; g.beginPath(); g.moveTo(-4, -4); g.lineTo(4, 4); g.moveTo(4, -4); g.lineTo(-4, 4); g.stroke();
      return 11;
    }
    if (m.kind === 'mark' || m.heading == null) { g.moveTo(0, -6); g.lineTo(6, 0); g.lineTo(0, 6); g.lineTo(-6, 0); }
    else { g.rotate(m.heading * Math.PI / 180); g.moveTo(0, -11); g.lineTo(5, -3); g.lineTo(5, 8); g.lineTo(-5, 8); g.lineTo(-5, -3); }
    g.closePath(); g.fill(); g.stroke();
    return 10;
  };
  map.on('select', id => select(+id));
  map.on('click', () => select(null));
  function marker(v) {
    if (v.lat == null) { map.removeMarker(v.mmsi); return; }
    const kind = ALARM[v.kind] ? 'alarm' : v.kind === 'aircraft' ? 'plane' : v.kind === 'base' ? 'station' : v.kind === 'aton' ? 'mark' : 'ship';
    map.setMarker(v.mmsi, {lat: v.lat, lon: v.lon, kind, color: color(v), heading: v.heading ?? (v.speed > 0.5 ? v.course : null),
      label: opts.labels || v.mmsi === sel ? title(v) : '', trail: opts.trails || v.mmsi === sel ? v.trail.map(p => [p[1], p[2]]) : null,
      selected: v.mmsi === sel, dim: now() - v.seen > limit(v)});
  }
  $('fitBtn').onclick = () => { map.fitMarkers(); fitted = true; };
  for (const ev of ['pointerdown', 'wheel']) $('map').addEventListener(ev, () => { fitted = true; }, {passive: true});
  for (const [id, k] of [['labelsOn', 'labels'], ['trailsOn', 'trails']]) {
    $(id).checked = opts[k];
    $(id).onchange = e => { opts[k] = e.target.checked; save('ais.opts', opts); vessels.forEach(marker); };
  }

  // ---------------------------------------------------------------- connection
  let backoff = 500;
  function connect() {
    const u = new URL(url('ws'), location.href); u.protocol = u.protocol.replace('http', 'ws');
    ws = new WebSocket(u); ws.binaryType = 'arraybuffer';
    let first = true;
    ws.onopen = () => { backoff = 500; $('dot').classList.add('on'); $('connText').textContent = 'Connected'; };
    ws.onclose = () => {
      $('dot').classList.remove('on'); $('connText').textContent = 'Reconnecting…';
      setTimeout(connect, backoff); backoff = Math.min(backoff * 2, 5000);
    };
    ws.onmessage = ev => {
      try {
        if (typeof ev.data !== 'string') { onSpectrum(ev.data); return; }
        const m = JSON.parse(ev.data);
        if (m.type === 'state') {
          if (first) { first = false; const h = load(LS_HOME, null); if (!m.home && h) send({type: 'home', lat: h[0], lon: h[1]}); }
          onState(m);
        } else if (m.type === 'vessels') onVessels(m);
        else if (m.type === 'message') onMessage(m);
        else if (m.type === 'alert') { if (m.active !== false) beep(); }
        else if (m.type === 'cleared') { vessels.clear(); map.clear(); log.length = 0; sel = null; renderAll(); renderLog(); }
        else if (m.type === 'error') showErr(m.message, true);
      } catch (e) { console.error(e); }
    };
  }
  function send(o) { if (ws && ws.readyState === 1) ws.send(JSON.stringify(o)); }
  function showErr(t, passing) {
    clearTimeout(errTimer); errTimer = 0;
    $('errText').textContent = t || ''; $('errBox').classList.toggle('hidden', !t);
    if (t && passing) errTimer = setTimeout(() => { errTimer = 0; showErr(lastState && lastState.error); }, 6000);
  }

  function onState(m) {
    lastState = m; clock = m.now - Date.now() / 1000;
    const hw = m.hardware, s = m.stats;
    $('devTag').textContent = m.demo ? 'DEMO' : (hw.name || (hw.kind === 'none' ? '' : hw.kind)); $('devTag').classList.toggle('demo', m.demo);
    if (!errTimer) showErr(m.error);
    $('resumeBtn').classList.toggle('hidden', m.running);
    $('spanBox').classList.toggle('hidden', !(m.running && m.out_of_span));
    if (document.activeElement !== $('gain')) {
      $('gainAuto').checked = $('gain').disabled = hw.gain == null;
      if (hw.gain != null) $('gain').value = hw.gain;
      $('gainV').textContent = hw.gain == null ? 'auto' : hw.gain.toFixed(1) + ' dB';
    }
    if (document.activeElement !== $('ppm')) $('ppm').value = hw.ppm || 0;
    $('stVes').textContent = s.vessels; $('stPos').textContent = s.with_position; $('stMsg').textContent = s.messages;
    $('stA').textContent = s.per_min.A; $('stB').textContent = s.per_min.B; $('stBad').textContent = s.bad_crc;
    $('stRange').textContent = m.home && s.max_range_km ? s.max_range_km.toFixed(0) + ' km' : '—';
    $('stOff').textContent = s.freq_offset_hz == null ? '—' : `${s.freq_offset_hz > 0 ? '+' : ''}${s.freq_offset_hz} Hz (${(s.freq_offset_hz / 162).toFixed(1)} ppm)`;
    $('stCpu').textContent = (s.cpu_load * 100).toFixed(0) + ' %';
    if (JSON.stringify(m.home) !== JSON.stringify(home)) applyHome(m.home);
    renderAlerts(m.alerts);
  }
  $('resumeBtn').onclick = () => send({type: 'resume'});
  $('tuneBtn').onclick = () => send({type: 'hardware', center_hz: 162e6});
  $('gainAuto').onchange = e => { $('gain').disabled = e.target.checked; send({type: 'hardware', gain: e.target.checked ? null : +$('gain').value}); };
  $('gain').oninput = e => { $('gainV').textContent = (+e.target.value).toFixed(1) + ' dB'; };
  $('gain').onchange = e => { send({type: 'hardware', gain: +e.target.value}); e.target.blur(); };
  $('ppm').onchange = e => { send({type: 'hardware', ppm: parseInt(e.target.value || '0', 10)}); e.target.blur(); };

  // ---------------------------------------------------------------- receiver position
  function applyHome(h) {
    home = h;
    if (h) { map.setHome(h[0], h[1]); $('homeLat').value = h[0].toFixed(5); $('homeLon').value = h[1].toFixed(5); if (!fitted) map.setView(h[0], h[1], 9); }
    else map.setHome(null);
  }
  function setHome(lat, lon) {
    if (!isFinite(lat) || !isFinite(lon) || Math.abs(lat) > 90 || Math.abs(lon) > 180) { showErr('Invalid position', true); return; }
    save(LS_HOME, [lat, lon]); send({type: 'home', lat, lon});
  }
  const num = s => parseFloat(String(s).replace(',', '.'));
  $('homeSet').onclick = () => setHome(num($('homeLat').value), num($('homeLon').value));
  $('homeClear').onclick = () => { save(LS_HOME, null); $('homeLat').value = $('homeLon').value = ''; send({type: 'home', lat: null, lon: null}); };
  $('homeGeo').onclick = () => {
    if (!navigator.geolocation) { showErr('This browser has no geolocation', true); return; }
    navigator.geolocation.getCurrentPosition(p => setHome(p.coords.latitude, p.coords.longitude),
      e => showErr('Could not get the location: ' + e.message, true), {timeout: 10000});
  };
  WsdrMap.bindPick(map, $('homePick'), at => setHome(at.lat, at.lon));
  for (const id of ['homeLat', 'homeLon']) $(id).addEventListener('keydown', e => { if (e.key === 'Enter') $('homeSet').click(); });

  // ---------------------------------------------------------------- vessels
  function onVessels(m) {
    clock = m.now - Date.now() / 1000;
    if (m.full) { vessels.clear(); map.clear(); log.length = 0; }       // after every (re)connection; the last messages follow
    for (const k of m.removed) { vessels.delete(k); map.removeMarker(k); if (sel === k) sel = null; }
    for (const v of m.vessels) {
      const old = vessels.get(v.mmsi);
      if (!v.trail) {                                                   // an update: the trail is kept here
        v.trail = old ? old.trail : [];
        const p = v.trail[v.trail.length - 1];
        if (v.lat != null && !v.coarse && v.kind !== 'base' && v.kind !== 'aton' && (!p || WsdrMap.distanceKm(p[1], p[2], v.lat, v.lon) > 0.03)) {
          v.trail.push([v.pos_time, v.lat, v.lon]);
          if (v.trail.length > MAX_TRAIL) v.trail.shift();
        }
      }
      vessels.set(v.mmsi, v);
      marker(v);
    }
    if (!fitted && [...vessels.values()].filter(v => v.lat != null).length >= 2) {
      map.fitMarkers();                                                 // follow the first arrivals until the user moves the map
      if (performance.now() > 60000) fitted = true;
    }
    renderAll();
  }
  function select(id) {
    const old = vessels.get(sel); sel = id; fitted = true;
    if (old) marker(old);
    const v = vessels.get(id);
    if (v) { marker(v); if (v.lat != null) { const [x, y] = map.project(v.lat, v.lon); if (x < 20 || y < 20 || x > map.w - 20 || y > map.h - 20) map.setView(v.lat, v.lon); } }
    renderAll();
  }
  $('selClose').onclick = () => select(null);
  const fmt = (v, d = 0, u = '') => v == null ? '—' : (+v).toFixed(d) + u;
  const age = v => { const s = Math.max(0, now() - v.seen); return s < 100 ? s.toFixed(0) + ' s' : (s / 60).toFixed(0) + ' min'; };
  function renderAll() { renderTable(); renderSel(); }
  function renderSel() {
    const v = vessels.get(sel);
    $('selEmpty').classList.toggle('hidden', !!v); $('selBody').classList.toggle('hidden', !v); $('selClose').classList.toggle('hidden', !v);
    if (!v) return;
    $('sName').textContent = title(v);
    $('sBadge').textContent = v.kind === 'ship' ? 'Class ' + v.class : ''; $('sBadge').classList.toggle('hidden', v.kind !== 'ship');
    $('sSub').textContent = [what(v), v.country].filter(Boolean).join(' · ');
    const speed = v.speed == null ? null : v.kind !== 'aircraft' && v.speed >= 102.2 ? '≥ 102 kn' : v.speed + ' kn';
    const rows = [['MMSI', String(v.mmsi).padStart(9, '0')], ['Callsign', v.callsign], ['IMO', v.imo], ['Mother ship', v.mothership], ['Status', v.status_text],
      ['Speed', speed], ['Course', v.course == null ? null : v.course + '°'], ['Heading', v.heading == null ? null : v.heading + '°'],
      ['Rate of turn', v.turn ? v.turn + '°/min' : null], ['Altitude', v.altitude == null ? null : v.altitude + ' m'], ['Destination', v.destination],
      ['ETA (UTC)', v.eta], ['Draught', v.draught ? v.draught + ' m' : null], ['Size', v.length ? v.length + ' × ' + (v.beam || '?') + ' m' : null],
      ['Position', v.lat == null ? null : v.lat.toFixed(5) + ', ' + v.lon.toFixed(5) + (v.coarse ? ' (coarse)' : '')],
      ['Virtual', v.virtual ? 'yes, no physical buoy' : null], ['Off position', v.off_position ? 'YES' : null], ['Clock (UTC)', v.utc],
      ['Safety text', v.text], ['Distance', v.distance_km == null ? null : `${v.distance_km.toFixed(1)} km (${(v.distance_km / 1.852).toFixed(1)} nm)`],
      ['Bearing', v.bearing == null ? null : v.bearing.toFixed(0) + '°'], ['Signal', `${fmt(v.level_db, 1)} dBFS, SNR ${fmt(v.snr_db, 0)} dB, ch. ${v.ch}`],
      ['Carrier error', fmt(v.freq_hz, 0, ' Hz')], ['Messages', v.messages], ['Last seen', age(v) + ' ago']];
    $('selKv').innerHTML = rows.filter(r => r[1] != null && r[1] !== '').map(r => `<span>${r[0]}</span><span>${esc(r[1])}</span>`).join('');
  }

  const NEEDLE = ['name', 'mmsi', 'callsign', 'destination', 'country', 'imo'];
  function filtered() {
    const q = $('q').value.trim().toUpperCase(), k = $('kindSel').value, pos = $('onlyPos').checked;
    return [...vessels.values()].filter(v => (!pos || v.lat != null) &&
      (!k || v.kind === k || (k === 'A' || k === 'B') && v.kind === 'ship' && v.class === k || k === 'moving' && v.speed > 0.5 || k === 'alarm' && ALARM[v.kind]) &&
      (!q || NEEDLE.some(f => v[f] != null && String(v[f]).toUpperCase().includes(q))));
  }
  function renderTable() {
    const list = filtered(), {k, desc} = sort, val = v => k === 'what' ? what(v) || null : v[k] ?? null;
    list.sort((a, b) => {
      const x = val(a), y = val(b);
      if (x === null || y === null) return x === y ? a.mmsi - b.mmsi : x === null ? 1 : -1;
      const c = typeof x === 'string' ? x.localeCompare(y) : x - y;
      return (desc ? -c : c) || a.mmsi - b.mmsi;
    });
    const t = now();
    $('vBody').innerHTML = list.slice(0, MAX_ROWS).map(v => {
      const cls = [v.mmsi === sel ? 'sel' : '', t - v.seen > limit(v) ? 'old' : '', ALARM[v.kind] ? 'em' : ''].join(' ');
      return `<tr data-id="${+v.mmsi}" class="${cls}"><td class="call">${v.name ? esc(v.name) : '—'}</td><td>${String(+v.mmsi).padStart(9, '0')}</td>` +
        `<td class="l">${esc(v.country || '—')}</td><td class="l">${esc(what(v) || '—')}</td><td>${fmt(v.speed, 1)}</td><td>${fmt(v.course, 0, '°')}</td>` +
        `<td class="l">${esc(v.destination || '—')}</td><td>${fmt(v.distance_km, 1)}</td><td>${fmt(v.bearing, 0, '°')}</td><td>${fmt(v.level_db, 0)}</td>` +
        `<td>${+v.messages}</td><td>${age(v)}</td></tr>`;
    }).join('');
    const more = list.length - MAX_ROWS;
    $('vEmpty').textContent = more > 0 ? `… and ${more} more: use the filter` : list.length ? '' : vessels.size ? 'No vessel matches the filter' :
      'Waiting for the first message… Ships under way transmit every few seconds, so a minute of silence means nothing is in range.';
    $('vEmpty').classList.toggle('hidden', !$('vEmpty').textContent);
    document.querySelectorAll('#vTable th').forEach(th => {
      th.classList.toggle('sort', th.dataset.k === k); th.classList.toggle('desc', th.dataset.k === k && desc);
    });
  }
  $('vBody').addEventListener('click', e => { const tr = e.target.closest('tr'); if (tr) select(+tr.dataset.id); });
  $('vTable').querySelector('thead').addEventListener('click', e => {
    const th = e.target.closest('th'); if (!th) return;
    const k = th.dataset.k;
    sort = sort.k === k ? {k, desc: !sort.desc} : {k, desc: k === 'seen' || k === 'messages'};
    renderTable();
  });
  for (const id of ['q', 'kindSel', 'onlyPos']) $(id).addEventListener('input', renderTable);
  $('clearBtn').onclick = () => send({type: 'clear'});
  setInterval(() => { vessels.forEach(marker); renderAll(); }, 5000);  // ages and faded symbols

  // ---------------------------------------------------------------- alerts
  function renderAlerts(list) {
    const b = $('alertBox'), real = list.filter(a => a.active !== false), show = real.length ? real : list;
    b.classList.toggle('hidden', !show.length); b.classList.toggle('test', !real.length);
    b.innerHTML = show.map(a => `${real.length ? '⚠ ' : 'Test: '}<a data-id="${+a.mmsi}">${esc(a.title)} ${+a.mmsi}</a>` +
      (a.lat != null ? ` at ${a.lat.toFixed(4)}, ${a.lon.toFixed(4)}` : ', no position') +
      (a.distance_km != null ? ` (${a.distance_km.toFixed(1)} km, ${a.bearing.toFixed(0)}°)` : '') + (a.text ? ` “${esc(a.text)}”` : '')).join(' · ');
  }
  $('alertBox').addEventListener('click', e => { if (e.target.dataset.id) select(+e.target.dataset.id); });
  function beep() {
    try {
      const c = new (window.AudioContext || window.webkitAudioContext)(), o = c.createOscillator(), g = c.createGain();
      o.frequency.value = 880; g.gain.value = 0.05; o.connect(g); g.connect(c.destination); o.start(); o.stop(c.currentTime + 0.4);
      o.onended = () => c.close();
    } catch (e) { /* autoplay blocked */ }
  }

  // ---------------------------------------------------------------- message log
  let logDirty = false;
  function onMessage(m) {
    if (log.length && m.id <= log[log.length - 1].id) return;           // sent again after a reconnection
    log.push(m); if (log.length > MAX_LOG) log.shift();
    if (!logDirty) { logDirty = true; setTimeout(() => { logDirty = false; renderLog(); }, 250); }
  }
  function renderLog() {
    if ($('pauseOn').checked) return;
    const el = $('log'), raw = $('rawOn').checked, end = el.scrollTop + el.clientHeight > el.scrollHeight - 30;
    el.innerHTML = log.map(m => `<div>${new Date(m.t * 1000).toLocaleTimeString('en-GB')} ${esc(m.ch)} type ${+m.msg} <b>${m.name ? esc(m.name) : String(+m.mmsi).padStart(9, '0')}</b> ` +
      `${esc(m.info)}${raw ? ' <i>' + m.nmea.map(esc).join('<br>') + '</i>' : ''}</div>`).join('');
    if (end) el.scrollTop = el.scrollHeight;
  }
  $('rawOn').onchange = $('pauseOn').onchange = renderLog;

  // ---------------------------------------------------------------- spectrum: 'S', f64 centre, f32 rate, u16 bins, u8 dB = -130 + v / 2
  let peak = null;
  const HALF = 60e3;
  function onSpectrum(buf) {
    const d = new DataView(buf);
    if (d.getUint8(0) !== 83) return;
    const center = d.getFloat64(1, true), fs = d.getFloat32(9, true), n = d.getUint16(13, true), bins = new Uint8Array(buf, 15, n);
    if (!peak || peak.length !== n || peak.center !== center) { peak = new Float32Array(n); peak.center = center; }
    for (let i = 0; i < n; i++) peak[i] = Math.max(bins[i], peak[i] - 1.5);   // the bursts are short: let them fade slowly
    const cv = $('spec'), dpr = window.devicePixelRatio || 1, W = cv.clientWidth, H = cv.clientHeight;
    if (!W || !H) return;
    if (cv.width !== Math.round(W * dpr) || cv.height !== Math.round(H * dpr)) { cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr); }
    const g = cv.getContext('2d'); g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, W, H);
    const x = f => (f - 162e6 + HALF) / (2 * HALF) * W, bin = f => Math.round((f - center) / fs * n + n / 2);
    const a = Math.max(0, bin(162e6 - HALF)), b = Math.min(n - 1, bin(162e6 + HALF));
    g.font = '10px system-ui,sans-serif'; g.textAlign = 'center';
    for (const [name, f] of [['A 161.975', 161.975e6], ['B 162.025', 162.025e6]]) {
      g.fillStyle = '#4cc2ff1f'; g.fillRect(x(f - 9e3), 0, x(f + 9e3) - x(f - 9e3), H);
      g.fillStyle = '#8b97a8'; g.fillText(name, x(f), 11);
    }
    if (b <= a) { g.fillText('outside of the received band', W / 2, H / 2); return; }
    let lo = 255, hi = 0;
    for (let i = a; i <= b; i++) { lo = Math.min(lo, bins[i]); hi = Math.max(hi, peak[i]); }
    lo -= 6; hi = Math.max(hi + 6, lo + 60);
    const y = v => 16 + (hi - v) / (hi - lo) * (H - 18);
    for (const [arr, col] of [[peak, '#ffb84d99'], [bins, '#4cc2ff']]) {
      g.strokeStyle = col; g.lineWidth = 1.2; g.beginPath();
      for (let i = a; i <= b; i++) { const px = x(center + (i - n / 2) * fs / n), py = y(arr[i]); i === a ? g.moveTo(px, py) : g.lineTo(px, py); }
      g.stroke();
    }
    $('specInfo').textContent = `162 MHz ± 60 kHz · ${(-130 + lo / 2).toFixed(0)} to ${(-130 + hi / 2).toFixed(0)} dBFS`;
  }

  renderAll();
  connect();
})();
