/* Antennas app: designer, cable and noise calculator, catalogue.  Everything shown comes from the server; user text goes through esc(). */
'use strict';
const $ = (id) => document.getElementById(id);
const QUERY = new URLSearchParams(location.search);
const TOKEN = QUERY.get('token');
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const url = (p) => p + (TOKEN ? (p.includes('?') ? '&' : '?') + 'token=' + encodeURIComponent(TOKEN) : '');
const store = { get(k) { try { return JSON.parse(localStorage.getItem('antennas.' + k)); } catch { return null; } }, set(k, v) { try { localStorage.setItem('antennas.' + k, JSON.stringify(v)); } catch { /* private mode */ } } };

let INFO = null, ANTS = [], DEVS = [], APPS = [];
let R = null;                                              // last design result
const P = {};                                              // type -> parameters typed by the user (blank ones are left out)

async function api(path, body, method) {
  const r = await fetch(url(path), body === undefined && !method ? {} : { method: method || 'POST', headers: { 'Content-Type': 'application/json' }, body: body === undefined ? undefined : JSON.stringify(body) });
  let d = null;
  try { d = await r.json(); } catch { /* not JSON */ }
  if (!r.ok) throw new Error((d && d.error) || (r.status === 401 ? 'Not authorised: open the page with its token' : `Server error ${r.status}`));
  return d;
}
let toastT;
function toast(text, bad) {
  $('toast').textContent = text; $('toast').className = 'toast' + (bad ? ' bad' : '');
  clearTimeout(toastT); toastT = setTimeout(() => $('toast').classList.add('hidden'), bad ? 7000 : 3000);
}
const showErr = (id, e) => { $(id).textContent = e ? e.message || e : ''; $(id).classList.toggle('hidden', !e); };
const mhz = (hz, d = 4) => String(+(hz / 1e6).toPrecision(Math.max(d, 4)));
const range = (lo, hi) => `${+lo.toFixed(3)}–${+hi.toFixed(3)} MHz`;
const mm = (v) => (v >= 100 ? v.toFixed(0) : v.toFixed(1));
const opt = (v, t, sel) => `<option value="${esc(v)}"${sel ? ' selected' : ''}>${esc(t)}</option>`;

/* ---------------------------------------------------------------- tabs */
function showTab(t) {
  for (const b of $('tabs').children) { const on = b.dataset.tab === t; b.classList.toggle('on', on); b.setAttribute('aria-selected', on); }
  for (const x of ['design', 'test', 'station', 'mine']) $('pane-' + x).classList.toggle('hidden', x !== t);
  store.set('tab', t);
  if (t === 'mine') loadMine();
  if (t === 'test') loadAnts().catch(() => {}).then(showTests); else if (typeof M !== 'undefined' && M.test && !M.busy) leaveTest();      // the receiver is not kept for a tab nobody sees
  if (t === 'station') runStation();
}
$('tabs').addEventListener('click', (e) => { const b = e.target.closest('button'); if (b) showTab(b.dataset.tab); });

/* ---------------------------------------------------------------- designer */
const typeOf = (id) => INFO.types.find((t) => t.id === id);

function buildParams() {
  const t = typeOf($('dType').value), mine = P[t.id] = P[t.id] || {};
  $('dParams').innerHTML = Object.entries(t.params).map(([k, s]) => {
    const v = mine[k];
    if (s.kind === 'choice') return `<label data-k="${k}" title="${esc(s.help)}">${esc(s.label)} <select data-p="${k}">${s.options.map((o) => opt(o, o, (v ?? s.default) === o)).join('')}</select></label>`;
    return `<label data-k="${k}" title="${esc(s.help)}">${esc(s.label)} <span class="inl"><input data-p="${k}" type="number" min="${s.min}" max="${s.max}" step="${s.kind === 'int' ? 1 : 'any'}" value="${v ?? ''}" placeholder="${s.default ?? 'auto'}">${s.unit ? ' ' + esc(s.unit) : ''}</span></label>`;
  }).join('');
  $('dTune').classList.toggle('hidden', !t.tune);
  relevant();
}
function relevant() {                                      // hide what does not apply to the choices made
  const val = (k) => $('dParams').querySelector(`[data-p="${k}"]`)?.value;
  const show = (k, on) => $('dParams').querySelector(`[data-k="${k}"]`)?.classList.toggle('hidden', !on);
  const sheet = val('ground') === 'metal sheet' || val('reflector') === 'metal screen';
  show('env', !sheet); show('height_m', !sheet && val('env') === 'perfect ground');
  if ($('dType').value !== 'five8' || sheet) { show('radials', !sheet); show('droop', !sheet); }
  show('boom_mm', val('boom') !== 'insulated / plastic boom');
}
function readParam(el) {
  const mine = P[$('dType').value], k = el.dataset.p;
  if (el.tagName === 'SELECT') mine[k] = el.value;
  else if (el.value === '' && !el.validity.badInput) delete mine[k];
  else mine[k] = el.valueAsNumber;
}
let dT, dSeq = 0;
const later = () => { clearTimeout(dT); dT = setTimeout(runDesign, 180); };

async function runDesign(tune) {
  clearTimeout(dT);
  const kind = $('dType').value, f = $('dFreq').valueAsNumber, seq = ++dSeq;
  $('dOut').classList.add('stale');
  if (!(f > 0)) return showErr('dErr', 'Enter a frequency in MHz.');
  store.set('design', { type: kind, mhz: f, preset: $('dPreset').value, params: P });
  $('dTune').disabled = tune === true;
  try {
    const r = await api('api/design', { type: kind, freq_hz: Math.round(f * 1e6), params: P[kind], tune: tune === true, preset: $('dPreset').value || null });
    if (seq !== dSeq) return;
    R = r; showErr('dErr', null);
    if (tune === true) {
      Object.assign(P[kind], r.tuned); buildParams(); store.set('design', { type: kind, mhz: f, preset: $('dPreset').value, params: P });
      toast(`Tuned: ${r.z[0].toFixed(0)} ${r.z[1] < 0 ? '−' : '+'} j${Math.abs(r.z[1]).toFixed(0)} Ω`);
    }
    for (const el of $('dParams').querySelectorAll('input')) if (el.value === '') el.placeholder = r.params[el.dataset.p] ?? 'auto';
    renderDesign(); $('dOut').classList.remove('stale');
  } catch (e) { if (seq === dSeq) showErr('dErr', e); } finally { if (seq === dSeq) $('dTune').disabled = false; }
}

function tile(k, v, s) { return `<div class="tile"><div class="k">${esc(k)}</div><div class="v">${esc(v)}</div><div class="s">${esc(s || '')}</div></div>`; }

function renderDesign() {
  const r = R, z0 = +$('dZ0').value, m = r.match.find((x) => x.z0 === z0), sim = r.method === 'simulated';
  $('dTitle').textContent = `${r.title}, ${mhz(r.freq_hz, 6)} MHz`;
  $('dMethod').textContent = sim ? 'simulated' : 'estimate'; $('dMethod').className = 'tag ' + (sim ? 'sim' : 'est');
  $('dMethod').title = sim ? 'Computed with a thin-wire method of moments' : 'From closed formulas, not simulated';
  const u = r.usable_hz, open = (r.bands.matched || {})['3'];
  $('dTiles').innerHTML = tile('Gain', `${r.gain_dbi.toFixed(1)} dBi`, `${sim ? '' : 'estimate, '}toward ${r.peak_el.toFixed(0)}° elevation`)
    + tile('Impedance', `${r.z[0].toFixed(0)} ${r.z[1] < 0 ? '−' : '+'} j${Math.abs(r.z[1]).toFixed(0)} Ω`, 'at the feed point')
    + tile(`SWR on ${z0} Ω`, m.swr > 50 ? '> 50' : m.swr.toFixed(2), `mismatch loss ${m.mismatch_db.toFixed(1)} dB`)
    + tile('Usable range', u ? `${mhz(u[0])}–${mhz(u[1])} MHz` : 'not resonant', u ? `SWR below ${r.type === 'discone' ? '2-2.5' : '3'} once matched${open && (open[2] || open[3]) ? ', or wider' : ''}` : 'tune it first')
    + tile('Polarisation', r.polarisation, r.axial_ratio_db != null ? `axial ratio ${r.axial_ratio_db.toFixed(1)} dB` : '')
    + (r.front_back_db != null && r.front_back_db > 3 ? tile('Front-to-back', `${r.front_back_db.toFixed(0)} dB`, r.beam_az ? `beam ${r.beam_az.toFixed(0)}° wide` : '') : '')
    + tile('Efficiency', `${(r.efficiency * 100).toFixed(r.efficiency > 0.1 ? 0 : 1)} %`, sim ? 'metal and line loss' : 'estimate');
  const s = r.suitability;
  $('dWarn').innerHTML = (s ? `<div class="fit ${s.rating}"><b>${{ good: '✓ Good', fair: '~ Fair', poor: '✕ Poor' }[s.rating]} for ${esc(s.preset)}.</b> ${s.reasons.map(esc).join(' ')}</div>` : '')
    + r.warnings.map((w) => `<div class="warn">⚠ ${esc(w)}</div>`).join('');
  $('dDims').innerHTML = '<tr><th>Part</th><th class="n">mm</th><th></th></tr>' + r.dims.map((d) => `<tr><td>${esc(d.label)}</td><td class="n">${d.mm != null ? d.mm.toFixed(r.wavelength_mm < 500 ? 1 : 0) : ''}</td><td class="muted">${d.text != null ? `<b>${esc(d.text)}</b>${d.note ? ', ' : ''}` : ''}${esc(d.note)}</td></tr>`).join('');
  $('dView').textContent = `${r.drawing.view}, to scale`;
  drawAntenna($('dDraw'), r.drawing);
  $('dMatch').innerHTML = `<ul>${m.steps.map((x) => `<li>${esc(x)}</li>`).join('')}</ul>`;
  $('dNotes').innerHTML = r.notes.map((x) => `<li>${esc(x)}</li>`).join('');
  const hasR = r.cover[0].rhcp !== undefined && /circular/.test(r.polarisation);
  $('dCover').innerHTML = `<tr><th>Elevation</th><th class="n">average</th><th class="n">lowest</th><th class="n">highest</th>${hasR ? '<th class="n">RHCP</th>' : ''}</tr>`
    + r.cover.map((c) => `<tr><td>${c.el}°</td>${[c.avg, c.min, c.max].concat(hasR ? [c.rhcp] : []).map((x) => `<td class="n">${x < -40 ? '< −40' : x.toFixed(1)}</td>`).join('')}</tr>`).join('');
  $('dAbout').innerHTML = sim
    ? `Computed with a thin-wire method of moments (${r.quality.segments} segments; power balance ${(r.quality.power_balance * 100).toFixed(1)} %), ${r.ground ? 'over a perfect ground' : 'in free space'}. Real ground, the mast, the coax and nearby objects change the impedance and, above all, the elevation pattern. Lengths are normally right to about 1–2 %: cut long and trim with an analyser.`
    : 'Estimate from closed formulas, not simulated: use it as a starting point and measure the result.';
  // SWR and impedance
  const sw = r.sweep;
  if (!sw) {
    for (const id of ['dSwr', 'dZ']) $(id).innerHTML = '<div class="muted">No curve: this type is only covered by a rule of thumb (SWR below about 2-2.5 over its range).</div>';
    $('dSwrLegend').innerHTML = $('dZLegend').innerHTML = $('dSwrSub').textContent = '';
  } else {
    const swr = (z) => sw.f.map((_, i) => { const a = sw.r[i] - z, b = sw.x[i], c = sw.r[i] + z, g = Math.sqrt((a * a + b * b) / (c * c + b * b)); return Math.min(99, (1 + g) / Math.max(1 - g, 1e-3)); });
    const r0 = r.z[0], same = Math.abs(r0 - z0) < 0.03 * z0;
    const series = [{ cls: 's1', col: '--s1', name: `on ${z0} Ω`, y: swr(z0) }];
    if (!same) series.push({ cls: 's2', col: '--s2', name: `after matching ${r0.toFixed(0)} Ω to ${z0} Ω`, y: swr(r0) });
    legend('dSwrLegend', series);
    $('dSwrSub').textContent = 'lower is better; below 3 is fine for listening';
    const pr = INFO.presets.find((p) => p.id === $('dPreset').value);
    lineChart($('dSwr'), { x: sw.f.map((f) => f / 1e6), series, ymin: 1, ymax: 5, yticks: [1, 2, 3, 4, 5], xlabel: 'MHz', ylabel: 'SWR', fmt: (v) => (v > 20 ? '> 20' : v.toFixed(2)), mark: r.freq_hz / 1e6, lim: [2, 3], band: pr && [pr.lo_hz / 1e6, pr.hi_hz / 1e6] });
    const zs = [{ cls: 's1', col: '--s1', name: 'resistance', y: sw.r }, { cls: 's2', col: '--s2', name: 'reactance', y: sw.x }];
    legend('dZLegend', zs);
    const all = sw.r.concat(sw.x), pad = (Math.max(...all) - Math.min(...all)) * 0.06 || 5;
    lineChart($('dZ'), { x: sw.f.map((f) => f / 1e6), series: zs, ymin: Math.max(-600, Math.min(...all) - pad), ymax: Math.min(1200, Math.max(...all) + pad), xlabel: 'MHz', ylabel: 'Ω', fmt: (v) => v.toFixed(0) + ' Ω', mark: r.freq_hz / 1e6, zero: true });
  }
  // patterns
  const pt = r.pattern, circ = !!pt.el_co;
  const ser = (k) => (circ ? [{ cls: 's1', col: '--s1', name: `wanted (${r.polarisation.startsWith('right') ? 'RHCP' : 'LHCP'})`, y: pt[k + '_co'] }, { cls: 's2', col: '--s2', name: 'opposite', y: pt[k + '_cx'] }] : [{ cls: 's1', col: '--s1', name: 'gain', y: pt[k] }]);
  legend('dElLegend', ser('el')); legend('dAzLegend', ser('az'));
  $('dElSub').textContent = `vertical cut at azimuth ${pt.el_az.toFixed(0)}°, dBi`;
  $('dAzSub').textContent = `at ${pt.az_el.toFixed(0)}° elevation, seen from above, dBi`;
  polar($('dEl'), ser('el'), pt.step, true, r.gain_dbi); polar($('dAz'), ser('az'), pt.step, false, r.gain_dbi);
}
const legend = (id, s) => { $(id).innerHTML = s.length < 2 ? '' : s.map((x) => `<span><i style="border-color:var(${x.col})"></i>${esc(x.name)}</span>`).join(''); };

/* ---------------------------------------------------------------- charts (SVG) */
const NS = 'http://www.w3.org/2000/svg';
function ticks(lo, hi, n) {
  const raw = (hi - lo) / n, p = 10 ** Math.floor(Math.log10(raw)), s = [1, 2, 5, 10].find((k) => k * p >= raw) * p, out = [];
  for (let v = Math.ceil(lo / s - 1e-9) * s; v <= hi + s * 1e-9; v += s) out.push(+v.toPrecision(10));
  return out;
}
function tipAt(e, text) {
  const t = $('tip');
  t.textContent = text; t.classList.remove('hidden');
  const w = t.offsetWidth, h = t.offsetHeight;
  t.style.left = Math.min(innerWidth - w - 6, e.clientX + 14) + 'px'; t.style.top = Math.max(4, e.clientY - h - 12) + 'px';
}
const tipOff = () => $('tip').classList.add('hidden');

function lineChart(box, o) {
  const W = 460, H = 240, l = 44, r = 12, t = 12, b = 34, x0 = o.x[0], x1 = o.x[o.x.length - 1];
  const X = (v) => l + (v - x0) / (x1 - x0) * (W - l - r), Y = (v) => t + (o.ymax - Math.max(o.ymin, Math.min(o.ymax, v))) / (o.ymax - o.ymin) * (H - t - b);
  const yt = o.yticks || ticks(o.ymin, o.ymax, 5), xt = ticks(x0, x1, 5);
  let h = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(o.series.map((s) => s.name).join(', '))} against frequency">`;
  if (o.band) { const a = Math.max(l, X(o.band[0])), c = Math.min(W - r, X(o.band[1])); if (c > a) h += `<rect class="band" x="${a}" y="${t}" width="${Math.max(2, c - a)}" height="${H - t - b}"/>`; }
  for (const v of yt) h += `<line class="gl" x1="${l}" x2="${W - r}" y1="${Y(v)}" y2="${Y(v)}"/><text x="${l - 6}" y="${Y(v) + 4}" text-anchor="end">${v}</text>`;
  for (const v of xt) h += `<line class="gl" y1="${t}" y2="${H - b}" x1="${X(v)}" x2="${X(v)}"/><text x="${X(v)}" y="${H - b + 15}" text-anchor="middle">${v}</text>`;
  for (const v of o.lim || []) h += `<line class="lim" x1="${l}" x2="${W - r}" y1="${Y(v)}" y2="${Y(v)}"/>`;
  if (o.zero && o.ymin < 0) h += `<line class="axis" x1="${l}" x2="${W - r}" y1="${Y(0)}" y2="${Y(0)}"/>`;
  h += `<line class="axis" x1="${X(o.mark)}" x2="${X(o.mark)}" y1="${t}" y2="${H - b}"/><text x="${X(o.mark) + 4}" y="${t + 10}">target</text>`;
  h += `<text x="${W - r}" y="${H - 4}" text-anchor="end">${o.xlabel}</text><text x="4" y="${t + 2}">${o.ylabel}</text>`;
  for (const s of o.series) {                              // drawn only where it is inside the scale
    let d = '', pen = false;
    s.y.forEach((v, i) => {
      const inside = v <= o.ymax && v >= o.ymin, next = s.y[i + 1], near = inside || (next <= o.ymax && next >= o.ymin) || (s.y[i - 1] <= o.ymax && s.y[i - 1] >= o.ymin);
      if (near) { d += `${pen ? 'L' : 'M'}${X(o.x[i]).toFixed(1)} ${Y(v).toFixed(1)}`; pen = true; } else pen = false;
    });
    h += `<path class="${s.cls}" d="${d}"/>`;
  }
  box.innerHTML = h + '<g class="hv"></g></svg>';
  const svg = box.firstChild, hv = svg.querySelector('.hv');
  svg.onpointermove = (e) => {
    const q = svg.getBoundingClientRect(), px = (e.clientX - q.left) / q.width * W, f = Math.max(x0, Math.min(x1, x0 + (px - l) / (W - l - r) * (x1 - x0)));
    const k = Math.min(o.x.length - 2, Math.max(0, Math.floor((f - x0) / (x1 - x0) * (o.x.length - 1)))), u = (f - o.x[k]) / (o.x[k + 1] - o.x[k]);
    const vals = o.series.map((s) => s.y[k] * (1 - u) + s.y[k + 1] * u);
    hv.innerHTML = `<line class="cur" x1="${X(f)}" x2="${X(f)}" y1="${t}" y2="${H - b}"/>` + o.series.map((s, i) => `<circle class="dot" r="4.5" style="fill:var(${s.col})" cx="${X(f)}" cy="${Y(vals[i])}"/>`).join('');
    tipAt(e, [`${+f.toPrecision(6)} MHz`, ...o.series.map((s, i) => `${s.name}: ${o.fmt(vals[i])}`)].join('\n'));
  };
  svg.onpointerleave = () => { hv.innerHTML = ''; tipOff(); };
}

function polar(box, series, step, elev, gain) {
  const W = 340, H = 316, cx = W / 2, cy = H / 2, RR = 128, top = Math.ceil(Math.max(gain, -30) / 5 + 0.01) * 5, depth = 35;
  const rad = (v) => Math.max(0, (v - (top - depth)) / depth) * RR;
  const at = (deg, q) => { const a = deg * Math.PI / 180; return elev ? [cx + q * Math.cos(a), cy - q * Math.sin(a)] : [cx + q * Math.sin(a), cy - q * Math.cos(a)]; };
  let h = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${elev ? 'Elevation' : 'Azimuth'} pattern in dBi">`;
  for (let v = top; v > top - depth; v -= 5) h += `<circle class="gl" cx="${cx}" cy="${cy}" r="${rad(v)}"/>`;
  for (let a = 0; a < 360; a += 30) {
    const [x, y] = at(a, RR), [u, w] = at(a, RR + 15), name = elev ? (a <= 90 ? a : a <= 180 ? 180 - a : a <= 270 ? 180 - a : a - 360) : a;
    h += `<line class="${a % 90 ? 'gl' : 'axis'}" x1="${cx}" y1="${cy}" x2="${x}" y2="${y}"/><text x="${u}" y="${w + 4}" text-anchor="middle">${String(name).replace('-', '−')}°</text>`;
  }
  for (let v = top; v > top - depth; v -= 10) { const [x, y] = at(elev ? 75 : 15, rad(v)); h += `<text class="lbl" x="${x + 2}" y="${y - 2}">${String(v).replace('-', '−')}</text>`; }
  for (const s of series.slice().reverse()) h += `<path class="${s.cls}" d="${s.y.map((v, i) => { const [x, y] = at(i * step, rad(v)); return `${i ? 'L' : 'M'}${x.toFixed(1)} ${y.toFixed(1)}`; }).join('')}Z"/>`;
  box.innerHTML = h + '<g class="hv"></g></svg>';
  box.firstChild.style.maxWidth = '420px';
  const svg = box.firstChild, hv = svg.querySelector('.hv');
  svg.onpointermove = (e) => {
    const q = svg.getBoundingClientRect(), x = (e.clientX - q.left) / q.width * W - cx, y = cy - (e.clientY - q.top) / q.height * H;
    if (Math.hypot(x, y) > RR + 24) { hv.innerHTML = ''; return tipOff(); }
    const deg = ((elev ? Math.atan2(y, x) : Math.atan2(x, y)) * 180 / Math.PI + 360) % 360, i = Math.round(deg / step) % series[0].y.length, a = i * step, [ex, ey] = at(a, RR);
    hv.innerHTML = `<line class="cur" x1="${cx}" y1="${cy}" x2="${ex}" y2="${ey}"/>` + series.map((s) => { const [u, w] = at(a, rad(s.y[i])); return `<circle class="dot" r="4.5" style="fill:var(${s.col})" cx="${u}" cy="${w}"/>`; }).join('');
    const nm = elev ? (a <= 90 ? `${a}° elevation` : a < 180 ? `${180 - a}° elevation, behind` : a <= 270 ? `${180 - a}° elevation, behind` : `${a - 360}° elevation`) : `${a}° azimuth`;
    tipAt(e, [nm.replace('-', '−'), ...series.map((s) => `${s.name}: ${s.y[i] <= -40 ? 'below −40' : s.y[i].toFixed(1).replace('-', '−')} dBi`)].join('\n'));
  };
  svg.onpointerleave = () => { hv.innerHTML = ''; tipOff(); };
}

function drawAntenna(box, d) {
  const pts = [...d.lines.flatMap((l) => l.pts), ...d.marks.flatMap((m) => [m[0], m[1]]), ...d.texts.map((t) => t[0])];
  let ax = Infinity, bx = -Infinity, ay = Infinity, by = -Infinity;
  for (const [x, y] of pts) { ax = Math.min(ax, x); bx = Math.max(bx, x); ay = Math.min(ay, y); by = Math.max(by, y); }
  const W = 460, M = 72, w = Math.max(bx - ax, 1e-6), hh = Math.max(by - ay, 1e-6), k = Math.min((W - 2 * M) / w, 330 / hh), H = Math.max(120, hh * k + 2 * M - 16);
  const X = (x) => W / 2 + (x - (ax + bx) / 2) * k, Y = (y) => H / 2 - (y - (ay + by) / 2) * k;
  const mx = W / 2, my = H / 2;
  let h = `<svg viewBox="0 0 ${W} ${H.toFixed(0)}" role="img" aria-label="Drawing of the antenna, to scale"><defs><marker id="ar" viewBox="0 0 6 6" refX="5.5" refY="3" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M0 0L6 3L0 6z" fill="#8b97a8"/></marker></defs>`;
  for (const l of d.lines) h += `<path class="${esc(l.cls)}" d="${l.pts.map(([x, y], i) => `${i ? 'L' : 'M'}${X(x).toFixed(1)} ${Y(y).toFixed(1)}`).join('')}"/>`;
  for (const [x, y] of d.feeds) h += `<circle class="fp" cx="${X(x)}" cy="${Y(y)}" r="4"><title>Feed point</title></circle>`;
  const used = [];
  for (const [a, b, text] of d.marks) {
    let x1 = X(a[0]), y1 = Y(a[1]), x2 = X(b[0]), y2 = Y(b[1]);
    const len = Math.hypot(x2 - x1, y2 - y1), dx = (x2 - x1) / (len || 1), dy = (y2 - y1) / (len || 1);
    let nx = -dy, ny = dx, side = (((x1 + x2) / 2 - mx) * nx + ((y1 + y2) / 2 - my) * ny);
    if (Math.abs(side) < 2 ? (nx + ny < 0) : side < 0) { nx = -nx; ny = -ny; }
    let off = 14;                                          // away from the middle, and clear of the previous dimension lines
    for (let g = 0; g < 6; g++, off += 16) {
      const px = (x1 + x2) / 2 + nx * off, py = (y1 + y2) / 2 + ny * off, r = len / 2;
      if (!used.some((u) => Math.abs(nx * u[2] + ny * u[3]) > 0.95 && Math.abs((px - u[0]) * u[2] + (py - u[1]) * u[3]) < 13 && Math.abs((px - u[0]) * -u[3] + (py - u[1]) * u[2]) < r + u[4] - 4)) break;
    }
    used.push([(x1 + x2) / 2 + nx * off, (y1 + y2) / 2 + ny * off, nx, ny, Math.max(len / 2, 4)]);
    h += `<path class="dim" opacity=".5" d="M${x1} ${y1}l${nx * (off + 3)} ${ny * (off + 3)}M${x2} ${y2}l${nx * (off + 3)} ${ny * (off + 3)}"/>`;
    x1 += nx * off; x2 += nx * off; y1 += ny * off; y2 += ny * off;
    h += `<path class="dim" d="M${x1} ${y1}L${x2} ${y2}" ${len > 16 ? 'marker-start="url(#ar)" marker-end="url(#ar)"' : ''}/>`;
    const steep = Math.abs(ny) < 0.5, tx = (x1 + x2) / 2 + nx * 5, ty = (y1 + y2) / 2 + ny * (steep ? 5 : 9) + 4;
    h += `<text class="lbl" x="${tx.toFixed(1)}" y="${ty.toFixed(1)}" text-anchor="${steep ? (nx > 0 ? 'start' : 'end') : 'middle'}">${esc(text)}</text>`;
  }
  const crowd = d.texts.length > 3 && d.texts[0][1].length > 2;
  for (const [p, t] of d.texts) h += crowd ? `<text class="lbl" transform="translate(${X(p[0]) + 3} ${Y(p[1]) - 6}) rotate(-60)">${esc(t)}</text>` : `<text class="lbl" x="${X(p[0]) - 6}" y="${Y(p[1]) + 4}" text-anchor="end">${esc(t)}</text>`;
  box.innerHTML = h + '</svg>';
}

/* ---------------------------------------------------------------- cable and noise */
let sT, sSeq = 0;
const nf = (v, d = 1) => (Math.abs(v) < 10 ** -d / 2 ? 0 : v).toFixed(d).replace('-', '−');
async function runStation() {
  clearTimeout(sT);
  const f = $('sForm'), o = {}, seq = ++sSeq;
  for (const el of f.elements) if (el.name) o[el.name] = el.type === 'number' ? (el.value === '' ? null : el.valueAsNumber) : el.value;
  store.set('station', o);
  o.freq_hz = (o.freq_mhz || 0) * 1e6; o.bandwidth_hz = (o.bandwidth_khz || 0) * 1e3;
  try {
    const r = await api('api/station', o);
    if (seq !== sSeq) return;
    showErr('sErr', null); renderStation(r, o);
  } catch (e) { if (seq === sSeq) showErr('sErr', e); }
}
function renderStation(r, o) {
  const k = r.link, best = Math.min(...r.chains.map((c) => c.t_sys_k));
  $('sOut').innerHTML = `<div class="tiles">${tile('Cable loss', nf(r.coax_db) + ' dB', `${r.coax}, ${r.length_m} m`)}${tile('Connectors', nf(r.connectors_db, 2) + ' dB', 'rule of thumb')}${tile('Reaches the receiver', r.delivered_pct.toFixed(0) + ' %', 'of the signal power, without amplifier')}${tile('Path loss', nf(k.two_ray_db != null ? Math.max(k.fspl_db, k.two_ray_db) : k.fspl_db, 0) + ' dB', `free space ${nf(k.fspl_db, 0)} dB`)}${k.horizon_km != null ? tile('Radio horizon', nf(k.horizon_km, 0) + ' km', 'smooth earth, no obstacles') : ''}</div>
  <div class="fit">${esc(r.advice)}</div>
  ${k.beyond_horizon ? `<div class="warn">⚠ ${o.distance_km} km is beyond the radio horizon for these heights: expect a much weaker signal than shown, or none.</div>` : ''}
  <div class="grid2">
  <div class="card wide"><h2>Where to put the amplifier</h2><div class="tw"><table><tr><th>Setup</th><th class="n">System noise figure</th><th class="n">Noise floor</th><th class="n">Lost to own noise</th>${k.received_dbm != null ? '<th class="n">Signal-to-noise</th><th class="n">Margin</th>' : ''}</tr>
  ${r.chains.map((c) => `<tr class="${c.t_sys_k === best ? 'hl' : ''}"><td>${esc(c.name)}${c.t_sys_k === best ? ' ✓' : ''}</td><td class="n">${nf(c.nf_db)} dB</td><td class="n">${nf(c.floor_dbm)} dBm</td><td class="n">${nf(c.loss_vs_ideal_db)} dB</td>${k.received_dbm != null ? `<td class="n">${nf(c.snr_db)} dB</td><td class="n">${nf(c.margin_db)} dB</td>` : ''}</tr>`).join('')}</table></div>
  <p class="muted">The noise floor is referred to the antenna terminals in ${o.bandwidth_khz} kHz. External noise: ${Math.round(r.t_ant_k)} K (${esc(o.noise)}, ITU-R P.372 median${r.noise_extrapolated ? ', extrapolated above 250 MHz' : ''}); a local interferer can be far stronger.</p></div>
  <div class="card"><h2>Path</h2><table>
  <tr><td>Free space loss</td><td class="n">${nf(k.fspl_db)} dB</td></tr>
  ${k.two_ray_db != null ? `<tr><td>Two-ray, flat ground</td><td class="n">${nf(k.two_ray_db)} dB</td></tr><tr><td>Breakpoint</td><td class="n">${k.breakpoint_km < 1 ? nf(k.breakpoint_km * 1000, 0) + ' m' : nf(k.breakpoint_km) + ' km'}</td></tr>` : ''}
  ${k.received_dbm != null ? `<tr><td>Signal at the antenna</td><td class="n">${nf(k.received_dbm)} dBm</td></tr>` : ''}</table>
  <p class="muted">Beyond the breakpoint the ground reflection makes the loss grow with the fourth power of the distance. Buildings, hills and trees are not included. The other station is taken with a 0 dBi antenna.</p></div>
  <div class="card wide"><h2>Cables <small>loss in dB per 100 m, new cable, 50 Ω unless noted</small></h2><div class="tw"><table><tr><th>Cable</th>${r.table.freqs.map((f) => `<th class="n">${+(f / 1e6).toFixed(0)} MHz</th>`).join('')}<th class="n">yours, ${r.length_m} m</th><th>Source</th></tr>
  ${r.table.rows.map((c) => `<tr class="${c.name === r.coax ? 'hl' : ''}"><td>${esc(c.name)}</td>${c.db_100m.map((x) => `<td class="n">${nf(x)}</td>`).join('')}<td class="n">${nf(c.here_db)} dB</td><td class="muted">${esc(c.source)}</td></tr>`).join('')}</table></div></div></div>`;
}
$('sForm').addEventListener('input', (e) => { if (e.target.id !== 'sAnt') { clearTimeout(sT); sT = setTimeout(runStation, 150); } });
$('sForm').addEventListener('submit', (e) => e.preventDefault());
$('sAnt').onchange = () => {
  const a = ANTS.find((x) => x.id === $('sAnt').value), f = $('sForm').elements;
  if (!a) return;
  f.freq_mhz.value = +Math.sqrt(a.lo_mhz * a.hi_mhz).toPrecision(5);
  if (a.gain_dbi != null) f.antenna_gain_dbi.value = a.gain_dbi;
  if (INFO.coax.includes(a.cable)) f.coax.value = a.cable;
  if (a.cable_m != null) f.length_m.value = a.cable_m;
  if (a.lna_gain_db != null) f.lna_gain_db.value = a.lna_gain_db;
  if (a.lna_nf_db != null) f.lna_nf_db.value = a.lna_nf_db;
  runStation();
};

/* ---------------------------------------------------------------- my antennas */
async function loadAnts() {
  const d = await api('api/antennas');
  ANTS = d.antennas; $('nAnt').textContent = ANTS.length;
  const cur = $('sAnt').value;
  $('sAnt').innerHTML = opt('', ANTS.length ? 'choose…' : 'none saved yet') + ANTS.map((a) => opt(a.id, a.name, a.id === cur)).join('');
  return d;
}
async function loadMine() {
  try {
    const [d, dev, apps] = await Promise.all([loadAnts(), api('../api/devices').catch(() => null), api('../api/apps').catch(() => [])]);
    DEVS = dev ? dev.devices : []; APPS = apps;
    renderMine(d, !dev);
  } catch (e) { toast(e.message, true); }
}
const bandOf = (a) => [a.lo_mhz * 1e6, a.hi_mhz * 1e6];

function renderMine(d, noDevs) {
  const w = [];
  if (d && d.problem) w.push(d.problem);
  if (d && !d.saved) w.push('Demo mode: the catalogue is not saved to disk.');
  if (ANTS.length) {
    const missing = APPS.filter((a) => !a.instance && INFO.app_bands[a.id]).filter((a) => { const [lo, hi] = INFO.app_bands[a.id]; return !ANTS.some((x) => x.lo_mhz * 1e6 <= lo && x.hi_mhz * 1e6 >= hi); });
    if (missing.length) w.push('No antenna covers the whole usual band of: ' + missing.map((a) => `${a.title} (${range(INFO.app_bands[a.id][0] / 1e6, INFO.app_bands[a.id][1] / 1e6)})`).join(', ') + '.');
  }
  $('mWarn').innerHTML = w.map((x) => `<div class="warn">⚠ ${esc(x)}</div>`).join('');
  $('mRx').innerHTML = DEVS.map((s) => {
    const a = ANTS.find((x) => x.id === s.antenna), lost = s.antenna && !a;
    const use = s.center_hz && a && (s.center_hz < a.lo_mhz * 1e6 || s.center_hz > a.hi_mhz * 1e6);
    const other = a && s.band && (Math.abs(s.band[0] - a.lo_mhz * 1e6) > 1e3 || Math.abs(s.band[1] - a.hi_mhz * 1e6) > 1e3);
    return `<div class="card ant ${s.present ? '' : 'gone'}"><div class="nm">${esc(s.label || s.name || s.id)} ${s.present ? '' : '<span class="tag">not connected</span>'}</div>
      <div class="sub">${esc(s.id)}${s.serial ? ', serial ' + esc(s.serial) : ''}</div>
      <label class="muted">Antenna <select data-rx="${esc(s.id)}">${opt('', 'none / not known', !s.antenna)}${lost ? opt(s.antenna, `deleted antenna (${s.antenna})`, true) : ''}${ANTS.map((x) => opt(x.id, `${x.name} (${range(x.lo_mhz, x.hi_mhz)})`, x.id === s.antenna)).join('')}</select></label>
      <div class="sub">${s.band ? 'Receives ' + range(s.band[0] / 1e6, s.band[1] / 1e6) : 'No range set: used for any frequency'}</div>
      ${other ? `<div class="sub" style="color:var(--warn)">⚠ This range differs from the one of the antenna. <button class="btn small" data-sync="${esc(s.id)}">Use the antenna's</button></div>` : ''}
      ${use ? `<div class="sub" style="color:var(--warn)">⚠ Now tuned to ${mhz(s.center_hz)} MHz, outside the range of this antenna.</div>` : ''}</div>`;
  }).join('') || `<div class="empty">${noDevs ? 'The list of receivers is not available.' : 'No receivers found.'}</div>`;
  $('mList').innerHTML = ANTS.map((a) => {
    const rx = DEVS.filter((s) => s.antenna === a.id).map((s) => s.label || s.name || s.id);
    const extra = [a.gain_dbi != null && `${a.gain_dbi} dBi`, a.polarisation, (a.cable || a.cable_m != null) && `${a.cable || 'cable'}${a.cable_m != null ? ` ${a.cable_m} m` : ''}${a.cable_loss_db != null ? ` (${a.cable_loss_db} dB)` : ''}`, a.lna_gain_db != null && `amplifier ${a.lna_gain_db} dB${a.lna_nf_db != null ? `, NF ${a.lna_nf_db} dB` : ''}`].filter(Boolean).join(' · ');
    return `<div class="card ant"><div class="nm">${esc(a.name)}</div><div class="sub">${esc(a.type || 'Antenna')} · ${esc(range(a.lo_mhz, a.hi_mhz))}</div><div class="sub">${esc(extra)}</div>
      ${rx.length ? `<div class="sub">Connected to <b>${esc(rx.join(', '))}</b></div>` : ''}${a.notes ? `<div class="notes">${esc(a.notes)}</div>` : ''}
      <div class="row"><button class="btn small" data-edit="${esc(a.id)}">Edit</button>${a.design ? `<button class="btn small" data-open="${esc(a.id)}">Open design</button>` : ''}<span class="spacer"></span><button class="btn small del" data-del="${esc(a.id)}">Delete</button></div></div>`;
  }).join('') || '<div class="empty">No antennas yet. Add the ones you own, or save one from the designer.</div>';
}
async function assign(slot, id) {
  const a = ANTS.find((x) => x.id === id);
  await api('../api/devices/' + encodeURIComponent(slot), { antenna: a ? a.id : null, band: a ? bandOf(a) : null });
}
$('mRx').addEventListener('change', async (e) => {
  const s = e.target.dataset.rx; if (!s) return;
  try { await assign(s, e.target.value); toast('Saved'); } catch (x) { toast(x.message, true); }
  loadMine();
});
$('mRx').addEventListener('click', async (e) => {
  const s = e.target.dataset.sync; if (!s) return;
  try { await assign(s, DEVS.find((x) => x.id === s).antenna); } catch (x) { toast(x.message, true); }
  loadMine();
});
$('mList').addEventListener('click', async (e) => {
  const t = e.target.dataset, a = ANTS.find((x) => x.id === (t.edit || t.open || t.del)); if (!a) return;
  if (t.edit) return editAnt(a);
  if (t.open) return openDesign(a.design);
  const rx = DEVS.filter((s) => s.antenna === a.id);
  if (!confirm(`Delete “${a.name}”?` + (rx.length ? ` It is connected to ${rx.map((s) => s.label || s.name || s.id).join(', ')}.` : ''))) return;
  try { for (const s of rx) await assign(s.id, null); await api('api/antennas/' + encodeURIComponent(a.id), undefined, 'DELETE'); } catch (x) { toast(x.message, true); }
  loadMine();
});
$('mAdd').onclick = () => editAnt(null);
$('mExport').onclick = () => { const l = document.createElement('a'); l.href = url('api/export'); l.download = 'websdr-antennas.json'; l.click(); };
$('mImport').onclick = () => $('mFile').click();
$('mFile').onchange = async () => {
  const f = $('mFile').files[0]; $('mFile').value = ''; if (!f) return;
  try {
    let d; try { d = JSON.parse(await f.text()); } catch { throw new Error('That file is not JSON.'); }
    const r = await api('api/import', d); toast(`${r.imported} antenna(s) imported`);
  } catch (e) { toast(e.message, true); }
  loadMine();
};

/* editor */
let editing = null;                                        // {id | null, design}
function editAnt(a) {
  editing = { id: a && a.id, design: a && a.design };
  $('aTitle').textContent = a && a.id ? 'Edit antenna' : 'New antenna';
  for (const el of $('aForm').elements) if (el.name) el.value = (a && a[el.name]) ?? (el.name === 'polarisation' ? 'vertical' : '');
  showErr('aErr', null); $('dlg').showModal();
}
$('aCancel').onclick = () => $('dlg').close();
$('aLoss').onclick = async () => {
  const f = $('aForm').elements, lo = f.lo_mhz.valueAsNumber, hi = f.hi_mhz.valueAsNumber;
  if (!INFO.coax.includes(f.cable.value) || !(f.cable_m.valueAsNumber >= 0) || !(lo > 0) || !(hi > 0)) return showErr('aErr', 'Choose a cable from the list, its length and the frequency range first.');
  try { const r = await api('api/station', { freq_hz: Math.sqrt(lo * hi) * 1e6, coax: f.cable.value, length_m: f.cable_m.valueAsNumber }); f.cable_loss_db.value = r.coax_db.toFixed(1); showErr('aErr', null); } catch (e) { showErr('aErr', e); }
};
$('aForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const o = { design: editing.design || null };
  for (const el of $('aForm').elements) if (el.name) o[el.name] = el.type === 'number' ? (el.value === '' ? null : el.valueAsNumber) : el.value;
  try {
    const a = await api('api/antennas' + (editing.id ? '/' + encodeURIComponent(editing.id) : ''), o, editing.id ? 'PUT' : 'POST');
    if (editing.id) for (const s of DEVS.filter((x) => x.antenna === a.id)) await assignBand(s.id, a);
    $('dlg').close(); toast(`“${a.name}” saved`); loadMine();
  } catch (x) { showErr('aErr', x); }
});
const assignBand = (slot, a) => api('../api/devices/' + encodeURIComponent(slot), { antenna: a.id, band: bandOf(a) });

function openDesign(d) {
  $('dType').value = d.type; P[d.type] = { ...d.params }; $('dFreq').value = d.freq_hz / 1e6; matchPreset(); buildParams(); showTab('design'); runDesign();
}
$('dSave').onclick = () => {
  if (!R || $('dOut').classList.contains('stale')) return toast('Wait for a valid design first.', true);
  const u = R.usable_hz || [R.freq_hz * 0.98, R.freq_hz * 1.02], circ = /circular/.test(R.polarisation), params = {};
  for (const [k, v] of Object.entries(R.params)) if (v != null && !R.auto.includes(k)) params[k] = v;
  editAnt({ name: `${R.title} ${mhz(R.freq_hz, 4)} MHz`, type: R.title, lo_mhz: +(u[0] / 1e6).toFixed(3), hi_mhz: +(u[1] / 1e6).toFixed(3), gain_dbi: +R.gain_dbi.toFixed(1),
    polarisation: circ ? (R.polarisation.startsWith('right') ? 'RHCP' : 'LHCP') : R.polarisation.startsWith('vertical') ? 'vertical' : R.polarisation.startsWith('horizontal') ? 'horizontal' : 'other',
    design: { type: R.type, freq_hz: R.freq_hz, params } });
};
$('dCopy').onclick = async () => {
  const text = `${R.title}, ${mhz(R.freq_hz, 6)} MHz\n` + R.dims.map((d) => `${d.label}: ${d.mm != null ? mm(d.mm) + ' mm' : ''}${d.text != null ? d.text : ''}${d.note ? ` (${d.note})` : ''}`).join('\n');
  try { await navigator.clipboard.writeText(text); toast('Copied'); } catch { prompt('Copy the dimensions:', text); }
};

/* ---------------------------------------------------------------- start */
function matchPreset() {                                   // the narrowest preset that contains the frequency
  const f = $('dFreq').valueAsNumber * 1e6;
  const c = INFO.presets.filter((p) => f >= p.lo_hz && f <= p.hi_hz).sort((a, b) => (a.hi_hz - a.lo_hz) - (b.hi_hz - b.lo_hz))[0];
  $('dPreset').value = c ? c.id : '';
}
$('dType').onchange = () => { buildParams(); runDesign(); };
$('dPreset').onchange = () => { const p = INFO.presets.find((x) => x.id === $('dPreset').value); if (p) $('dFreq').value = p.freq_hz / 1e6; runDesign(); };
$('dFreq').oninput = () => { matchPreset(); later(); };
$('dParams').addEventListener('input', (e) => { if (e.target.dataset.p) { readParam(e.target); relevant(); later(); } });
$('dTune').onclick = () => runDesign(true);
$('dReset').onclick = () => { P[$('dType').value] = {}; buildParams(); runDesign(); };
$('dForm').addEventListener('submit', (e) => { e.preventDefault(); runDesign(); });
$('dZ0').onchange = () => { store.set('z0', $('dZ0').value); if (R) renderDesign(); };

(async () => {
  try { INFO = await api('api/info'); } catch (e) { $('dOut').innerHTML = `<div class="err">${esc(e.message)}</div>`; return; }
  $('dType').innerHTML = INFO.types.map((t) => opt(t.id, t.title + (t.method === 'estimate' ? ' (estimate)' : ''))).join('');
  $('dPreset').innerHTML = opt('', 'other frequency') + INFO.presets.map((p) => opt(p.id, p.title)).join('');
  $('sCoax').innerHTML = INFO.coax.map((c) => opt(c, c, c === 'RG-58')).join(''); $('coaxList').innerHTML = INFO.coax.map((c) => opt(c, c)).join('');
  $('sConn').innerHTML = INFO.connectors.map((c) => opt(c, c, c === 'SMA')).join('');
  $('sNoise').innerHTML = INFO.noise.map((c) => opt(c, c, c === 'residential')).join('');
  $('aPol').innerHTML = INFO.polarisations.map((c) => opt(c, c)).join('');
  for (const [k, [a, b]] of Object.entries(INFO.limits)) { const el = $('aForm').elements[k]; el.min = a; el.max = b; }
  const s = store.get('design') || {}, st = store.get('station') || {}, q = Number(QUERY.get('freq'));
  if (s.params && typeof s.params === 'object') Object.assign(P, s.params);
  $('dType').value = typeOf(QUERY.get('type')) ? QUERY.get('type') : typeOf(s.type) ? s.type : 'dipole';
  const given = q >= 1e6 && q <= 6e9;
  $('dFreq').value = given ? q / 1e6 : s.mhz > 0 ? s.mhz : 137.5;
  $('dZ0').value = store.get('z0') === '75' ? '75' : '50';
  for (const el of $('sForm').elements) if (el.name && st[el.name] != null) el.value = st[el.name];
  if (given) $('sForm').elements.freq_mhz.value = q / 1e6;
  matchPreset(); buildParams(); runDesign();
  loadAnts().catch((e) => toast(e.message, true));
  const tab = QUERY.get('tab') || (given ? 'design' : store.get('tab'));
  showTab(['design', 'test', 'station', 'mine'].includes(tab) ? tab : 'design');
})();
