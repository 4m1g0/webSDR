'use strict';
/* TETRA transcript tab: log of what was said on finished calls (see websdr/apps/tetra/transcript.py). Plain JS. */
(() => {
  const TOKEN = new URLSearchParams(location.search).get('token');
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const url = (p, q = {}) => { const o = { ...q }; if (TOKEN) o.token = TOKEN; const s = new URLSearchParams(o).toString(); return 'api/transcript' + p + (s ? '?' + s : ''); };
  const T = { rows: new Map(), total: 0, offset: 0, per: 100, state: {}, playing: null, q: '', group: '' };

  /* ---- view tabs */
  document.querySelectorAll('#viewTabs .tab').forEach((b) => b.addEventListener('click', () => {
    document.querySelectorAll('#viewTabs .tab').forEach((x) => x.classList.toggle('on', x === b));
    ['monitorView', 'transcriptView'].forEach((v) => $(v).classList.toggle('vhide', v !== b.dataset.view));   // app.js owns the 'hidden' class of the first <main>
    document.getElementById('player').classList.toggle('vhide', b.dataset.view !== 'monitorView');
    if (b.dataset.view === 'transcriptView') { $('trBadge').textContent = ''; load(); }
  }));

  const clock = (t) => { const d = new Date(t * 1000), p = (n) => String(n).padStart(2, '0'); return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`; };
  const day = (t) => new Date(t * 1000).toLocaleDateString();

  function rowHtml(r) {
    const x = r.extra || {}, enc = !!x.encrypted;
    let txt;
    if (r.text) txt = `<div class="txt">${esc(r.text)}</div>`;
    else if (enc) txt = '<div class="txt empty">encrypted call: no audio, no transcript</div>';
    else if (r.stt_status === 'pending') txt = '<div class="txt empty">transcribing…</div>';
    else txt = `<div class="txt empty">${esc(r.stt_reason || '(no speech)')}</div>`;
    const badge = enc ? '<span class="badge bad">encrypted</span>'
      : { unavailable: '<span class="badge warn" title="' + esc(r.stt_reason) + '">waiting for model</span>', error: '<span class="badge bad">error</span>',
          dropped: '<span class="badge warn">skipped (busy)</span>' }[r.stt_status] || '';
    const conf = r.confidence != null && r.text ? ` · conf ${Math.round(r.confidence * 100)}%` : '';
    return `<div class="trrow${enc ? ' enc' : ''}${T.playing === r.id ? ' playing' : ''}" data-id="${r.id}">` +
      `<div class="t" title="${esc(day(r.t_start))}">${clock(r.t_start)}</div>` +
      `<div class="who"><b>${esc(x.channel || '')}</b> · GSSI <b>${esc(x.group ?? '?')}</b> · ISSI ${esc(x.talker ?? '?')}</div>` +
      `${txt}<div>${badge} <span class="dur">${(+r.duration_s).toFixed(1)} s${conf}</span></div></div>`;
  }

  function render() {
    const rows = [...T.rows.values()].filter(match).sort((a, b) => b.t_start - a.t_start);
    $('trRows').innerHTML = rows.length ? rows.map(rowHtml).join('') : '<div class="empty">No calls transcribed yet. Finished calls appear here as soon as they end.</div>';
    $('trCount').textContent = T.total ? `(${T.total})` : '';
    $('trMore').hidden = T.offset + T.per >= T.total;
    renderLive();
  }
  const LIVE_N = 12;
  const L = new Map();
  function renderLive() {
    const rows = [...L.values()].sort((a, b) => b.t_start - a.t_start).slice(0, LIVE_N);
    $('trLive').innerHTML = rows.length ? rows.map(rowHtml).join('')
      : '<div class="empty">' + (T.state.available === false ? 'Transcription is not available in this server.' : 'What is said on each call appears here as soon as the call ends.') + '</div>';
    $('trLiveState').textContent = T.state.state ? '· ' + (T.state.state === 'ready' ? 'Whisper ready' : T.state.state) : '';
  }
  async function loadLive() {
    try { const r = await fetch(url('', { limit: LIVE_N })); if (!r.ok) return; (await r.json()).rows.forEach((x) => L.set(x.id, x)); renderLive(); } catch (e) { /* offline */ }
  }
  $('trLiveOpen').addEventListener('click', () => document.querySelector('#viewTabs [data-view="transcriptView"]').click());
  $('trLive').addEventListener('click', (e) => {
    const el = e.target.closest('.trrow'); if (!el) return;
    const r = L.get(+el.dataset.id); if (!r || !r.path) return;
    const a = $('trAudio');
    if (T.playing === r.id && !a.paused) { a.pause(); T.playing = null; } else { T.playing = r.id; a.src = url(`/audio/${r.id}.wav`); a.play().catch(() => {}); }
    render(); renderLive();
  });

  function match(r) {
    const x = r.extra || {};
    if (T.group && String(x.group) !== T.group) return false;
    if (T.q) { const n = T.q.toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, '').split(/\s+/); const h = (r.text || '').toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, ''); if (!n.every((w) => h.includes(w))) return false; }
    return true;
  }

  async function load(more) {
    if (!more) { T.offset = 0; T.rows.clear(); } else T.offset += T.per;
    try {
      const q = { limit: T.per, offset: T.offset }; if (T.q) q.q = T.q; if (T.group) q.group = T.group;
      const r = await fetch(url('', q));
      if (r.status === 503) { setState({ state: 'unavailable', available: false }); return; }
      const j = await r.json();
      T.total = j.total; j.rows.forEach((x) => T.rows.set(x.id, x));
      const sel = $('trGroup'), cur = sel.value;
      sel.innerHTML = '<option value="">All talkgroups</option>' + j.groups.map((g) => `<option value="${esc(g.value)}">GSSI ${esc(g.value)} (${g.count})</option>`).join('');
      sel.value = cur;
      setState(j.state); render();
    } catch (e) { /* offline: keep what we have */ }
  }

  function setState(s) {
    T.state = s; renderLive();
    $('trOn').checked = !!s.enabled;
    const label = { ready: 'Whisper ready', loading: 'loading model…', downloading: 'downloading model…', installing: 'installing speech engine…',
      offline: 'offline: model not available (retrying)', error: 'setup problem', idle: 'ready', disabled: 'off',
      unavailable: 'transcription not available' }[s.state] || s.state;
    const bad = s.state === 'offline' || s.state === 'error' || s.state === 'unavailable';
    $('trState').innerHTML = `<b style="color:var(${bad ? '--bad' : s.state === 'ready' ? '--ok' : '--mute'})">${esc(label)}</b>` + (s.model ? ` · ${esc(s.model)}` : '') + (s.queued ? ` · queue ${s.queued}` : '');
    const p = s.progress || {}, dl = s.state === 'downloading' && p.total > 0;
    $('trBarWrap').classList.toggle('hidden', !dl);
    if (dl) $('trBar').style.width = Math.min(100, 100 * p.done / p.total).toFixed(1) + '%';
    $('trNote').textContent = dl ? `Downloading ${p.file}: ${(p.done / 1e6).toFixed(0)} / ${(p.total / 1e6).toFixed(0)} MB` + (p.speed ? ` (${(p.speed / 1e6).toFixed(1)} MB/s)` : '') + ' — first use only'
      : (bad ? (s.last_error || p.message || '') : (s.state === 'ready' ? '' : (p.message || '')));
  }

  /* ---- live updates */
  function connect() {
    const u = new URL(url('/ws'), location.href);
    u.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const ws = new WebSocket(u.href);
    ws.onmessage = (e) => {
      const m = JSON.parse(e.data);
      if (m.type === 'state') setState(m);
      else if (m.type === 'row') {
        const known = T.rows.has(m.row.id);
        T.rows.set(m.row.id, m.row); L.set(m.row.id, m.row);
        if (!known) { T.total++; if ($('transcriptView').classList.contains('vhide')) { const b = $('trBadge'); b.textContent = (+b.textContent || 0) + 1; } }
        render();
      }
    };
    ws.onclose = () => setTimeout(connect, 3000);
    ws.onerror = () => ws.close();
  }

  /* ---- interactions */
  $('trOn').addEventListener('change', async (e) => {
    const r = await fetch(url('/enable'), { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ enabled: e.target.checked }) });
    if (r.ok) setState(await r.json());
  });
  let qt = null;
  $('trQ').addEventListener('input', (e) => { T.q = e.target.value.trim(); clearTimeout(qt); qt = setTimeout(() => load(), 250); });
  $('trGroup').addEventListener('change', (e) => { T.group = e.target.value; load(); });
  $('trMore').addEventListener('click', () => load(true));
  $('trRetry').addEventListener('click', async () => { await fetch(url('/retry'), { method: 'POST' }); load(); });
  const exportQ = () => { const q = {}; if (T.q) q.q = T.q; if (T.group) q.group = T.group; return q; };
  $('trCsv').addEventListener('click', (e) => { e.currentTarget.href = url('/export.csv', exportQ()); });
  $('trJson').addEventListener('click', (e) => { e.currentTarget.href = url('/export.json', exportQ()); });
  $('trRows').addEventListener('click', (e) => {
    const el = e.target.closest('.trrow'); if (!el) return;
    const r = T.rows.get(+el.dataset.id); if (!r || !r.path) return;
    const a = $('trAudio');
    if (T.playing === r.id && !a.paused) { a.pause(); T.playing = null; render(); return; }
    T.playing = r.id; a.src = url(`/audio/${r.id}.wav`); a.play().catch(() => {}); render();
  });
  $('trAudio').addEventListener('ended', () => { T.playing = null; render(); });

  if (location.hash === '#transcript') document.querySelector('#viewTabs [data-view="transcriptView"]').click();   // deep link
  load(); loadLive(); connect();
  setInterval(() => { if (['downloading', 'installing', 'loading', 'offline'].includes(T.state.state)) fetch(url('/state')).then((r) => r.json()).then(setState).catch(() => {}); }, 1500);
})();
