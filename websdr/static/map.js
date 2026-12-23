/* WsdrMap: dependency-free slippy map on canvas (Web Mercator), used by the ADS-B and APRS apps.
 *
 *   const map = new WsdrMap(containerEl, {center:[lat,lon], zoom:7, tiles:true, home:[lat,lon]|null, rings:[km,...]});
 *   map.setView(lat, lon, zoom); map.getView() -> {lat,lon,zoom}; map.setTiles(bool); map.setHome(lat, lon|null); map.setRings([50,100]);
 *   map.setMarker(id, {lat, lon, kind:'plane'|'dot'|'symbol'|'station', heading, color, label, symbol:'/>'|null,
 *                      trail:[[lat,lon],...]|null, selected:bool, dim:bool});
 *   map.setPath(id, {points:[[lat,lon],...], color, width, alpha, dash}); map.removePath(id); map.clearPaths();   (polylines)
 *   WsdrMap.bindPick(map, buttonEl, ({lat,lon})=>..)  (button arms "pick on map": the next click sets a position; Esc cancels)
 *   map.removeMarker(id); map.clear(); map.fitMarkers(); map.on('select', id=>..); map.on('view', v=>..); map.on('click', ({lat,lon})=>..);
 *
 * Shared preference for all maps: tiles: WsdrMap.tilesPref() at construction and WsdrMap.bindTiles(map, checkboxEl) for the toggle.
 * Tiles: OSM raster tiles, darkened with a CSS filter (see map.css). Offline or tiles:false -> lat/lon graticule.
 * Include map.css as well. Extra (non-spec) helpers: map.getMarker(id), map.resize(), map.off(ev, fn).
 */
(function (global) {
  'use strict';
  const TILE = 256, MAXLAT = 85.0511287798;
  const TILE_URL = 'https://tile.openstreetmap.org/{z}/{x}/{y}.png';
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
  const rad = d => d * Math.PI / 180;
  const EARTH_KM = 6371.0088;

  function lonToX(lon, z) { return (lon + 180) / 360 * TILE * Math.pow(2, z); }
  function latToY(lat, z) {
    const s = Math.sin(rad(clamp(lat, -MAXLAT, MAXLAT)));
    return (0.5 - Math.log((1 + s) / (1 - s)) / (4 * Math.PI)) * TILE * Math.pow(2, z);
  }
  function xToLon(x, z) { return x / (TILE * Math.pow(2, z)) * 360 - 180; }
  function yToLat(y, z) {
    const n = Math.PI - 2 * Math.PI * y / (TILE * Math.pow(2, z));
    return 180 / Math.PI * Math.atan(0.5 * (Math.exp(n) - Math.exp(-n)));
  }

  class WsdrMap {
    constructor(el, opts) {
      opts = opts || {};
      this.el = el;
      el.classList.add('wsdr-map');
      const c = opts.center || [40.4, -3.7];
      this.lat = c[0]; this.lon = c[1]; this.zoom = opts.zoom != null ? opts.zoom : 7;
      this.minZoom = 2; this.maxZoom = 18;
      this.tilesOn = opts.tiles !== false;
      this.home = opts.home || null;
      this.rings = opts.rings || [];
      this.markers = new Map();
      this.paths = new Map();
      this.handlers = {select: [], view: [], click: []};
      this.tileCache = new Map();            // key -> {img, ok, err}
      this.tilesDrawn = 0; this.tilesFailed = 0;
      this._hit = [];                        // [{id,x,y,r}] screen hit targets of the last frame
      this._raf = 0;

      this.cTiles = document.createElement('canvas'); this.cTiles.className = 'wm-tiles';
      this.cTop = document.createElement('canvas'); this.cTop.className = 'wm-top';
      el.appendChild(this.cTiles); el.appendChild(this.cTop);
      this.gT = this.cTiles.getContext('2d'); this.g = this.cTop.getContext('2d');
      const zb = document.createElement('div'); zb.className = 'wm-zoom';
      zb.innerHTML = '<button type="button" title="Zoom in" data-z="1">+</button><button type="button" title="Zoom out" data-z="-1">−</button>';
      el.appendChild(zb);
      zb.addEventListener('pointerdown', e => e.stopPropagation());
      zb.addEventListener('click', e => {
        const b = e.target.closest('button'); if (!b) return;
        this._zoomAt(this.w / 2, this.h / 2, this.zoom + (+b.dataset.z));
      });
      this.attr = document.createElement('div'); this.attr.className = 'wm-attr'; el.appendChild(this.attr);
      this.info = document.createElement('div'); this.info.className = 'wm-info'; el.appendChild(this.info);
      this._updAttr();

      this._bind();
      this._ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(() => this.resize()) : null;
      if (this._ro) this._ro.observe(el); else global.addEventListener('resize', () => this.resize());
      this.resize();
    }

    // ------------------------------------------------------------------ public API
    on(ev, fn) { (this.handlers[ev] || (this.handlers[ev] = [])).push(fn); return this; }
    off(ev, fn) { const a = this.handlers[ev]; if (a) { const i = a.indexOf(fn); if (i >= 0) a.splice(i, 1); } return this; }
    _emit(ev, v) { for (const f of (this.handlers[ev] || [])) { try { f(v); } catch (e) { console.error(e); } } }

    setView(lat, lon, zoom) {
      this.lat = clamp(lat, -MAXLAT, MAXLAT); this.lon = ((lon + 540) % 360) - 180;
      if (zoom != null) this.zoom = clamp(zoom, this.minZoom, this.maxZoom);
      this._viewChanged();
    }
    getView() { return {lat: this.lat, lon: this.lon, zoom: this.zoom}; }
    setTiles(on) { this.tilesOn = !!on; this._updAttr(); this.draw(); }
    setHome(lat, lon) { this.home = (lat == null || lon == null) ? null : [lat, lon]; this.draw(); }
    setRings(km) { this.rings = (km || []).slice(); this.draw(); }
    setMarker(id, m) {
      const o = this.markers.get(id) || {};
      const n = Object.assign({kind: 'dot', color: '#4cc2ff'}, o, m, {id});
      this.markers.set(id, n);
      this.draw();
    }
    getMarker(id) { return this.markers.get(id) || null; }
    // Polylines (e.g. satellite ground tracks): setPath(id, {points:[[lat,lon],...], color, width, alpha, dash:[a,b]|null}).
    // A jump of more than 180 degrees of longitude between two points starts a new segment (antimeridian).
    setPath(id, p) { this.paths.set(id, Object.assign({color: '#ffb84d', width: 1.5, alpha: 0.7, dash: null, points: []}, p, {id})); this.draw(); }
    removePath(id) { if (this.paths.delete(id)) this.draw(); }
    removePathsWhere(fn) { let n = 0; for (const id of [...this.paths.keys()]) if (fn(id)) { this.paths.delete(id); n++; } if (n) this.draw(); }
    clearPaths() { this.paths.clear(); this.draw(); }
    removeMarker(id) { if (this.markers.delete(id)) this.draw(); }
    clear() { this.markers.clear(); this.draw(); }
    fitMarkers(pad) {
      const pts = [];
      for (const m of this.markers.values()) if (isFinite(m.lat) && isFinite(m.lon)) pts.push(m);
      if (this.home) pts.push({lat: this.home[0], lon: this.home[1]});
      if (!pts.length) return;
      let la0 = 90, la1 = -90, lo0 = 180, lo1 = -180;
      for (const p of pts) { la0 = Math.min(la0, p.lat); la1 = Math.max(la1, p.lat); lo0 = Math.min(lo0, p.lon); lo1 = Math.max(lo1, p.lon); }
      pad = pad == null ? 40 : pad;
      let z = this.maxZoom;
      for (; z > this.minZoom; z -= 0.25) {
        const w = Math.abs(lonToX(lo1, z) - lonToX(lo0, z)), h = Math.abs(latToY(la0, z) - latToY(la1, z));
        if (w <= this.w - 2 * pad && h <= this.h - 2 * pad) break;
      }
      this.setView((la0 + la1) / 2, (lo0 + lo1) / 2, Math.min(z, 14));
    }
    resize() {
      const r = this.el.getBoundingClientRect();
      this.w = Math.max(1, r.width); this.h = Math.max(1, r.height);
      this.dpr = global.devicePixelRatio || 1;
      for (const c of [this.cTiles, this.cTop]) { c.width = Math.round(this.w * this.dpr); c.height = Math.round(this.h * this.dpr); }
      this.draw();
    }
    /** screen <-> geo helpers */
    project(lat, lon) {
      const z = this.zoom, cx = lonToX(this.lon, z), cy = latToY(this.lat, z);
      return [lonToX(lon, z) - cx + this.w / 2, latToY(lat, z) - cy + this.h / 2];
    }
    unproject(x, y) {
      const z = this.zoom, cx = lonToX(this.lon, z), cy = latToY(this.lat, z);
      return {lat: yToLat(cy + y - this.h / 2, z), lon: xToLon(cx + x - this.w / 2, z)};
    }

    // ------------------------------------------------------------------ interaction
    _viewChanged() { this.draw(); this._emit('view', this.getView()); }
    _updAttr() { this.attr.textContent = this.tilesOn ? '© OpenStreetMap contributors' : ''; this.attr.style.display = this.tilesOn ? '' : 'none'; }
    _zoomAt(x, y, nz) {
      nz = clamp(nz, this.minZoom, this.maxZoom);
      if (nz === this.zoom) return;
      const before = this.unproject(x, y);
      this.zoom = nz;
      const px = lonToX(before.lon, nz), py = latToY(before.lat, nz);
      // keep the geo point under (x,y): new centre = point - (offset from centre)
      this.lon = xToLon(px - (x - this.w / 2), nz);
      this.lat = clamp(yToLat(py - (y - this.h / 2), nz), -MAXLAT, MAXLAT);
      this._viewChanged();
    }
    _bind() {
      const el = this.el, ptrs = new Map();
      let moved = 0, pinch0 = null;
      el.addEventListener('pointerdown', e => {
        if (e.button > 0) return;
        el.setPointerCapture(e.pointerId);
        ptrs.set(e.pointerId, {x: e.offsetX, y: e.offsetY});
        moved = 0;
        if (ptrs.size === 2) { const [a, b] = [...ptrs.values()]; pinch0 = {d: Math.hypot(a.x - b.x, a.y - b.y), z: this.zoom}; }
      });
      el.addEventListener('pointermove', e => {
        const p = ptrs.get(e.pointerId);
        if (!p) { this._hover(e.offsetX, e.offsetY); return; }
        const dx = e.offsetX - p.x, dy = e.offsetY - p.y;
        p.x = e.offsetX; p.y = e.offsetY;
        moved += Math.abs(dx) + Math.abs(dy);
        if (ptrs.size === 2 && pinch0) {
          const [a, b] = [...ptrs.values()], d = Math.hypot(a.x - b.x, a.y - b.y);
          if (pinch0.d > 0) this._zoomAt((a.x + b.x) / 2, (a.y + b.y) / 2, pinch0.z + Math.log2(d / pinch0.d));
        } else if (ptrs.size === 1 && moved > 3) {
          el.classList.add('dragging');
          const cx = lonToX(this.lon, this.zoom) - dx, cy = latToY(this.lat, this.zoom) - dy;
          this.lon = xToLon(cx, this.zoom); this.lat = clamp(yToLat(cy, this.zoom), -MAXLAT, MAXLAT);
          this._viewChanged();
        }
      });
      const up = e => {
        const was = ptrs.has(e.pointerId);
        ptrs.delete(e.pointerId); pinch0 = null;
        el.classList.remove('dragging');
        if (was && ptrs.size === 0 && moved <= 3 && e.type === 'pointerup') this._click(e.offsetX, e.offsetY);
      };
      el.addEventListener('pointerup', up); el.addEventListener('pointercancel', up);
      el.addEventListener('wheel', e => {
        e.preventDefault();
        this._zoomAt(e.offsetX, e.offsetY, this.zoom - Math.sign(e.deltaY) * 0.5);
      }, {passive: false});
      el.addEventListener('dblclick', e => this._zoomAt(e.offsetX, e.offsetY, this.zoom + 1));
    }
    _pick(x, y) {
      let best = null, bd = 1e9;
      for (const h of this._hit) {
        const d = Math.hypot(h.x - x, h.y - y);
        if (d <= h.r && d < bd) { best = h.id; bd = d; }
      }
      return best;
    }
    _hover(x, y) {
      const g = this.unproject(x, y);
      this.info.textContent = g.lat.toFixed(4) + ', ' + g.lon.toFixed(4) + '  z' + this.zoom.toFixed(1);
      this.el.style.cursor = this._pick(x, y) != null ? 'pointer' : '';
    }
    // Pick mode: the next click on the map (even on a marker) is handed to cb({lat, lon}) instead of selecting / emitting 'click'.
    pick(cb, onEnd) {
      this.cancelPick();
      this._pickCb = cb; this._pickEnd = onEnd || null;
      this.el.classList.add('picking');
      if (!this._pickHint) { this._pickHint = document.createElement('div'); this._pickHint.className = 'wm-pickhint'; this.el.appendChild(this._pickHint); }
      this._pickHint.textContent = 'Click the map to set the position · Esc to cancel'; this._pickHint.style.display = '';
    }
    cancelPick() {
      if (!this._pickCb && !this.el.classList.contains('picking')) return;
      this._pickCb = null; this.el.classList.remove('picking');
      if (this._pickHint) this._pickHint.style.display = 'none';
      const end = this._pickEnd; this._pickEnd = null; if (end) end();
    }
    _click(x, y) {
      if (this._pickCb) { const cb = this._pickCb, at = this.unproject(x, y); this.cancelPick(); cb({lat: at.lat, lon: at.lon}); return; }
      const id = this._pick(x, y);
      if (id != null) this._emit('select', id);
      else this._emit('click', this.unproject(x, y));
    }

    // ------------------------------------------------------------------ drawing
    draw() {
      if (this._raf) return;
      this._raf = requestAnimationFrame(() => { this._raf = 0; this._render(); });
    }
    _render() {
      const dpr = this.dpr, w = this.w, h = this.h;
      this.gT.setTransform(dpr, 0, 0, dpr, 0, 0); this.g.setTransform(dpr, 0, 0, dpr, 0, 0);
      this.gT.clearRect(0, 0, w, h); this.g.clearRect(0, 0, w, h);
      this.tilesDrawn = 0;
      if (this.tilesOn) this._drawTiles();
      const offline = !this.tilesOn || (this.tilesDrawn === 0 && this.tilesFailed > 0);
      this.cTiles.style.display = this.tilesOn ? '' : 'none';
      if (offline || !this.tilesOn) this._drawGraticule();
      this._drawRings();
      this._drawPaths();
      this._drawMarkers();
    }
    _drawTiles() {
      const z = this.zoom, zi = clamp(Math.round(z), 0, 19), scale = Math.pow(2, z - zi), ts = TILE * scale;
      const cx = lonToX(this.lon, zi), cy = latToY(this.lat, zi), n = Math.pow(2, zi);
      // tile-space centre -> screen
      const x0 = Math.floor((cx - this.w / 2 / scale) / TILE), x1 = Math.floor((cx + this.w / 2 / scale) / TILE);
      const y0 = Math.floor((cy - this.h / 2 / scale) / TILE), y1 = Math.floor((cy + this.h / 2 / scale) / TILE);
      for (let ty = y0; ty <= y1; ty++) {
        if (ty < 0 || ty >= n) continue;
        for (let tx = x0; tx <= x1; tx++) {
          const wx = ((tx % n) + n) % n;
          const t = this._tile(zi, wx, ty);
          const sx = (tx * TILE - cx) * scale + this.w / 2, sy = (ty * TILE - cy) * scale + this.h / 2;
          if (t.ok) { this.gT.drawImage(t.img, sx, sy, ts + 0.5, ts + 0.5); this.tilesDrawn++; }
        }
      }
    }
    _tile(z, x, y) {
      const key = z + '/' + x + '/' + y;
      let t = this.tileCache.get(key);
      if (t) { this.tileCache.delete(key); this.tileCache.set(key, t); return t; }   // LRU touch
      const img = new Image();
      t = {img, ok: false, err: false};
      img.onload = () => { t.ok = true; this.draw(); };
      img.onerror = () => { t.err = true; this.tilesFailed++; this.draw(); };
      img.decoding = 'async';
      img.src = TILE_URL.replace('{z}', z).replace('{x}', x).replace('{y}', y);
      this.tileCache.set(key, t);
      if (this.tileCache.size > 400) { const k = this.tileCache.keys().next().value; this.tileCache.delete(k); }
      return t;
    }
    _drawGraticule() {
      const g = this.g, z = this.zoom, w = this.w, h = this.h;
      g.fillStyle = '#0b0f14'; g.fillRect(0, 0, w, h);
      const tl = this.unproject(0, 0), br = this.unproject(w, h);
      const span = Math.max(Math.abs(br.lon - tl.lon), Math.abs(tl.lat - br.lat));
      const steps = [60, 30, 20, 10, 5, 2, 1, 0.5, 0.2, 0.1, 0.05, 0.02, 0.01, 0.005, 0.002, 0.001];
      let step = steps[steps.length - 1];
      for (const s of steps) if (span / s >= 3) { step = s; break; }
      g.lineWidth = 1; g.strokeStyle = '#1b2430'; g.fillStyle = '#4a5666'; g.font = '10px ui-monospace,monospace';
      g.textBaseline = 'top'; g.textAlign = 'left';
      g.beginPath();
      for (let lo = Math.floor(tl.lon / step) * step; lo <= br.lon + step; lo += step) {
        const x = Math.round(this.project(0, lo)[0]) + 0.5; g.moveTo(x, 0); g.lineTo(x, h);
      }
      for (let la = Math.floor(br.lat / step) * step; la <= tl.lat + step; la += step) {
        const y = Math.round(this.project(la, 0)[1]) + 0.5; g.moveTo(0, y); g.lineTo(w, y);
      }
      g.stroke();
      const dec = step >= 1 ? 0 : Math.min(4, Math.ceil(-Math.log10(step)));
      for (let lo = Math.floor(tl.lon / step) * step; lo <= br.lon + step; lo += step) g.fillText(lo.toFixed(dec) + '°', this.project(0, lo)[0] + 3, 3);
      for (let la = Math.floor(br.lat / step) * step; la <= tl.lat + step; la += step) g.fillText(la.toFixed(dec) + '°', 3, this.project(la, 0)[1] + 3);
    }
    _drawRings() {
      if (!this.home || !this.rings.length) return;
      const g = this.g, [hla, hlo] = this.home, [hx, hy] = this.project(hla, hlo);
      // metres per pixel at the home latitude
      const mpp = 40075016.686 * Math.cos(rad(hla)) / (TILE * Math.pow(2, this.zoom));
      g.save();
      g.lineWidth = 1; g.strokeStyle = '#4cc2ff55'; g.fillStyle = '#4cc2ffaa'; g.font = '11px system-ui,sans-serif';
      g.textAlign = 'center'; g.textBaseline = 'bottom'; g.setLineDash([4, 4]);
      for (const km of this.rings) {
        const r = km * 1000 / mpp;
        if (r < 4 || r > 20000) continue;
        g.beginPath(); g.arc(hx, hy, r, 0, 2 * Math.PI); g.stroke();
        if (hy - r > 8 && hy - r < this.h && hx > 0 && hx < this.w) g.fillText(km + ' km', hx, hy - r - 1);
      }
      g.restore();
      // home marker
      g.save(); g.translate(hx, hy);
      g.strokeStyle = '#4cc2ff'; g.fillStyle = '#4cc2ff'; g.lineWidth = 2;
      g.beginPath(); g.arc(0, 0, 5, 0, 2 * Math.PI); g.stroke();
      g.beginPath(); g.arc(0, 0, 1.8, 0, 2 * Math.PI); g.fill();
      g.restore();
    }
    _drawPaths() {
      if (!this.paths.size) return;
      const g = this.g, w = this.w, h = this.h, z = this.zoom, cx = lonToX(this.lon, z), cy = latToY(this.lat, z);
      const worldW = TILE * Math.pow(2, z);
      g.save(); g.lineJoin = 'round'; g.lineCap = 'round';
      for (const p of this.paths.values()) {
        const pts = p.points;
        if (!pts || pts.length < 2) continue;
        g.beginPath();
        let prevLon = null;
        for (const q of pts) {
          let x = lonToX(q[1], z) - cx; if (x > worldW / 2) x -= worldW; else if (x < -worldW / 2) x += worldW;
          x += w / 2; const y = latToY(q[0], z) - cy + h / 2;
          if (prevLon === null || Math.abs(q[1] - prevLon) > 180) g.moveTo(x, y); else g.lineTo(x, y);
          prevLon = q[1];
        }
        g.strokeStyle = p.color; g.globalAlpha = p.alpha; g.lineWidth = p.width; g.setLineDash(p.dash || []);
        g.stroke();
      }
      g.restore();
    }
    _drawMarkers() {
      const g = this.g, w = this.w, h = this.h, margin = 40;
      this._hit = [];
      const vis = [];
      const z = this.zoom, cx = lonToX(this.lon, z), cy = latToY(this.lat, z);
      const worldW = TILE * Math.pow(2, z);
      for (const m of this.markers.values()) {
        if (!isFinite(m.lat) || !isFinite(m.lon)) continue;
        let x = lonToX(m.lon, z) - cx;
        if (x > worldW / 2) x -= worldW; else if (x < -worldW / 2) x += worldW;
        x += w / 2;
        const y = latToY(m.lat, z) - cy + h / 2;
        const inView = x > -margin && x < w + margin && y > -margin && y < h + margin;
        if (!inView && !(m.trail && m.trail.length > 1)) continue;
        vis.push({m, x, y, inView});
      }
      // trails first (below icons)
      g.save(); g.lineJoin = 'round'; g.lineCap = 'round';
      for (const v of vis) {
        const m = v.m;
        if (!m.trail || m.trail.length < 2) continue;
        g.beginPath();
        let ox = 0;
        m.trail.forEach((p, i) => {
          let x = lonToX(p[1], z) - cx; if (x > worldW / 2) x -= worldW; else if (x < -worldW / 2) x += worldW;
          x += w / 2; const y = latToY(p[0], z) - cy + h / 2;
          if (i === 0) g.moveTo(x, y); else g.lineTo(x, y);
        });
        g.lineTo(v.x, v.y);
        g.strokeStyle = m.color || '#4cc2ff'; g.globalAlpha = m.dim ? 0.2 : (m.selected ? 0.95 : 0.55);
        g.lineWidth = m.selected ? 2.5 : 1.5; g.stroke();
      }
      g.restore();
      // draw dim first, selected last
      vis.sort((a, b) => (a.m.selected ? 1 : 0) - (b.m.selected ? 1 : 0) || (b.m.dim ? 1 : 0) - (a.m.dim ? 1 : 0));
      const labels = [];
      for (const v of vis) {
        if (!v.inView) continue;
        const m = v.m;
        g.save(); g.translate(v.x, v.y);
        g.globalAlpha = m.dim ? 0.3 : 1;
        const r = this._icon(g, m);
        g.restore();
        this._hit.push({id: m.id, x: v.x, y: v.y, r: Math.max(r, 9)});
        if (m.label) labels.push({v, r});
      }
      this._drawLabels(labels);
    }
    _icon(g, m) {
      const col = m.color || '#4cc2ff';
      const sel = !!m.selected;
      if (sel) { g.strokeStyle = '#fff'; g.lineWidth = 1.5; g.beginPath(); g.arc(0, 0, 14, 0, 2 * Math.PI); g.stroke(); }
      g.fillStyle = col; g.strokeStyle = '#0b0f14'; g.lineWidth = 1.2;
      switch (m.kind) {
        case 'plane': {
          g.rotate(rad(m.heading == null ? 0 : m.heading));
          const k = m.heading == null ? 0.8 : 1;
          g.scale(k, k);
          g.beginPath();                 // simple airliner silhouette pointing up
          g.moveTo(0, -11); g.lineTo(1.8, -6); g.lineTo(1.6, -2); g.lineTo(10, 3); g.lineTo(10, 5.2); g.lineTo(1.4, 2.6);
          g.lineTo(1.2, 7); g.lineTo(4, 9.2); g.lineTo(4, 10.6); g.lineTo(0, 9.6); g.lineTo(-4, 10.6); g.lineTo(-4, 9.2);
          g.lineTo(-1.2, 7); g.lineTo(-1.4, 2.6); g.lineTo(-10, 5.2); g.lineTo(-10, 3); g.lineTo(-1.6, -2); g.lineTo(-1.8, -6);
          g.closePath(); g.fill(); g.stroke();
          return 11;
        }
        case 'symbol': {
          const ch = m.symbol ? m.symbol.charAt(1) || m.symbol.charAt(0) : '?';
          const alt = m.symbol && m.symbol.charAt(0) !== '/';
          g.beginPath(); g.roundRect ? g.roundRect(-8, -8, 16, 16, 4) : g.rect(-8, -8, 16, 16);
          g.fillStyle = col; g.fill(); g.stroke();
          if (alt) { g.strokeStyle = '#fff'; g.lineWidth = 1; g.strokeRect(-6.5, -6.5, 13, 13); }
          g.fillStyle = '#0b0f14'; g.font = '700 11px ui-monospace,Consolas,monospace'; g.textAlign = 'center'; g.textBaseline = 'middle';
          g.fillText(ch, 0, 0.5);
          return 9;
        }
        case 'station': {
          g.beginPath(); g.moveTo(0, -9); g.lineTo(8, -1); g.lineTo(5.5, -1); g.lineTo(5.5, 7); g.lineTo(-5.5, 7); g.lineTo(-5.5, -1); g.lineTo(-8, -1);
          g.closePath(); g.fill(); g.stroke();
          return 9;
        }
        default: {
          g.beginPath(); g.arc(0, 0, 4.5, 0, 2 * Math.PI); g.fill(); g.stroke();
          return 6;
        }
      }
    }
    _drawLabels(labels) {
      const g = this.g, boxes = [];
      g.font = '11px system-ui,sans-serif'; g.textBaseline = 'middle'; g.textAlign = 'left';
      // priority: selected, then others in insertion order; draw only when no overlap
      labels.sort((a, b) => (b.v.m.selected ? 1 : 0) - (a.v.m.selected ? 1 : 0));
      let count = 0;
      for (const {v, r} of labels) {
        const m = v.m, tw = g.measureText(m.label).width, bx = v.x + r + 3, by = v.y - 7, bw = tw + 6, bh = 14;
        if (!m.selected && (count > 400 || m.dim && boxes.length > 80)) continue;
        let clash = false;
        for (const b of boxes) if (bx < b[0] + b[2] && bx + bw > b[0] && by < b[1] + b[3] && by + bh > b[1]) { clash = true; break; }
        if (clash && !m.selected) continue;
        boxes.push([bx, by, bw, bh]); count++;
        g.globalAlpha = m.dim ? 0.4 : 1;
        g.fillStyle = '#0b0f14cc'; g.fillRect(bx, by, bw, bh);
        g.fillStyle = m.selected ? '#fff' : '#d5dde8';
        g.fillText(m.label, bx + 3, by + bh / 2 + 0.5);
      }
      g.globalAlpha = 1;
    }
  }

  WsdrMap.distanceKm = function (la1, lo1, la2, lo2) {
    const dLa = rad(la2 - la1), dLo = rad(lo2 - lo1);
    const a = Math.sin(dLa / 2) ** 2 + Math.cos(rad(la1)) * Math.cos(rad(la2)) * Math.sin(dLo / 2) ** 2;
    return 2 * EARTH_KM * Math.asin(Math.min(1, Math.sqrt(a)));
  };
  WsdrMap.bearingDeg = function (la1, lo1, la2, lo2) {
    const y = Math.sin(rad(lo2 - lo1)) * Math.cos(rad(la2));
    const x = Math.cos(rad(la1)) * Math.sin(rad(la2)) - Math.sin(rad(la1)) * Math.cos(rad(la2)) * Math.cos(rad(lo2 - lo1));
    return (Math.atan2(y, x) * 180 / Math.PI + 360) % 360;
  };
  // Shared "show map tiles" preference: ONE setting for every map of the program (ADS-B, APRS, satellites), tiles on unless the
  // user switched them off. Changing it in one tab applies to the others (storage event).
  const TILES_KEY = 'websdr.map.tiles';
  WsdrMap.tilesPref = function () {
    try { return JSON.parse(localStorage.getItem(TILES_KEY)) !== false; } catch (e) { return true; }
  };
  WsdrMap.bindTiles = function (map, checkbox) {
    const apply = v => { map.setTiles(v); if (checkbox) checkbox.checked = v; };
    apply(WsdrMap.tilesPref());
    if (checkbox) checkbox.addEventListener('change', () => {
      try { localStorage.setItem(TILES_KEY, JSON.stringify(checkbox.checked)); } catch (e) { /* private mode */ }
      map.setTiles(checkbox.checked);
    });
    window.addEventListener('storage', e => { if (e.key === TILES_KEY) apply(WsdrMap.tilesPref()); });
  };
  // "Pick on map" button for a position field: WsdrMap.bindPick(map, buttonEl, ({lat, lon}) => ...). Click the button, then the map.
  WsdrMap.bindPick = function (map, button, cb) {
    const label = button.textContent;
    const idle = () => { button.classList.remove('active'); button.textContent = label; };
    button.addEventListener('click', () => {
      if (button.classList.contains('active')) { map.cancelPick(); return; }
      button.classList.add('active'); button.textContent = 'Click the map…';
      map.pick(at => cb({lat: +at.lat.toFixed(5), lon: +(((at.lon + 180) % 360 + 360) % 360 - 180).toFixed(5)}), idle);
    });
    document.addEventListener('keydown', e => { if (e.key === 'Escape') map.cancelPick(); });
  };
  global.WsdrMap = WsdrMap;
})(window);
