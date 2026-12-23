'use strict';
/* WebSDR · LoRa — Debug panel (LoRaWAN / Meshtastic layered decode, keys, auto-try, presets). Vanilla JS.
   Keys are kept in localStorage (key 'lora-debug-keys') and sent to the local server only; the server keeps them in memory. */
(() => {
const $ = id => document.getElementById(id);
const esc = s => String(s == null ? '' : s).replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
const send = o => window.loraSend && window.loraSend(o);
const TOKEN = new URLSearchParams(location.search).get('token');
const tq = TOKEN ? '?token=' + encodeURIComponent(TOKEN) : '';
const LS = 'lora-debug-keys';
const D = {pk: new Map(), order: [], sel: null, detail: null, presets: null, keys: loadKeys(), mesh: null, view: {stages: false}, filt: {}};
const DEMO = {devaddr: '26011BEF', nwk: '000102030405060708090a0b0c0d0e0f', app: '101112131415161718191a1b1c1d1e1f'};

function loadKeys() {
  try { const k = JSON.parse(localStorage.getItem(LS)); if (k) return Object.assign({lorawan: [], app_keys: [], mesh: []}, k); } catch (e) {}
  return {lorawan: [], app_keys: [], mesh: []};
}
const hex2 = n => n.toString(16).toUpperCase().padStart(2, '0');
const fmtT = t => new Date(t * 1000).toLocaleTimeString('en-GB');
const badge = s => s === 'ok' ? '<span class="badge ok">MIC OK</span>' : s === 'bad' ? '<span class="badge bad">MIC bad</span>' : '<span class="badge unk">MIC unknown (no key)</span>';

/* ---------- messages from lora.js ---------- */
window.addEventListener('lora-msg', ev => {
  const m = ev.detail;
  switch (m.type) {
    case 'packet': addPk(m); break;
    case 'debug_list': m.packets.forEach(p => addPk(p, true)); renderList(); break;
    case 'debug_update': m.items.forEach(i => { const p = D.pk.get(i.id); if (p) p.debug = i.debug; });
      if (m.keys) $('kStatus').textContent = 'Server: ' + m.keys.sessions.length + ' session(s), ' + m.keys.app_keys + ' AppKey(s), mesh channels: ' + (m.keys.mesh_channels.join(', ') || 'default only');
      renderList(); if (D.sel) send({type: 'debug_get', id: D.sel, ignore_crc: $('fIgnore').checked}); break;
    case 'debug_detail': if (m.id === D.sel) { D.detail = m.debug; renderDetail(); } break;
    case 'debug_decode': onDecode(m); break;
    case 'debug_autotry': onTry(m); break;
    case 'mesh': D.mesh = m; renderMesh(); break;
    case 'cleared': D.pk.clear(); D.order = []; D.sel = null; D.detail = null; renderList(); renderDetail(); break;
    case 'state': onState(m); break;
  }
});
function addPk(p, quiet) {
  if (!D.pk.has(p.id)) D.order.push(p.id);
  D.pk.set(p.id, p);
  while (D.order.length > 500) D.pk.delete(D.order.shift());
  if (!quiet) renderList();
}
function onState(m) {
  if (m.phy) {
    $('oInv').checked = !!m.phy.iq_inverted;
    $('oLdro').value = m.phy.ldro == null ? 'auto' : m.phy.ldro ? 'on' : 'off';
    $('oImp').checked = !!m.phy.implicit;
    if (m.phy.implicit) { $('oLen').value = m.phy.implicit.length; $('oCr').value = m.phy.implicit.cr; $('oCrc').checked = m.phy.implicit.crc; }
  }
  if (m.keys && !D.keysSent) { D.keysSent = true; if (D.keys.lorawan.length || D.keys.app_keys.length || D.keys.mesh.length) pushKeys(); }
  if (m.channel) { D.ch = m.channel; $('oSync').value = m.channel.sync_word == null ? '' : String(m.channel.sync_word); }
  renderPlanHint();
}

/* ---------- tabs ---------- */
document.querySelectorAll('#dbgTabs button').forEach(b => b.onclick = () => {
  document.querySelectorAll('#dbgTabs button').forEach(x => x.classList.toggle('on', x === b));
  document.querySelectorAll('.dbg .pane').forEach(p => p.classList.toggle('on', p.id === 'pane-' + b.dataset.p));
  if (b.dataset.p === 'mesh') send({type: 'mesh_get'});
});

/* ---------- packet list ---------- */
function netOf(p) { return (p.debug && p.debug.network) || 'unknown'; }
function passes(p) {
  const f = D.filt, d = p.debug || {}, dec = p.decoded || {};
  if (f.net && f.net !== 'all' && netOf(p) !== f.net) return false;
  if (f.crc && dec.crc_ok !== true) return false;
  if (f.addr) {
    const a = ((d.lorawan && d.lorawan.devaddr) || '').toUpperCase();
    if (!a.includes(f.addr.toUpperCase().replace(/^0X/, ''))) return false;
  }
  if (f.node) {
    const h = d.meshtastic && d.meshtastic.header;
    const q = f.node.toLowerCase().replace(/^!/, '');
    if (!h || !(h.sender_str.includes(q) || h.dest_str.includes(q))) return false;
  }
  return true;
}
function rowStatus(p) {
  const d = p.debug || {};
  if (d.lorawan) return badge(d.lorawan.mic_status);
  if (d.meshtastic) return d.meshtastic.decrypted ? '<span class="badge ok">decrypted</span>' : '<span class="badge unk">encrypted</span>';
  return '';
}
function renderList() {
  const body = $('dbgBody'); let n = 0, html = '';
  for (let i = D.order.length - 1; i >= 0 && n < 300; i--) {
    const p = D.pk.get(D.order[i]); if (!p || !passes(p)) continue; n++;
    const dec = p.decoded || {}, d = p.debug || {};
    const crc = !dec.header_ok ? '<span class="dim">—</span>' : dec.crc_ok === true ? '<span class="ok">✓</span>' : dec.crc_ok === false ? '<span class="bad">✗</span>' : '<span class="dim">–</span>';
    html += `<tr data-id="${p.id}" class="${p.id === D.sel ? 'sel' : ''}"><td>${fmtT(p.t)}</td><td>${esc(d.sync ? d.sync.network : '?')}/${esc(netOf(p))}</td><td>SF${p.sf}</td><td>${crc}</td><td>${rowStatus(p)}</td><td class="ct">${esc(d.summary || (dec.payload_ascii || ''))}</td></tr>`;
  }
  body.innerHTML = html;
  $('dbgCount').textContent = n + ' shown / ' + D.order.length;
}
$('dbgBody').addEventListener('click', e => { const tr = e.target.closest('tr'); if (tr) select(+tr.dataset.id); });
function select(id) {
  D.sel = id; D.detail = null; $('tryOut').innerHTML = ''; $('decOut').innerHTML = '';
  send({type: 'debug_get', id, ignore_crc: $('fIgnore').checked});
  const p = D.pk.get(id);
  if (p) { $('dLen').value = p.decoded && p.decoded.length || 20; $('dSf').value = p.sf; }
  renderList(); renderDetail();
}
window.addEventListener('lora-select', e => select(e.detail.id));
['fNet', 'fAddr', 'fNode', 'fCrc'].forEach(id => $(id).addEventListener('input', () => {
  D.filt = {net: $('fNet').value, addr: $('fAddr').value.trim(), node: $('fNode').value.trim(), crc: $('fCrc').checked}; renderList();
}));
$('fIgnore').onchange = () => D.sel && send({type: 'debug_get', id: D.sel, ignore_crc: $('fIgnore').checked});
$('dbgClear').onclick = () => send({type: 'clear'});
$('dbgExportAll').href = 'api/debug/export.json' + tq;

/* ---------- detail ---------- */
const fld = (k, v) => `<b>${esc(k)}</b><span>${v}</span>`;
const sub = t => `<div class="sub">${esc(t)}</div>`;
const yn = v => v === true ? 'yes' : v === false ? 'no' : '—';
const fx = (v, d = 1) => v == null ? '—' : (+v).toFixed(d);
function objRows(o, skip = []) {
  let h = '';
  for (const [k, v] of Object.entries(o || {})) {
    if (skip.includes(k) || k === '_unknown') continue;
    if (v && typeof v === 'object' && !Array.isArray(v)) h += sub(k) + objRows(v, skip);
    else h += fld(k, esc(Array.isArray(v) ? JSON.stringify(v) : v));
  }
  return h;
}
function hexView(hex, fields) {
  const n = hex.length / 2; if (!n) return '<span class="dim">no payload</span>';
  const cls = new Array(n).fill('none'), names = new Array(n).fill('');
  (fields || []).forEach(f => { for (let i = f.start; i < Math.min(f.end, n); i++) { cls[i] = f.cls; names[i] = f.name; } });
  let h = '';
  for (let i = 0; i < n; i++) h += `<i class="c-${cls[i]}" title="${esc(names[i])} [${i}]">${hex.substr(2 * i, 2)}</i>`;
  const names2 = [...new Set((fields || []).map(f => f.name))];
  const leg = (fields || []).length ? '<div class="legend">' + (fields || []).map(f => `<i class="c-${f.cls}">${esc(f.name)}</i>`).join('') + '</div>' : '';
  return `<div class="hex">${h}</div>${leg}`;
}
function renderDetail() {
  const el = $('dbgDet'), p = D.pk.get(D.sel);
  if (!p) { el.innerHTML = '<span class="muted">Select a packet.</span>'; return; }
  const d = D.detail || p.debug || {}, ph = d.phy || {}, dec = p.decoded || {};
  const layers = (d.layers || ['PHY']).map(l => `<span class="on">${esc(l)}</span>`).join('');
  let h = `<div class="layers">${layers}</div>`;
  h += '<div class="fld">' + sub('PHY') +
    fld('Frequency / BW / SF', `${(p.freq_hz / 1e6).toFixed(4)} MHz · ${p.bw / 1000} kHz · SF${p.sf}`) +
    fld('SNR / RSSI', `${fx(ph.snr_db)} dB / ${fx(ph.rssi_dbfs)} dBFS`) +
    fld('CFO', `${fx(ph.cfo_hz, 0)} Hz` + (ph.cfo_ppm != null ? ` (${fx(ph.cfo_ppm)} ppm)` : '')) +
    fld('Timing offset (STO)', ph.sto_bins == null ? '—' : `${fx(ph.sto_bins, 2)} bins (${fx(ph.sto_us, 1)} µs)`) +
    fld('Sampling clock offset', ph.sfo_ppm == null ? '—' : `${fx(ph.sfo_ppm, 1)} ppm`) +
    fld('Preamble up-chirps', ph.preamble_upchirps) +
    fld('Sync word', ph.sync ? `${ph.sync.sync_word == null ? '?' : '0x' + hex2(ph.sync.sync_word)} → ${esc(ph.sync.label)}` + (ph.sync.symbols ? ` (symbols ${ph.sync.symbols.join(', ')})` : '') : '—') +
    fld('Header checksum', ph.header_checksum_ok == null ? 'implicit / n.a.' : ph.header_checksum_ok ? '<span class="ok">OK</span>' : '<span class="bad">FAILED</span>') +
    fld('Length / CR / CRC', dec.header_ok ? `${dec.length} B · 4/${dec.cr + 4} · CRC ${dec.crc_present ? 'present' : 'absent'} · LDRO ${yn(dec.ldro)}` : '<span class="bad">invalid header</span>') +
    fld('CRC', dec.crc_ok === true ? `<span class="ok">OK</span> (0x${(dec.crc_rx || 0).toString(16)})` : dec.crc_ok === false ? `<span class="bad">bad</span> rx 0x${(dec.crc_rx || 0).toString(16)} calc 0x${(dec.crc_calc || 0).toString(16)}` : '—') +
    fld('Hamming', `${dec.corrected || 0} corrected, ${dec.uncorrectable || 0} uncorrectable`) +
    fld('Symbols', `${ph.n_symbols}` + (ph.n_symbols_expected ? ` of ${ph.n_symbols_expected} expected` : '') + (ph.truncated ? ' <span class="bad">truncated</span>' : '')) + '</div>';
  if (ph.symbol_hints && ph.symbol_hints.length)
    h += '<h4>Symbol-error hints</h4><div class="note">' + ph.symbol_hints.slice(0, 12).map(x => `#${x.index} (=${x.value}): ${esc(x.hints.join('; '))}`).join('<br>') + (ph.symbol_hints.length > 12 ? `<br>… ${ph.symbol_hints.length - 12} more` : '') + '</div>';
  if (d.note) h += `<div class="note">${esc(d.note)}</div>`;
  if (d.lorawan) h += lorawanHtml(d.lorawan, d);
  else if (d.meshtastic) h += meshHtml(d.meshtastic);
  else if (d.meshtastic_probe) h += `<div class="note">Meshtastic probe: ${esc(d.meshtastic_probe.status)}</div>`;
  h += '<h4>Bytes</h4>' + hexView(d.payload_hex || '', d.fields);
  h += symbolsHtml(p, d);
  h += `<h4>Export</h4><div class="frow"><a class="btn small" href="api/packets/${p.id}/export.json${tq}" download>JSON</a>
    <a class="btn small" href="api/packets/${p.id}/payload.hex${tq}" download="packet-${p.id}.hex">raw hex</a>
    <a class="btn small" href="api/packets/${p.id}/iq.cu8${tq}" download>IQ (cu8, channel rate)</a></div>`;
  el.innerHTML = h;
  const sb = $('stageBtn'); if (sb) sb.onclick = () => { D.view.stages = !D.view.stages; renderDetail(); };
}
function lorawanHtml(l, d) {
  let h = '<div class="fld">' + sub('LoRaWAN MAC') + fld('MType / Major', `${esc(l.mtype)} · v${l.major}`) +
    fld('Direction', l.uplink ? 'uplink' : 'downlink') + fld('MIC', badge(l.mic_status) + (l.mic_status === 'bad' && l.mic_expected ? ` expected ${l.mic_expected}, got ${l.mic}` : ` ${l.mic || ''}`));
  if (l.devaddr) {
    const i = l.devaddr_info || {};
    h += fld('DevAddr', `<b style="color:var(--text)">${l.devaddr}</b> · type ${i.type} (prefix ${i.prefix}) · NwkID ${i.nwk_id} · NetID ${i.net_id}${l.net_name ? ' (' + esc(l.net_name) + ')' : ''}`);
  }
  if (l.fctrl) h += fld('FCtrl', `ADR ${yn(l.fctrl.adr)} · ACK ${yn(l.fctrl.ack)} · ` + (l.uplink ? `ADRACKReq ${yn(l.fctrl.adr_ack_req)} · ClassB ${yn(l.fctrl.class_b)}` : `FPending ${yn(l.fctrl.fpending)}`) + ` · FOptsLen ${l.fctrl.fopts_len}`);
  if (l.fcnt16 != null) {
    const t = l.fcnt_track || {}, fl = [t.duplicate && 'duplicate', t.reset && 'RESET', t.rollover && 'rollover', t.gap > 0 && ('gap ' + t.gap)].filter(Boolean);
    h += fld('FCnt', `${l.fcnt16} (16-bit) → ${l.fcnt32} (32-bit, ${esc(l.fcnt_source)})` + (fl.length ? ' <span class="badge unk">' + fl.join(', ') + '</span>' : ''));
    h += fld('FPort / confirmed', `${l.fport == null ? '—' : l.fport} · ${l.confirmed ? 'confirmed' : 'unconfirmed'}`);
  }
  if (l.join_eui) h += fld('JoinEUI / DevEUI', `${l.join_eui} / ${l.dev_eui}`) + fld('DevNonce', l.dev_nonce);
  if (l.join_accept) h += sub('Join-accept (decrypted)') + objRows(l.join_accept) + fld('Session keys', l.session_keys_derived ? 'derived and stored (server memory)' : esc(l.note || 'not derived'));
  if (l.fopts_commands) h += sub('FOpts MAC commands') + macHtml(l.fopts_commands);
  if (l.mac_commands) h += sub('FPort 0 MAC commands') + macHtml(l.mac_commands);
  if (l.frm_payload_hex) {
    h += sub('FRMPayload') + fld('Encrypted', l.frm_payload_hex);
    if (l.frm_payload_plain_hex != null) h += fld('Decrypted', `${l.frm_payload_plain_hex}<br>"${esc(l.frm_payload_ascii)}"`);
    else h += fld('Decrypted', '<span class="dim">need ' + (l.mic_status === 'bad' ? 'correct keys' : 'AppSKey') + '</span>');
  }
  if (l.plans && l.plans.length) h += sub('Regional plan') + l.plans.slice(0, 3).map(p => fld(p.name, `${p.channel ? esc(p.channel.kind) + (p.channel.index != null ? ' #' + p.channel.index : '') + (p.channel.sub_band ? ' (sub-band ' + p.channel.sub_band + ')' : '') : 'off the default channels'}${p.data_rate != null ? ' · DR' + p.data_rate : ''}`)).join('');
  return h + '</div>';
}
function macHtml(cmds) {
  return cmds.map(c => fld(`0x${hex2(c.cid)} ${c.name}`, c.fields ? esc(JSON.stringify(c.fields)) : `<span class="dim">${esc(c.raw || '(no payload)')}${c.truncated ? ' truncated' : ''}${c.unknown ? ' unknown' : ''}</span>`)).join('');
}
function meshHtml(m) {
  const h = m.header; let o = '<div class="fld">' + sub('Meshtastic header') +
    fld('From → To', `${h.sender_str} → ${h.dest_str}`) + fld('Packet ID', `${h.packet_id} (0x${h.packet_id.toString(16)})`) +
    fld('Flags', `hop_limit ${h.hop_limit} · hop_start ${h.hop_start}` + (h.hops_away != null ? ` (${h.hops_away} hop${h.hops_away === 1 ? '' : 's'} away)` : '') + ` · want_ack ${yn(h.want_ack)} · via_mqtt ${yn(h.via_mqtt)}`) +
    fld('Channel hash', '0x' + hex2(h.channel_hash)) + fld('next_hop / relay', `0x${hex2(h.next_hop)} / 0x${hex2(h.relay_node)} <span class="dim">(newer firmware; 0 on older)</span>`) +
    fld('Decryption', m.decrypted ? `<span class="ok">${esc(m.status)}</span>` : `<span class="bad">${esc(m.status)}</span>`);
  if (m.data) {
    const x = m.data; o += sub('Data protobuf') + fld('portnum', `${x.portnum} ${esc(x.portnum_name)}`) +
      fld('want_response / dest / source', `${yn(x.want_response)} / ${x.dest != null ? '!' + x.dest.toString(16).padStart(8, '0') : '—'} / ${x.source != null ? '!' + x.source.toString(16).padStart(8, '0') : '—'}`) +
      (x.request_id != null ? fld('request_id', x.request_id) : '') + (x.reply_id != null ? fld('reply_id', x.reply_id) : '') + (x.emoji != null ? fld('emoji', x.emoji) : '');
    o += sub('Payload') + (x.decoded.fields ? fieldTree(x.decoded.fields) + (x.decoded.note ? fld('note', esc(x.decoded.note)) : '') : objRows(x.decoded, ['latitude_i', 'longitude_i']));
    if (x.decoded._unknown) o += sub('Unknown fields') + fieldTree(x.decoded._unknown);
  }
  return o + '</div>';
}
function fieldTree(f, d = 0) {
  return f.map(x => fld('  '.repeat(d) + 'field ' + x.field + ' (' + x.wire + ')', x.text != null ? '"' + esc(x.text) + '"' : x.fields ? '' : esc(x.value != null ? x.value : x.hex)) + (x.fields ? fieldTree(x.fields, d + 1) : '')).join('');
}
function symbolsHtml(p, d) {
  const hints = new Map(((d.phy || {}).symbol_hints || []).map(h => [h.index, h]));
  let h = `<h4>Symbols <button class="btn small" id="stageBtn">${D.view.stages ? 'hide' : 'show'} Gray / Hamming / whitening stages</button></h4><div class="syms">`;
  (p.symbols || []).forEach((s, i) => { const k = hints.get(i); h += `<span class="${k ? (k.hints.some(x => /Hamming/.test(x)) ? 'e' : 'w') : ''}" title="${k ? esc(k.hints.join('; ')) : 'raw value'}">${s}</span>`; });
  h += '</div>';
  if (D.view.stages && d.stages) {
    h += '<h4>Stages (per block of symbols)</h4>' + d.stages.blocks.map(b =>
      `<div class="blk"><b>${b.kind} block ${b.index}</b> · CR 4/${b.cr + 4}${b.reduced_rate ? ' · reduced rate' : ''}<br>raw: ${b.symbols.join(' ')}<br>Gray(-1${b.reduced_rate ? ',/4' : ''}): ${b.gray.join(' ')}<br>codewords: ${b.codewords.join(' ')}<br>nibbles: ${b.nibbles.map((n, i) => n.toString(16) + (b.status[i] === 1 ? '*' : b.status[i] === 2 ? '!' : '')).join(' ')}</div>`).join('');
    const dc = (p.decoded || {});
    h += `<div class="note">* corrected, ! uncorrectable. Payload bytes are the nibbles low-first, then XORed with the whitening sequence${dc.payload_hex ? '; result: ' + dc.payload_hex : ''}.</div>`;
  }
  return h;
}

/* ---------- decode with other settings / auto-try ---------- */
$('dDecode').onclick = () => {
  if (!D.sel) return;
  const o = {type: 'debug_decode', id: D.sel, explicit: $('dHdr').value === 'explicit', length: +$('dLen').value, cr: +$('dCr').value, crc: $('dCrcOn').checked,
    ldro: $('dLdro').value === 'auto' ? null : $('dLdro').value === 'on', inverted: $('dInv').checked, ignore_crc: $('fIgnore').checked};
  const sf = +$('dSf').value; const p = D.pk.get(D.sel); if (sf && p && sf !== p.sf) o.sf = sf;
  $('decOut').innerHTML = '<span class="muted">working…</span>'; send(o);
};
function onDecode(m) {
  if (m.id !== D.sel) return;
  if (m.error) { $('decOut').innerHTML = `<span class="bad">${esc(m.error)}</span>`; return; }
  const d = m.decoded;
  let h = `<div class="note">${d.header_ok ? `header ok · ${d.length} B · CRC ${d.crc_ok === true ? '<span class="ok">OK</span>' : d.crc_ok === false ? '<span class="bad">bad</span>' : 'n.a.'}` : '<span class="bad">header invalid</span>'}</div>`;
  if (d.payload_hex) h += `<div class="hex" style="gap:0 6px">${esc(d.payload_hex)}</div><div class="note">"${esc(d.payload_ascii)}"</div>`;
  if (m.debug && m.debug.network !== 'unknown') h += `<div class="note">→ ${esc(m.debug.summary || m.debug.network)}${m.debug.lorawan ? ' · ' + badge(m.debug.lorawan.mic_status) : ''}</div>`;
  $('decOut').innerHTML = h;
}
$('dTry').onclick = () => { if (!D.sel) return; $('tryOut').innerHTML = '<span class="muted">sweeping…</span>'; send({type: 'debug_autotry', id: D.sel, iq: $('dTryIq').checked}); };
function onTry(m) {
  if (m.id !== D.sel) return;
  if (!m.results.length) { $('tryOut').innerHTML = '<span class="bad">No combination decodes (no valid header).</span>'; return; }
  const ok = m.results.filter(r => r.valid_crc);
  $('tryOut').innerHTML = `<div class="note">${ok.length ? `<span class="ok">${ok.length} combination(s) with valid CRC</span>` : '<span class="bad">no combination gives a valid CRC</span>'}</div>` +
    '<table class="try"><thead><tr><th>Settings</th><th>CRC</th><th>Len</th><th>Payload</th></tr></thead><tbody>' + m.results.map(r =>
      `<tr><td>${esc(r.label)}${r.default ? ' <span class="dim">(current)</span>' : ''}</td><td class="${r.valid_crc ? 'v' : ''}">${r.valid_crc ? '✓' : r.decoded.crc_ok === false ? '✗' : '–'}</td><td>${r.decoded.length}</td><td class="ct">${esc((r.decoded.payload_hex || '').slice(0, 48))}</td></tr>`).join('') + '</tbody></table>';
}

/* ---------- keys ---------- */
function keyRow(cls, vals, ph, rm) {
  const d = document.createElement('div'); d.className = 'keyrow ' + cls;
  d.innerHTML = vals.map((v, i) => `<input type="text" spellcheck="false" placeholder="${ph[i]}" value="${esc(v)}">`).join('') + '<button class="btn small" title="Remove">✕</button>';
  d.querySelector('button').onclick = () => d.remove();
  return d;
}
function renderKeys() {
  const L = $('kLw'), A = $('kApp'), M = $('kMesh'); L.innerHTML = A.innerHTML = M.innerHTML = '';
  D.keys.lorawan.forEach(s => L.append(keyRow('', [s.devaddr, s.nwk_skey || '', s.app_skey || ''], ['DevAddr hex', 'NwkSKey (32 hex)', 'AppSKey (32 hex)'])));
  D.keys.app_keys.forEach(s => A.append(keyRow('app', [s.label || '', s.key], ['label', 'AppKey (32 hex)'])));
  D.keys.mesh.forEach(s => M.append(keyRow('mesh', [s.name, s.psk], ['channel name', 'PSK base64 or hex (AQ== = default)'])));
}
function collectKeys() {
  const rows = id => [...$(id).children].map(r => [...r.querySelectorAll('input')].map(i => i.value.trim()));
  D.keys = {lorawan: rows('kLw').filter(r => r[0]).map(r => ({devaddr: r[0], nwk_skey: r[1], app_skey: r[2]})),
    app_keys: rows('kApp').filter(r => r[1]).map(r => ({label: r[0], key: r[1]})), mesh: rows('kMesh').filter(r => r[0] || r[1]).map(r => ({name: r[0], psk: r[1]}))};
}
function pushKeys() { send(Object.assign({type: 'debug_keys'}, D.keys)); }
$('kSave').onclick = () => { collectKeys(); try { localStorage.setItem(LS, JSON.stringify(D.keys)); } catch (e) {} $('kStatus').textContent = 'Saving…'; pushKeys(); };
$('kAddLw').onclick = () => $('kLw').append(keyRow('', ['', '', ''], ['DevAddr hex', 'NwkSKey (32 hex)', 'AppSKey (32 hex)']));
$('kAddApp').onclick = () => $('kApp').append(keyRow('app', ['', ''], ['label', 'AppKey (32 hex)']));
$('kAddMesh').onclick = () => $('kMesh').append(keyRow('mesh', ['', ''], ['channel name', 'PSK base64 or hex (AQ== = default)']));
$('kDemo').onclick = () => { collectKeys(); D.keys.lorawan.push({devaddr: DEMO.devaddr, nwk_skey: DEMO.nwk, app_skey: DEMO.app}); renderKeys(); };
$('kClear').onclick = () => { D.keys = {lorawan: [], app_keys: [], mesh: []}; try { localStorage.removeItem(LS); } catch (e) {} renderKeys(); pushKeys(); };

/* ---------- mesh view ---------- */
function renderMesh() {
  const m = D.mesh; if (!m) return;
  $('mBody').innerHTML = m.nodes.map(n => `<tr><td>${esc(n.id)}</td><td>${esc(n.long_name || '')} ${n.short_name ? '<span class="dim">(' + esc(n.short_name) + ')</span>' : ''}</td><td>${esc(n.hw || '')}</td><td>${n.age_s}s</td><td>${n.hops_away == null ? '—' : n.hops_away}</td><td>${n.packets}</td><td>${n.pkts_per_min}</td><td>${n.snr_db != null ? n.snr_db.toFixed(1) : '—'}</td><td>${n.lat != null ? n.lat.toFixed(4) + ', ' + n.lon.toFixed(4) : ''}</td><td>${n.battery != null ? n.battery + '%' : ''}</td><td>${esc(n.last_port || '')}</td></tr>`).join('');
  $('mText').innerHTML = m.texts.slice().reverse().map(t => `<div><span class="dim">${fmtT(t.t)}</span> <b>${esc(t.from)}</b> → ${esc(t.to)}: ${esc(t.text)}</div>`).join('') || '<span class="muted">No text messages yet.</span>';
}
$('mReset').onclick = () => send({type: 'mesh_reset'});

/* ---------- receiver: presets, plans, PHY options ---------- */
function fillPresets() {
  fetch('api/debug/presets' + tq).then(r => r.json()).then(p => {
    D.presets = p;
    $('mRegion').innerHTML = Object.keys(p.meshtastic.regions).map(r => `<option>${r}</option>`).join('');
    $('mPreset').innerHTML = Object.keys(p.meshtastic.presets).map(r => `<option>${r}</option>`).join('');
    $('mRegion').value = 'EU_868'; $('mPreset').value = 'LongFast';
    $('lPlan').innerHTML = Object.entries(p.lorawan.plans).map(([k, v]) => `<option value="${k}">${esc(v.name)}</option>`).join('');
    fillLwChannels(); updMesh();
  }).catch(() => {});
}
function updMesh() {
  const p = D.presets; if (!p) return;
  const pr = p.meshtastic.presets[$('mPreset').value], r = p.meshtastic.regions[$('mRegion').value], f = r.default[$('mPreset').value];
  $('mSlot').max = f.num_slots; $('mSlot').value = f.slot;
  $('mInfo').textContent = `SF${pr.sf} · ${pr.bw / 1000} kHz · CR 4/${pr.cr} · sync 0x2B · preamble 16 · ${f.freq_hz / 1e6} MHz (slot ${f.slot}/${f.num_slots})` + (pr.note ? ' · ' + pr.note : '');
}
$('mRegion').onchange = $('mPreset').onchange = updMesh;
$('mSlot').onchange = () => {
  const p = D.presets, reg = p.meshtastic.regions[$('mRegion').value], pr = p.meshtastic.presets[$('mPreset').value];
  const slot = +$('mSlot').value, f = (reg.start_mhz + pr.bw / 2e6 + (slot - 1) * pr.bw / 1e6) * 1e6;
  $('mInfo').textContent = `slot ${slot}: ${(f / 1e6).toFixed(3)} MHz`; $('mSlot').dataset.f = f;
};
$('mApply').onclick = () => {
  const p = D.presets; if (!p) return;
  const pr = p.meshtastic.presets[$('mPreset').value], reg = p.meshtastic.regions[$('mRegion').value];
  const slot = +$('mSlot').value, f = Math.round((reg.start_mhz + pr.bw / 2e6 + (slot - 1) * pr.bw / 1e6) * 1e6);
  if (![125000, 250000, 500000].includes(pr.bw)) { $('mInfo').textContent = 'This preset uses ' + pr.bw / 1000 + ' kHz which the receiver does not support.'; return; }
  send({type: 'channel', freq_hz: f, bw: pr.bw}); send({type: 'sf', sf: pr.sf}); send({type: 'sync', sync_word: 0x2B});
  $('mInfo').textContent = `Receiver set to ${(f / 1e6).toFixed(3)} MHz, SF${pr.sf}, ${pr.bw / 1000} kHz, sync 0x2B`;
};
function fillLwChannels() {
  const p = D.presets && D.presets.lorawan.plans[$('lPlan').value]; if (!p) return;
  const opts = [];
  (p.default_up || []).forEach((f, i) => opts.push([f, 'default uplink ' + i + ' · ' + (f / 1e6).toFixed(4)]));
  (p.channels || []).forEach((f, i) => opts.push([f, 'channel · ' + (f / 1e6).toFixed(4)]));
  if (p.rx2) opts.push([p.rx2[0], 'RX2 · ' + (p.rx2[0] / 1e6).toFixed(4)]);
  if (p.up125) for (let i = 0; i < 64; i++) opts.push([p.up125[0] + i * p.up125[1], `UL ch ${i} (sub-band ${(i >> 3) + 1}) · ${((p.up125[0] + i * p.up125[1]) / 1e6).toFixed(1)}`]);
  if (p.down500) for (let i = 0; i < 8; i++) opts.push([p.down500[0] + i * p.down500[1], `DL ch ${i} (500k) · ${((p.down500[0] + i * p.down500[1]) / 1e6).toFixed(1)}`]);
  $('lCh').innerHTML = opts.map(o => `<option value="${Math.round(o[0])}">${esc(o[1])}</option>`).join('');
  $('lDr').innerHTML = Object.entries(p.dr).map(([d, x]) => `<option value="${d}" data-sf="${x[0]}" data-bw="${x[1]}">DR${d} · SF${x[0]}/${x[1]}</option>`).join('');
}
$('lPlan').onchange = fillLwChannels;
$('lApply').onclick = () => {
  const o = $('lDr').selectedOptions[0]; if (!o) return;
  send({type: 'channel', freq_hz: +$('lCh').value, bw: +o.dataset.bw * 1000}); send({type: 'sf', sf: +o.dataset.sf}); send({type: 'sync', sync_word: 0x34});
};
$('oSync').onchange = () => send({type: 'sync', sync_word: $('oSync').value === '' ? null : +$('oSync').value});
const sendPhy = () => send({type: 'phy_options', iq_inverted: $('oInv').checked, ldro: $('oLdro').value === 'auto' ? null : $('oLdro').value === 'on',
  implicit: $('oImp').checked ? {length: +$('oLen').value, cr: +$('oCr').value, crc: $('oCrc').checked} : null});
['oInv', 'oLdro', 'oImp', 'oLen', 'oCr', 'oCrc'].forEach(id => $(id).onchange = sendPhy);
function renderPlanHint() {
  const c = D.ch; if (!c || !D.presets) return;
  const f = c.freq_hz; let h = '';
  for (const [k, v] of Object.entries(D.presets.lorawan.plans)) {
    const lo = (v.default_up || []).concat(v.channels || [], v.rx2 ? [v.rx2[0]] : []);
    if (lo.some(x => Math.abs(x - f) < 5e3)) h += `LoRaWAN ${v.name} channel. `;
  }
  for (const [r, v] of Object.entries(D.presets.meshtastic.regions)) for (const [n, x] of Object.entries(v.default)) if (Math.abs(x.freq_hz - f) < 5e3 && x.bw === c.bw) h += `Meshtastic ${r}/${n} default slot. `;
  $('planHint').textContent = h ? 'Current channel matches: ' + h : '';
}

$('oSync').innerHTML = '<option value="">any (auto)</option><option value="18">0x12 private</option><option value="52">0x34 LoRaWAN public</option><option value="43">0x2B Meshtastic</option>';
renderKeys(); fillPresets(); renderList(); renderDetail();
window.addEventListener('lora-open', () => { D.keysSent = false; send({type: 'debug_list'}); });
})();
