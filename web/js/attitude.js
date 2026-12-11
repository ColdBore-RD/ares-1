// Attitude estimate from a 6-axis IMU: gyro integration with an accelerometer tilt
// reference that is used only when the board is still and reads about 1 g.
//
// What this can and cannot know:
//   - Tilt (pitch and roll against gravity) is absolute while the board is still.
//   - Heading is relative: there is no magnetometer, so rotation about the vertical drifts.
//   - Under thrust and in free fall the accelerometer is not a gravity reference, so in
//     flight the estimate is gyro only and its error grows with time.
//   - A gyro at the end of its range, a restart or a hole in the data loses the attitude.
// The estimator reports this as a trust level; the display must show it.
import { qMul, qUnit, qRot, qConj, qFromRotVec, qFromTwo, vCross, vLen } from './quat.js';
import { G0, DEG } from './vehicle.js';
import { saturated } from './track.js';

export const TRUST = Object.freeze({ REF: 0, GYRO: 1, DRIFT: 2, LOST: 3 });
export const MAX_INTEGRATE_DT = 0.05; // s: samples further apart than this are not integrated across

/** True for a step (s) too long to integrate across. Compared in whole milliseconds, the resolution of the log,
 * so that an exact 50 ms step counts the same wherever it falls (2.100 - 2.050 is not exactly 0.05). */
export function tooFarApart(dt) {
  return Math.round(dt * 1000) > Math.round(MAX_INTEGRATE_DT * 1000);
}
export const TRUST_TEXT = [
  'Tilt referenced to gravity',
  'Gyro only',
  'Gyro only for a long time: drift',
  'Not trustworthy',
];

const DEFAULTS = {
  restTime: 1.0, // seconds of stillness before the gyro bias is learned
  restGyroStd: 0.6 * DEG, // rad/s: gyro spread below this counts as still
  restGyroMax: 5 * DEG, // rad/s: a steady rate above this is motion, not bias
  restAccelStd: 0.03 * G0, // m/s2
  restAccelTol: 0.08, // |a| within this fraction of 1 g
  tiltGain: 2.0, // 1/s: how fast tilt follows the accelerometer when allowed
  tiltGyroMax: 40 * DEG, // rad/s: no tilt correction while turning faster than this
  tiltAccelTol: 0.1,
  driftAfter: 30, // seconds of gyro-only before the estimate is called drifting
};

export class AttitudeEstimator {
  constructor(options = {}) {
    this.o = { ...DEFAULTS, ...options };
    this.reset();
  }

  reset() {
    this.q = [1, 0, 0, 0];
    this.bias = [0, 0, 0];
    this.biasKnown = false;
    this.restFor = 0;
    this.atRest = false;
    this.sinceRef = Infinity; // seconds since the last gravity reference
    this.lost = 'no gravity reference yet';
    this._mg = null; // running mean and variance of gyro and accel (about 0.4 s)
    this._ma = null;
    this._vg = 0;
    this._va = 0;
  }

  /** Flag the attitude as lost (restart, hole in the data, dead sensor). */
  lose(reason) {
    this.lost = reason;
    this.sinceRef = Infinity;
  }

  /** Set the tilt from one accelerometer reading (heading stays as it is: unknown). */
  alignTo(accel) {
    const n = vLen(accel);
    if (n < 1e-6) return;
    const up = qRot(qConj(this.q), [0, 0, 1]);
    const fix = qFromTwo(up, [accel[0] / n, accel[1] / n, accel[2] / n]);
    this.q = qUnit(qMul(this.q, qConj(fix)));
  }

  /**
   * One sample. gyro in rad/s and accel in m/s2, rocket axes; dt in seconds.
   * allowAccel: may the accelerometer be used as a gravity reference now?
   * atLimit: is a gyro axis at the end of its range in this sample?
   */
  update(gyro, accel, dt, { allowAccel = true, atLimit = false } = {}) {
    const o = this.o;
    // running statistics for the stillness test
    const k = Math.min(1, dt / 0.4);
    if (!this._mg) {
      this._mg = gyro.slice();
      this._ma = accel.slice();
    }
    let dg = 0;
    let da = 0;
    for (let i = 0; i < 3; i++) {
      const eg = gyro[i] - this._mg[i];
      const ea = accel[i] - this._ma[i];
      this._mg[i] += k * eg;
      this._ma[i] += k * ea;
      dg += eg * eg;
      da += ea * ea;
    }
    this._vg += k * (dg - this._vg);
    this._va += k * (da - this._va);
    const aMag = vLen(accel);
    const nearG = Math.abs(aMag / G0 - 1);
    const still = Math.sqrt(this._vg) < o.restGyroStd && Math.sqrt(this._va) < o.restAccelStd && nearG < o.restAccelTol;
    this.restFor = still ? this.restFor + dt : 0;
    this.atRest = this.restFor >= o.restTime;
    if (this.atRest && allowAccel && vLen(this._mg) < o.restGyroMax) {
      // learn the gyro bias: at rest the true rate is zero
      const kb = this.biasKnown ? Math.min(1, dt / 1.0) : 1;
      for (let i = 0; i < 3; i++) this.bias[i] += kb * (this._mg[i] - this.bias[i]);
      this.biasKnown = true;
    }

    const w = [gyro[0] - this.bias[0], gyro[1] - this.bias[1], gyro[2] - this.bias[2]];
    const rate = vLen(w);
    let corr = [0, 0, 0];
    const canTilt = allowAccel && nearG < o.tiltAccelTol && rate < o.tiltGyroMax && aMag > 1e-6;
    if (canTilt) {
      // rotate so that "up" as estimated (in rocket axes) moves toward the measured direction
      const up = qRot(qConj(this.q), [0, 0, 1]);
      const m = [accel[0] / aMag, accel[1] / aMag, accel[2] / aMag];
      const e = vCross(m, up);
      const err = vLen(e);
      const gain = this.lost || this.sinceRef > 5 ? 8 * o.tiltGain : o.tiltGain; // catch up fast after a loss
      corr = [e[0] * gain, e[1] * gain, e[2] * gain];
      if (err < 0.05 || this.sinceRef < 1) {
        this.sinceRef = 0;
        this.lost = null;
      }
    }
    this.q = qUnit(qMul(this.q, qFromRotVec([(w[0] + corr[0]) * dt, (w[1] + corr[1]) * dt, (w[2] + corr[2]) * dt])));
    if (!canTilt || this.sinceRef > 0) this.sinceRef += dt;
    if (atLimit) this.lose('gyro at the end of its range');
    return this.q;
  }

  get trust() {
    if (this.lost) return TRUST.LOST;
    if (this.sinceRef < 0.5) return TRUST.REF;
    return this.sinceRef > this.o.driftAfter ? TRUST.DRIFT : TRUST.GYRO;
  }

  /** A sentence for the display. */
  describe() {
    const t = this.trust;
    if (t === TRUST.LOST) return `${TRUST_TEXT[t]}: ${this.lost}`;
    if (t === TRUST.REF) return TRUST_TEXT[t];
    return `${TRUST_TEXT[t]} for ${this.sinceRef.toFixed(0)} s`;
  }
}

/**
 * Attitude for every sample of a recorded flight.
 * On the pad the accelerometer gives the tilt and the gyro bias is learned. From launch the
 * estimate is gyro only. After a restart, a hole in the data or a gyro at its limit the
 * attitude is lost until the rocket is still again. Samples more than 50 ms apart (the 1 Hz
 * parts of a log) cannot be integrated: each one stands alone, with the tilt from the
 * accelerometer if it reads about 1 g, and lost if it does not.
 * Returns {q: Float32Array(4n), trust: Uint8Array(n), reason: string[] per trust change}.
 */
/** True when time tc lies after sample i (the sample at or before tc) in an interval the estimator did not
 * integrate across: a hole, or two samples too far apart (a late sample). The pose of sample i is then not the
 * pose at tc from the moment after the sample, even where the plots stay connected. After the last sample,
 * 20 ms (a step and a margin) still count as its own. */
export function attitudeGapAt(track, i, tc) {
  if (!(tc > track.t[i])) return false;
  if (i === track.n - 1) return tc - track.t[i] > 0.02;
  return !!track.brk[i + 1] || tooFarApart(track.t[i + 1] - track.t[i]);
}

export function attitudeTrack(track) {
  const n = track.n;
  const q = new Float32Array(4 * n);
  const trust = new Uint8Array(n);
  const notes = [];
  const est = new AttitudeEstimator();
  let inFlight = false;
  let lastNote = null;
  for (let i = 0; i < n; i++) {
    const acc = [track.acc[3 * i], track.acc[3 * i + 1], track.acc[3 * i + 2]];
    const gyr = [track.gyr[3 * i], track.gyr[3 * i + 1], track.gyr[3 * i + 2]];
    const state = track.state[i];
    if (state >= 1 && state <= 3) inFlight = true;
    const newSeg = i > 0 && track.seg[i] !== track.seg[i - 1];
    const dt = i > 0 && !newSeg ? track.t[i] - track.t[i - 1] : 0;
    const atLimit = saturated(track.rawG[3 * i]) || saturated(track.rawG[3 * i + 1]) || saturated(track.rawG[3 * i + 2]);
    // The accelerometer is a gravity reference on the pad, and again when the rocket has
    // been still for a while (on the ground). Never between launch and that moment.
    const allowAccel = !track.bad[i] && (state === 0 || state === 4 || !inFlight || est.restFor > 2.0);
    if (state === 4) inFlight = false;

    if (track.bad[i]) {
      est.lose('the IMU returned no data');
    } else if (i === 0 || newSeg) {
      if (newSeg) est.lose('restart: attitude before it is not carried over');
      else est.alignTo(acc);
      est.update(gyr, acc, 0.001, { allowAccel, atLimit });
    } else if (tooFarApart(dt) || track.brk[i]) {
      // Too far apart to integrate. What the board did in between is not known, so the
      // attitude is lost here, and it comes back only if the accelerometer can give the tilt.
      est.lose(track.brk[i] ? 'data missing' : 'samples too far apart to integrate');
      est.restFor = 0;
      if (allowAccel && Math.abs(vLen(acc) / G0 - 1) < 0.1) {
        est.alignTo(acc);
        if (!inFlight) {
          est.lost = null;
          est.sinceRef = 0;
        }
      }
    } else {
      est.update(gyr, acc, dt, { allowAccel, atLimit });
    }
    q.set(est.q, 4 * i);
    trust[i] = est.trust;
    const note = est.describe().replace(/ for \d+ s$/, '');
    if (note !== lastNote) {
      notes.push({ t: track.t[i], index: i, trust: trust[i], text: note });
      lastNote = note;
    }
  }
  return { q, trust, notes };
}
