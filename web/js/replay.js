// The replay view: open a flight log (.bin or its .csv), then scrub or play it. Works from
// plain files with no helper. Holes, failed checks and restarts are drawn and listed; no
// value is made up for a time that has no data.
import { decodeLog, STATES, SOURCE_SYNTHETIC, SOURCE_LIVE } from './logformat.js';
import { parseCsv } from './csv.js';
import { buildTrack, indexAt, INFO_ISSUES } from './track.js';
import { analyze } from './analysis.js';
import { attitudeTrack, attitudeGapAt, TRUST, TRUST_TEXT } from './attitude.js';
import { tiltDeg } from './quat.js';
import { G0, DEG } from './vehicle.js';
import { TimePlot, PlotGroup } from './plot.js';
import { RocketView, axesKey, AXIS_COLORS } from './rocket3d.js';
import { $, el, setChip, setText, tile, trustLevel, ICON } from './ui.js';

const INK = '#e8ece9';
const LINE = '#4bc92a';
const ISSUE_NAME = {
  crc: 'Record failed its check', restart: 'Restart', gap: 'Hole in the data', 'seq-gap': 'Records missing',
  duplicate: 'Repeated record', truncated: 'File cut short', 'imu-fault': 'IMU gave no data',
  'accel-limit': 'Accelerometer at its limit', 'gyro-limit': 'Gyro at its limit', header: 'No header record',
  late: 'Late sample',
};

/** Join issues of one kind that follow each other closely, so a long fault is one entry. Restarts and notes
 * (late samples) stay one entry each: each is counted, and each keeps its own detail. Notes are set aside while
 * joining, so a note between two warnings does not split them; the result is in time order. */
export function mergeIssues(issues) {
  const out = [];
  const notes = [];
  for (const s of issues) {
    if (INFO_ISSUES.has(s.kind)) {
      notes.push({ ...s, count: 1 });
      continue;
    }
    const last = out[out.length - 1];
    if (last && last.kind === s.kind && s.t - last.t2 < 0.05 && s.kind !== 'restart') {
      last.t2 = Math.max(last.t2, s.t2);
      last.count++;
    } else {
      out.push({ ...s, count: 1 });
    }
  }
  return out.concat(notes).sort((a, b) => a.t - b.t);
}

/** The list rows of the flight events, as pickRows takes them. A provisional landing is an inferred guess, so its row
 * is a note: on a long log with many of them it fills what is left of the list instead of crowding out the rest. */
export function eventRows(an) {
  const rows = [];
  for (const e of an.events) {
    if (e.key === 'restart') continue; // listed as a data issue
    let detail = '';
    if (e.key === 'apogee') detail = `${an.apogee.alt.toFixed(0)} m above the pad`;
    if (e.key === 'launch' && an.peakBoost) detail = `peak ${an.peakBoost.g.toFixed(1)} g during boost`;
    if (e.key === 'touchdown') detail = 'estimated from pressure';
    if (e.key === 'landed') detail = 'state change logged by the flight computer';
    if (e.key === 'landed_provisional') detail = 'inferred with no pressure data: the rocket may still have been in the air';
    if (e.key === 'landed' && an.landed && an.landed.atRestT !== null) detail = 'the inferred landing became final';
    rows.push({ t: e.t, level: 'off', icon: '\u25c7', title: e.label, detail, note: e.key === 'landed_provisional' });
  }
  return rows;
}

/** The rows the list shows, at most `limit`, in time order. Flight events and warnings come first; notes
 * (late samples) fill what is left, so that many notes cannot push a warning out of the list. */
export function pickRows(rows, limit = 200) {
  const main = rows.filter((r) => !r.note);
  const notes = rows.filter((r) => r.note);
  const keep = main.slice(0, limit).concat(notes.slice(0, Math.max(0, limit - main.length)));
  keep.sort((a, b) => a.t - b.t);
  return { rows: keep, hidden: rows.length - keep.length, hiddenNotes: notes.length - (keep.length - Math.min(main.length, limit)) };
}

export class ReplayView {
  constructor(vehicle, helper) {
    this.vehicle = vehicle;
    this.helper = helper;
    this.track = null;
    this.playing = false;
    this.speed = 1;
    this.tc = 0;
    this.lastFrame = 0;
    this.cursorDirty = false;
    this.tableIndex = -1;

    this.view = new RocketView($('rp-scene'), vehicle);
    axesKey($('rp-axes-key'), vehicle);

    $('rp-open').addEventListener('click', () => $('rp-file').click());
    $('rp-file').addEventListener('change', async (e) => {
      const f = e.target.files[0];
      if (f) this.open(f.name, await f.arrayBuffer());
      e.target.value = '';
    });
    $('rp-demo').addEventListener('click', () => this.openUrl('demo/synthetic-flight.bin', 'synthetic-flight.bin'));
    $('rp-saved').addEventListener('change', (e) => {
      const name = e.target.value;
      e.target.selectedIndex = 0;
      if (name) this.openSaved(name);
    });
    const zone = $('view-replay');
    zone.addEventListener('dragover', (e) => {
      e.preventDefault();
      zone.classList.add('drop');
    });
    zone.addEventListener('dragleave', () => zone.classList.remove('drop'));
    zone.addEventListener('drop', async (e) => {
      e.preventDefault();
      zone.classList.remove('drop');
      const f = e.dataTransfer.files[0];
      if (f) this.open(f.name, await f.arrayBuffer());
    });

    $('rp-play').addEventListener('click', () => this.toggle());
    $('rp-speed').addEventListener('change', (e) => (this.speed = parseFloat(e.target.value)));
    $('rp-scrub').addEventListener('input', (e) => this.setCursor(parseFloat(e.target.value), true));
    for (const [id, key] of [['rp-zoom-all', 'all'], ['rp-zoom-flight', 'flight'], ['rp-zoom-ascent', 'ascent']]) {
      $(id).addEventListener('click', () => this.zoomTo(key));
    }
    $('rp-table-box').addEventListener('toggle', () => {
      this.tableIndex = -1;
      this.cursorDirty = true;
    });
    document.addEventListener('keydown', (e) => this._key(e));
    this.refreshSaved();
  }

  async refreshSaved() {
    if (!this.helper.present) return;
    try {
      const { files } = await this.helper.get('/api/saved');
      const pick = $('rp-saved');
      pick.hidden = !files.length;
      pick.replaceChildren(new Option('Saved files…', ''), ...files.map((f) => new Option(f.name, f.name)));
    } catch (e) {
      /* the list is a convenience: a file can still be opened by hand */
    }
  }

  openSaved(name) {
    return this.openUrl('data/' + encodeURIComponent(name), name);
  }

  async openUrl(url, name) {
    try {
      const res = await fetch(url);
      if (!res.ok) throw new Error(`cannot read ${name} (${res.status})`);
      this.open(name, await res.arrayBuffer());
    } catch (e) {
      this._error(`Cannot open ${name}: ${e.message}`);
    }
  }

  _error(text) {
    const box = $('rp-error');
    box.hidden = false;
    box.replaceChildren(el('h2', '', 'This file cannot be shown'), el('p', '', text));
  }

  /** Decode a file and show it. */
  open(name, buffer) {
    $('rp-error').hidden = true;
    let log;
    try {
      const bytes = new Uint8Array(buffer);
      const head = new TextDecoder().decode(bytes.subarray(0, 24));
      const isCsv = /\.csv$/i.test(name) || head.startsWith('# ares-1 flight log csv');
      log = isCsv ? parseCsv(new TextDecoder().decode(bytes)) : decodeLog(bytes);
    } catch (e) {
      return this._error(e.message);
    }
    const track = buildTrack(log, this.vehicle, name);
    if (!track.n) {
      const bad = log.records.filter((r) => r.type === 'corrupt').length;
      return this._error(`${name} has no valid data records (${log.records.length} records read, ${bad} failed their check). Is it an ares-1 flight log?`);
    }
    this.pause();
    this.track = track;
    this.an = analyze(track);
    this.att = attitudeTrack(track);
    this.issues = mergeIssues(track.issues);
    if (!track.hasHeader) {
      this.issues.unshift({ kind: 'header', t: track.t[0], t2: track.t[0], count: 1, detail: 'the scale factors and offsets of the vehicle profile are used' });
    }
    this.origin = this.an.tLaunch !== null ? this.an.tLaunch : track.t[0];
    this.prefix = this.an.tLaunch !== null ? 'T' : 't';

    $('rp-empty').hidden = true;
    $('rp-main').hidden = false;
    setText($('rp-name'), name);
    const buildEl = $('rp-build');
    buildEl.hidden = !track.hasHeader;
    if (track.hasHeader) setText(buildEl, `firmware ${track.header.fw.join('.')}, build ${track.header.build || 'unknown'}`);
    const flags = track.header.source_flags || 0;
    $('rp-synthetic').hidden = !(flags & SOURCE_SYNTHETIC);
    const kind = $('rp-kind');
    kind.hidden = !(flags & SOURCE_LIVE);
    kind.textContent = 'Live recording';

    this._tiles();
    this._list();
    this._plots();
    const endT = this.an.flightEndT; // the final landing, never a provisional one (flag bit 5)
    const t0 = track.t[0];
    const t1 = track.t[track.n - 1];
    const pad = Math.max(0.05, (t1 - t0) * 0.01);
    this.ranges = { all: [t0 - pad, t1 + pad] };
    if (this.an.tLaunch !== null) {
      this.ranges.flight = [Math.max(t0 - pad, this.an.tLaunch - 2), Math.min(t1 + pad, (endT !== null ? endT : t1) + 3)];
      if (this.an.apogee) this.ranges.ascent = [Math.max(t0 - pad, this.an.tLaunch - 1), Math.min(t1 + pad, this.an.apogee.t + 3)];
    }
    $('rp-zoom-flight').disabled = !this.ranges.flight;
    $('rp-zoom-ascent').disabled = !this.ranges.ascent;
    const scrub = $('rp-scrub');
    scrub.min = t0.toFixed(2);
    scrub.max = t1.toFixed(2);
    this.zoomTo(this.ranges.flight ? 'flight' : 'all');
    this.setCursor(this.an.tLaunch !== null ? Math.max(t0, this.an.tLaunch - 1) : t0);
  }

  fmt(t, digits = 2) {
    const d = t - this.origin;
    return `${this.prefix}${d < 0 ? '−' : '+'}${Math.abs(d).toFixed(digits)} s`;
  }

  _tiles() {
    const an = this.an;
    const host = $('rp-tiles');
    const none = '–';
    const tiles = [];
    if (an.tLaunch === null) {
      tiles.push(tile('Flight', 'None', '', 'no launch in this file'));
      tiles.push(tile('Length', an.duration.toFixed(1), 's', `${this.track.n} samples`));
    }
    if (an.apogee) tiles.push(tile('Apogee', an.apogee.alt.toFixed(0), 'm', `above the pad, at ${this.fmt(an.apogee.t, 1)}`));
    else tiles.push(tile('Apogee', none, '', an.hasBaro ? 'no flight found' : 'no pressure data in this file'));
    const peak = an.peakBoost || an.peakAny;
    if (peak) tiles.push(tile('Peak acceleration', peak.g.toFixed(1), 'g', `${an.peakBoost ? 'during boost' : 'whole file'}, at ${this.fmt(peak.t, 1)}`));
    if (an.maxSpeed && an.tLaunch !== null) tiles.push(tile('Max vertical speed', an.maxSpeed.v.toFixed(0), 'm/s', `from pressure, at ${this.fmt(an.maxSpeed.t, 1)}`));
    if (an.descentRate !== null) tiles.push(tile('Descent rate', an.descentRate.toFixed(1), 'm/s', 'lower half of the descent'));
    const landed = an.landed;
    if (an.tLaunch !== null) {
      if (an.touchdown) tiles.push(tile('Flight time', (an.touchdown.t - an.tLaunch).toFixed(1), 's', 'launch to touchdown, from pressure'));
      else if (landed && landed.atRestT !== null) tiles.push(tile('Flight time', (landed.atRestT - an.tLaunch).toFixed(1), 's', 'launch to landing inferred at rest, no pressure data'));
      else if (landed) tiles.push(tile('Flight time', (landed.t - an.tLaunch).toFixed(1), 's', 'launch to landing detected'));
      else tiles.push(tile('Flight time', none, '', 'no landing in this file'));
    }
    // data quality: an icon and words, never a colour alone
    // late samples are notes: listed, but they do not make the data unclean
    const problems = this.issues.filter((s) => !INFO_ISSUES.has(s.kind));
    const notes = this.issues.length - problems.length;
    const n = problems.length;
    const q = tile('Data', n ? String(n) : 'Clean', n ? (n === 1 ? 'issue' : 'issues') : '', '');
    const counts = {};
    for (const s of problems) counts[s.kind] = (counts[s.kind] || 0) + 1;
    const late = notes ? `${notes} × late sample (a note)` : '';
    q.lastChild.textContent = n
      ? [...Object.entries(counts).map(([k, c]) => `${c} × ${ISSUE_NAME[k].toLowerCase()}`), late].filter(Boolean).join(', ')
      : ['no failed checks, holes or restarts', late].filter(Boolean).join('; ');
    q.classList.add(n ? 's-warn' : 's-good');
    const icon = el('span', 'icon', n ? ICON.warn : ICON.good);
    q.querySelector('.value').prepend(icon, ' ');
    tiles.push(q);
    host.replaceChildren(...tiles);
  }

  _list() {
    const rows = eventRows(this.an);
    for (const s of this.issues) {
      const span = s.t2 - s.t > 0.02 ? `${(s.t2 - s.t).toFixed(2)} s without data. ` : '';
      const many = s.count > 1 ? `${s.count} in a row. ` : '';
      const info = INFO_ISSUES.has(s.kind);
      const gap = info ? '' : span; // a late sample is not missing data
      rows.push({ t: s.t, level: info ? 'off' : 'warn', icon: info ? ICON.off : ICON.warn, title: ISSUE_NAME[s.kind] || s.kind, detail: gap + many + s.detail, note: info });
    }
    rows.sort((a, b) => a.t - b.t);
    const host = $('rp-list');
    host.replaceChildren();
    const shown = pickRows(rows);
    for (const r of shown.rows) {
      const b = el('button');
      b.type = 'button';
      b.className = 's-' + r.level;
      const what = el('span', 'what', r.title);
      if (r.detail) what.append(el('small', '', r.detail));
      b.append(el('span', 'icon', r.icon), el('span', 'when', this.fmt(r.t)), what);
      b.addEventListener('click', () => this.jump(r.t));
      const li = el('li');
      li.append(b);
      host.append(li);
    }
    if (shown.hidden) {
      const what = shown.hidden === shown.hiddenNotes ? ' notes' : '';
      host.append(el('li', 'hint', `and ${shown.hidden} more${what}`));
    }
  }

  _plots() {
    const track = this.track;
    const an = this.an;
    const n = track.n;
    const accG = new Float32Array(3 * n);
    const gyrD = new Float32Array(3 * n);
    for (let i = 0; i < n; i++) {
      for (let k = 0; k < 3; k++) {
        accG[3 * i + k] = track.bad[i] ? NaN : track.acc[3 * i + k] / G0;
        gyrD[3 * i + k] = track.bad[i] ? NaN : track.gyr[3 * i + k] / DEG;
      }
    }
    const one = (a) => ({ a, stride: 1, off: 0 });
    const data = (this.data = {
      n, t: track.t, brk: track.brk,
      cols: {
        alt: one(an.alt), vs: one(an.vspeed), mag: one(an.accMag), temp: one(track.temp), vbat: one(track.vbat),
        ax: { a: accG, stride: 3, off: 0 }, ay: { a: accG, stride: 3, off: 1 }, az: { a: accG, stride: 3, off: 2 },
        gx: { a: gyrD, stride: 3, off: 0 }, gy: { a: gyrD, stride: 3, off: 1 }, gz: { a: gyrD, stride: 3, off: 2 },
      },
    });
    const xyz = (p) => [
      { key: p + 'x', label: 'X', color: AXIS_COLORS.x }, { key: p + 'y', label: 'Y', color: AXIS_COLORS.y },
      { key: p + 'z', label: 'Z', color: AXIS_COLORS.z },
    ];
    const hasBatt = track.vbat.some((v) => !Number.isNaN(v));
    const host = $('rp-plots');
    host.replaceChildren();
    const group = (this.group = new PlotGroup());
    group.onScrub = (t) => this.setCursor(t);
    group.onZoom = (t, f) => this.zoomBy(t, f);
    const common = {
      xOrigin: this.origin,
      xLabel: (t, step) => {
        const d = t - this.origin;
        const text = Math.abs(d).toFixed(step < 1 ? (step < 0.1 ? 2 : 1) : 0);
        return (d < -1e-9 ? '−' : '') + text + ' s';
      },
    };
    const events = an.events;
    const add = (options) => {
      const p = group.add(new TimePlot(host, { ...common, ...options }));
      p.setData(data);
      p.setOverlays({ bands: an.bands, events, issues: this.issues.filter((s) => !INFO_ISSUES.has(s.kind)) });
      return p;
    };
    add({ strip: true });
    if (an.hasBaro) {
      const alt = add({ title: 'Altitude above the pad', unit: 'm, from pressure', series: [{ key: 'alt', label: 'Altitude', color: LINE }], includeZero: true, minSpan: 10, digits: 1, height: 190 });
      if (an.apogee) alt.setOverlays({ marks: [{ t: an.apogee.t, y: an.apogee.alt, label: `Apogee ${an.apogee.alt.toFixed(0)} m` }] });
      add({ title: 'Vertical speed', unit: 'm/s, from pressure', series: [{ key: 'vs', label: 'Vertical speed', color: LINE }], includeZero: true, minSpan: 4, digits: 1, height: 130 });
    } else {
      host.append(el('p', 'hint', 'This file has no pressure data, so there is no altitude or vertical speed.'));
    }
    add({ title: 'Acceleration', unit: 'g, rocket axes', series: [...xyz('a'), { key: 'mag', label: 'Magnitude', color: INK, width: 1.25 }], includeZero: true, minSpan: 2.4, height: 180 });
    add({ title: 'Rotation rate', unit: '°/s, rocket axes', series: xyz('g'), symmetric: true, minSpan: 60, digits: 1, height: 160 });
    add({ title: 'Temperature', unit: '°C', series: [{ key: 'temp', label: 'Temperature', color: LINE }], minSpan: 2, height: 100 });
    if (hasBatt) add({ title: 'Battery', unit: 'V', series: [{ key: 'vbat', label: 'Battery', color: LINE }], minSpan: 0.2, digits: 3, height: 100 });
  }

  zoomTo(key) {
    const r = this.ranges[key];
    if (!r) return;
    this.group.setRange(r[0], r[1]);
    this._preset(key);
  }

  _preset(key) {
    for (const k of ['all', 'flight', 'ascent']) $('rp-zoom-' + k).setAttribute('aria-pressed', String(k === key));
  }

  zoomBy(t, factor) {
    const [a, b] = this.group.range;
    const all = this.ranges.all;
    const span = Math.max(0.25, Math.min(all[1] - all[0], (b - a) * factor));
    const f = (t - a) / (b - a);
    let t0 = t - f * span;
    t0 = Math.max(all[0], Math.min(all[1] - span, t0));
    this.group.setRange(t0, t0 + span);
    this._preset(null);
  }

  /** Move the cursor to t and bring it into view. */
  jump(t) {
    this.setCursor(t);
    const [a, b] = this.group.range;
    if (this.tc < a || this.tc > b) {
      const span = b - a;
      const all = this.ranges.all;
      const t0 = Math.max(all[0], Math.min(all[1] - span, this.tc - span / 2));
      this.group.setRange(t0, t0 + span);
      this._preset(null);
    }
  }

  setCursor(t, fromScrubber = false) {
    const tr = this.track;
    if (!tr) return;
    this.tc = Math.max(tr.t[0], Math.min(tr.t[tr.n - 1], t));
    this.group.setCursor(this.tc);
    if (!fromScrubber) $('rp-scrub').value = this.tc.toFixed(2);
    this.cursorDirty = true;
  }

  toggle() {
    if (!this.track) return;
    if (this.playing) return this.pause();
    const tr = this.track;
    if (this.tc >= tr.t[tr.n - 1] - 0.01) this.setCursor(this.ranges.flight ? this.ranges.flight[0] : tr.t[0]);
    this.playing = true;
    this.lastFrame = 0;
    const b = $('rp-play');
    b.textContent = 'Pause';
    b.setAttribute('aria-label', 'Pause');
  }

  pause() {
    this.playing = false;
    const b = $('rp-play');
    b.textContent = 'Play';
    b.setAttribute('aria-label', 'Play');
  }

  _key(e) {
    if (!this.track || $('view-replay').hidden || e.altKey || e.ctrlKey || e.metaKey) return;
    if (e.target.closest && e.target.closest('input, select, button, summary, a, textarea')) return;
    if (e.key === ' ') {
      e.preventDefault();
      this.toggle();
    } else if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') {
      e.preventDefault();
      const dir = e.key === 'ArrowRight' ? 1 : -1;
      if (e.shiftKey) return this.jump(this.tc + dir);
      const tr = this.track;
      const i = indexAt(tr, this.tc);
      const j = Math.max(0, Math.min(tr.n - 1, tr.t[i] < this.tc && dir < 0 ? i : i + dir));
      this.jump(tr.t[j]);
    }
  }

  /** Called once per animation frame while the replay view is shown. */
  frame(now) {
    const tr = this.track;
    if (!tr) return;
    if (this.playing) {
      const dt = this.lastFrame ? Math.min(0.1, (now - this.lastFrame) / 1000) : 0;
      this.lastFrame = now;
      const end = tr.t[tr.n - 1];
      this.setCursor(this.tc + dt * this.speed);
      if (this.tc >= end) this.pause();
      const [a, b] = this.group.range;
      if (this.tc > b || this.tc < a) {
        // follow the cursor: turn the page
        const span = b - a;
        const all = this.ranges.all;
        const t0 = Math.max(all[0], Math.min(all[1] - span, this.tc - span * 0.05));
        this.group.setRange(t0, t0 + span);
        this._preset(null);
      }
    }
    if (this.cursorDirty) {
      this.cursorDirty = false;
      this._atCursor();
    }
    this.group.draw();
    this.view.render();
  }

  _atCursor() {
    const tr = this.track;
    const i = indexAt(tr, this.tc);
    // in a hole: the last sample before it is not the attitude now
    const hole = this.tc - tr.t[i] > 0.02 && (i === tr.n - 1 || tr.brk[i + 1]);
    // nor inside a late sample's long step: the plots stay connected, but the estimator did not integrate across it
    const gap = attitudeGapAt(tr, i, this.tc);
    const q = [this.att.q[4 * i], this.att.q[4 * i + 1], this.att.q[4 * i + 2], this.att.q[4 * i + 3]];
    const trust = this.att.trust[i];
    const lost = gap || trust === TRUST.LOST;
    this.view.setAttitude(q, lost);
    let text = TRUST_TEXT[trust];
    if (hole) text = 'No data at this time';
    else if (gap) text = 'Not known between these samples';
    else if (trust === TRUST.LOST) {
      for (const note of this.att.notes) {
        if (note.index > i) break;
        text = note.text;
      }
    }
    setChip($('rp-trust'), gap ? 'critical' : trustLevel(trust), text);
    setText($('rp-tilt'), lost ? 'not known' : tiltDeg(q).toFixed(0) + '°');
    setText($('rp-now'), this.fmt(this.tc));
    setText($('rp-state'), hole ? 'NO DATA' : STATES[tr.state[i]] || '?');
    if ($('rp-table-box').open && i !== this.tableIndex) this._table(i);
  }

  _table(i) {
    this.tableIndex = i;
    const tr = this.track;
    const c = this.data.cols;
    const table = $('rp-table');
    const head = el('tr');
    for (const h of ['time', 'seq', 'state', 'ax raw', 'ay raw', 'az raw', 'gx raw', 'gy raw', 'gz raw', 'aX g', 'aY g', 'aZ g',
      'ωX °/s', 'ωY °/s', 'ωZ °/s', 'pressure Pa', 'altitude m', 'temp °C', 'battery V', 'flags']) head.append(el('th', '', h));
    const rows = [head];
    const num = (v, d) => (Number.isFinite(v) ? v.toFixed(d) : '–');
    for (let k = Math.max(0, i - 6); k <= Math.min(tr.n - 1, i + 6); k++) {
      const r = el('tr', k === i ? 'at' : '');
      const cells = [
        this.fmt(tr.t[k], 3), tr.seq[k], STATES[tr.state[k]] || '?',
        tr.rawA[3 * k], tr.rawA[3 * k + 1], tr.rawA[3 * k + 2], tr.rawG[3 * k], tr.rawG[3 * k + 1], tr.rawG[3 * k + 2],
        num(c.ax.a[3 * k], 3), num(c.ax.a[3 * k + 1], 3), num(c.ax.a[3 * k + 2], 3),
        num(c.gx.a[3 * k], 1), num(c.gx.a[3 * k + 1], 1), num(c.gx.a[3 * k + 2], 1),
        num(tr.pressure[k], 0), num(this.an.alt[k], 1), num(tr.temp[k], 2), num(tr.vbat[k], 3),
        '0x' + tr.flags[k].toString(16).padStart(2, '0') + (tr.brk[k] && k ? ' ← data missing before' : ''),
      ];
      for (const v of cells) r.append(el('td', '', String(v)));
      rows.push(r);
    }
    table.replaceChildren(...rows);
  }
}
