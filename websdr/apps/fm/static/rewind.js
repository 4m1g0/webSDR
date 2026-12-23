'use strict';
/* WebSDR · FM Radio — rewind: scroll the waterfall back in time, play the past, select a range, save IQ / audio.
   Works on top of fm.js (window.FM).  Rows are the server's spectrogram rows (row = sample // row_samples, 20 per second);
   "pos" is the playhead in samples.  The playhead keeps a constant distance (R.off rows) below the top edge of the waterfall, so
   scrolling and playing move the picture and the playhead together. */
(() => {
const FM = window.FM, S = FM.S, send = FM.send, clamp = FM.clamp, wf = FM.wf, wctx = FM.wctx;
const $ = id => document.getElementById(id);
const tok = FM.token ? '&token=' + encodeURIComponent(FM.token) : '';
const STEPS = [1, 2, 4, 8, 16];

const R = {
  rw: null, stateAt: 0, ringId: null,
  local: false, enteredAt: 0,             // rewind mode (client side; confirmed by state.rewind.pb)
  step: 2,                                // rows per pixel of the past view
  off: 0,                                 // rows between the top edge and the playhead
  pos: 0, reportAt: 0, playing: false, loop: null, holdUntil: 0,
  sel: null, selMode: false,
  cache: null, fetching: false, wantCache: null,
  liveFps: 15, lastRow: 0,
  img: null, pendingSeek: null, seekTimer: 0, notice: '', noticeUntil: 0,
};

/* ---------------------------------------------------------------- time mapping */
const ring = () => R.rw && R.rw.ring;
const rowS = () => ring() ? ring().row_s : 0.05;
const rowSamples = () => ring() ? ring().row_samples : 1;
const fsr = () => ring() ? ring().sample_rate : S.hw.sample_rate;
const gaps = () => (R.rw && R.rw.gaps) || [];
const recording = () => !!(R.rw && R.rw.recording);
function headRowNow() {
  const r = ring(); if (!r) return 0;
  return r.head_row + (recording() ? (performance.now() - R.stateAt) / 1000 / r.row_s : 0);
}
const headSampleNow = () => headRowNow() * rowSamples();
function rowTime(row) {
  const r = ring(); if (!r) return 0;
  let lost = 0; for (const g of gaps()) if (g.row > row) lost += g.lost_s;
  return r.t_head - (r.head_row - row) * r.row_s - lost;
}
function timeToRow(T) {
  const r = ring(); if (!r) return 0;
  let row = r.head_row - (r.t_head - T) / r.row_s;
  for (let k = 0; k < 3; k++) {
    let lost = 0; for (const g of gaps()) if (g.row > row) lost += g.lost_s;
    row = r.head_row - (r.t_head - T - lost) / r.row_s;
  }
  return row;
}
const sampleTime = smp => rowTime(smp / rowSamples());
const nowWall = () => ring() ? rowTime(headRowNow()) : Date.now() / 1000;
const oldestSample = () => ring() ? ring().oldest_row * rowSamples() : 0;

function curPos() {                      // playhead (samples), extrapolated between state messages
  let p = R.pos;
  if (R.local && R.playing) {
    p += (performance.now() - R.reportAt) / 1000 * fsr();
    if (R.loop && p >= R.loop[1]) p = R.loop[0] + (p - R.loop[0]) % Math.max(1, R.loop[1] - R.loop[0]);
  }
  return clamp(p, oldestSample(), Math.max(oldestSample(), (headRowNow() - 1) * rowSamples()));
}
const viewEnd = () => curPos() / rowSamples() + R.off;       // row at the top edge
const rpp = () => R.step;                                    // rows per pixel
const wfH = () => Math.max(1, wf.height);
function clampOff() { R.off = clamp(R.off, 0, Math.max(1, wfH() * rpp() * 0.9)); }

const pad2 = n => String(Math.floor(n)).padStart(2, '0');
const hms = t => { const d = new Date(t * 1000); return pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ':' + pad2(d.getSeconds()); };
const rel = s => { const a = Math.max(0, Math.round(s)); return '-' + pad2(a / 60) + ':' + pad2(a % 60); };
const dur = s => s < 60 ? s.toFixed(s < 10 ? 1 : 0) + ' s' : Math.floor(s / 60) + ' min ' + pad2(s % 60) + ' s';
const mb = b => b >= 1e9 ? (b / 1e9).toFixed(2) + ' GB' : (b / 1e6).toFixed(b < 1e7 ? 1 : 0) + ' MB';

/* ---------------------------------------------------------------- commands */
function seekTo(sample, play) {          // client side immediately, server throttled
  const lo = oldestSample(), hi = Math.max(lo, (headRowNow() - 1) * rowSamples());
  R.pos = clamp(sample, lo, hi);
  R.reportAt = performance.now(); R.holdUntil = R.reportAt + 800;
  if (!R.local) { R.local = true; R.enteredAt = R.reportAt; if (!R.off) R.off = Math.round(wfH() * rpp() * 0.25); }
  if (play !== undefined) R.playing = !!play;
  R.pendingSeek = {type: 'rw_seek', sample: Math.round(R.pos)};
  if (play !== undefined) R.pendingSeek.play = !!play;
  if (!R.seekTimer) R.seekTimer = setTimeout(() => {
    R.seekTimer = 0; if (R.pendingSeek) { send(R.pendingSeek); R.pendingSeek = null; }
  }, 70);
  ui(); dirty();
}
function scrollRows(d) {                 // d > 0: newer, d < 0: older
  if (!ring()) return;
  if (!R.local) {
    if (d >= 0) return;
    if (!R.off) R.off = Math.round(wfH() * rpp() * 0.25);
    R.pos = (headRowNow() - R.off) * rowSamples();
  }
  seekTo(curPos() + d * rowSamples());
  // never show anything newer than the live edge
  const over = viewEnd() - headRowNow();
  if (over > 0) R.pos -= over * rowSamples();
}
function goLive() {
  if (!R.local) return;
  R.local = false; R.playing = false; R.selMode = false; R.loop = null;
  R.pendingSeek = null;
  send({type: 'rw_live'});
  S.first = true;
  prefillLive();
  ui();
}
function togglePlay() {
  if (!ring()) return;
  if (!S.audioOn) $('audioBtn').click();           // a click is a user gesture: audio can start
  if (!R.local) { seekTo(headSampleNow() - 10 * fsr(), true); return; }
  const play = !R.playing;
  R.pos = curPos(); R.reportAt = performance.now(); R.holdUntil = R.reportAt + 800; R.playing = play;
  send({type: 'rw_play', playing: play});
  ui();
}
function jump(sec) {
  if (!ring()) return;
  if (!S.audioOn && !R.local) $('audioBtn').click();
  seekTo((R.local ? curPos() : headSampleNow()) + sec * fsr(), R.local ? undefined : sec < 0);
}
function setSel(s0, s1) {
  const lo = oldestSample(), hi = headSampleNow();
  s0 = clamp(Math.round(s0), lo, hi); s1 = clamp(Math.round(s1), lo, hi);
  R.sel = s1 - s0 >= 0.2 * fsr() ? {s0, s1} : null;
  if (R.loop && !R.sel) { send({type: 'rw_loop'}); }
  updateSel(); ui();
}
function lastSeconds(n) { const h = headSampleNow(); setSel(h - n * fsr(), h); }
function toggleLoop() {
  if (R.loop) { send({type: 'rw_loop'}); R.loop = null; ui(); return; }
  if (!R.sel) { lastSeconds(10); }
  if (!R.sel) return;
  if (!S.audioOn) $('audioBtn').click();
  R.loop = [R.sel.s0, R.sel.s1];
  R.local = true; R.enteredAt = performance.now();
  send({type: 'rw_loop', start: R.sel.s0, end: R.sel.s1});
  R.pos = R.sel.s0; R.reportAt = performance.now(); R.holdUntil = R.reportAt + 800; R.playing = true;
  if (!R.off) R.off = Math.round(wfH() * rpp() * 0.25);
  send({type: 'rw_play', playing: true});
  ui();
}

/* ---------------------------------------------------------------- state from the server */
function onState(m) {
  const rw = m.rewind; if (!rw) return;
  const prev = R.ringId, now = performance.now();
  R.rw = rw; R.stateAt = now;
  const id = rw.ring ? rw.ring.id : null;
  if (id !== prev) {
    if (prev && R.local) { R.local = false; R.playing = false; }
    R.ringId = id; R.cache = null; R.sel = null; R.loop = null;
    if (prev && id) note('Receiver span changed: the rewind recording started again');
    if (prev && !id) note('Rewind recording stopped');
  }
  const pb = rw.pb;
  if (pb) {
    if (!R.local) { R.local = true; R.enteredAt = now; R.pos = pb.sample; R.reportAt = now; if (!R.off) R.off = Math.round(wfH() * rpp() * 0.25); }
    if (now > R.holdUntil) { R.playing = pb.playing; R.pos = pb.sample - (pb.playing ? 0.3 * fsr() : 0); R.reportAt = now; }
    R.loop = pb.loop;
  } else if (R.local && now - R.enteredAt > 1500) {
    R.local = false; R.playing = false; R.loop = null; prefillLive();
  }
  if (document.activeElement !== $('rwMin')) $('rwMin').value = String(rw.minutes);
  ui();
}
function note(t) { R.notice = t; R.noticeUntil = performance.now() + 9000; }

/* ---------------------------------------------------------------- rows (spectrogram history) */
async function fetchRows(r0, r1, step) {
  const r = ring(); if (!r) return null;
  try {
    const res = await fetch(`api/rows?start=${r0}&end=${r1}&step=${step}&rec=${r.id}` + tok, {cache: 'no-store'});
    if (!res.ok) return null;
    const data = new Uint8Array(await res.arrayBuffer());
    return {row0: +res.headers.get('X-Row0'), step: +res.headers.get('X-Step'), n: +res.headers.get('X-Rows'), nb: +res.headers.get('X-Bins'),
            data, rec: r.id};
  } catch (e) { return null; }
}
function cacheCovers() {
  const c = R.cache, r = ring();
  if (!c || !r || c.rec !== r.id || c.step !== rpp()) return false;
  const top = viewEnd(), bot = top - wfH() * rpp();
  const lo = c.row0, hi = c.row0 + c.n * c.step;
  const head = r.head_row;
  return bot >= lo - c.step && (top <= hi || hi >= head - c.step);
}
async function ensureCache() {
  if (R.fetching || !ring() || cacheCovers()) return;
  R.fetching = true;
  try {
    const st = rpp(), H = wfH(), top = viewEnd();
    const r1 = Math.ceil((top + H * st * 0.5) / st) * st, r0 = Math.max(0, r1 - 2 * H * st);
    const c = await fetchRows(r0, r1, st);
    if (c && c.step === st) { R.cache = c; dirty(); }
  } finally { R.fetching = false; }
}
let needDraw = true;
function dirty() { needDraw = true; }

function paint(c, topRow, perPx) {
  const n = S.n || 1024, H = wfH();
  if (!R.img || R.img.width !== n || R.img.height !== H) R.img = wctx.createImageData(n, H);
  const u32 = new Uint32Array(R.img.data.buffer);
  u32.fill(0xff0a0705);
  const lo = S.lo, span = Math.max(10, S.hi - S.lo), LUT = FM.LUT;
  if (c && c.nb === n) {
    for (let j = 0; j < c.n; j++) {
      const y = Math.round((topRow - (c.row0 + (j + 1) * c.step)) / perPx);
      if (y < 0 || y >= H) continue;
      const base = j * c.nb, o = y * n;
      for (let i = 0; i < n; i++) {
        const t = ((-130 + c.data[base + i] * 0.5) - lo) / span;
        u32[o + i] = LUT[t <= 0 ? 0 : t >= 1 ? 255 : (t * 255) | 0];
      }
    }
  }
  wctx.putImageData(R.img, 0, 0);
}
async function prefillLive() {                   // back to live: fill the scrolling canvas with the most recent history
  const r = ring(); if (!r) return;
  const H = wfH(), perPx = 1 / Math.max(1, R.liveFps) / r.row_s;       // rows per live pixel (one pixel per spectrum frame)
  const head = r.head_row, c = await fetchRows(Math.max(0, head - Math.ceil(H * perPx) - 2), head, 1);
  if (c && !R.local) paint(c, head, perPx);
}
function spectrumFromCache() {
  const c = R.cache; if (!c || !S.sm || c.nb !== S.n) return;
  const row = curPos() / rowSamples();
  const j = clamp(Math.floor((row - c.row0) / c.step), 0, c.n - 1);
  if (j < 0 || c.n === 0) return;
  for (let i = 0; i < c.nb; i++) S.sm[i] = -130 + c.data[j * c.nb + i] * 0.5;
  S.pk.fill(-200);
}

/* ---------------------------------------------------------------- drawing */
const tcol = $('tcol'), tctx = tcol.getContext('2d'), scrub = $('scrub'), sctx2 = scrub.getContext('2d');
const wfw = $('wfwrap');
const yOfRow = row => R.local ? (viewEnd() - row) / rpp() : (headRowNow() - row) * rowS() * R.liveFps;
const rowAtY = y => R.local ? viewEnd() - y * rpp() : headRowNow() - y / (rowS() * R.liveFps);
const yOfTime = T => yOfRow(timeToRow(T));
const IVS = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600];

function drawTcol() {
  const [w, h] = FM.fitCanvas(tcol, tctx), c = tctx;
  c.clearRect(0, 0, w, h);
  if (!ring()) return;
  const pxPerSec = R.local ? 1 / (rpp() * rowS()) : R.liveFps;
  const iv = IVS.find(v => v * pxPerSec >= 34) || 3600;
  const tTop = R.local ? rowTime(viewEnd()) : nowWall(), tBot = tTop - h / pxPerSec, now = nowWall();
  c.font = '10px ui-monospace,Consolas,monospace'; c.textBaseline = 'middle';
  for (let T = Math.floor(tTop / iv) * iv; T > tBot; T -= iv) {
    const y = R.local ? yOfTime(T) : (tTop - T) * pxPerSec;
    if (y < 0 || y > h) continue;
    c.strokeStyle = '#4a5a6e'; c.beginPath(); c.moveTo(0, Math.round(y) + .5); c.lineTo(8, Math.round(y) + .5); c.stroke();
    if (y > 8 && y < h - 8) {
      c.fillStyle = '#e6ebf2'; c.fillText(rel(now - T), 12, y - 5);
      c.fillStyle = '#7e8da0'; c.fillText(hms(T), 12, y + 6);
    }
  }
  if (!R.local) { c.fillStyle = '#3ddc97'; c.fillText('LIVE', 12, 8); }
}

function drawScrub() {
  const [w, h] = FM.fitCanvas(scrub, sctx2), c = sctx2;
  c.clearRect(0, 0, w, h);
  const r = ring();
  if (!r) { c.fillStyle = '#6b7788'; c.font = '11px system-ui'; c.fillText(R.rw && R.rw.error ? R.rw.error : 'no recording', 8, h / 2 + 4); return; }
  const t0 = rowTime(r.oldest_row), t1 = nowWall(), span = Math.max(1, t1 - t0);
  const xT = T => (T - t0) / span * w, xS = smp => xT(sampleTime(smp));
  c.fillStyle = '#10161d'; c.fillRect(0, 0, w, h);
  const iv = IVS.find(v => v / span * w >= 46) || 3600;
  c.font = '9px ui-monospace,Consolas,monospace'; c.textBaseline = 'top'; c.fillStyle = '#5d6b7c'; c.strokeStyle = '#27323f';
  for (let T = Math.ceil(t0 / iv) * iv; T < t1; T += iv) {
    const x = Math.round(xT(T)) + .5; c.beginPath(); c.moveTo(x, h - 7); c.lineTo(x, h); c.stroke();
    if (x > 20 && x < w - 24) c.fillText(rel(t1 - T), x + 2, 2);
  }
  for (const g of gaps()) { const x = xT(rowTime(g.row) ); c.fillStyle = '#ff6b6b88'; c.fillRect(x - 1, 0, 2 + g.lost_s / span * w, h); }
  if (R.sel) { c.fillStyle = '#ffb84d44'; c.fillRect(xS(R.sel.s0), 0, Math.max(2, xS(R.sel.s1) - xS(R.sel.s0)), h); c.strokeStyle = '#ffb84d'; c.strokeRect(xS(R.sel.s0) + .5, .5, Math.max(2, xS(R.sel.s1) - xS(R.sel.s0)), h - 1); }
  if (R.loop) { c.fillStyle = '#3ddc9733'; c.fillRect(xS(R.loop[0]), h - 8, Math.max(2, xS(R.loop[1]) - xS(R.loop[0])), 8); }
  if (R.local) {
    const top = viewEnd(), bot = top - wfH() * rpp();
    c.strokeStyle = '#4cc2ff99'; c.strokeRect(xT(rowTime(bot)) + .5, 1.5, Math.max(3, xT(rowTime(top)) - xT(rowTime(bot))), h - 3);
    const x = xS(curPos()); c.fillStyle = '#ff5c5c'; c.fillRect(x - 1, 0, 2, h);
    c.beginPath(); c.moveTo(x - 5, 0); c.lineTo(x + 5, 0); c.lineTo(x, 6); c.closePath(); c.fill();
  } else { c.fillStyle = '#3ddc97'; c.fillRect(w - 3, 0, 3, h); }
}

function updateSel() {
  const sb = $('selBand'), lb = $('loopBand');
  const band = (el, a, b) => {
    if (a == null || !ring()) { el.classList.add('hidden'); return; }
    const y0 = yOfRow(b / rowSamples()), y1 = yOfRow(a / rowSamples()), H = wfw.clientHeight;
    if (y1 < 0 || y0 > H) { el.classList.add('hidden'); return; }
    el.classList.remove('hidden'); el.style.top = Math.max(0, y0) + 'px'; el.style.height = Math.max(2, Math.min(H, y1) - Math.max(0, y0)) + 'px';
  };
  band(sb, R.sel ? R.sel.s0 : null, R.sel ? R.sel.s1 : null);
  band(lb, R.loop ? R.loop[0] : null, R.loop ? R.loop[1] : null);
  const pl = $('playLine');
  if (R.local && ring()) {
    pl.classList.remove('hidden'); pl.style.top = Math.round(R.off / rpp()) + 'px';
    $('playTag').textContent = (R.playing ? '▶ ' : '⏸ ') + rel(nowWall() - sampleTime(curPos())) + '  ' + hms(sampleTime(curPos()));
  } else pl.classList.add('hidden');
}

function tick() {
  if (!ring()) { ui(); return; }
  const now = performance.now();
  if (R.local) {
    clampOff();
    if (viewEnd() > headRowNow() + 0.5) R.pos = (headRowNow() - R.off) * rowSamples();
    ensureCache();
    if (R.cache && (needDraw || R.playing || recording())) { paint(R.cache, viewEnd(), rpp()); needDraw = false; }
    spectrumFromCache(); FM.drawSpec(); FM.drawAxis();
  }
  drawTcol(); drawScrub(); updateSel(); uiLabels(now);
}
setInterval(tick, 66);

/* ---------------------------------------------------------------- UI */
function uiLabels(now) {
  const r = ring(), past = R.local;
  const pos = $('rwPos');
  if (!r) pos.textContent = R.rw && R.rw.enabled ? 'no recording' : 'rewind off';
  else if (past) { const t = sampleTime(curPos()); pos.textContent = rel(nowWall() - t) + '  ' + hms(t); }
  else pos.textContent = 'LIVE';
  pos.classList.toggle('past', past);
  $('rwWin').textContent = dur(wfH() * rpp() * rowS()) + ' / screen';
  if (R.sel) {
    $('rwSel').textContent = hms(sampleTime(R.sel.s0)) + ' → ' + hms(sampleTime(R.sel.s1)) + '  (' + dur((R.sel.s1 - R.sel.s0) / fsr()) + ')';
    $('rwSel').classList.remove('muted');
  } else { $('rwSel').textContent = 'no selection'; $('rwSel').classList.add('muted'); }
  let info = '—';
  if (r) {
    const have = (r.head_row - r.oldest_row) * r.row_s;
    info = dur(have) + ' / ' + dur(r.minutes * 60) + ' · ' + (r.mode === 'disk' ? 'disk' : 'RAM') + ' ' + mb(r.bytes);
  } else if (R.rw && R.rw.error) info = R.rw.error;
  else if (R.rw && !R.rw.enabled) info = 'off';
  if (R.notice && now < R.noticeUntil) info = R.notice;
  $('rwInfo').textContent = info; $('rwInfo').title = info;
}
function ui() {
  const past = R.local, has = !!ring();
  $('analyzer').classList.toggle('past', past);
  $('analyzer').classList.toggle('selmode', R.selMode);
  const live = $('rwLive');
  live.classList.toggle('past', past); live.classList.toggle('on', !past);
  live.textContent = past ? '⏭ Go live' : '● LIVE';
  $('rwPlay').textContent = R.local && R.playing ? '⏸ Pause' : '▶ Play';
  $('rwSelBtn').classList.toggle('on', R.selMode);
  $('rwLoop').classList.toggle('on', !!R.loop);
  for (const id of ['rwPlay', 'rwBack', 'rwFwd', 'rwSelBtn', 'rwL10', 'rwL30', 'rwL60', 'rwHere', 'rwLoop', 'rwSave', 'zoomIn', 'zoomOut']) $(id).disabled = !has;
  $('rwFwd').disabled = !has || !past;
  $('rwHere').disabled = !has || !past;
  $('rwSelClr').disabled = !R.sel;
  $('rewind').classList.toggle('off', !has);
}

/* ---------------------------------------------------------------- pointer handling on the waterfall */
let D = null;
const anRect = () => $('analyzer').getBoundingClientRect();
wfw.addEventListener('pointerdown', e => {
  if (e.button !== 0 || !ring() && e.target === tcol) return;
  e.stopPropagation(); wfw.setPointerCapture(e.pointerId);
  const col = e.target === tcol, r = wfw.getBoundingClientRect();
  D = {x: e.clientX, y: e.clientY, mode: null, col, y0: e.clientY - r.top, pos0: null, selA: null};
  if (R.selMode && !col && ring()) { if (!R.local) seekTo(headSampleNow() - 10 * fsr(), false); D.mode = 'select'; D.selA = rowAtY(D.y0) * rowSamples(); }
}, true);
wfw.addEventListener('pointermove', e => {
  if (!D) return;
  const dx = e.clientX - D.x, dy = e.clientY - D.y, r = wfw.getBoundingClientRect();
  if (!D.mode) {
    if (Math.abs(dx) < 5 && Math.abs(dy) < 5) return;
    D.mode = D.col || Math.abs(dy) > Math.abs(dx) ? 'scrub' : 'tune';
    if (D.mode === 'tune') FM.setDragging(true);
    if (D.mode === 'scrub' && ring()) {
      if (!R.local) { if (!R.off) R.off = Math.round(wfH() * rpp() * 0.25); R.pos = (headRowNow() - R.off) * rowSamples(); }
      D.pos0 = curPos();
    }
  }
  if (D.mode === 'scrub' && ring()) { seekTo(D.pos0 + dy * rpp() * rowSamples()); }
  else if (D.mode === 'tune') { const ar = anRect(); FM.tune(FM.snap(FM.xToF(e.clientX - ar.left, ar.width))); }
  else if (D.mode === 'select') { const b = rowAtY(clamp(e.clientY - r.top, 0, r.height)) * rowSamples(); setSelRaw(D.selA, b); }
}, true);
function setSelRaw(a, b) { const lo = Math.min(a, b), hi = Math.max(a, b); R.sel = {s0: Math.max(oldestSample(), lo), s1: Math.min(headSampleNow(), hi)}; updateSel(); uiLabels(performance.now()); }
const endDrag = e => {
  if (!D) return;
  const d = D; D = null;
  if (d.mode === 'tune') { FM.setDragging(false); FM.flushTune(); return; }
  if (d.mode === 'select') { if (R.sel && R.sel.s1 - R.sel.s0 < 0.2 * fsr()) R.sel = null; ui(); return; }
  if (d.mode === 'scrub') return;
  if (d.col || e.type === 'pointercancel') return;
  // plain click: tune there; in rewind mode also move the playhead to that time
  const ar = anRect();
  FM.tune(FM.snap(FM.xToF(e.clientX - ar.left, ar.width)), true);
  if (R.local && ring()) {
    R.off = clamp(d.y0 * rpp(), 0, wfH() * rpp() * 0.9);
    seekTo(rowAtY(d.y0) * rowSamples());
  }
};
wfw.addEventListener('pointerup', endDrag, true);
wfw.addEventListener('pointercancel', endDrag, true);
wfw.addEventListener('wheel', e => {
  e.preventDefault(); e.stopPropagation();
  if (e.ctrlKey || e.metaKey) { zoom(e.deltaY < 0 ? -1 : 1); return; }
  const px = e.deltaMode === 1 ? e.deltaY * 16 : e.deltaY;
  scrollRows(-px * rpp() * 0.5);
}, {passive: false, capture: true});
function zoom(dir) {
  const i = clamp(STEPS.indexOf(R.step) + dir, 0, STEPS.length - 1);
  if (STEPS[i] === R.step) return;
  R.step = STEPS[i]; R.cache = null; dirty();
}
new ResizeObserver(dirty).observe(wfw);
$('zoomIn').onclick = () => zoom(-1);
$('zoomOut').onclick = () => zoom(1);

/* scrubber */
let scrubbing = false;
function scrubTo(e) {
  const r = ring(); if (!r) return;
  const b = scrub.getBoundingClientRect(), t0 = rowTime(r.oldest_row), t1 = nowWall();
  const T = t0 + clamp((e.clientX - b.left) / b.width, 0, 1) * (t1 - t0);
  if (!S.audioOn && !R.local) $('audioBtn').click();
  seekTo(timeToRow(T) * rowSamples(), R.local ? undefined : false);
}
scrub.addEventListener('pointerdown', e => { scrubbing = true; scrub.setPointerCapture(e.pointerId); scrubTo(e); });
scrub.addEventListener('pointermove', e => { if (scrubbing) scrubTo(e); });
scrub.addEventListener('pointerup', () => { scrubbing = false; });
scrub.addEventListener('pointercancel', () => { scrubbing = false; });

/* buttons */
$('rwPlay').onclick = togglePlay;
$('rwBack').onclick = () => jump(-10);
$('rwFwd').onclick = () => jump(10);
$('rwLive').onclick = goLive;
$('rwSelBtn').onclick = () => { R.selMode = !R.selMode; if (R.selMode && !R.local && ring()) seekTo(headSampleNow() - 10 * fsr(), false); ui(); };
$('rwL10').onclick = () => lastSeconds(10);
$('rwL30').onclick = () => lastSeconds(30);
$('rwL60').onclick = () => lastSeconds(60);
$('rwHere').onclick = () => setSel(curPos(), headSampleNow());
$('rwLoop').onclick = toggleLoop;
$('rwSelClr').onclick = () => { R.sel = null; if (R.loop) { send({type: 'rw_loop'}); R.loop = null; } ui(); };
$('rwMin').onchange = () => {
  const m = +$('rwMin').value, r = ring();
  if (r && (r.head_row - r.oldest_row) * r.row_s > 20 && !confirm('Changing the buffer size starts a new recording: the current history is lost. Continue?')) { $('rwMin').value = String(R.rw.minutes); return; }
  send({type: 'rw_config', minutes: m});
};
document.addEventListener('keydown', e => {
  if (/INPUT|SELECT|TEXTAREA|BUTTON/.test(document.activeElement.tagName)) return;
  if (e.key === ' ' && ring()) { e.preventDefault(); togglePlay(); }
  if (e.key === 'Escape' && R.local) goLive();
});

/* ---------------------------------------------------------------- saving */
const box = $('saveBox');
function selOrDefault() { if (!R.sel) lastSeconds(30); return R.sel; }
function exportUrl(kind, dry) {
  const sel = R.sel, v = S.vfo, fmt = kind === 'channel' ? $('sbFmt').value : kind === 'raw' ? 'cu8' : 'wav';
  const q = new URLSearchParams({kind, fmt, start: Math.round(sel.s0), end: Math.round(sel.s1), freq: Math.round(v.freq_hz), mode: v.mode,
                                 bw: v.bandwidth_hz, deemph: v.deemph_us, rec: ring().id});
  if (v.squelch_db != null) q.set('squelch', v.squelch_db);
  if (dry) q.set('dry', '1');
  return 'api/export?' + q.toString() + tok;
}
async function checkSizes() {
  if (!R.sel || !ring()) return;
  $('sbRange').textContent = hms(sampleTime(R.sel.s0)) + ' → ' + hms(sampleTime(R.sel.s1)) + ' (' + dur((R.sel.s1 - R.sel.s0) / fsr()) + ')';
  $('sbFreq').textContent = (isSsb() ? (S.vfo.freq_hz / 1e3).toFixed(3) + ' kHz ' : (S.vfo.freq_hz / 1e6).toFixed(4) + ' MHz ') + S.vfo.mode.toUpperCase() + ' ' + (S.vfo.bandwidth_hz / 1e3) + ' kHz';
  const mk = {raw: $('szRaw'), channel: $('szCh'), audio: $('szAu')};
  const seq = R.sizeSeq = (R.sizeSeq || 0) + 1;
  for (const kind of ['raw', 'channel', 'audio']) {
    mk[kind].textContent = '…'; mk[kind].parentElement.classList.remove('bad');
    let txt, bad = false;
    try {
      const res = await fetch(exportUrl(kind, true)), j = await res.json();
      if (seq !== R.sizeSeq) return;
      if (!res.ok) { txt = j.error || 'not available'; bad = true; } else txt = mb(j.bytes);
    } catch (e) { txt = 'error'; bad = true; }
    mk[kind].textContent = txt; mk[kind].title = txt; mk[kind].parentElement.classList.toggle('bad', bad);
    mk[kind].dataset.err = bad ? txt : '';
  }
  const kind = document.querySelector('input[name=skind]:checked').value;
  $('sbMsg').textContent = mk[kind].dataset.err || '';
}
const isSsb = () => FM.isSsb(S.vfo.mode);
$('rwSave').onclick = () => { if (!ring()) return; selOrDefault(); box.classList.toggle('hidden'); if (!box.classList.contains('hidden')) checkSizes(); };
$('sbClose').onclick = () => box.classList.add('hidden');
document.querySelectorAll('input[name=skind]').forEach(el => el.onchange = checkSizes);
$('sbFmt').onchange = () => { document.querySelector('input[name=skind][value=channel]').checked = true; checkSizes(); };
$('sbGo').onclick = async () => {
  if (!R.sel || !ring()) return;
  const kind = document.querySelector('input[name=skind]:checked').value;
  const res = await fetch(exportUrl(kind, true)), j = await res.json();
  if (!res.ok) { $('sbMsg').textContent = j.error || 'cannot export'; return; }
  $('sbMsg').textContent = 'Preparing ' + j.name + ' (' + mb(j.bytes) + ')… the download starts when it is ready.';
  const a = document.createElement('a'); a.href = exportUrl(kind, false); a.download = j.name; document.body.appendChild(a); a.click(); a.remove();
};
// the saved channel follows the VFO: refresh the numbers when the tuning or the selection changes while the box is open
setInterval(() => { if (!box.classList.contains('hidden')) { const k = `${S.vfo.freq_hz}|${S.vfo.mode}|${S.vfo.bandwidth_hz}|${R.sel && R.sel.s0}|${R.sel && R.sel.s1}`; if (k !== R.sk) { R.sk = k; checkSizes(); } } }, 600);

/* ---------------------------------------------------------------- hooks used by fm.js */
window.FMR = {
  onState, past: () => R.local,
  onLiveRow: () => { const n = performance.now(); if (R.lastRow) { const f = 1000 / Math.max(1, n - R.lastRow); R.liveFps = R.liveFps * 0.95 + f * 0.05; } R.lastRow = n; },
};
ui();
})();
