'use strict';
/* WebSDR shell: tabs (one per app / receiver instance), device panel, per-app receiver selector, kept-alive iframes.
   Server API: docs/websdr-spec.md and docs/lora-rds-spec.md section 5.1. */

const $ = (id) => document.getElementById(id);
const LAST = 'websdr.lastApp', KEEP = 'websdr.keep', INST = 'websdr.instances';
const TOKEN = new URLSearchParams(location.search).get('token');   // cookie normally covers it; kept for safety
const AUDIO_APPS = new Set(['fm', 'aprs']);                        // keep running in the background by default
const COLORS = ['#4cc2ff', '#3ddc97', '#ffb84d', '#c792ea', '#ff6b6b', '#f5e663', '#5ce1e6', '#ff8fb8'];
const S = { apps: [], devs: null, sel: null, fails: 0, restored: false, menuFor: null };

const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const url = (p) => p + (TOKEN ? (p.includes('?') ? '&' : '?') + 'token=' + encodeURIComponent(TOKEN) : '');
const load = (k, d) => { try { return JSON.parse(localStorage.getItem(k)) ?? d; } catch (e) { return d; } };
const save = (k, v) => localStorage.setItem(k, JSON.stringify(v));

async function api(path, method = 'GET', body) {
  const r = await fetch(url(path), {
    method, cache: 'no-store',
    headers: body !== undefined ? { 'Content-Type': 'application/json' } : undefined,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  let data = null;
  try { data = await r.json(); } catch (e) { /* empty body */ }
  if (!r.ok) throw new Error((data && data.error) || r.status);
  return data;
}

const appById = (id) => S.apps.find((a) => a.id === id);
const slotColor = (id) => {
  const i = S.devs ? S.devs.devices.findIndex((d) => d.id === id) : -1;
  return COLORS[(i < 0 ? 0 : i) % COLORS.length];
};
const keepApp = (a) => {
  const k = load(KEEP, {});
  return k[a.id] !== undefined ? !!k[a.id] : (a.running && AUDIO_APPS.has(a.base));
};

/* ------------------------------------------------------------------ frames (kept alive when switching) */
function frameFor(id) { return $('frames').querySelector(`iframe[data-id="${CSS.escape(id)}"]`); }

function select(id) {
  if (S.sel === id) return;
  S.sel = id;
  localStorage.setItem(LAST, id);
  for (const f of [...$('frames').children]) {
    if (f.dataset.id === id) continue;
    const a = appById(f.dataset.id);
    if (a && keepApp(a)) f.classList.add('bg'); else f.remove();     // others are reloaded when visited again
  }
  let f = frameFor(id);
  if (!f) {
    f = document.createElement('iframe');
    f.dataset.id = id;
    f.title = 'Application';
    f.allow = 'autoplay';
    // forward ?freq=&mode= (deep link, e.g. from the spectrum analyzer) to the app
    const qp = new URLSearchParams(location.search), extra = new URLSearchParams();
    for (const k of ['freq', 'mode']) if (qp.get(k)) extra.set(k, qp.get(k));
    const x = extra.toString();
    f.src = url(id + '/') + (x ? (url(id + '/').includes('?') ? '&' : '?') + x : '');
    $('frames').appendChild(f);
  }
  f.classList.remove('bg');
  renderApps();
  const b = $('apps').querySelector(`[data-id="${CSS.escape(id)}"]`);
  if (b) b.scrollIntoView({ block: 'nearest', inline: 'nearest' });
}

function pruneFrames() {
  for (const f of [...$('frames').children]) {
    const a = appById(f.dataset.id);
    if (!a) { f.remove(); if (S.sel === f.dataset.id) S.sel = null; continue; }
    if (f.classList.contains('bg') && !keepApp(a)) f.remove();
  }
}

/* ------------------------------------------------------------------ tabs */
function renderApps() {
  const nav = $('apps');
  const key = S.apps.map((a) => a.id).join(',');
  if (nav.dataset.key !== key) {                      // rebuild only when the set of tabs changes
    nav.dataset.key = key;
    nav.innerHTML = '';
    for (const a of S.apps) {
      const b = document.createElement('button');
      b.className = 'app';
      b.dataset.id = a.id;
      b.innerHTML = `<span class="ico">${esc(a.icon || '📻')}</span><span class="t">${esc(a.title)}</span>` +
        `<span class="rdot none"></span><span class="kebab" title="Receiver and options">⋮</span>`;
      b.onclick = (e) => {
        if (e.target.classList.contains('kebab')) { openMenu(a.id, e.target); e.stopPropagation(); return; }
        select(a.id);
      };
      b.oncontextmenu = (e) => { e.preventDefault(); openMenu(a.id, b); };
      nav.appendChild(b);
    }
  }
  for (const b of nav.children) {
    const a = appById(b.dataset.id);
    if (!a) continue;
    b.classList.toggle('sel', a.id === S.sel);
    const slots = a.device || [];
    const dot = b.querySelector('.rdot');
    dot.className = 'rdot' + (a.running || slots.length ? '' : ' none');
    dot.style.background = slots.length ? slotColor(slots[0]) : 'var(--ok)';
    const pref = a.device_pref && a.device_pref !== 'auto' ? ` · receiver ${a.device_pref}` : '';
    b.title = (a.description || a.title) + (slots.length ? ` (uses ${slots.join(', ')})` : '') + pref;
  }
  $('empty').classList.toggle('hidden', S.apps.length > 0);
}

/* ------------------------------------------------------------------ menus */
function placeMenu(el, anchor) {
  const r = anchor.getBoundingClientRect();
  el.classList.remove('hidden');
  el.style.left = Math.max(6, Math.min(r.left, innerWidth - el.offsetWidth - 6)) + 'px';
  el.style.top = Math.min(r.bottom + 4, Math.max(6, innerHeight - el.offsetHeight - 6)) + 'px';
}
function closeMenu() { $('menu').classList.add('hidden'); S.menuFor = null; }

function slotLabel(d) {
  const who = d.owner ? (appById(d.owner) || { title: d.owner }).title : null;
  return `${d.id} · ${d.name}` + (who ? ` — ${who}${d.role === 'elastic' ? ' (elastic)' : ''}` : ' — free');
}

function openMenu(id, anchor) {
  const a = appById(id);
  if (!a) return;
  S.menuFor = id;
  const m = $('menu');
  const pref = a.device_pref || 'auto';
  const devs = (S.devs && S.devs.devices) || [];
  let h = `<h4>${esc(a.icon || '')} ${esc(a.title)}</h4><h4>Receiver</h4>`;
  const item = (val, label) => `<button class="it" data-dev="${esc(val)}" role="menuitemradio"><span class="ck">${pref === val ? '●' : ''}</span><span>${esc(label)}</span></button>`;
  h += item('auto', 'Auto (first free)');
  for (const d of devs) h += item(d.id, slotLabel(d));
  h += '<hr>';
  h += `<button class="it" data-act="keep" role="menuitemcheckbox"><span class="ck">${keepApp(a) ? '✓' : ''}</span><span>Keep running in background</span></button>`;
  if (a.can_instance) h += '<button class="it" data-act="inst">＋ Receiver<span class="m">another copy of the app</span></button>';
  if (a.instance) h += '<button class="it" data-act="close">✕ Close this receiver</button>';
  if (a.running) h += '<button class="it" data-act="stop">■ Stop</button>';
  m.innerHTML = h;
  m.onclick = async (e) => {
    const it = e.target.closest('.it');
    if (!it) return;
    closeMenu();
    try {
      if (it.dataset.dev) {
        await api(`api/apps/${id}/device`, 'POST', { device: it.dataset.dev });
      } else if (it.dataset.act === 'keep') {
        const k = load(KEEP, {}); k[id] = !keepApp(a); save(KEEP, k);
      } else if (it.dataset.act === 'inst') {
        const r = await api(`api/apps/${a.base}/instance`, 'POST', {});
        await refresh();
        select(r.id);
      } else if (it.dataset.act === 'close') {
        await api(`api/apps/${a.base}/instance`, 'POST', { remove: id });
        if (S.sel === id) { const f = frameFor(id); if (f) f.remove(); S.sel = null; }
        await refresh();
        if (!S.sel && S.apps.length) select(a.base);
      } else if (it.dataset.act === 'stop') {
        await api(`api/apps/${id}/deactivate`, 'POST');
      }
    } catch (err) { alert('Error: ' + err.message); }
    refresh();
  };
  placeMenu(m, anchor);
}

function openAllMenu() {
  const m = $('menu');
  S.menuFor = '*';
  m.innerHTML = '<h4>Applications</h4>' + S.apps.map((a) =>
    `<button class="it" data-id="${esc(a.id)}"><span class="ck">${a.id === S.sel ? '●' : ''}</span><span>${esc(a.icon || '')} ${esc(a.title)}</span>` +
    `<span class="m">${a.running ? 'active' : ''}</span></button>`).join('');
  m.onclick = (e) => { const it = e.target.closest('.it'); if (it) { closeMenu(); select(it.dataset.id); } };
  placeMenu(m, $('more'));
}

/* ------------------------------------------------------------------ device chip + panel */
function renderDevice() {
  const d = S.devs, dot = $('devDot');
  if (!d) { dot.className = 'dot'; $('devText').textContent = 'no data'; return; }
  const n = d.devices.length, busy = d.devices.filter((x) => x.owner).length;
  const absent = d.devices.every((x) => !x.present);
  dot.className = 'dot ' + (absent ? '' : busy ? 'ok' : 'idle');
  const kind = d.kind === 'synthetic' ? 'Demo' : 'RTL-SDR';
  $('devText').innerHTML = n === 1
    ? `<b>${esc(kind)}</b> · ${busy ? 'in use by ' + esc((appById(d.devices[0].owner) || { title: d.devices[0].owner }).title) : 'free'}`
    : `<b>${n} receivers</b> · ${busy} in use`;
  if (d.duplicate_serial) $('devText').innerHTML += ' <span title="Duplicate serial numbers">⚠</span>';
  if (!$('devpanel').classList.contains('hidden')) renderPanel();
}

function renderPanel() {
  const d = S.devs, p = $('devpanel');
  if (!d) return;
  let h = '<div class="ph"><b>Receivers</b><button class="btn" id="rescan"' + (d.kind === 'rtl' ? '' : ' disabled title="RTL dongles only"') + '>Rescan</button></div>';
  if (d.duplicate_serial) {
    h += '<div class="warn">Some dongles share the same serial number. Their order may change when reconnected: ' +
      'check the index and name before assigning tasks, or change the serial with <code>rtl_eeprom -s</code>.</div>';
  }
  for (const x of d.devices) {
    const who = x.owner ? (appById(x.owner) || { title: x.owner }).title : null;
    const st = !x.present ? 'absent' : who ? 'busy' : 'free';
    h += `<div class="card" style="--rc:${slotColor(x.id)}"><div><div class="nm">${esc(x.id)} · ${esc(x.name)}</div>` +
      `<div class="sub">${x.kind === 'rtl' ? `index ${x.index} · serial ${esc(x.serial || '—')}` : 'synthetic'}` +
      `${who ? ` · used by <b>${esc(who)}</b>${x.role === 'elastic' ? ' (elastic: released if another app asks for it)' : ''}` : ''}</div></div>` +
      `<span class="st ${who ? 'busy' : 'free'}">${st}</span>${x.duplicate_serial ? '<span class="st dup">duplicate serial</span>' : ''}</div>`;
  }
  p.innerHTML = h;
  const rb = $('rescan');
  if (rb) rb.onclick = async () => {
    rb.disabled = true; rb.textContent = 'Scanning…';
    try { S.devs = await api('api/devices/rescan', 'POST'); } catch (e) { /* keep old list */ }
    renderDevice(); renderPanel(); refresh();
  };
}

/* ------------------------------------------------------------------ refresh loop */
async function restoreInstances() {
  S.restored = true;
  const have = new Set(S.apps.map((a) => a.id));
  let changed = false;
  for (const id of load(INST, [])) {
    if (have.has(id)) continue;
    const base = id.replace(/-\d+$/, '');
    try { await api(`api/apps/${base}/instance`, 'POST', { id }); changed = true; } catch (e) { /* app gone */ }
  }
  return changed;
}

async function refresh() {
  try {
    const [apps, devs] = await Promise.all([api('api/apps'), api('api/devices').catch(() => null)]);
    S.apps = apps; S.devs = devs; S.fails = 0;
    $('offline').classList.add('hidden');
    if (!S.restored && await restoreInstances()) { S.apps = await api('api/apps'); }
    save(INST, S.apps.filter((a) => a.instance).map((a) => a.id));
    pruneFrames();
    renderApps(); renderDevice();
    if (!S.sel && S.apps.length) {
      const want = new URLSearchParams(location.search).get('app') || localStorage.getItem(LAST);
      select(S.apps.some((a) => a.id === want) ? want : (S.apps.find((a) => a.active) || S.apps[0]).id);
    }
  } catch (e) {
    if (++S.fails >= 2) $('offline').classList.remove('hidden');
  }
}

$('device').onclick = (e) => {
  e.stopPropagation();
  const p = $('devpanel');
  p.classList.toggle('hidden');
  if (!p.classList.contains('hidden')) renderPanel();
};
$('more').onclick = (e) => { e.stopPropagation(); S.menuFor === '*' ? closeMenu() : openAllMenu(); };
$('apps').addEventListener('wheel', (e) => {
  if (Math.abs(e.deltaY) > Math.abs(e.deltaX)) { $('apps').scrollLeft += e.deltaY; e.preventDefault(); }
}, { passive: false });
document.addEventListener('click', (e) => {
  if (!e.target.closest('#menu')) closeMenu();
  if (!e.target.closest('#devpanel') && !e.target.closest('#device')) $('devpanel').classList.add('hidden');
});
document.addEventListener('keydown', (e) => { if (e.key === 'Escape') { closeMenu(); $('devpanel').classList.add('hidden'); } });

refresh();
setInterval(refresh, 1500);
