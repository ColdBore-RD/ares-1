// Time plots on a canvas: linked plots with one y-axis each, a shared time axis, a time
// cursor and a hover crosshair. Lines lift at every break in the data: nothing is joined
// across a hole. Text is drawn in the ink colours; a series colour marks the line only.

const C = {
  ink: '#e8ece9', ink2: '#a3aba6', ink3: '#6f7772', grid: '#262b28', strong: '#363d39', panel: '#111312',
  warn: '#fbb315', bandFill: 'rgba(255,255,255,0.028)',
};
const BAND_FILL = { PAD: '#1a1e1c', BOOST: '#3d4641', COAST: '#2b322e', DESCENT: '#222825', LANDED: '#1a1e1c' };
export const MARGIN = { left: 50, right: 12, top: 6, bottom: 19 };
const TICK_FONT = '10px "JetBrains Mono", ui-monospace, monospace';
const LABEL_FONT = '500 11px "Inter", system-ui, sans-serif';

function niceStep(raw) {
  if (!(raw > 0)) return 1;
  const p = Math.pow(10, Math.floor(Math.log10(raw)));
  const f = raw / p;
  return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10) * p;
}

function decimals(step) {
  return Math.max(0, Math.min(4, -Math.floor(Math.log10(step) + 1e-9)));
}

let hatch = null;
function hatchPattern(ctx) {
  if (!hatch) {
    hatch = document.createElement('canvas');
    hatch.width = hatch.height = 8;
    const h = hatch.getContext('2d');
    h.strokeStyle = 'rgba(251,179,21,0.5)';
    h.lineWidth = 1.2;
    h.beginPath();
    h.moveTo(-2, 10); h.lineTo(10, -2);
    h.moveTo(-6, 10); h.lineTo(6, -2);
    h.moveTo(2, 10); h.lineTo(14, -2);
    h.stroke();
  }
  return ctx.createPattern(hatch, 'repeat');
}

/**
 * One plot. Options:
 *   title, unit, height, series: [{key, label, color, width}], digits (readout decimals),
 *   minSpan (smallest y range), includeZero, symmetric, strip (draw the state timeline
 *   instead of a y-axis), xLabel(t) (tick text), xOrigin (ticks are placed from this time).
 * Data: {n, t, brk, cols: {key: {a, stride, off}}}; n may grow between frames.
 */
export class TimePlot {
  constructor(host, options) {
    this.o = { height: 150, digits: 2, minSpan: 0, includeZero: false, symmetric: false, strip: false,
      xLabel: (t) => t.toFixed(1), xOrigin: 0, ...options };
    this.series = (this.o.series || []).map((s) => ({ width: 2, ...s, on: true }));
    this.data = null;
    this.range = [0, 1];
    this.cursor = null;
    this.hover = null;
    this.bands = [];
    this.events = [];
    this.issues = [];
    this.marks = [];
    this.dirty = true;
    this.touched = true;
    this.w = 0;

    const el = (this.el = document.createElement('div'));
    el.className = 'plot' + (this.o.strip ? ' strip' : '');
    if (!this.o.strip) {
      const head = document.createElement('div');
      head.className = 'plot-head';
      const h3 = document.createElement('h3');
      h3.textContent = this.o.title;
      if (this.o.unit) {
        const u = document.createElement('span');
        u.className = 'unit';
        u.textContent = this.o.unit;
        h3.append(u);
      }
      const legend = document.createElement('div');
      legend.className = 'legend';
      const many = this.series.length > 1;
      for (const s of this.series) {
        // two or more series: a legend entry that also shows and hides the line;
        // one series: the title names it, so only the value is shown
        const item = document.createElement(many ? 'button' : 'span');
        if (many) {
          item.type = 'button';
          item.setAttribute('aria-pressed', 'true');
          item.title = 'Show or hide ' + s.label;
          const sw = document.createElement('span');
          sw.className = 'swatch';
          sw.style.background = s.color;
          const name = document.createElement('span');
          name.textContent = s.label;
          item.append(sw, name);
          item.addEventListener('click', () => {
            s.on = !s.on;
            item.setAttribute('aria-pressed', String(s.on));
            this.invalidate();
          });
        } else {
          item.className = 'entry';
        }
        s.valEl = document.createElement('span');
        s.valEl.className = 'val';
        s.valEl.textContent = '–';
        item.append(s.valEl);
        legend.append(item);
      }
      head.append(h3, legend);
      el.append(head);
    }
    this.canvas = document.createElement('canvas');
    this.canvas.setAttribute('role', 'img');
    this.canvas.setAttribute('aria-label', this.o.strip ? 'Flight states and events on the time axis' : `${this.o.title} against time`);
    el.append(this.canvas);
    host.append(el);
    this.ctx = this.canvas.getContext('2d');
    this.layer = document.createElement('canvas');
    this.h = this.o.strip ? 50 : this.o.height;
    this.canvas.style.height = this.h + 'px';
    new ResizeObserver(() => this._size()).observe(this.canvas);
    this._size();
    this._pointer();
  }

  _size() {
    const w = Math.floor(this.canvas.clientWidth);
    const dpr = Math.min(3, window.devicePixelRatio || 1);
    if (!w || (w === this.w && dpr === this.dpr)) return;
    this.w = w;
    this.dpr = dpr;
    for (const c of [this.canvas, this.layer]) {
      c.width = Math.round(w * dpr);
      c.height = Math.round(this.h * dpr);
    }
    this.invalidate();
  }

  _pointer() {
    const c = this.canvas;
    const tAt = (e) => {
      const r = c.getBoundingClientRect();
      const f = (e.clientX - r.left - MARGIN.left) / (r.width - MARGIN.left - MARGIN.right);
      return this.range[0] + Math.max(0, Math.min(1, f)) * (this.range[1] - this.range[0]);
    };
    let drag = false;
    c.addEventListener('pointerdown', (e) => {
      if (!this.onScrub || (e.pointerType === 'mouse' && e.button !== 0)) return;
      drag = true;
      c.setPointerCapture(e.pointerId);
      this.onScrub(tAt(e));
    });
    c.addEventListener('pointermove', (e) => {
      const t = tAt(e);
      if (drag && this.onScrub) this.onScrub(t);
      if (this.onHover) this.onHover(e.pointerType === 'touch' && drag ? null : t);
    });
    const end = () => {
      drag = false;
    };
    c.addEventListener('pointerup', end);
    c.addEventListener('pointercancel', end);
    c.addEventListener('pointerleave', () => this.onHover && this.onHover(null));
    c.addEventListener('wheel', (e) => {
      if (!this.onZoom || !(e.shiftKey || e.ctrlKey)) return; // a plain wheel scrolls the page
      e.preventDefault();
      const d = e.deltaY || e.deltaX;
      this.onZoom(tAt(e), d > 0 ? 1.25 : 0.8);
    }, { passive: false });
  }

  setData(data) {
    this.data = data;
    this.invalidate();
  }

  setRange(t0, t1) {
    if (t0 === this.range[0] && t1 === this.range[1]) return;
    this.range = [t0, t1];
    this.invalidate();
  }

  setCursor(t) {
    if (t !== this.cursor) this.touched = true;
    this.cursor = t;
  }

  setHover(t) {
    if (t !== this.hover) this.touched = true;
    this.hover = t;
  }

  setOverlays({ bands, events, issues, marks }) {
    if (bands) this.bands = bands;
    if (events) this.events = events;
    if (issues) this.issues = issues;
    if (marks) this.marks = marks;
    this.invalidate();
  }

  invalidate() {
    this.dirty = true;
  }

  /** Index of the last sample at or before t, or -1. */
  indexAt(t) {
    const d = this.data;
    if (!d || !d.n || t < d.t[0]) return -1;
    let lo = 0;
    let hi = d.n - 1;
    while (lo < hi) {
      const mid = (lo + hi + 1) >> 1;
      if (d.t[mid] <= t) lo = mid;
      else hi = mid - 1;
    }
    return lo;
  }

  /** The sample to read at time t, or -1 when t is in a hole or outside the data. */
  sampleAt(t) {
    const d = this.data;
    const i = this.indexAt(t);
    if (i < 0) return -1;
    const late = t - d.t[i] > 0.02;
    if (late && (i === d.n - 1 || d.brk[i + 1])) return -1;
    return i;
  }

  /** Show the values at time t beside the series names. */
  readout(t) {
    if (this.o.strip) return;
    const i = t === null || t === undefined ? -1 : this.sampleAt(t);
    for (const s of this.series) {
      const c = this.data && this.data.cols[s.key];
      const v = i >= 0 && c ? c.a[i * c.stride + c.off] : NaN;
      const text = Number.isFinite(v) ? v.toFixed(this.o.digits) : i < 0 && t !== null && this.data && this.data.n ? 'no data' : '–';
      if (s.shown !== text) {
        s.valEl.textContent = text;
        s.shown = text;
      }
    }
  }

  _x(t) {
    return MARGIN.left + ((t - this.range[0]) / (this.range[1] - this.range[0])) * (this.w - MARGIN.left - MARGIN.right);
  }

  _visible() {
    const d = this.data;
    if (!d || !d.n) return null;
    const i0 = Math.max(0, this.indexAt(this.range[0]));
    const i1 = Math.min(d.n - 1, Math.max(0, this.indexAt(this.range[1])) + 1);
    return i1 >= i0 ? [i0, i1] : null;
  }

  _yRange(vis) {
    let lo = Infinity;
    let hi = -Infinity;
    if (vis) {
      for (const s of this.series) {
        if (!s.on) continue;
        const c = this.data.cols[s.key];
        if (!c) continue;
        for (let i = vis[0]; i <= vis[1]; i++) {
          const v = c.a[i * c.stride + c.off];
          if (v < lo) lo = v;
          if (v > hi) hi = v;
        }
      }
    }
    if (lo > hi) return null;
    if (this.marks.length) hi += (hi - lo) * 0.16; // room for a label above the highest point
    if (this.o.includeZero) {
      lo = Math.min(lo, 0);
      hi = Math.max(hi, 0);
    }
    if (this.o.symmetric) {
      const m = Math.max(Math.abs(lo), Math.abs(hi));
      lo = -m;
      hi = m;
    }
    if (hi - lo < this.o.minSpan) {
      const mid = this.o.includeZero && lo >= 0 ? this.o.minSpan / 2 : (lo + hi) / 2;
      lo = mid - this.o.minSpan / 2;
      hi = mid + this.o.minSpan / 2;
    }
    if (hi - lo < 1e-9) {
      lo -= 0.5;
      hi += 0.5;
    }
    const plotH = this.h - MARGIN.top - MARGIN.bottom;
    const step = niceStep((hi - lo) / Math.max(2, Math.floor(plotH / 30)));
    return { lo: Math.floor(lo / step + 1e-9) * step, hi: Math.ceil(hi / step - 1e-9) * step, step };
  }

  _xTicks(ctx, top, bottom, labels) {
    const [t0, t1] = this.range;
    const plotW = this.w - MARGIN.left - MARGIN.right;
    const step = niceStep((t1 - t0) / Math.max(2, Math.floor(plotW / 84)));
    const o = this.o.xOrigin;
    ctx.font = TICK_FONT;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'top';
    for (let k = Math.ceil((t0 - o) / step - 1e-9); o + k * step <= t1 + 1e-9; k++) {
      const t = o + k * step;
      const x = Math.round(this._x(t)) + 0.5;
      ctx.strokeStyle = C.grid;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(x, top);
      ctx.lineTo(x, bottom);
      ctx.stroke();
      if (labels) {
        ctx.fillStyle = C.ink3;
        ctx.fillText(this.o.xLabel(t, step), x, bottom + 5);
      }
    }
  }

  _renderStatic() {
    const ctx = this.layer.getContext('2d');
    const { w, h } = this;
    ctx.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    if (this.o.strip) return this._renderStrip(ctx);
    const left = MARGIN.left;
    const right = w - MARGIN.right;
    const top = MARGIN.top;
    const bottom = h - MARGIN.bottom;
    const vis = this._visible();
    const yr = this._yRange(vis);
    const clipX = (x) => Math.max(left, Math.min(right, x));

    // state bands: every second band is shaded; the timeline above names them
    this.bands.forEach((b, k) => {
      if (k % 2 === 0) return;
      const x0 = clipX(this._x(b.t0));
      const x1 = clipX(this._x(b.t1));
      if (x1 > x0) {
        ctx.fillStyle = C.bandFill;
        ctx.fillRect(x0, top, x1 - x0, bottom - top);
      }
    });
    this._xTicks(ctx, top, bottom, true);

    if (!yr) {
      ctx.fillStyle = C.ink3;
      ctx.font = LABEL_FONT;
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText(this.data && this.data.n ? 'No data in this time range' : 'No data', (left + right) / 2, (top + bottom) / 2);
      this.yr = null;
      return;
    }
    this.yr = yr;
    const yOf = (v) => bottom - ((v - yr.lo) / (yr.hi - yr.lo)) * (bottom - top);
    this._y = yOf;

    // horizontal grid and y tick labels
    ctx.font = TICK_FONT;
    ctx.textAlign = 'right';
    ctx.textBaseline = 'middle';
    const dec = decimals(yr.step);
    for (let v = yr.lo; v <= yr.hi + yr.step * 1e-6; v += yr.step) {
      const y = Math.round(yOf(v)) + 0.5;
      ctx.strokeStyle = Math.abs(v) < yr.step * 1e-6 ? C.strong : C.grid;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(left, y);
      ctx.lineTo(right, y);
      ctx.stroke();
      ctx.fillStyle = C.ink3;
      ctx.fillText((Math.abs(v) < yr.step * 1e-6 ? 0 : v).toFixed(dec), left - 6, y);
    }

    // data issues: a hatched span where data is missing or not usable, a mark for a single record
    for (const s of this.issues) {
      const x0 = this._x(s.t);
      const x1 = this._x(s.t2);
      if (x1 < left || x0 > right) continue;
      if (s.t2 - s.t > 0.02) {
        ctx.fillStyle = hatchPattern(ctx);
        ctx.fillRect(clipX(x0), top, Math.max(2, clipX(x1) - clipX(x0)), bottom - top);
      } else {
        ctx.fillStyle = C.warn;
        ctx.beginPath();
        ctx.moveTo(x0 - 4, top);
        ctx.lineTo(x0 + 4, top);
        ctx.lineTo(x0, top + 7);
        ctx.fill();
      }
    }

    // event lines
    ctx.save();
    ctx.setLineDash([3, 3]);
    ctx.strokeStyle = C.ink3;
    for (const e of this.events) {
      const x = Math.round(this._x(e.t)) + 0.5;
      if (x < left || x > right) continue;
      ctx.beginPath();
      ctx.moveTo(x, top);
      ctx.lineTo(x, bottom);
      ctx.stroke();
    }
    ctx.restore();

    // the lines
    ctx.save();
    ctx.beginPath();
    ctx.rect(left, top - 2, right - left, bottom - top + 4);
    ctx.clip();
    ctx.lineJoin = 'round';
    const d = this.data;
    const perPx = (vis[1] - vis[0]) / Math.max(1, right - left);
    for (const s of this.series) {
      const c = d.cols[s.key];
      if (!s.on || !c) continue;
      ctx.strokeStyle = s.color;
      ctx.fillStyle = s.color;
      ctx.lineWidth = s.width;
      ctx.beginPath();
      let pen = false;
      if (perPx <= 2) {
        const dots = perPx < 0.16;
        let lone = -1; // a sample with a break on both sides is drawn as a dot
        for (let i = vis[0]; i <= vis[1]; i++) {
          const v = c.a[i * c.stride + c.off];
          if (Number.isNaN(v)) {
            pen = false;
            continue;
          }
          const x = this._x(d.t[i]);
          const y = yOf(v);
          if (!pen || d.brk[i]) {
            ctx.moveTo(x, y);
            lone = i;
          } else {
            ctx.lineTo(x, y);
            lone = -1;
          }
          pen = true;
          if (dots || (lone === i && (i === vis[1] || d.brk[i + 1]))) {
            ctx.moveTo(x + 1.6, y);
            ctx.arc(x, y, 1.6, 0, 6.2832);
            ctx.moveTo(x, y);
          }
        }
      } else {
        // many samples per pixel: draw the low-to-high span of every pixel column
        let col = null;
        let lo = 0, hi = 0, last = 0;
        const flush = () => {
          if (col === null) return;
          if (pen) ctx.lineTo(col, lo === last ? hi : lo);
          else ctx.moveTo(col, lo);
          ctx.lineTo(col, lo);
          ctx.lineTo(col, hi);
          ctx.lineTo(col, last);
          pen = true;
          col = null;
        };
        for (let i = vis[0]; i <= vis[1]; i++) {
          const v = c.a[i * c.stride + c.off];
          if (Number.isNaN(v) || d.brk[i]) {
            flush();
            pen = false;
            if (Number.isNaN(v)) continue;
          }
          const x = Math.round(this._x(d.t[i]));
          const y = yOf(v);
          if (x !== col) {
            flush();
            col = x;
            lo = hi = y;
          } else {
            if (y < lo) lo = y;
            if (y > hi) hi = y;
          }
          last = y;
        }
        flush();
      }
      ctx.stroke();
    }
    ctx.restore();

    // labelled points (apogee)
    ctx.font = LABEL_FONT;
    for (const m of this.marks) {
      const x = this._x(m.t);
      if (x < left || x > right) continue;
      const y = yOf(m.y);
      ctx.fillStyle = C.panel;
      ctx.beginPath();
      ctx.arc(x, y, 6, 0, 6.2832);
      ctx.fill();
      ctx.fillStyle = C.ink;
      ctx.beginPath();
      ctx.arc(x, y, 4, 0, 6.2832);
      ctx.fill();
      const tw = ctx.measureText(m.label).width;
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText(m.label, Math.max(left + tw / 2 + 2, Math.min(right - tw / 2 - 2, x)), Math.max(top + 7, y - 15));
    }
  }

  _renderStrip(ctx) {
    const left = MARGIN.left;
    const right = this.w - MARGIN.right;
    const clipX = (x) => Math.max(left, Math.min(right, x));
    const rowTop = 19;
    const rowH = 18;
    ctx.font = LABEL_FONT;
    ctx.textBaseline = 'middle';
    for (const b of this.bands) {
      const x0 = clipX(this._x(b.t0));
      const x1 = clipX(this._x(b.t1));
      if (x1 - x0 < 1) continue;
      ctx.fillStyle = BAND_FILL[b.state] || '#1a1e1c';
      ctx.fillRect(x0 + 0.5, rowTop, Math.max(1, x1 - x0 - 1), rowH);
      if (x1 - x0 > ctx.measureText(b.state).width + 10) {
        ctx.fillStyle = C.ink;
        ctx.textAlign = 'center';
        ctx.fillText(b.state, (x0 + x1) / 2, rowTop + rowH / 2 + 0.5);
      }
    }
    // events: a tick, and the name where there is room
    let lastEnd = -Infinity;
    ctx.textAlign = 'left';
    for (const e of this.events) {
      const x = this._x(e.t);
      if (x < left - 0.5 || x > right + 0.5) continue;
      ctx.strokeStyle = C.ink;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(Math.round(x) + 0.5, 13);
      ctx.lineTo(Math.round(x) + 0.5, rowTop + rowH);
      ctx.stroke();
      const tw = ctx.measureText(e.label).width;
      let tx = x + 3;
      if (tx + tw > this.w - 2) tx = x - 3 - tw;
      if (tx > lastEnd + 6) {
        ctx.fillStyle = C.ink2;
        ctx.fillText(e.label, tx, 8);
        lastEnd = tx + tw;
      }
    }
    // data issues along the bottom edge
    for (const s of this.issues) {
      const x0 = this._x(s.t);
      const x1 = this._x(s.t2);
      if (x1 < left || x0 > right) continue;
      ctx.fillStyle = C.warn;
      if (s.t2 - s.t > 0.02) ctx.fillRect(clipX(x0), rowTop + rowH + 4, Math.max(3, clipX(x1) - clipX(x0)), 4);
      else {
        ctx.beginPath();
        ctx.moveTo(x0 - 4, rowTop + rowH + 9);
        ctx.lineTo(x0 + 4, rowTop + rowH + 9);
        ctx.lineTo(x0, rowTop + rowH + 2);
        ctx.fill();
      }
    }
  }

  /** Draw if anything changed since the last frame. */
  draw() {
    if (!this.w || !(this.dirty || this.touched)) return;
    if (this.dirty) this._renderStatic();
    this.dirty = this.touched = false;
    const ctx = this.ctx;
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, this.canvas.width, this.canvas.height);
    ctx.drawImage(this.layer, 0, 0);
    ctx.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);
    const top = this.o.strip ? 2 : MARGIN.top;
    const bottom = this.o.strip ? this.h - 2 : this.h - MARGIN.bottom;
    const inside = (t) => t !== null && t >= this.range[0] && t <= this.range[1];
    if (inside(this.hover)) {
      ctx.save();
      ctx.setLineDash([2, 3]);
      ctx.strokeStyle = C.ink2;
      ctx.lineWidth = 1;
      const x = Math.round(this._x(this.hover)) + 0.5;
      ctx.beginPath();
      ctx.moveTo(x, top);
      ctx.lineTo(x, bottom);
      ctx.stroke();
      ctx.restore();
    }
    if (inside(this.cursor)) {
      const x = Math.round(this._x(this.cursor)) + 0.5;
      ctx.strokeStyle = C.ink;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(x, top);
      ctx.lineTo(x, bottom);
      ctx.stroke();
    }
    // a ringed dot on every line at the time that the values are read
    const tr = this.hover !== null ? this.hover : this.cursor;
    if (this.o.strip || !this.yr || !inside(tr)) return;
    const i = this.sampleAt(tr);
    if (i < 0) return;
    for (const s of this.series) {
      const c = this.data.cols[s.key];
      if (!s.on || !c) continue;
      const v = c.a[i * c.stride + c.off];
      if (!Number.isFinite(v)) continue;
      const x = this._x(this.data.t[i]);
      const y = this._y(v);
      ctx.fillStyle = C.panel;
      ctx.beginPath();
      ctx.arc(x, y, 6, 0, 6.2832);
      ctx.fill();
      ctx.fillStyle = s.color;
      ctx.beginPath();
      ctx.arc(x, y, 4, 0, 6.2832);
      ctx.fill();
    }
  }
}

/** Plots that share one time range, one cursor and one hover position. */
export class PlotGroup {
  constructor() {
    this.plots = [];
    this.range = [0, 1];
    this.cursor = null;
    this.hover = null;
    this.latest = null; // live: values are read at the newest sample unless the pointer is on a plot
    this._read = undefined;
  }

  add(plot) {
    this.plots.push(plot);
    plot.onHover = (t) => this.setHover(t);
    if (this.onScrub) plot.onScrub = (t) => this.onScrub(t);
    if (this.onZoom) plot.onZoom = (t, f) => this.onZoom(t, f);
    plot.setRange(this.range[0], this.range[1]);
    return plot;
  }

  setRange(t0, t1) {
    this.range = [t0, t1];
    for (const p of this.plots) p.setRange(t0, t1);
  }

  setCursor(t) {
    this.cursor = t;
    for (const p of this.plots) p.setCursor(t);
  }

  setHover(t) {
    this.hover = t;
    for (const p of this.plots) p.setHover(t);
  }

  invalidate() {
    for (const p of this.plots) p.invalidate();
    this._read = undefined;
  }

  draw() {
    const t = this.hover !== null ? this.hover : this.cursor !== null ? this.cursor : this.latest;
    const changed = t !== this._read;
    this._read = t;
    for (const p of this.plots) {
      if (changed) p.readout(t);
      p.draw();
    }
  }
}
