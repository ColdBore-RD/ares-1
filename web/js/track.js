// The one data model for live data, downloads and replay: time-indexed samples in SI units
// and rocket axes, with the raw counts kept.
//
// A Track holds column arrays of the same length n (one entry per data sample):
//   t        seconds on one timeline (power-on of the first boot is 0)
//   seg      index of the boot segment the sample belongs to
//   seq, state, flags
//   rawA/rawG  int16 counts as logged (3 per sample)
//   acc      m/s2, rocket axes, calibration offset removed (3 per sample)
//   gyr      rad/s, rocket axes, calibration offset removed (3 per sample)
//   pressure Pa (NaN when not measured), temp deg C, vbat V (NaN when not measured)
//   brk      1 when data is missing just before this sample: a plot must lift its pen
//   bad      1 when the IMU values of this sample are not usable (dead sensor)
// plus gps fixes, boot segments and a list of issues. Nothing is interpolated: a gap, a
// failed check or a restart becomes an issue and a break. One late sample with an unbroken
// sequence (a tick held up by a flash write) is an info-level 'late' note, not a break.
import { DEFAULT_HEADER, AXES_SENSOR, NOT_IN_FLIGHT, ALT_UNKNOWN, FLAG_RESET, FLAG_IMU_FAULT } from './logformat.js';
import { G0, DEG } from './vehicle.js';

export const HIGH_RATE_MAX_DT = 0.015; // a 100 Hz step, with margin
export const LATE_MAX_DT = 0.1; // a longer step, or one across a sequence jump, is a hole in the data
/** Issue kinds that are notes, not problems: shown, but no break and no warning. */
export const INFO_ISSUES = new Set(['late']);
const M_PER_DEG = 111320;

export class TrackBuilder {
  constructor(vehicle, header = {}, capacity = 1024) {
    this.vehicle = vehicle;
    this.header = { ...DEFAULT_HEADER, ...header };
    this.hasHeader = Object.keys(header).length > 0;
    this.aScale = this.header.accel_ug_per_lsb * 1e-6 * G0;
    this.gScale = this.header.gyro_udps_per_lsb * 1e-6 * DEG;
    this.mapAxes = this.header.axes_frame === AXES_SENSOR;
    this.n = 0;
    this._alloc(capacity);
    this.gps = [];
    this.segments = [];
    this.issues = [];
    this._pendingBreak = false;
  }

  _alloc(cap) {
    const grow = (Type, per, old) => {
      const a = new Type(cap * per);
      if (old) a.set(old.subarray(0, this.n * per));
      return a;
    };
    this.t = grow(Float64Array, 1, this.t);
    this.seg = grow(Uint16Array, 1, this.seg);
    this.seq = grow(Uint16Array, 1, this.seq);
    this.state = grow(Uint8Array, 1, this.state);
    this.flags = grow(Uint8Array, 1, this.flags);
    this.rawA = grow(Int16Array, 3, this.rawA);
    this.rawG = grow(Int16Array, 3, this.rawG);
    this.acc = grow(Float32Array, 3, this.acc);
    this.gyr = grow(Float32Array, 3, this.gyr);
    this.pressure = grow(Float32Array, 1, this.pressure);
    this.temp = grow(Float32Array, 1, this.temp);
    this.vbat = grow(Float32Array, 1, this.vbat);
    this.brk = grow(Uint8Array, 1, this.brk);
    this.bad = grow(Uint8Array, 1, this.bad);
    this.cap = cap;
  }

  /** Flag that data is missing before the next sample. */
  breakNext() {
    this._pendingBreak = true;
  }

  /** Add one sample. accel and gyro are raw counts as logged; t is seconds on the track timeline. */
  push(t, seg, seq, state, flags, accel, gyro, pressurePa, tempC, vbatV) {
    if (this.n === this.cap) this._alloc(this.cap * 2);
    const i = this.n++;
    const h = this.header;
    let a = [accel[0] - h.accel_offset[0], accel[1] - h.accel_offset[1], accel[2] - h.accel_offset[2]];
    let g = [gyro[0] - h.gyro_offset[0], gyro[1] - h.gyro_offset[1], gyro[2] - h.gyro_offset[2]];
    if (this.mapAxes) {
      a = this.vehicle.toRocket(a);
      g = this.vehicle.toRocket(g);
    }
    this.t[i] = t;
    this.seg[i] = seg;
    this.seq[i] = seq;
    this.state[i] = state;
    this.flags[i] = flags;
    for (let k = 0; k < 3; k++) {
      this.rawA[3 * i + k] = accel[k];
      this.rawG[3 * i + k] = gyro[k];
      this.acc[3 * i + k] = a[k] * this.aScale;
      this.gyr[3 * i + k] = g[k] * this.gScale;
    }
    this.pressure[i] = pressurePa > 0 ? pressurePa : NaN;
    this.temp[i] = tempC;
    this.vbat[i] = vbatV > 0 ? vbatV : NaN;
    this.brk[i] = this._pendingBreak || i === 0 ? 1 : 0;
    // An unpowered IMU answers with exact zeros and no bus error: zeros on all six axes are a fault.
    const zeros = !accel[0] && !accel[1] && !accel[2] && !gyro[0] && !gyro[1] && !gyro[2];
    this.bad[i] = zeros || flags & FLAG_IMU_FAULT ? 1 : 0;
    this._pendingBreak = false;
    return i;
  }

  issue(kind, t, detail, t2) {
    this.issues.push({ kind, t, t2: t2 ?? t, detail });
  }
}

/** Is the raw value at the end of the int16 range (sensor at its limit)? */
export const saturated = (raw) => raw >= 32767 || raw <= -32768;

/**
 * Build a Track from a decoded log ({header, records, truncated} from decodeLog or parseCsv).
 */
export function buildTrack(log, vehicle, source = '') {
  const b = new TrackBuilder(vehicle, log.header, Math.max(16, log.records.length));
  b.source = source;
  b.format = log.format || 'bin';
  let seg = -1;
  let offset = 0; // seconds: track time = offset + t_ms / 1000 inside a segment
  let last = null; // the previous data record in this segment
  let lastT = 0;
  let launchT = null; // track time of the first record in a flight state
  let pendingBoot = null;
  let prevDt = Infinity;
  let gapCandidate = null;
  const startSegment = (bootRecord, firstMs) => {
    let approx = false;
    if (seg >= 0) {
      // The millisecond clock restarted. The earliest possible start is the last record
      // before the restart. If the boot record carries the time since launch, use it.
      let o = lastT - firstMs / 1000 + 0.001;
      if (bootRecord && bootRecord.since_launch_ms !== NOT_IN_FLIGHT && launchT !== null) {
        o = Math.max(o, launchT + bootRecord.since_launch_ms / 1000);
      }
      offset = o;
      approx = true;
    }
    seg++;
    b.segments.push({ start: b.n, end: b.n, boot: bootRecord, offset, timeApproximate: approx });
    last = null;
    prevDt = Infinity;
    gapCandidate = null;
  };

  for (const r of log.records) {
    if (r.type === 'corrupt') {
      b.issue('crc', lastT, `record at byte ${r.offset} failed its check (${r.why})`);
      b.breakNext();
      continue;
    }
    if (r.type === 'boot') {
      pendingBoot = r;
      continue;
    }
    if (r.type === 'gps') {
      if (seg < 0) startSegment(null, r.t_ms);
      b.gps.push({
        t: offset + r.t_ms / 1000, seg, lat: r.lat_e7 / 1e7, lon: r.lon_e7 / 1e7,
        alt: r.alt_cm === ALT_UNKNOWN ? NaN : r.alt_cm / 100, // no altitude from the receiver: never drawn as a value
        sats: r.sats, fix: r.fix, hdop: r.hdop_x100 / 100, speed: r.speed_cm_s / 100, course: r.course_cdeg / 100,
      });
      continue;
    }
    if (r.type !== 'data') continue;

    const backward = last && r.t_ms < last.t_ms;
    if (seg < 0 || pendingBoot || backward || (last && r.flags & FLAG_RESET)) {
      const hadData = seg >= 0 && b.n > 0;
      const boot = pendingBoot;
      pendingBoot = null;
      startSegment(boot, r.t_ms);
      if (hadData) {
        const t0 = offset + r.t_ms / 1000;
        const why = boot
          ? `restart (reset reason ${boot.reset_reason}, boot ${boot.boot_count}): time after it is approximate`
          : 'restart without a boot record: the clock went backward';
        b.issue('restart', lastT, why, t0);
        b.breakNext();
      }
    }
    const t = offset + r.t_ms / 1000;
    if (last) {
      if (r.seq === last.seq && r.t_ms === last.t_ms) {
        b.issue('duplicate', t, `record at byte ${r.offset} repeats sequence number ${r.seq}`);
        continue;
      }
      const step = (r.seq - last.seq + 65536) % 65536;
      if (step !== 1) {
        b.issue('seq-gap', lastT, `${(step + 65535) % 65536} records missing (sequence ${last.seq} to ${r.seq})`, t);
        b.breakNext();
      }
      // A hole inside a 100 Hz run: one long step with normal steps on both sides. Up to
      // LATE_MAX_DT with consecutive seq it is one late sample (the sketch reports late ticks).
      const dt = (r.t_ms - last.t_ms) / 1000;
      if (gapCandidate && dt <= HIGH_RATE_MAX_DT) {
        const ms = Math.round(gapCandidate.dt * 1000);
        // a step already broken (a record failed its check in it, say) stays a hole
        if (gapCandidate.step === 1 && gapCandidate.dt <= LATE_MAX_DT && !b.brk[gapCandidate.index]) {
          b.issue('late', gapCandidate.t0, `one sample ${ms} ms after the one before, sequence unbroken`, gapCandidate.t1);
        } else {
          b.issue('gap', gapCandidate.t0, `no samples for ${ms} ms`, gapCandidate.t1);
          b.brk[gapCandidate.index] = 1;
        }
      }
      gapCandidate = dt > HIGH_RATE_MAX_DT && prevDt <= HIGH_RATE_MAX_DT ? { t0: lastT, t1: t, dt, step, index: b.n } : null;
      prevDt = dt;
    }
    const i = b.push(t, seg, r.seq, r.state, r.flags, r.accel, r.gyro, r.pressure_pa, r.temp_c_x100 / 100, r.vbat_mv / 1000);
    if (b.bad[i]) b.issue('imu-fault', t, 'the IMU returned zeros on every axis');
    if (launchT === null && r.state >= 1 && r.state <= 3) launchT = t;
    b.segments[seg].end = b.n;
    last = r;
    lastT = t;
  }
  if (log.truncated) b.issue('truncated', lastT, `the file ends inside a record (${log.truncated} extra bytes)`);
  return finish(b);
}

/** Freeze a builder into a Track (also used for live recordings). */
export function finish(b) {
  const n = b.n;
  const track = {
    n, vehicle: b.vehicle, header: b.header, hasHeader: b.hasHeader, source: b.source || '', format: b.format || '',
    t: b.t.subarray(0, n), seg: b.seg.subarray(0, n), seq: b.seq.subarray(0, n), state: b.state.subarray(0, n),
    flags: b.flags.subarray(0, n), rawA: b.rawA.subarray(0, 3 * n), rawG: b.rawG.subarray(0, 3 * n),
    acc: b.acc.subarray(0, 3 * n), gyr: b.gyr.subarray(0, 3 * n), pressure: b.pressure.subarray(0, n),
    temp: b.temp.subarray(0, n), vbat: b.vbat.subarray(0, n), brk: b.brk.subarray(0, n), bad: b.bad.subarray(0, n),
    gps: b.gps, segments: b.segments, issues: b.issues,
  };
  // sensor at its limit: one issue per run
  for (const [name, raw] of [['accelerometer', track.rawA], ['gyro', track.rawG]]) {
    let from = -1;
    for (let i = 0; i <= n; i++) {
      const sat = i < n && (saturated(raw[3 * i]) || saturated(raw[3 * i + 1]) || saturated(raw[3 * i + 2]));
      if (sat && from < 0) from = i;
      if (!sat && from >= 0) {
        track.issues.push({
          kind: name === 'gyro' ? 'gyro-limit' : 'accel-limit', t: track.t[from], t2: track.t[i - 1],
          detail: `${name} at the end of its range for ${i - from} samples`,
        });
        from = -1;
      }
    }
  }
  // GPS positions as metres east and north of the first fix
  const first = track.gps.find((g) => g.fix);
  if (first) {
    const k = Math.cos(first.lat * DEG);
    for (const g of track.gps) {
      g.east = (g.lon - first.lon) * M_PER_DEG * k;
      g.north = (g.lat - first.lat) * M_PER_DEG;
    }
  }
  track.issues.sort((a, b2) => a.t - b2.t);
  return track;
}

/** Index of the last sample at or before time t (binary search). */
export function indexAt(track, t) {
  let lo = 0;
  let hi = track.n - 1;
  if (hi < 0 || t <= track.t[0]) return 0;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (track.t[mid] <= t) lo = mid;
    else hi = mid - 1;
  }
  return lo;
}
