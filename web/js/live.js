// The live view: samples from the helper drive the attitude estimate, the 3D rocket,
// three scrolling plots and the raw console. When the stream stops the view says so and
// the rocket becomes a ghost: an old value is never shown as live.
import { TimePlot, PlotGroup } from './plot.js';
import { RocketView, axesKey, AXIS_COLORS } from './rocket3d.js';
import { AttitudeEstimator, TRUST } from './attitude.js';
import { qMul, qConj, tiltDeg } from './quat.js';
import { G0, DEG } from './vehicle.js';
import { saturated } from './track.js';
import { $, drawCells, setChip, setText, trustLevel } from './ui.js';
import { PadState } from './pad.js';
import { RadioState } from './radio.js';

const WINDOW_S = 10; // seconds of data on the plots
const CAP = 8192; // samples kept (more than WINDOW_S at any rate up to 400 Hz)
const STALE_MS = 600;
const INK = '#e8ece9';
const LINK_TEXT = {
  streaming: ['good', 'Live'], silent: ['warn', 'No valid samples'], downloading: ['warn', 'Downloading'],
  unplugged: ['critical', 'Unplugged'], busy: ['critical', 'Port in use'], error: ['critical', 'Error'],
  refused: ['critical', 'Refused'], idle: ['off', 'Not connected'], lost: ['critical', 'Helper stopped'],
  connecting: ['warn', 'Connecting'], reconnecting: ['warn', 'Reconnecting'],
};

/** [level, text] of the connection pill. "No valid samples" is a warning only for a board that should stream: a flight
 *  computer or a LoRa receiver sends none by design, and the helper says so (`by_design`). A board that has said nothing yet
 *  is neither, for a few seconds (`waiting`). */
export function linkChip(status) {
  if (status.link === 'silent' && status.by_design) return ['good', 'Connected'];
  if (status.link === 'silent' && status.waiting) return ['off', 'Waiting for the board'];
  return LINK_TEXT[status.link] || ['off', status.link];
}

/** One stored file as the board listed it. A mark the board did not send is left out, not guessed. */
export function fileLabel(f) {
  const launch = f.launch === null ? '' : f.launch ? ' · launch' : ' · no launch';
  const got = f.downloaded === null ? '' : f.downloaded ? ' · downloaded' : ' · not downloaded';
  return `${f.index}: ${f.size} bytes · CRC ${f.crc32}${launch}${got}`;
}

export class LiveView {
  constructor(vehicle, helper, openSaved) {
    this.vehicle = vehicle;
    this.helper = helper;
    this.openSaved = openSaved;
    this.status = { link: 'idle', message: '' };
    this.overview = null;
    this.est = new AttitudeEstimator();
    this.qRef = null;
    this.aScale = vehicle.accelGPerLsb; // g per count
    this.gScale = vehicle.gyroDpsPerLsb; // deg/s per count
    this.buf = {
      n: 0, t: new Float64Array(CAP), brk: new Uint8Array(CAP),
      acc: new Float32Array(3 * CAP), mag: new Float32Array(CAP), gyr: new Float32Array(3 * CAP),
    };
    const b = this.buf;
    b.cols = {
      ax: { a: b.acc, stride: 3, off: 0 }, ay: { a: b.acc, stride: 3, off: 1 }, az: { a: b.acc, stride: 3, off: 2 },
      mag: { a: b.mag, stride: 1, off: 0 },
      gx: { a: b.gyr, stride: 3, off: 0 }, gy: { a: b.gyr, stride: 3, off: 1 }, gz: { a: b.gyr, stride: 3, off: 2 },
    };
    this._resetStream();
    this.lines = [];
    this.paused = false;
    this.fresh = false;
    this.lastWall = 0;
    this.lastUi = 0;
    this.savedName = null;
    this.pad = new PadState();
    this.radio = new RadioState();

    if (!helper.present) {
      $('live-nohelper').hidden = false;
      $('live-main').hidden = true;
      return;
    }
    this.view = new RocketView($('live-scene'), vehicle);
    axesKey($('live-axes-key'), vehicle);
    const xyz = (p) => [
      { key: p + 'x', label: 'X', color: AXIS_COLORS.x }, { key: p + 'y', label: 'Y', color: AXIS_COLORS.y },
      { key: p + 'z', label: 'Z', color: AXIS_COLORS.z },
    ];
    const xLabel = (t, step) => t.toFixed(step < 1 ? 1 : 0) + ' s';
    const host = $('live-plots');
    this.group = new PlotGroup();
    for (const options of [
      { title: 'Acceleration', unit: 'g, rocket axes', series: xyz('a'), symmetric: true, minSpan: 2.4, height: 170 },
      { title: 'Acceleration magnitude', unit: 'g', series: [{ key: 'mag', label: 'Magnitude', color: INK }], includeZero: true, minSpan: 2, height: 120 },
      { title: 'Rotation rate', unit: '°/s, rocket axes', series: xyz('g'), symmetric: true, minSpan: 200, digits: 1, height: 170 },
    ]) {
      this.group.add(new TimePlot(host, { ...options, xLabel })).setData(this.buf);
    }
    this.group.setRange(-WINDOW_S, 0);

    helper.on('status', (s) => this._onStatus(s));
    helper.on('samples', (d) => {
      for (const s of d.s) this._ingest(s);
    });
    helper.on('download', (d) => this._onDownload(d));
    helper.on('files', (d) => this._onFiles(d));
    helper.on('ack', (d) => this._onAck(d));
    helper.on('pad', (d) => {
      this.pad.feed(d, performance.now());
      $('live-pad').hidden = false;
    });
    helper.on('radio', (d) => {
      this.radio.feed(d, performance.now());
      $('live-radio').hidden = false;
    });
    helper.on('recording', (d) => {
      if (d.state === 'error') this._note(d.message);
      else this._note(`Saved ${d.bin} and its .csv: ${d.samples} samples.`, d.bin);
    });
    helper.on('lost', () => this._onStatus({ link: 'lost', message: 'The helper stopped. Start it again: python -m ares' }));
    helper.on('reconnecting', (d) => {
      this._onStatus({ link: 'reconnecting', message: d.message });
      // a download's last event may be lost with the stream: do not leave its progress bar standing
      if (!$('live-progress').hidden) this._note('The page lost contact during the download. Look for the file among the saved files in Replay, or download again.');
    });

    $('live-connect').addEventListener('click', () => this._connectClick());
    $('live-record').addEventListener('click', () => this._command('/api/record', { on: !this.status.recording }));
    $('live-list').addEventListener('click', () => {
      this._note('Asking the board for its file list.');
      this._command('/api/list', {});
    });
    $('live-download').addEventListener('click', () => {
      const pick = $('live-file');
      this._note('Asking the board for its flight log.');
      this._command('/api/download', { index: pick.hidden ? 0 : Number(pick.value) });   // 0 is the newest file
    });
    $('live-upright').addEventListener('click', () => {
      this.qRef = this.est.q.slice();
      $('live-upright-clear').hidden = false;
      setText($('live-hint'), 'Offset on: the position of the board when you pressed the button is shown as nose up. Heading is relative: the board has no compass.');
    });
    $('live-upright-clear').addEventListener('click', () => {
      this.qRef = null;
      $('live-upright-clear').hidden = true;
      setText($('live-hint'), 'Tilt comes from gravity while the board is still. Heading is relative: the board has no compass, so rotation about the vertical drifts.');
    });
    $('live-console-pause').addEventListener('click', (e) => {
      this.paused = !this.paused;
      e.currentTarget.setAttribute('aria-pressed', String(this.paused));
      e.currentTarget.textContent = this.paused ? 'Resume' : 'Pause';
    });
    $('live-open-saved').addEventListener('click', () => this.savedName && this.openSaved(this.savedName));
    this._onStatus(this.status);
    this._poll();
    setInterval(() => this._poll(), 2000);
  }

  _resetStream() {
    this.buf.n = 0;
    this.lastUs = null;
    this.lastSeq = null;
    this.lastT = 0;
    this.wraps = 0;
    this.t0 = null;
    this.tempC = null;
    this.est.reset();
  }

  async _poll() {
    if (document.hidden) return;
    try {
      this.overview = await this.helper.get('/api/status');
    } catch (e) {
      return;
    }
    this._controls();
  }

  async _command(path, body) {
    const res = await this.helper.post(path, body);
    if (res && res.ok === false) this._note(res.message || 'The helper refused the command.');
    return res;
  }

  _connectClick() {
    const link = this.status.link;
    if (link === 'idle' || link === 'refused') {
      const boards = (this.overview && this.overview.boards) || [];
      const pick = $('live-board');
      const id = boards.length > 1 ? pick.value : boards[0] && boards[0].id;
      if (id) this._command('/api/connect', { board: id });
    } else {
      this._command('/api/disconnect', {});
    }
  }

  _note(text, savedName = null) {
    $('live-notes').hidden = false;
    setText($('live-note'), text);
    this.savedName = savedName;
    $('live-open-saved').hidden = !savedName;
    $('live-progress').hidden = true;
  }

  _onDownload(d) {
    if (d.state === 'running') {
      $('live-notes').hidden = false;
      $('live-open-saved').hidden = true;
      const bar = $('live-progress');
      bar.hidden = false;
      const f = d.size ? d.received / d.size : 0;
      bar.firstElementChild.style.width = (100 * f).toFixed(1) + '%';
      setText($('live-note'), d.size ? `Downloading: ${d.received} of ${d.size} bytes.` : 'Downloading.');
    } else if (d.state === 'done') {
      const bad = d.failed_checks ? ` ${d.failed_checks} failed their check.` : '';
      this._note(`Saved ${d.bin} and ${d.csv}: ${d.bytes} bytes, ${d.records} records.${bad} The file matches the board's checksum.`, d.bin);
    } else {
      this._note(d.message || 'The download failed.');
    }
  }

  _onFiles(d) {
    const pick = $('live-file');
    if (d.state !== 'done') {
      pick.hidden = true;
      this._note(d.message || 'The file list failed.');
      return;
    }
    pick.replaceChildren(...d.files.map((f) => new Option(fileLabel(f), f.index)));
    pick.hidden = !d.files.length;
    const waiting = d.files.filter((f) => f.launch && f.downloaded === false).length;
    this._note(d.files.length
      ? `${d.files.length} file(s) on the board, the newest first.` + (waiting ? ` ${waiting} with a launch not downloaded yet.` : '')
      : 'The board holds no files.');
  }

  _onAck(d) {
    // Added to the note of the download it belongs to: whether the board now knows the file is safe here.
    setText($('live-note'), `${$('live-note').textContent} ${d.message}`);
    if (d.state !== 'marked') return;
    for (const o of $('live-file').options) {
      if (Number(o.value) === d.index) o.textContent = o.textContent.replace('not downloaded', 'downloaded');
    }
  }

  _onStatus(s) {
    const was = this.status.link;
    this.status = s;
    const up = (l) => l === 'streaming' || l === 'silent' || l === 'downloading';
    if (s.link === 'streaming' && !up(was)) this._resetStream();
    if (up(s.link) && !up(was)) {
      this.pad.reset(); // the status of another connection is not this one's
      this.radio.reset();
    }
    const [level, text] = linkChip(s);
    const who = s.board ? ` · ${s.board.label}${s.board.hint ? ' ' + s.board.hint : ''}` : '';
    setChip($('live-status'), level, text + who);
    setChip($('link-chip'), level, text);
    setText($('live-message'), s.link === 'streaming' ? '' : s.message || '');
    $('live-synthetic').hidden = !s.synthetic;
    const n = (v) => (v === null || v === undefined ? '–' : String(v));
    setText($('lt-rate'), s.rate_hz ? s.rate_hz.toFixed(1) + ' Hz' : '–');
    setText($('lt-samples'), n(s.samples));
    setText($('lt-gaps'), n(s.seq_gaps));
    setText($('lt-bad'), n(s.bad_lines));
    setText($('lt-imu'), s.imu || '–');
    setText($('lt-sketch'), s.sketch ? 'sketch ' + s.sketch : ' ');
    this._controls();
  }

  _controls() {
    const link = this.status.link;
    const o = this.overview;
    const boards = (o && o.boards) || [];
    const off = link === 'idle' || link === 'refused';
    const connect = $('live-connect');
    connect.textContent = off ? 'Connect' : 'Disconnect';
    connect.className = off ? 'primary' : '';
    connect.disabled = link === 'lost' || link === 'reconnecting' || (off && !boards.length);
    const pick = $('live-board');
    pick.hidden = !(off && boards.length > 1);
    const want = boards.map((b) => b.id).join(',');
    if (pick.dataset.ids !== want) {
      pick.dataset.ids = want;
      pick.replaceChildren(...boards.map((b) => new Option(`${b.label} ${b.hint}`, b.id)));
    }
    const up = link === 'streaming' || link === 'silent';
    const rec = $('live-record');
    rec.disabled = link !== 'streaming' && !this.status.recording;
    rec.setAttribute('aria-pressed', String(!!this.status.recording));
    rec.textContent = this.status.recording ? 'Stop recording' : 'Record';
    $('live-download').disabled = !up;
    $('live-list').disabled = !up;
    if (!up && link !== 'downloading') $('live-file').hidden = true;   // a file list belongs to one connection
    if (off && o && !boards.length) {
      const refused = o.refused && o.refused.length ? ` ${o.refused.length} other port(s) refused.` : '';
      setText($('live-message'), (o.problem || 'No allowlisted board is plugged in.') + refused);
    }
  }

  /** The flight computer panel. A warning is never shown by colour alone: it carries its icon. */
  _drawPad(now) {
    if ($('live-pad').hidden) return;
    const link = this.status.link;
    const v = this.pad.view(now, link === 'streaming' || link === 'silent' || link === 'downloading');
    setText($('pad-why'), v.why);
    drawCells('pad', v.cells);
  }

  /** The radio panel: values only from packets that counted; a reject, a gap and a restart said in words. */
  _drawRadio(now) {
    if ($('live-radio').hidden) return;
    const v = this.radio.view(now);
    drawCells('radio', v.cells);
    setText($('radio-events'), v.events.slice(-3).map((e) => e.text).join(' · '));
  }

  /** One sample from the helper: [seq, t_us, ax, ay, az, gx, gy, gz, temp_raw], raw counts, sensor axes. */
  _ingest(s) {
    const seq = s[0];
    const us = s[1];
    if (this.lastUs !== null && us < this.lastUs) {
      if (this.lastUs > 4.0e9 && us < 3.0e8) this.wraps++; // the 32-bit microsecond counter wrapped
      else this._resetStream(); // the board restarted: its clock began again
    }
    const first = this.lastUs === null;
    if (first) this.t0 = us;
    this.lastUs = us;
    const t = (this.wraps * 4294967296 + us - this.t0) / 1e6;
    const dt = first ? 0 : t - this.lastT;
    const lostSeq = !first && ((seq - this.lastSeq) & 0xffff) !== 1;
    this.lastSeq = seq;
    this.lastT = t;

    const rawA = [s[2], s[3], s[4]];
    const rawG = [s[5], s[6], s[7]];
    const a = this.vehicle.toRocket(rawA).map((v) => v * this.aScale);
    const g = this.vehicle.toRocket(rawG).map((v) => v * this.gScale);
    // An unpowered IMU answers with exact zeros on every axis.
    const dead = !rawA[0] && !rawA[1] && !rawA[2] && !rawG[0] && !rawG[1] && !rawG[2];
    const acc = a.map((v) => v * G0);
    const gyr = g.map((v) => v * DEG);
    if (dead) {
      this.est.lose('the IMU returned no data');
    } else if (first) {
      this.est.alignTo(acc);
      this.est.update(gyr, acc, 0.001);
    } else if (dt > 0.05) {
      this.est.lose('data missing');
      this.est.update(gyr, acc, 0.001);
    } else {
      this.est.update(gyr, acc, dt, { atLimit: rawG.some(saturated) });
    }
    this.tempC = this.vehicle.profile.imu.temp_offset_c + s[8] / this.vehicle.profile.imu.temp_lsb_per_c;

    const b = this.buf;
    if (b.n === CAP) {
      const keep = CAP / 2;
      b.t.copyWithin(0, keep);
      b.brk.copyWithin(0, keep);
      b.mag.copyWithin(0, keep);
      b.acc.copyWithin(0, 3 * keep);
      b.gyr.copyWithin(0, 3 * keep);
      b.n = keep;
    }
    const i = b.n++;
    b.t[i] = t;
    b.brk[i] = first || lostSeq || dt > 0.05 ? 1 : 0;
    for (let k = 0; k < 3; k++) {
      b.acc[3 * i + k] = dead ? NaN : a[k];
      b.gyr[3 * i + k] = dead ? NaN : g[k];
    }
    b.mag[i] = dead ? NaN : Math.hypot(a[0], a[1], a[2]);

    if (!this.paused) {
      const pad = (v, w) => String(v).padStart(w);
      this.lines.push(`${pad(seq, 6)} ${pad(us, 11)} ${rawA.map((v) => pad(v, 7)).join('')}  ${rawG.map((v) => pad(v, 7)).join('')} ${pad(s[8], 7)}${lostSeq ? '   <- samples lost before this one' : ''}`);
      if (this.lines.length > 200) this.lines.splice(0, this.lines.length - 200);
    }
    this.fresh = true;
    this.lastWall = performance.now();
  }

  /** Called once per animation frame while the live view is shown. */
  frame(now) {
    if (!this.helper.present) return;
    const b = this.buf;
    if (this.fresh) {
      this.fresh = false;
      const tLast = b.n ? b.t[b.n - 1] : 0;
      this.group.latest = tLast;
      this.group.setRange(tLast - WINDOW_S, tLast);
      this.group.invalidate();
    }
    this.group.draw();

    const stale = this.status.link !== 'streaming' || now - this.lastWall > STALE_MS || !b.n;
    const q = this.qRef ? qMul(this.est.q, qConj(this.qRef)) : this.est.q;
    const lost = this.est.trust === TRUST.LOST;
    if (this.view) {
      this.view.setAttitude(q, stale || lost);
      this.view.render();
    }
    if (now - this.lastUi < 120) return;
    this.lastUi = now;
    const overlay = $('live-stale');
    overlay.hidden = !stale;
    $('live-plots').classList.toggle('stale', stale);
    if (stale) this.group.latest = null; // old values are history: they are not shown as the present reading
    else if (b.n) this.group.latest = b.t[b.n - 1];
    if (stale) {
      const why = this.status.link === 'streaming' ? 'Waiting for samples.' : this.status.message || 'Not connected.';
      setText(overlay, `No live data. ${why}`);
      setChip($('live-trust'), 'off', 'No live data');
      setText($('live-tilt'), '–');
    } else {
      setChip($('live-trust'), trustLevel(this.est.trust), this.est.describe());
      setText($('live-tilt'), lost ? 'not known' : tiltDeg(q).toFixed(0) + '°');
    }
    setText($('lt-temp'), this.tempC === null || stale ? '–' : this.tempC.toFixed(1) + ' °C');
    this._drawPad(now);
    this._drawRadio(now);
    if (!this.paused) {
      const box = $('live-console');
      const head = '   seq        t_us      ax     ay     az       gx     gy     gz    temp';
      const text = head + '\n' + this.lines.slice(-60).join('\n');
      if (box.textContent !== text) {
        box.textContent = text;
        box.scrollTop = box.scrollHeight;
      }
    }
  }
}
