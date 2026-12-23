'use strict';
/* WebSDR shell: tabs (one per app / receiver instance), split view, receivers panel, audio mixer, kept-alive iframes.
   The state arrives through one socket (api/ws, only when something changes); see docs/receivers.md. */

const $ = (id) => document.getElementById(id);
const LAST = 'websdr.lastApp', KEEP = 'websdr.keep', VIEW = 'websdr.view', MIX = 'websdr.mix';
const QUERY = new URLSearchParams(location.search);
const TOKEN = QUERY.get('token');                                             // cookie normally covers it; kept for safety
const AUDIO_APPS = new Set(['fm', 'aprs', 'scanner', 'tetra', 'sweep', 'dmr']);       // apps that can sound
const BACKGROUND_APPS = new Set(['fm', 'aprs', 'scanner', 'dmr', 'ais', 'sonde']);                    // keep running in the background by default
const FOLDABLE = new Set(['fm', 'sweep', 'adsb', 'aprs', 'ism', 'lora', 'sat', 'ais', 'dmr', 'sonde']);     // their controls can be folded (never Transmit: STOP is there)
const COLORS = ['#4cc2ff', '#3ddc97', '#ffb84d', '#c792ea', '#ff6b6b', '#f5e663', '#5ce1e6', '#ff8fb8'];
const RECTS = {                                                                // layout -> [left, top, width, height] in %
  1: [[0, 0, 100, 100]],
  2: [[0, 0, 50, 100], [50, 0, 50, 100]],
  3: [[0, 0, 100, 50], [0, 50, 100, 50]],
  4: [[0, 0, 50, 50], [50, 0, 50, 50], [0, 50, 50, 50], [50, 50, 50, 50]],
};

const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const url = (p) => p + (TOKEN ? (p.includes('?') ? '&' : '?') + 'token=' + encodeURIComponent(TOKEN) : '');
const load = (k, d) => { try { return JSON.parse(localStorage.getItem(k)) ?? d; } catch (e) { return d; } };
const save = (k, v) => localStorage.setItem(k, JSON.stringify(v));
const mhz = (hz) => (hz / 1e6).toFixed(hz % 1e5 ? 3 : 1);

const V = load(VIEW, {});
const S = {
  apps: [], devs: null, ready: false, lastEvent: null,
  layout: RECTS[V.layout] ? V.layout : 1, panes: Array.isArray(V.panes) ? V.panes.slice(0, 4) : [], focus: 0,
  antennas: [], mix: load(MIX, {}),                                                        // app id -> {mute, pan}
};

async function api(path, body, get) {
  const r = await fetch(url(path), get ? { cache: 'no-store' } : {
    method: 'POST', cache: 'no-store', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}),
  });
  let data = null;
  try { data = await r.json(); } catch (e) { /* empty body */ }
  if (!r.ok) throw new Error((data && data.error) || r.status);
  return data;
}

const appById = (id) => S.apps.find((a) => a.id === id);
const devices = () => (S.devs && S.devs.devices) || [];
const devById = (id) => devices().find((d) => d.id === id);
const devTitle = (d) => d.label || d.id;
const ownersOf = (d) => d.owners || (d.owner ? [d.owner] : []);
const ownerTitle = (d) => ownersOf(d).map((o) => (appById(o) || { title: o }).title).join(' + ') || null;
const slotColor = (id) => COLORS[Math.max(0, devices().findIndex((d) => d.id === id)) % COLORS.length];
const visible = () => S.panes.slice(0, RECTS[S.layout].length);
const keepApp = (a) => {
  const k = load(KEEP, {});
  return k[a.id] !== undefined ? !!k[a.id] : (a.running && BACKGROUND_APPS.has(a.base));
};

/* ------------------------------------------------------------------ toasts */
function toast(text, { action, onAction, bad, ms = 8000 } = {}) {
  const t = document.createElement('div');
  t.className = 'toast' + (bad ? ' bad' : '');
  t.innerHTML = `<span>${esc(text)}</span>` + (action ? `<button class="btn">${esc(action)}</button>` : '') +
    '<button class="x" aria-label="Dismiss">✕</button>';
  t.querySelector('.x').onclick = () => t.remove();
  if (action) t.querySelector('.btn').onclick = () => { t.remove(); onAction(); };
  $('toasts').appendChild(t);
  while ($('toasts').children.length > 4) $('toasts').firstChild.remove();
  setTimeout(() => t.remove(), ms);
}
const attempt = async (fn) => { try { return await fn(); } catch (e) { toast(e.message, { bad: true }); return null; } };

function showEvents(events) {
  const last = events.length ? events[events.length - 1].n : 0;
  if (S.lastEvent !== null) {
    for (const e of events.filter((x) => x.n > S.lastEvent)) {
      toast(`${e.to_title} took receiver ${e.receiver}: ${e.from_title} was stopped.`, {
        action: `Back to ${e.from_title}`, ms: 15000,
        onAction: () => attempt(() => api(`api/apps/${e.from}/resume`, { device: e.slot })),
      });
    }
  }
  S.lastEvent = last;
}

/* ------------------------------------------------------------------ frames: never moved in the DOM (that reloads them), only placed */
function frameFor(id) { return $('frames').querySelector(`iframe[data-id="${CSS.escape(id)}"]`); }

function frameUrl(id, params) {
  const q = new URLSearchParams(params || {}).toString();
  return url(id + '/') + (q ? (TOKEN ? '&' : '?') + q : '');
}

function makeFrame(id, params) {
  const f = document.createElement('iframe');
  f.dataset.id = id;
  f.title = (appById(id) || { title: 'Application' }).title;
  f.allow = 'autoplay';
  f.onload = () => hookFrame(f);
  f.src = frameUrl(id, params);
  $('frames').appendChild(f);
  return f;
}

function layoutFrames(params) {
  const rects = RECTS[S.layout], shown = visible(), split = rects.length > 1;
  for (const f of [...$('frames').children]) {
    if (shown.includes(f.dataset.id)) continue;
    const a = appById(f.dataset.id);
    if (a && keepApp(a)) f.classList.add('bg'); else f.remove();             // the others are reloaded when visited again
  }
  rects.forEach((r, i) => {
    const id = shown[i];
    if (!id || !appById(id)) return;
    const wanted = params && params.id === id ? params.q : null;
    let f = frameFor(id);
    if (!f) f = makeFrame(id, wanted); else if (wanted) f.src = frameUrl(id, wanted);
    f.classList.remove('bg');
    f.style.left = r[0] + '%'; f.style.width = r[2] + '%';
    f.style.top = split ? `calc(${r[1]}% + 32px)` : '0';
    applyFold(id);
    f.style.height = split ? `calc(${r[3]}% - 32px)` : '100%';
  });
}

/* ------------------------------------------------------------------ audio: every app plays through a gain + pan of the shell */
function hookFrame(f) {
  let w;
  try { w = f.contentWindow; if (!w || !w.document) return; } catch (e) { return; }
  w.addEventListener('keydown', onKey);
  applyFold(f.dataset.id);
  w.addEventListener('pointerdown', () => { closePopups(); focusPane(visible().indexOf(f.dataset.id)); });
  const Orig = w.AudioContext;
  if (!Orig || Orig.websdr) { applyMix(f.dataset.id); return; }
  f.mixers = [];
  w.AudioContext = class extends Orig {                                       // contexts are created on a click, after this hook
    constructor(...a) {
      super(...a);
      const out = super.destination, gain = this.createGain(), pan = this.createStereoPanner();
      gain.connect(pan).connect(out);
      this.websdrOut = gain;
      f.mixers.push({ gain, pan });
      applyMix(f.dataset.id);
    }
    get destination() { return this.websdrOut || super.destination; }
    static get websdr() { return true; }
  };
}

const mixOf = (id) => S.mix[id] || {};                                         // {mute, pan, fold}
function applyFold(id) {                                                      // in split view the controls of an app can be folded away
  const f = frameFor(id);
  let d;
  try { d = f && f.contentDocument; } catch (e) { return; }
  if (!d || !d.head) return;
  const on = S.layout !== 1 && !!mixOf(id).fold, old = d.getElementById('websdr-fold');
  if (on === !!old) return;
  if (old) old.remove();
  else { const s = d.createElement('style'); s.id = 'websdr-fold'; s.textContent = 'header.tool{display:none!important}'; d.head.appendChild(s); }
  f.contentWindow.dispatchEvent(new Event('resize'));
}
function applyMix(id) {
  const f = frameFor(id), m = mixOf(id);
  if (!f) return;
  for (const x of f.mixers || []) { x.gain.gain.value = m.mute ? 0 : 1; x.pan.pan.value = m.pan || 0; }
  try { f.contentDocument.querySelectorAll('audio,video').forEach((e) => { e.muted = !!m.mute; }); } catch (e) { /* not loaded */ }
}
function setMix(id, change) {
  S.mix[id] = { ...mixOf(id), ...change };
  save(MIX, S.mix);
  applyMix(id);
  render();
}
function solo(id) {
  const others = S.apps.filter((a) => a.id !== id && AUDIO_APPS.has(a.base) && frameFor(a.id));
  const already = !mixOf(id).mute && others.length && others.every((a) => mixOf(a.id).mute);
  for (const a of others) { S.mix[a.id] = { ...mixOf(a.id), mute: !already }; applyMix(a.id); }
  setMix(id, { mute: false });
}

/* ------------------------------------------------------------------ choosing what is on screen */
function storeView() {
  save(VIEW, { layout: S.layout, panes: S.panes });
  if (S.panes[S.focus]) localStorage.setItem(LAST, S.panes[S.focus]);
}

function select(id, q) {
  const at = visible().indexOf(id);
  if (at >= 0) S.focus = at; else S.panes[S.focus] = id;
  const later = S.panes.indexOf(id, RECTS[S.layout].length);                  // it was waiting in a hidden pane
  if (at < 0 && later >= 0) S.panes[later] = null;
  storeView();
  layoutFrames(q ? { id, q } : null);
  render();
  const b = $('apps').querySelector(`[data-id="${CSS.escape(id)}"]`);
  if (b) b.scrollIntoView({ block: 'nearest', inline: 'nearest' });
}

function focusPane(i) {
  if (i < 0 || i === S.focus || i >= RECTS[S.layout].length) return;
  S.focus = i;
  storeView(); render();
}

function setLayout(n) {
  if (RECTS[n].length <= S.focus) {                                           // keep what the user was looking at
    const id = S.panes[S.focus];
    [S.panes[0], S.panes[S.focus]] = [id, S.panes[0]];
    S.focus = 0;
  }
  S.layout = n;
  storeView(); layoutFrames(); render();
}

function openBeside(id, q) {
  if (visible().includes(id)) { select(id, q); return; }
  if (narrow.matches) { select(id, q); return; }
  if (RECTS[S.layout].length === 1) { S.layout = innerWidth < innerHeight ? 3 : 2; S.panes[1] = null; }
  const n = RECTS[S.layout].length;
  let i = [...Array(n).keys()].find((k) => !S.panes[k]);
  if (i === undefined) i = (S.focus + 1) % n;
  S.focus = i;
  select(id, q);
}

function closePane(i) {
  S.panes[i] = null;
  const left = visible().filter(Boolean);
  if (left.length <= 1) { S.layout = 1; S.panes = left; S.focus = 0; } else S.focus = visible().findIndex(Boolean);
  storeView(); layoutFrames(); render();
}

async function addInstance(base, beside) {
  const r = await attempt(() => api(`api/apps/${base}/instance`));
  if (!r) return;
  if (!appById(r.id)) S.apps.splice(S.apps.findIndex((a) => a.id === base) + 1, 0, r);
  if (beside) openBeside(r.id); else select(r.id);
}

/* ------------------------------------------------------------------ rendering */
function render() { renderTabs(); renderPanes(); renderDevice(); }

function renderTabs() {
  const nav = $('apps'), key = S.apps.map((a) => a.id).join(',');
  if (nav.dataset.key !== key) {                                              // rebuild only when the set of tabs changes
    nav.dataset.key = key;
    nav.innerHTML = '';
    for (const a of S.apps) {
      const b = document.createElement('div');
      b.className = 'app';
      b.dataset.id = a.id;
      b.innerHTML = `<button class="open"><span class="ico">${esc(a.icon || '📻')}</span><span class="t">${esc(a.title)}</span><span class="rdot none"></span><span class="lk"></span></button>` +
        `<button class="kebab" title="Receiver and options" aria-label="${esc(a.title)}: receiver and options">⋮</button>`;
      b.querySelector('.open').onclick = (e) => { if (e.ctrlKey || e.metaKey || e.shiftKey) openBeside(a.id); else select(a.id); };
      b.querySelector('.open').onauxclick = (e) => { if (e.button === 1) { e.preventDefault(); openBeside(a.id); } };
      b.querySelector('.kebab').onclick = (e) => { e.stopPropagation(); openMenu(a.id, e.currentTarget); };
      b.oncontextmenu = (e) => { e.preventDefault(); openMenu(a.id, b); };
      nav.appendChild(b);
    }
  }
  const shown = visible();
  for (const b of nav.children) {
    const a = appById(b.dataset.id), slots = a.device || [], open = b.querySelector('.open'), dot = b.querySelector('.rdot');
    b.classList.toggle('sel', a.id === S.panes[S.focus]);
    b.classList.toggle('shown', shown.includes(a.id));
    open.setAttribute('aria-current', a.id === S.panes[S.focus] ? 'page' : 'false');
    dot.className = 'rdot' + (a.running || slots.length ? '' : ' none');
    dot.style.background = slots.length ? slotColor(slots[0]) : 'var(--ok)';
    b.querySelector('.lk').textContent = (a.protected ? '🔒' : '') + (mixOf(a.id).mute && frameFor(a.id) ? '🔇' : '');
    open.title = (a.description || a.title) + (slots.length ? `\nUses ${slots.map((s) => devTitle(devById(s) || { id: s })).join(', ')}` : '') +
      '\nCtrl+click: open beside';
  }
  $('empty').classList.toggle('hidden', S.apps.length > 0);
  for (const b of $('layouts').children) b.classList.toggle('on', +b.dataset.n === S.layout);
}

function receiverText(a) {
  const slots = (a.device || []).map(devById).filter(Boolean);
  if (slots.length) return devTitle(slots[0]) + (slots.length > 1 ? ` +${slots.length - 1}` : '');
  const d = a.device_pref !== 'auto' ? devById(a.device_pref) : null;
  return d ? `${devTitle(d)} (idle)` : 'no receiver';
}

function renderPanes() {
  const box = $('panes'), rects = RECTS[S.layout], shown = visible();
  if (rects.length === 1) { box.innerHTML = ''; box.dataset.k = ''; return; }
  const html = rects.map((r, i) => {
    const a = shown[i] && appById(shown[i]), pos = `left:${r[0]}%;top:${r[1]}%;width:${r[2]}%`;
    if (!a) {
      return `<div class="pick${i === S.focus ? ' focus' : ''}" data-i="${i}" style="${pos};height:${r[3]}%"><div class="hint">Choose an application for this pane</div><div class="grid">` +
        S.apps.filter((x) => !shown.includes(x.id)).map((x) => `<button data-act="put" data-id="${esc(x.id)}">${esc(x.icon || '')} ${esc(x.title)}</button>`).join('') +
        '</div><button class="btn" data-act="closep">Close pane</button></div>';
    }
    const m = mixOf(a.id), slot = (a.device || [])[0];
    const pan = m.pan ? (m.pan < 0 ? 'L' : 'R') : 'L+R';
    return `<div class="phead${i === S.focus ? ' focus' : ''}" data-i="${i}" data-app="${esc(a.id)}" style="${pos}">` +
      `<span class="pt">${esc(a.icon || '')} ${esc(a.title)}</span>` +
      `<button class="prx" data-act="menu" title="Receiver of this pane" style="--rc:${slot ? slotColor(slot) : 'var(--line)'}">${esc(receiverText(a))} ▾</button>` +
      (a.error && !a.running ? `<span class="perr" title="${esc(a.error)}">⚠ ${esc(a.error)}</span>` : '<span class="perr"></span>') +
      (AUDIO_APPS.has(a.base) ? `<button data-act="mute" title="Mute / unmute" aria-pressed="${!!m.mute}">${m.mute ? '🔇' : '🔊'}</button>` +
        `<button data-act="solo" title="Solo: silence the other applications" aria-label="Solo">S</button>` +
        `<button data-act="pan" title="Ear: both, left, right" aria-label="Ear: ${pan}">${pan}</button>` : '') +
      (FOLDABLE.has(a.base) ? `<button data-act="fold" title="${m.fold ? 'Show' : 'Hide'} the controls" aria-pressed="${!!m.fold}">${m.fold ? '▾' : '▴'} controls</button>` : '') +
      `<button data-act="lock" title="${a.protected ? 'Protected: no other application can take its receiver' : 'Protect: do not let other applications take its receiver'}" aria-pressed="${!!a.protected}">${a.protected ? '🔒' : '🔓'}</button>` +
      '<button data-act="max" title="Show only this one" aria-label="Show only this one">⛶</button><button data-act="closep" title="Close pane" aria-label="Close pane">✕</button></div>';
  }).join('');
  if (box.dataset.k !== html) { box.dataset.k = html; box.innerHTML = html; }     // untouched while nothing changes (keeps focus)
}

$('panes').onclick = (e) => {
  const p = e.target.closest('[data-i]'), b = e.target.closest('button');
  if (!p) return;
  const i = +p.dataset.i, id = p.dataset.app, a = id && appById(id);
  if (!b) { focusPane(i); return; }
  e.stopPropagation();
  const act = b.dataset.act;
  if (act === 'put') { S.focus = i; select(b.dataset.id); }
  else if (act === 'closep') closePane(i);
  else if (act === 'max') { S.focus = i; setLayout(1); }
  else if (act === 'menu') openMenu(id, b);
  else if (act === 'mute') setMix(id, { mute: !mixOf(id).mute });
  else if (act === 'solo') solo(id);
  else if (act === 'pan') setMix(id, { pan: { 0: -1, '-1': 1, 1: 0 }[mixOf(id).pan || 0] });
  else if (act === 'fold') { setMix(id, { fold: !mixOf(id).fold }); applyFold(id); }
  else if (act === 'lock') attempt(() => api(`api/apps/${id}/protect`, { protected: !a.protected }));
};

/* ------------------------------------------------------------------ menus */
function placeMenu(el, anchor) {
  const r = anchor.getBoundingClientRect();
  el.classList.remove('hidden');
  el.style.left = Math.max(6, Math.min(r.left, innerWidth - el.offsetWidth - 6)) + 'px';
  el.style.top = Math.max(6, Math.min(r.bottom + 4, innerHeight - el.offsetHeight - 6)) + 'px';
  const first = el.querySelector('.it');
  if (first) first.focus({ preventScroll: true });
}
const closeMenu = () => { $('menu').classList.add('hidden'); $('menu').dataset.k = ''; };
function closePanel() { $('devpanel').classList.add('hidden'); $('device').setAttribute('aria-expanded', 'false'); }
function closeTg() { $('tgpanel').classList.add('hidden'); $('tg').setAttribute('aria-expanded', 'false'); }
function closeMcp() { $('mcppanel').classList.add('hidden'); $('mcp').setAttribute('aria-expanded', 'false'); }
function closePopups() { closeMenu(); closePanel(); closeTg(); closeMcp(); }

async function chooseReceiver(id, want) {
  await attempt(() => api(`api/apps/${id}/device`, { device: want, swap: true }));      // a stopped app is announced by the event
}

function openMenu(id, anchor) {
  const a = appById(id), m = $('menu');
  if (!a) return;
  if (!m.classList.contains('hidden') && m.dataset.k === id) { closeMenu(); return; }
  closePanel(); closeTg(); closeMcp();
  const pref = a.device_pref || 'auto', now = a.device || [];
  const item = (attrs, mark, label, note) => `<button class="it" ${attrs}><span class="ck">${mark}</span><span>${label}</span>${note ? `<span class="m">${esc(note)}</span>` : ''}</button>`;
  let h = `<h4>${esc(a.icon || '')} ${esc(a.title)} · receiver</h4>`;
  h += item('data-dev="auto" role="menuitemradio"', pref === 'auto' ? '●' : '', 'Automatic', now.length && pref === 'auto' ? `now ${receiverText(a)}` : 'best free one');
  for (const d of devices().filter((x) => x.present)) {
    const who = ownerTitle(d);
    h += item(`data-dev="${esc(d.id)}" role="menuitemradio"`, pref === d.id ? '●' : '', `<i class="sw" style="background:${slotColor(d.id)}"></i>${esc(devTitle(d))}`,
      ownersOf(d).includes(id) ? (ownersOf(d).length > 1 ? `shared: ${who}` : 'in use here')
        : who ? (d.role === 'elastic' ? `lent to ${who}` : (a.can_share || []).includes(d.id) ? `share with ${who}` : `swap with ${who}`) : d.reserved ? 'free · reserved' : 'free');
  }
  h += '<hr>' + (visible().includes(id) && S.layout !== 1 ? '' : item('data-act="beside"', '◫', 'Open beside'));
  if (a.can_instance) h += item('data-act="inst"', '＋', 'Second receiver', 'another copy beside');
  h += item('data-act="lock" role="menuitemcheckbox"', a.protected ? '✓' : '', 'Protect its receiver', 'nobody takes it');
  h += item('data-act="keep" role="menuitemcheckbox"', keepApp(a) ? '✓' : '', 'Keep running in background');
  if (AUDIO_APPS.has(a.base)) h += item('data-act="mute" role="menuitemcheckbox"', mixOf(id).mute ? '✓' : '', 'Mute');
  if (a.running) h += item('data-act="stop"', '■', 'Stop and free the receiver');
  if (a.instance) h += item('data-act="close"', '✕', 'Close this copy');
  m.innerHTML = h;
  m.onclick = (e) => {
    const it = e.target.closest('.it');
    if (!it) return;
    closeMenu();
    const act = it.dataset.act;
    if (it.dataset.dev) chooseReceiver(id, it.dataset.dev);
    else if (act === 'beside') openBeside(id);
    else if (act === 'inst') addInstance(a.base, true);
    else if (act === 'lock') attempt(() => api(`api/apps/${id}/protect`, { protected: !a.protected }));
    else if (act === 'keep') { const k = load(KEEP, {}); k[id] = !keepApp(a); save(KEEP, k); layoutFrames(); }
    else if (act === 'mute') setMix(id, { mute: !mixOf(id).mute });
    else if (act === 'stop') attempt(() => api(`api/apps/${id}/deactivate`));
    else if (act === 'close') attempt(() => api(`api/apps/${a.base}/instance`, { remove: id }));
  };
  placeMenu(m, anchor);
  m.dataset.k = id;
}

function openAllMenu() {
  const m = $('menu');
  if (!m.classList.contains('hidden') && m.dataset.k === '*') { closeMenu(); return; }
  closePanel();
  m.innerHTML = '<h4>Applications</h4>' + S.apps.map((a, i) =>
    `<button class="it" data-id="${esc(a.id)}"><span class="ck">${visible().includes(a.id) ? '●' : ''}</span><span>${esc(a.icon || '')} ${esc(a.title)}</span>` +
    `<span class="m">${a.running ? 'running' : ''}${i < 9 ? ` Alt+${i + 1}` : ''}</span></button>`).join('');
  m.onclick = (e) => { const it = e.target.closest('.it'); if (it) { closeMenu(); select(it.dataset.id); } };
  placeMenu(m, $('more'));
  m.dataset.k = '*';
}

/* ------------------------------------------------------------------ receivers: chip + panel */
function renderDevice() {
  const ds = devices();
  if (!ds.length) { $('devText').textContent = 'no receivers'; return; }
  const html = ds.length <= 4
    ? ds.map((d) => `<span class="rx${d.owner ? '' : ' free'}${d.present ? '' : ' gone'}" style="--rc:${slotColor(d.id)}"><i></i><b>${esc(devTitle(d))}</b>${d.bias ? '<span class="bias" title="Bias tee on: there is voltage on the antenna connector">⚡</span>' : ''}<span class="who">${esc(d.present ? ownerTitle(d) || 'free' : 'unplugged')}</span></span>`).join('')
    : `<b>${ds.length} receivers</b> · ${ds.filter((d) => d.owner).length} in use${ds.some((d) => d.bias) ? ' <span class="bias" title="Bias tee on in some receiver">⚡</span>' : ''}`;
  if ($('devText').dataset.k !== html) { $('devText').dataset.k = html; $('devText').innerHTML = html; }
  const p = $('devpanel');
  if (!p.classList.contains('hidden') && !p.contains(document.activeElement)) renderPanel();     // never while something is being typed
}

function flowText(d) {
  if (d.flow === null || d.flow === undefined || !d.owner || d.kind === 'synthetic') return '';
  if (d.flow === 0) return '<span class="flow bad">no samples arriving</span>';
  return d.flow < 0.95 ? `<span class="flow bad" title="USB bandwidth or CPU: samples are being lost">losing ${Math.round((1 - d.flow) * 100)} % of the samples</span>` : '<span class="flow">signal OK</span>';
}

function renderPanel() {
  const d = S.devs, p = $('devpanel');
  if (!d) return;
  const open = new Set([...p.querySelectorAll('details[open]')].map((x) => x.dataset.id));
  let h = `<div class="ph"><b>Receivers</b><button class="btn" id="addRemote" title="A dongle plugged into another computer that runs rtl_tcp">＋ Remote</button><button class="btn" id="rescan" ${d.kind === 'synthetic' ? 'disabled title="Demo receivers"' : 'title="Radios are also detected by themselves when plugged in or out"'}>Rescan</button></div>`;
  if (d.duplicate_serial) {
    h += '<div class="warn">Some dongles share a serial number, so names and corrections follow the USB order and may be mixed up after replugging. ' +
      'Give each one its own with <code>rtl_eeprom -d N -s 00000002</code>.</div>';
  }
  for (const x of d.devices) {
    const who = ownerTitle(x);
    h += `<section class="card${x.present ? '' : ' gone'}" data-id="${esc(x.id)}" style="--rc:${slotColor(x.id)}">` +
      `<div class="row"><span class="nm">${esc(devTitle(x))}</span><span class="st ${who ? 'busy' : 'free'}">${!x.present ? 'unplugged' : who ? esc(who) + (x.role === 'elastic' ? ' (lent)' : ownersOf(x).length > 1 ? ' (shared)' : '') : x.reserved ? 'reserved' : 'free'}</span></div>` +
      `<div class="sub">${esc(x.name)}${x.serial && x.kind !== 'synthetic' ? ` · serial ${esc(x.serial)}` : ''}${x.duplicate_serial ? ' ⚠' : ''}</div>` +
      (x.owner && x.center_hz ? `<div class="sub tun">${mhz(x.center_hz)} MHz${x.sample_rate ? ` · ${(x.sample_rate / 1e6).toFixed(2)} MS/s` : ''} ${flowText(x)}</div>` : '') +
      `<div class="row"><select data-assign aria-label="Use ${esc(devTitle(x))} for" ${x.present ? '' : 'disabled'}><option value="">Use for…</option>` +
      S.apps.filter((a) => a.receiver !== false && (!ownersOf(x).includes(a.id) || x.role === 'elastic')).map((a) => `<option value="${esc(a.id)}">${esc(a.title)}</option>`).join('') + '</select>' +
      (x.owner ? '<button class="btn" data-stop>Stop</button><button class="btn" data-show>Show</button>' : '') + (x.remote && !x.owner ? '<button class="btn" data-forget>Remove</button>' : '') + '</div>' +
      (x.bias === null || x.bias === undefined ? '' : `<label class="ckl biasl${x.bias ? ' on' : ''}" title="Feeds an LNA through the antenna cable. Only for dongles with a bias tee (RTL-SDR Blog V3 / V4 and similar)"><input type="checkbox" data-bias ${x.bias ? 'checked' : ''} ${x.present || x.bias ? '' : 'disabled'}> ⚡ Bias tee ${x.bias ? 'on: voltage on the antenna connector' : '(power for an LNA)'}</label>`) +
      `<details data-id="${esc(x.id)}" ${open.has(x.id) ? 'open' : ''}><summary>Name, correction and antenna</summary><form>` +
      `<label>Name <input name="label" maxlength="40" placeholder="${esc(x.id)}" value="${esc(x.label || '')}"></label>` +
      `<label>Crystal correction <span><input name="ppm" type="number" min="-200" max="200" step="1" value="${x.ppm || 0}"> ppm</span></label>` +
      (S.antennas.length ? `<label>Antenna <select name="antenna"><option value="">not specified</option>${S.antennas.map((a) => `<option value="${esc(a.id)}" ${a.id === x.antenna ? 'selected' : ''}>${esc(a.name || a.id)}</option>`).join('')}</select></label>` : '') +
      `<label>Antenna good for <span><input name="lo" type="number" min="0" step="any" placeholder="any" value="${x.band ? x.band[0] / 1e6 : ''}"> – <input name="hi" type="number" min="0" step="any" placeholder="any" value="${x.band ? x.band[1] / 1e6 : ''}"> MHz</span></label>` +
      `<label class="ckl"><input name="reserved" type="checkbox" ${x.reserved ? 'checked' : ''}> Only when I choose it (never assigned automatically)</label>` +
      '<div class="row"><button class="btn pri">Save</button></div></form></details></section>';
  }
  p.innerHTML = h;
}

$('devpanel').onclick = async (e) => {
  const card = e.target.closest('.card'), d = card && devById(card.dataset.id);
  if (e.target.id === 'rescan') {
    e.target.disabled = true; e.target.textContent = 'Scanning…';
    const r = await attempt(() => api('api/devices/rescan'));
    if (r) S.devs = r;
    document.activeElement.blur(); renderPanel(); render();
  } else if (d && e.target.closest('[data-stop]')) {
    ownersOf(d).forEach((o) => attempt(() => api(`api/apps/${o}/deactivate`)));
    e.target.blur();
  } else if (e.target.id === 'addRemote') {
    const addr = prompt('Address of the rtl_tcp server (host or host:port).\nOn the other computer: rtl_tcp -a 0.0.0.0', '');
    const r = addr && await attempt(() => api('api/devices/remote', { add: addr }));
    if (r) { S.devs = r; renderPanel(); render(); }
  } else if (d && e.target.closest('[data-forget]')) {
    const r = await attempt(() => api('api/devices/remote', { remove: d.id }));
    if (r) { S.devs = r; renderPanel(); render(); }
  } else if (d && e.target.closest('[data-show]')) { closePanel(); select(d.owner); }
};
async function switchBias(box) {
  const id = box.closest('.card').dataset.id, on = box.checked, d = devById(id);
  if (on && !confirm(`Turn on the bias tee of ${devTitle(d)}?\n\nIt puts about 4.5 V on the antenna connector. Do it only with an LNA (or another device) made to be powered through the cable: ` +
    'an antenna that is a short circuit for DC, or equipment connected directly, can be damaged.\n\nIt stays on for every application until you turn it off here.')) { box.checked = false; return; }
  box.disabled = true;
  const r = await attempt(() => api(`api/devices/${id}`, { bias: on }));
  if (r) { S.devs = r; toast(on ? 'Bias tee on.' : 'Bias tee off.', { ms: 2500 }); }
  box.blur(); renderPanel(); render();
}
$('devpanel').onchange = async (e) => {
  if (e.target.matches('[data-bias]')) { switchBias(e.target); return; }
  if (!e.target.matches('[data-assign]') || !e.target.value) return;
  const id = e.target.value, want = e.target.closest('.card').dataset.id;
  e.target.value = ''; e.target.blur();
  await chooseReceiver(id, want);
  if (!visible().includes(id)) openBeside(id);
};
$('devpanel').onsubmit = async (e) => {
  e.preventDefault();
  const f = e.target.elements, id = e.target.closest('.card').dataset.id, lo = parseFloat(f.lo.value), hi = parseFloat(f.hi.value);
  if (isNaN(lo) !== isNaN(hi)) { toast('Give both ends of the antenna range, or none.', { bad: true }); return; }
  const r = await attempt(() => api(`api/devices/${id}`, {
    ...(f.antenna ? { antenna: f.antenna.value } : {}), label: f.label.value, ppm: parseInt(f.ppm.value || '0', 10), reserved: f.reserved.checked, band: isNaN(lo) ? null : [lo * 1e6, hi * 1e6],
  }));
  if (!r) return;
  S.devs = r;
  document.activeElement.blur(); renderPanel(); render();
  toast('Receiver saved.', { ms: 2500 });
};

/* ------------------------------------------------------------------ Telegram */
async function loadTg() {
  try { S.tg = await api('api/telegram', null, true); } catch (e) { S.tg = null; }
  const t = S.tg;
  $('tg').classList.toggle('hidden', !t);
  $('tgDot').className = !t || !t.enabled ? '' : t.last_error ? 'bad' : 'on';
}
function renderTg() {
  const t = S.tg;
  if (!t) return;
  $('tgpanel').innerHTML = `<div class="ph"><b>Telegram</b></div><p class="sub">Every transmission that is transcribed goes to your channel as a voice message with its text.
    Create a bot with <b>@BotFather</b>, add it to the channel as an administrator and paste its token here.</p><form>
    <label>Bot token <input name="token" type="password" autocomplete="off" placeholder="${t.token_set ? `saved (bot ${esc(t.bot_id)})` : '123456789:AA…'}"></label>
    <label>Channel <input name="chat" placeholder="@my_channel or -100…" value="${esc(t.chat)}"></label>
    <div class="ckl srcs">${Object.entries(t.source_names).map(([k, n]) => `<label class="ckl"><input type="checkbox" name="src_${k}" ${t.sources[k] ? 'checked' : ''}> ${esc(n)}</label>`).join('')}</div>
    <label>Only with these words <input name="keywords" placeholder="all; or: fire, rescue" value="${esc(t.keywords)}"></label>
    <label>Minimum confidence <span><input name="conf" type="number" min="0" max="100" value="${Math.round(t.min_confidence * 100)}"> %</span></label>
    <label class="ckl"><input name="enabled" type="checkbox" ${t.enabled ? 'checked' : ''}> Send to Telegram</label>
    <div class="row"><button class="btn pri">Save</button><button class="btn" type="button" id="tgTest" ${t.token_set && t.chat ? '' : 'disabled'}>Send a test</button>${t.token_set ? '<button class="btn" type="button" id="tgForget">Forget the token</button>' : ''}</div></form>
    <div class="sub">${t.sent} sent${t.queued ? ` · ${t.queued} waiting` : ''}${t.failed ? ` · ${t.failed} failed` : ''}</div>
    ${t.last_error ? `<div class="warn">${esc(t.last_error)}</div>` : ''}
    ${t.voice ? '' : '<div class="warn">ffmpeg is not installed: the audio is sent as a WAV file, not as a voice message.</div>'}
    <p class="sub">In many countries passing on communications that are not addressed to you is an offence. Send only what you may, to a private channel. Encrypted calls are never sent.</p>`;
}
async function saveTg(d, msg) {
  const r = await attempt(() => api('api/telegram', d));
  if (r) { await loadTg(); renderTg(); toast(msg, { ms: 2500 }); }
  return r;
}
$('tg').onclick = async (e) => {
  e.stopPropagation(); closeMenu(); closePanel(); closeMcp();
  if (!$('tgpanel').classList.contains('hidden')) { closeTg(); return; }
  await loadTg(); renderTg();
  $('tgpanel').classList.remove('hidden'); $('tg').setAttribute('aria-expanded', 'true');
};
$('tgpanel').onsubmit = (e) => {
  e.preventDefault();
  const f = e.target.elements, sources = {};
  for (const k of Object.keys(S.tg.source_names)) sources[k] = f['src_' + k].checked;
  saveTg({ token: f.token.value, chat: f.chat.value, sources, keywords: f.keywords.value, min_confidence: (+f.conf.value || 0) / 100, enabled: f.enabled.checked }, 'Telegram settings saved.');
};
$('tgpanel').onclick = async (e) => {
  if (e.target.id === 'tgForget') saveTg({ forget: true }, 'Token deleted.');
  else if (e.target.id === 'tgTest') {
    e.target.disabled = true; e.target.textContent = 'Sending…';
    const r = await attempt(() => api('api/telegram/test'));
    await loadTg(); renderTg();
    if (r) toast('Sent: look at the channel.', { ms: 4000 });
  }
};
loadTg(); setInterval(loadTg, 30000);

/* ------------------------------------------------------------------ AI assistant (MCP) */
async function loadMcp() {
  try { S.mcp = await api('api/mcp', null, true); } catch (e) { S.mcp = null; }
  const m = S.mcp;
  $('mcp').classList.toggle('hidden', !m);
  $('mcpDot').className = m && m.enabled && m.listening.length ? 'on' : '';
  if (m && !$('mcppanel').classList.contains('hidden')) renderMcp();
}
function renderMcp() {
  const m = S.mcp;
  if (!m) return;
  const cmd = `claude mcp add ${m.needs_token ? '--env WEBSDR_TOKEN=YOUR_TOKEN ' : ''}--scope user websdr -- ` + m.command.map((x) => (/[^\w.:/-]/.test(x) ? `'${x}'` : x)).join(' ');
  $('mcppanel').innerHTML = `<div class="ph"><b>AI assistant (MCP)</b></div>
    <p class="sub">Claude can tune the receivers, wait for LoRa frames or 433 MHz sensors and measure the spectrum, to test over the air a device it is programming. It cannot transmit.</p>
    <label class="ckl"><input type="checkbox" id="mcpOn" ${m.enabled ? 'checked' : ''}> Allow it</label>
    <p class="sub">Register it once in Claude Code, on this computer:</p>
    <div class="row"><code id="mcpCmd">${esc(cmd)}</code><button class="btn" id="mcpCopy">Copy</button></div>
    ${m.needs_token ? '<p class="sub">Put the access token of this server (the one in its address, <code>?token=…</code>) instead of YOUR_TOKEN.</p>' : ''}
    ${m.listening.length ? `<b>Listening now</b>${m.listening.map((l) => `<div class="row"><span>${esc(l.title)} · ${Math.ceil(l.minutes_left)} min left</span><button class="btn" data-stop="${esc(l.app)}">Stop</button></div>`).join('')}` : '<p class="sub">It is not using any receiver now.</p>'}
    ${m.calls.length ? `<b>Last calls</b><ul class="calls">${m.calls.slice(0, 8).map((c) => `<li class="${c.ok === false ? 'bad' : ''}" title="${esc(c.error || '')}">${new Date(c.t * 1000).toLocaleTimeString()} ${esc(c.tool)}${c.ok === null ? ' · waiting' : c.ok ? '' : ' · failed'}</li>`).join('')}</ul>` : ''}`;
}
$('mcp').onclick = async (e) => {
  e.stopPropagation(); closeMenu(); closePanel(); closeTg();
  if (!$('mcppanel').classList.contains('hidden')) { closeMcp(); return; }
  await loadMcp(); renderMcp();
  $('mcppanel').classList.remove('hidden'); $('mcp').setAttribute('aria-expanded', 'true');
};
$('mcppanel').onclick = async (e) => {
  const t = e.target;
  if (t.id === 'mcpCopy') {
    try { await navigator.clipboard.writeText($('mcpCmd').textContent); toast('Copied.', { ms: 2000 }); }
    catch (err) { getSelection().selectAllChildren($('mcpCmd')); toast('Press Ctrl+C to copy it.', { ms: 3000 }); }
  } else if (t.dataset.stop) { await attempt(() => api('api/mcp', { stop: t.dataset.stop })); await loadMcp(); }
};
$('mcppanel').onchange = async (e) => {
  if (e.target.id === 'mcpOn') { await attempt(() => api('api/mcp', { enabled: e.target.checked })); await loadMcp(); }
};
loadMcp(); setInterval(loadMcp, 5000);

/* ------------------------------------------------------------------ state from the server */
function onState(m) {
  S.apps = m.apps; S.devs = m.devices;
  showEvents(m.events);
  S.panes = S.panes.map((id) => (id && appById(id) ? id : null));             // copies closed meanwhile
  if (!S.ready && S.apps.length) {
    S.ready = true;
    const want = QUERY.get('app') || S.panes[0] || localStorage.getItem(LAST);
    const id = appById(want) ? want : (S.apps.find((a) => a.active) || S.apps[0]).id;
    const q = {};
    if (QUERY.get('app') === id) for (const k of ['freq', 'mode']) if (QUERY.get(k)) q[k] = QUERY.get(k);     // deep link: only for that app
    select(id, Object.keys(q).length ? q : null);
    return;
  }
  if (!visible().some(Boolean) && S.apps.length) { S.layout = 1; S.focus = 0; select(S.apps[0].id); return; }
  layoutFrames(); render();
}

let retry = 500;
function connect() {
  const ws = new WebSocket(new URL(url('api/ws'), location.href).href.replace(/^http/, 'ws'));
  ws.onmessage = (e) => { retry = 500; $('offline').classList.add('hidden'); onState(JSON.parse(e.data)); };
  ws.onclose = () => {
    if (retry > 500) $('offline').classList.remove('hidden');
    setTimeout(connect, retry); retry = Math.min(retry * 2, 5000);
  };
}

/* ------------------------------------------------------------------ input */
window.addEventListener('message', (e) => {                                    // "open in ..." of the analyzer
  const m = e.data;
  if (e.origin !== location.origin || !m || m.type !== 'websdr:open' || !appById(m.app)) return;
  const q = { freq: m.freq };
  if (m.mode) q.mode = m.mode;
  if (devices().filter((d) => d.present).length > 1 || visible().includes(m.app)) openBeside(m.app, q); else select(m.app, q);
});
function onKey(e) {
  if (e.key === 'Escape') { closePopups(); return; }
  if (!e.altKey || e.ctrlKey || e.metaKey) return;
  const n = /^Digit([1-9])$/.exec(e.code || '');
  if (!n) return;
  if (e.shiftKey) { if (RECTS[n[1]]) { e.preventDefault(); setLayout(+n[1]); } } else if (S.apps[n[1] - 1]) { e.preventDefault(); select(S.apps[n[1] - 1].id); }
}
document.addEventListener('keydown', onKey);
$('menu').addEventListener('keydown', (e) => {
  if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
  e.preventDefault();
  const it = [...$('menu').querySelectorAll('.it')], i = it.indexOf(document.activeElement);
  it[(i + (e.key === 'ArrowDown' ? 1 : -1) + it.length) % it.length].focus();
});
$('device').onclick = (e) => {
  e.stopPropagation(); closeMenu(); closeTg(); closeMcp();
  if (appById('antennas')) {
    api('antennas/api/antennas', null, true).then((r) => { S.antennas = Array.isArray(r) ? r : r.antennas || []; renderDevice(); }, () => { S.antennas = []; });
  }
  if ($('devpanel').classList.contains('hidden')) {
    $('devpanel').classList.remove('hidden'); $('device').setAttribute('aria-expanded', 'true'); renderPanel();
  } else closePanel();
};
$('more').onclick = (e) => { e.stopPropagation(); openAllMenu(); };
$('layouts').onclick = (e) => { const b = e.target.closest('button'); if (b) setLayout(+b.dataset.n); };
$('apps').addEventListener('wheel', (e) => {
  if (Math.abs(e.deltaY) > Math.abs(e.deltaX)) { $('apps').scrollLeft += e.deltaY; e.preventDefault(); }
}, { passive: false });
document.addEventListener('click', (e) => {
  if (!e.target.closest('#menu')) closeMenu();
  if (e.target.isConnected && !e.target.closest('#devpanel') && !e.target.closest('#device')) closePanel();
  if (e.target.isConnected && !e.target.closest('#tgpanel') && !e.target.closest('#tg')) closeTg();
  if (e.target.isConnected && !e.target.closest('#mcppanel') && !e.target.closest('#mcp')) closeMcp();
});

const narrow = matchMedia('(max-width:760px)');                                // a phone shows one application at a time
const onNarrow = () => { if (narrow.matches && S.layout !== 1) setLayout(1); };
narrow.addEventListener('change', onNarrow);
onNarrow();
connect();
