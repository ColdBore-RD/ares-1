import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

import { AttitudeEstimator, attitudeTrack, TRUST } from '../../web/js/attitude.js';
import { qRot, qConj, qMul, qFromRotVec, qAngle, tiltDeg, vDot } from '../../web/js/quat.js';
import { Vehicle, G0, DEG } from '../../web/js/vehicle.js';
import { decodeLog } from '../../web/js/logformat.js';
import { buildTrack, indexAt } from '../../web/js/track.js';

const file = (rel) => fileURLToPath(new URL('../../' + rel, import.meta.url));
const json = (rel) => JSON.parse(readFileSync(file(rel), 'utf8'));
const vehicle = new Vehicle(json('web/vehicles/peregrine-1.json'));
const DT = 1 / 104;

/** What an ideal IMU reads for a body with attitude q, turning at body rate w, not accelerating. */
const reading = (q, w) => ({ gyro: w, accel: qRot(qConj(q), [0, 0, G0]) });

/** Rest for a while so the estimator has its gravity reference and bias. */
function settle(est, q, seconds = 2, bias = [0, 0, 0]) {
  for (let i = 0; i < seconds / DT; i++) {
    const r = reading(q, bias);
    est.update(r.gyro, r.accel, DT);
  }
}

test('at rest upright: stays upright and is referenced to gravity', () => {
  const est = new AttitudeEstimator();
  settle(est, [1, 0, 0, 0]);
  assert.ok(tiltDeg(est.q) < 0.1);
  assert.equal(est.trust, TRUST.REF);
});

test('tilt reference: a wrong start converges to the true tilt', () => {
  const truth = qFromRotVec([40 * DEG, -25 * DEG, 0]);
  const est = new AttitudeEstimator();
  settle(est, truth, 3);
  const up = qRot(qConj(est.q), [0, 0, 1]);
  const want = qRot(qConj(truth), [0, 0, 1]);
  assert.ok(Math.acos(Math.min(1, vDot(up, want))) / DEG < 0.5);
});

test('gyro integration: 90 degrees about each rocket axis', () => {
  for (const axis of [0, 1, 2]) {
    const est = new AttitudeEstimator();
    settle(est, [1, 0, 0, 0]);
    const w = [0, 0, 0];
    w[axis] = 90 * DEG;
    let truth = [1, 0, 0, 0];
    for (let i = 0; i < Math.round(1 / DT); i++) {
      truth = qMul(truth, qFromRotVec(w.map((c) => c * DT)));
      est.update(w, qRot(qConj(truth), [0, 0, G0]), DT, { allowAccel: false });
    }
    assert.ok(qAngle(est.q, truth) / DEG < 0.2, `axis ${axis}: ${qAngle(est.q, truth) / DEG} deg`);
    assert.equal(est.trust, TRUST.GYRO);
  }
});

test('tilting the board forward tilts the nose the same way', () => {
  // +X rotation (right-hand) from upright moves the nose (+Z) toward -Y
  const est = new AttitudeEstimator();
  settle(est, [1, 0, 0, 0]);
  const w = [30 * DEG, 0, 0];
  let truth = [1, 0, 0, 0];
  for (let i = 0; i < 104; i++) {
    truth = qMul(truth, qFromRotVec(w.map((c) => c * DT)));
    const r = reading(truth, w);
    est.update(r.gyro, r.accel, DT);
  }
  const nose = qRot(est.q, [0, 0, 1]);
  assert.ok(nose[1] < -0.45 && nose[1] > -0.55 && Math.abs(nose[0]) < 0.02, String(nose));
  assert.ok(Math.abs(tiltDeg(est.q) - 30) < 1);
});

test('gyro bias is learned at rest and removed', () => {
  const bias = [0.6 * DEG, -0.4 * DEG, 0.25 * DEG];
  const est = new AttitudeEstimator();
  settle(est, [1, 0, 0, 0], 4, bias);
  for (let i = 0; i < 3; i++) assert.ok(Math.abs(est.bias[i] - bias[i]) / DEG < 0.02);
  // 20 s of gyro only with the bias still present: heading holds to a fraction of a degree
  const before = est.q.slice();
  for (let i = 0; i < 20 / DT; i++) est.update(bias, [0, 0, G0], DT, { allowAccel: false });
  assert.ok(qAngle(est.q, before) / DEG < 0.5);
});

test('a steady turn is not mistaken for bias', () => {
  const est = new AttitudeEstimator();
  settle(est, [1, 0, 0, 0]);
  const w = [0, 0, 20 * DEG]; // smooth turn about the vertical: the accelerometer cannot see it
  for (let i = 0; i < 3 / DT; i++) est.update(w, [0, 0, G0], DT);
  assert.ok(Math.abs(est.bias[2]) / DEG < 0.1);
});

test('under thrust or in free fall the accelerometer is ignored', () => {
  const est = new AttitudeEstimator();
  settle(est, [1, 0, 0, 0]);
  for (let i = 0; i < 2 / DT; i++) est.update([0, 0, 0], [3 * G0, 0, 8 * G0], DT); // boost with a side load
  assert.ok(tiltDeg(est.q) < 0.1);
  for (let i = 0; i < 2 / DT; i++) est.update([0, 0, 0], [0.01, 0.02, -0.05], DT); // free fall
  assert.ok(tiltDeg(est.q) < 0.1);
  assert.equal(est.trust, TRUST.GYRO);
});

test('trust: drift after a long time, lost at the gyro limit, back after rest', () => {
  const est = new AttitudeEstimator();
  settle(est, [1, 0, 0, 0]);
  for (let i = 0; i < 31 / DT; i++) est.update([0, 0, 0], [0, 0, G0], DT, { allowAccel: false });
  assert.equal(est.trust, TRUST.DRIFT);
  est.update([0, 0, 34.9], [0, 0, G0], DT, { allowAccel: false, atLimit: true });
  assert.equal(est.trust, TRUST.LOST);
  assert.match(est.describe(), /end of its range/);
  settle(est, [1, 0, 0, 0], 2);
  assert.equal(est.trust, TRUST.REF);
});

test('replay of the synthetic flight: the nose follows the truth through the ascent', () => {
  const truth = json('web/demo/synthetic-flight.truth.json');
  const tr = buildTrack(decodeLog(new Uint8Array(readFileSync(file('web/demo/synthetic-flight.bin')))), vehicle);
  const att = attitudeTrack(tr);
  let worst = 0;
  for (const check of truth.attitude_checks) {
    const i = indexAt(tr, check.t_s);
    const nose = qRot(Array.from(att.q.subarray(4 * i, 4 * i + 4)), [0, 0, 1]);
    const err = Math.acos(Math.min(1, vDot(nose, check.nose))) / DEG;
    worst = Math.max(worst, err);
    assert.ok(att.trust[i] <= TRUST.GYRO, `trust at ${check.t_s} s`);
  }
  assert.ok(worst < 3, `worst nose error ${worst.toFixed(2)} deg`);

  // referenced to gravity on the pad, gyro only in flight, lost at the restart,
  // referenced again once the rocket lies still on the ground
  const at = (t) => att.trust[indexAt(tr, t)];
  const ev = truth.events_s_from_power_on;
  assert.equal(at(ev.ignition - 0.5), TRUST.REF);
  assert.equal(at(ev.burnout), TRUST.GYRO);
  assert.equal(at(truth.restart.first_record_s + 2), TRUST.LOST);
  assert.equal(at(ev.landing + 8), TRUST.REF);
  assert.ok(att.notes.some((n) => /restart/.test(n.text)));
});

/** A minimal track: rest upright on the pad at 100 Hz, with one sample replaced. */
function padTrack(n, change) {
  const tr = {
    n, t: new Float64Array(n), seg: new Int32Array(n), brk: new Uint8Array(n), bad: new Uint8Array(n),
    state: new Uint8Array(n), acc: new Float32Array(3 * n), gyr: new Float32Array(3 * n), rawG: new Int16Array(3 * n),
  };
  for (let i = 0; i < n; i++) {
    tr.t[i] = i * 0.01;
    tr.acc[3 * i + 2] = G0;
  }
  change(tr);
  return tr;
}

test('a hole on the pad: the attitude is lost unless the accelerometer gives it back', () => {
  // The board was moved during the hole and is still shaking after it: nothing gives the tilt.
  const shaken = padTrack(400, (tr) => {
    tr.brk[200] = 1;
    for (let i = 200; i < 400; i++) { tr.t[i] += 3; tr.acc[3 * i] = 0.4 * G0; tr.acc[3 * i + 2] = 1.2 * G0; }
  });
  const a = attitudeTrack(shaken);
  assert.equal(a.trust[199], TRUST.REF);
  assert.equal(a.trust[200], TRUST.LOST);
  // The same hole, but the board is still after it: the tilt comes back from gravity at once.
  const still = padTrack(400, (tr) => {
    tr.brk[200] = 1;
    for (let i = 200; i < 400; i++) tr.t[i] += 3;
  });
  const b = attitudeTrack(still);
  assert.equal(b.trust[200], TRUST.REF);
  assert.ok(tiltDeg([b.q[800], b.q[801], b.q[802], b.q[803]]) < 1);
});
