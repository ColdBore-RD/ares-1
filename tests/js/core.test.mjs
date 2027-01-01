import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

import { crc16, crc32 } from '../../web/js/crc.js';
import { decodeLog, RECORD_SIZE, ALT_UNKNOWN, FLAG_BARO_FAULT, FLAG_LANDED_PROVISIONAL, FLAG_NAMES, NOT_IN_FLIGHT, utcText, firstUtcDate } from '../../web/js/logformat.js';
import { parseCsv } from '../../web/js/csv.js';
import { Vehicle, G0, DEG } from '../../web/js/vehicle.js';
import { buildTrack, indexAt } from '../../web/js/track.js';
import { analyze } from '../../web/js/analysis.js';
import { attitudeGapAt, tooFarApart, MAX_INTEGRATE_DT } from '../../web/js/attitude.js';
import { mergeIssues, pickRows, eventRows } from '../../web/js/replay.js';

const file = (rel) => fileURLToPath(new URL('../../' + rel, import.meta.url));
const bytes = (rel) => new Uint8Array(readFileSync(file(rel)));
const json = (rel) => JSON.parse(readFileSync(file(rel), 'utf8'));
const vehicle = new Vehicle(json('web/vehicles/peregrine-1.json'));
const enc = (s) => new TextEncoder().encode(s);

const short = bytes('tests/fixtures/short-flight.bin');
const shortTruth = json('tests/fixtures/short-flight.truth.json');
const demo = bytes('web/demo/synthetic-flight.bin');
const demoTruth = json('web/demo/synthetic-flight.truth.json');

/** Recompute the CRC of the record at byte offset o (to build damaged-but-valid files). */
function reseal(buf, o) {
  const c = crc16(buf, o, o + 30);
  buf[o + 30] = c & 0xff;
  buf[o + 31] = c >> 8;
}

test('checksums give the published check values', () => {
  assert.equal(crc16(enc('123456789')), 0x29b1);
  assert.equal(crc32(enc('123456789')), 0xcbf43926);
});

test('axis mapping: the same cases as the firmware host test', () => {
  const want = [[-1, 0, 0], [0, 0, 1], [0, 1, 0]];
  const unit = [[1, 0, 0], [0, 1, 0], [0, 0, 1]];
  for (let s = 0; s < 3; s++) {
    const r = vehicle.toRocket(unit[s]);
    for (let k = 0; k < 3; k++) assert.equal(r[k], want[k][s]);
  }
  assert.deepEqual(vehicle.toRocket([0, 1, 0]), [0, 0, 1]); // +1 g on sensor Y is rocket Z
  assert.deepEqual(vehicle.toRocket([0, 0, 1]), [0, 1, 0]); // +1 g on sensor Z is rocket Y
  assert.deepEqual(vehicle.toSensor(vehicle.toRocket([0.25, -3.5, 12])), [0.25, -3.5, 12]);
  assert.deepEqual(vehicle.toRocket([-32768, 1024, -7]), [32768, -7, 1024]);
  assert.throws(() => new Vehicle({ id: 'x', imu: { sensor_to_rocket: [[1, 0, 0], [0, 0, 1], [0, 1, 0]] } }));
});

test('rotation check: the same fixture as the Python test', () => {
  const cases = json('tests/fixtures/rotations.json');
  const profile = (m) => ({ id: 'x', imu: { sensor_to_rocket: m, accel_g_per_lsb: 1, gyro_dps_per_lsb: 1 } });
  assert.ok(cases.accepted.length && cases.refused.length);
  for (const c of cases.accepted) {
    const v = new Vehicle(profile(c.sensor_to_rocket));
    const back = v.toSensor(v.toRocket([0.25, -3.5, 12]));
    [0.25, -3.5, 12].forEach((want, k) => assert.ok(Math.abs(back[k] - want) < 1e-9, c.name));
  }
  for (const c of cases.refused) assert.throws(() => new Vehicle(profile(c.sensor_to_rocket)), /rotation/, c.name);
  assert.throws(() => new Vehicle(profile([[NaN, 0, 0], [0, 1, 0], [0, 0, 1]])), /rotation/);
});

test('decoder: record counts match what the generator wrote', () => {
  for (const [buf, truth] of [[short, shortTruth], [demo, demoTruth]]) {
    const log = decodeLog(buf);
    const count = (type) => log.records.filter((r) => r.type === type).length;
    assert.equal(count('data'), truth.records.data);
    assert.equal(count('gps'), truth.records.gps);
    assert.equal(count('boot'), truth.records.boot);
    assert.equal(count('header'), 2);
    assert.deepEqual(log.records.filter((r) => r.type === 'corrupt').map((r) => r.offset), truth.corrupt_offsets);
    assert.equal(log.truncated, 0);
    assert.equal(log.header.accel_ug_per_lsb, 976);
    assert.equal(log.header.gyro_udps_per_lsb, 70000);
    assert.equal(log.header.source_flags, 1); // synthetic
  }
});

test('decoder: a .bin and its .csv give the same flight', () => {
  const a = buildTrack(decodeLog(short), vehicle);
  const b = buildTrack(parseCsv(readFileSync(file('tests/fixtures/short-flight.csv'), 'utf8')), vehicle);
  assert.equal(a.n, b.n);
  for (const key of ['t', 'seg', 'seq', 'state', 'flags', 'rawA', 'rawG', 'acc', 'gyr', 'pressure', 'temp', 'vbat', 'brk']) {
    assert.deepEqual(Array.from(a[key]), Array.from(b[key]), key);
  }
  assert.deepEqual(a.issues.map((i) => i.kind), b.issues.map((i) => i.kind));
  assert.equal(a.gps.length, b.gps.length);
  assert.throws(() => parseCsv('a,b,c\n1,2,3\n'), /not an ares-1/);
});

test('track: SI units and rocket axes on the pad', () => {
  const tr = buildTrack(decodeLog(short), vehicle);
  // upright on the pad: 1 g along the nose axis, gyro near zero after the header offset
  assert.ok(Math.abs(tr.acc[2] / G0 - 1) < 0.02);
  assert.ok(Math.hypot(tr.acc[0], tr.acc[1]) / G0 < 0.08);
  assert.ok(Math.hypot(tr.gyr[0], tr.gyr[1], tr.gyr[2]) / DEG < 0.5);
  // the raw counts are kept as logged: sensor Y carries the nose axis
  assert.ok(Math.abs(tr.rawA[1] * 0.000976 - 1) < 0.02);
  assert.equal(tr.brk[0], 1);
});

test('track: restart and torn record are visible, never bridged; the stall is a late sample', () => {
  const tr = buildTrack(decodeLog(demo), vehicle);
  const kinds = tr.issues.map((i) => i.kind);
  assert.deepEqual(kinds.filter((k) => ['crc', 'restart', 'gap', 'late'].includes(k)).sort(), ['crc', 'late', 'restart']);
  assert.equal(tr.segments.length, 2);
  assert.equal(tr.segments[1].timeApproximate, true);
  const restart = tr.issues.find((i) => i.kind === 'restart');
  assert.ok(Math.abs(restart.t - demoTruth.restart.cut_s) < 0.05);
  // time after the restart is approximate: never earlier than the last record before it,
  // and within about a second of the truth
  assert.ok(restart.t2 > restart.t);
  assert.ok(Math.abs(restart.t2 - demoTruth.restart.first_record_s) < 1.0);
  const first = tr.segments[1].start;
  assert.equal(tr.brk[first], 1);
  // the stall is one flash write of 70 ms with the sequence unbroken: a note, and the line is not broken
  const late = tr.issues.find((i) => i.kind === 'late');
  const shift = restart.t2 - demoTruth.restart.first_record_s; // the stall is after the restart
  assert.ok(Math.abs(late.t - shift - demoTruth.stall.from_s) < 0.03);
  assert.equal(tr.brk[indexAt(tr, late.t2)], 0);
  // time never runs backward on the track
  for (let i = 1; i < tr.n; i++) assert.ok(tr.t[i] > tr.t[i - 1], `sample ${i}`);
});

/** short-flight.bin with every data record from data record k on moved later by ms, and its seq raised by seqJump. */
function delayed(k, ms, seqJump = 0) {
  const buf = short.slice();
  const view = new DataView(buf.buffer);
  const data = decodeLog(short).records.filter((r) => r.type === 'data');
  for (const r of data.slice(k)) {
    view.setUint32(r.offset, r.t_ms + ms, true);
    view.setUint16(r.offset + 26, (r.seq + seqJump) % 65536, true);
    reseal(buf, r.offset);
  }
  return buildTrack(decodeLog(buf), vehicle);
}

/** The issue kinds a track has beyond those of the unchanged file. */
function addedKinds(tr) {
  const left = buildTrack(decodeLog(short), vehicle).issues.map((i) => i.kind);
  const out = [];
  for (const k of tr.issues.map((i) => i.kind)) {
    const j = left.indexOf(k);
    if (j >= 0) left.splice(j, 1);
    else out.push(k);
  }
  return out.sort();
}

test('track: one late sample is a note, a long step or a seq jump is a hole', () => {
  // one 20 ms step, seq unbroken: 'late', and the line is not broken
  let tr = delayed(200, 10);
  assert.deepEqual(addedKinds(tr), ['late']);
  const late = tr.issues.find((i) => i.kind === 'late');
  assert.match(late.detail, /^one sample 20 ms after the one before/);
  assert.equal(tr.brk[indexAt(tr, late.t2)], 0);
  // 100 ms is still late; 110 ms is a hole, and the line is broken there
  assert.deepEqual(addedKinds(delayed(200, 90)), ['late']);
  tr = delayed(200, 100);
  assert.deepEqual(addedKinds(tr), ['gap']);
  const gap = tr.issues.find((i) => i.kind === 'gap');
  assert.match(gap.detail, /no samples for 110 ms/);
  assert.equal(tr.brk[indexAt(tr, gap.t2)], 1);
  // a 20 ms step across a seq jump is a hole, and records missing
  assert.deepEqual(addedKinds(delayed(200, 10, 1)), ['gap', 'seq-gap']);
});

test('track: a late step that a failed record already broke stays a hole', () => {
  // a GPS record between two consecutive samples fails its check, and the samples are 30 ms apart
  const buf = short.slice();
  const view = new DataView(buf.buffer);
  const recs = decodeLog(short).records;
  const g = recs.findIndex((r, k) => k > 150 && r.type === 'gps' && recs[k - 1].type === 'data' && recs[k + 1].type === 'data');
  assert.equal(recs[g + 1].seq, recs[g - 1].seq + 1);
  for (const r of recs.slice(g + 1).filter((x) => x.type === 'data')) {
    view.setUint32(r.offset, r.t_ms + 20, true);
    reseal(buf, r.offset);
  }
  buf[recs[g].offset + 5] ^= 0xff; // damaged, not resealed
  const kinds = addedKinds(buildTrack(decodeLog(buf), vehicle));
  assert.ok(kinds.includes('gap') && !kinds.includes('late'), kinds.join(','));
});

test('attitude: an exact 50 ms step is integrated wherever it falls; a longer one is not', () => {
  assert.equal(tooFarApart(2.1 - 2.05), false); // 0.050000000000000266
  assert.equal(tooFarApart(0.05), false);
  assert.equal(tooFarApart(0.051), true);
});

test('replay cursor: inside a late sample too long to integrate, the pose before it is not shown as current', () => {
  // 60 ms: a late sample (the line is not broken), but longer than the estimator integrates across
  const tr = delayed(200, 50);
  const late = tr.issues.find((i) => i.kind === 'late');
  const i = indexAt(tr, late.t);
  assert.equal(tr.brk[i + 1], 0);
  assert.ok(tr.t[i + 1] - tr.t[i] > MAX_INTEGRATE_DT);
  assert.equal(attitudeGapAt(tr, i, (tr.t[i] + tr.t[i + 1]) / 2), true);
  assert.equal(attitudeGapAt(tr, i, tr.t[i] + 0.01), true); // from just after the sample, not 20 ms later
  assert.equal(attitudeGapAt(tr, i, tr.t[i]), false); // at the sample itself the pose is its own
  // 20 ms late: integrated across, so the pose holds between the samples
  const short20 = delayed(200, 10);
  const j = indexAt(short20, short20.issues.find((x) => x.kind === 'late').t);
  assert.equal(attitudeGapAt(short20, j, short20.t[j] + 0.019), false);
  assert.ok(short20.t[j + 1] - short20.t[j] <= MAX_INTEGRATE_DT);
});

test('replay list: late-sample notes never push a warning or an event out of the list', () => {
  const notes = Array.from({ length: 300 }, (_, k) => ({ t: k, note: true, title: 'Late sample' }));
  const rows = [...notes, { t: 299.5, title: 'Restart' }, { t: 0.5, title: 'Launch' }].sort((a, b) => a.t - b.t);
  const shown = pickRows(rows, 200);
  assert.equal(shown.rows.length, 200);
  assert.ok(shown.rows.some((r) => r.title === 'Restart') && shown.rows.some((r) => r.title === 'Launch'));
  assert.deepEqual(shown.rows.map((r) => r.t), [...shown.rows.map((r) => r.t)].sort((a, b) => a - b)); // in time order
  assert.equal(shown.hidden, 102);
  assert.equal(shown.hiddenNotes, 102);
  assert.deepEqual(pickRows(rows.slice(0, 5), 200).hidden, 0);
});

test('replay summary: late samples close together are each counted and keep their own detail', () => {
  const issues = [
    { kind: 'late', t: 1.0, t2: 1.02, detail: 'one sample 20 ms after the one before' },
    { kind: 'late', t: 1.03, t2: 1.1, detail: 'one sample 70 ms after the one before' },
    { kind: 'crc', t: 2.0, t2: 2.0, detail: 'a' },
    { kind: 'crc', t: 2.01, t2: 2.01, detail: 'b' },
  ];
  const merged = mergeIssues(issues);
  assert.deepEqual(merged.filter((s) => s.kind === 'late').map((s) => [s.count, s.detail]),
    [[1, issues[0].detail], [1, issues[1].detail]]);
  assert.deepEqual(merged.filter((s) => s.kind === 'crc').map((s) => s.count), [2]); // problems still join
  // a note between two warnings does not split them, and the result is in time order
  const split = mergeIssues([
    { kind: 'imu-fault', t: 3.0, t2: 3.0, detail: 'a' },
    { kind: 'late', t: 3.01, t2: 3.03, detail: 'one sample 20 ms after the one before' },
    { kind: 'imu-fault', t: 3.04, t2: 3.04, detail: 'b' },
  ]);
  assert.deepEqual(split.map((s) => [s.kind, s.count]), [['imu-fault', 2], ['late', 1]]);
});

test('track: duplicated and missing records', () => {
  const o = 40 * RECORD_SIZE;
  const dup = new Uint8Array(short.length + RECORD_SIZE);
  dup.set(short.subarray(0, o + RECORD_SIZE));
  dup.set(short.subarray(o), o + RECORD_SIZE);
  const base = buildTrack(decodeLog(short), vehicle);
  const a = buildTrack(decodeLog(dup), vehicle);
  assert.equal(a.n, base.n);
  assert.equal(a.issues.filter((i) => i.kind === 'duplicate').length, 1);

  const cut = new Uint8Array(short.length - 3 * RECORD_SIZE);
  cut.set(short.subarray(0, o));
  cut.set(short.subarray(o + 3 * RECORD_SIZE), o);
  const b = buildTrack(decodeLog(cut), vehicle);
  const missing = b.issues.filter((i) => i.kind === 'seq-gap');
  assert.equal(missing.length, 1);
  assert.match(missing[0].detail, /^3 records missing/);
  assert.equal(b.brk[indexAt(b, missing[0].t2)], 1);
});

test('track: truncated file and damaged bytes', () => {
  const tr = buildTrack(decodeLog(short.subarray(0, short.length - 11)), vehicle);
  assert.equal(tr.issues.filter((i) => i.kind === 'truncated').length, 1);
  const bad = short.slice();
  for (const rec of [50, 51, 52, 300]) bad[rec * RECORD_SIZE + 7] ^= 0x40;
  const t2 = buildTrack(decodeLog(bad), vehicle);
  assert.equal(t2.issues.filter((i) => i.kind === 'crc').length, 5); // 4 damaged + the torn one
  assert.equal(buildTrack(decodeLog(new Uint8Array(0)), vehicle).n, 0);
  assert.equal(buildTrack(decodeLog(short.subarray(0, 64)), vehicle).n, 0); // header only
});

test('track: an IMU that returns zeros is a fault, not data', () => {
  const buf = short.slice();
  const o = 60 * RECORD_SIZE;
  buf.fill(0, o + 6, o + 18); // six axes of exact zeros, as an unpowered sensor returns
  reseal(buf, o);
  const tr = buildTrack(decodeLog(buf), vehicle);
  assert.equal(tr.issues.filter((i) => i.kind === 'imu-fault').length, 1);
  assert.equal(Array.from(tr.bad).reduce((a, b) => a + b, 0), 1);
  assert.ok(Number.isNaN(analyze(tr).accMag[Array.from(tr.bad).indexOf(1)]));
});

test('track: a restart without a boot record is still a restart', () => {
  const log = decodeLog(short);
  log.records = log.records.filter((r) => r.type !== 'boot');
  const tr = buildTrack(log, vehicle);
  assert.equal(tr.segments.length, 2);
  assert.match(tr.issues.find((i) => i.kind === 'restart').detail, /without a boot record/);
});

test('analysis: events and apogee match the source within the added noise', () => {
  for (const truth of [shortTruth, demoTruth]) {
    const tr = buildTrack(decodeLog(truth === demoTruth ? demo : short), vehicle);
    const an = analyze(tr);
    const ev = truth.events_s_from_power_on;
    const keys = an.events.map((e) => e.key);
    const order = truth === demoTruth
      ? ['launch', 'burnout', 'apogee', 'restart', 'touchdown', 'landed'] : ['launch', 'burnout', 'apogee', 'restart'];
    assert.deepEqual(keys, order);
    // apogee height: the baro noise is 0.26 m per sample; the smoothed peak must be within 1 m
    assert.ok(Math.abs(an.apogee.alt - truth.apogee_m) < 1.0, `apogee ${an.apogee.alt} vs ${truth.apogee_m}`);
    assert.ok(Math.abs(an.apogee.t - ev.apogee) < 0.6);
    // launch is detected a few samples after ignition; burnout within 0.1 s
    assert.ok(an.tLaunch - ev.ignition > 0 && an.tLaunch - ev.ignition < 0.25);
    assert.ok(Math.abs(an.events.find((e) => e.key === 'burnout').t - ev.burnout) < 0.1);
    assert.ok(Math.abs(an.peakBoost.g - truth.peak_boost_accel_g) < 1.5);
    assert.ok(Math.abs(an.maxSpeed.v - truth.max_speed_m_s) < 3);
    assert.deepEqual(an.bands.map((b) => b.state).slice(0, 4), ['PAD', 'BOOST', 'COAST', 'DESCENT']);
    assert.ok(Math.abs(an.padPressure - truth.pad_pressure_pa) < 5);
  }
  const an = analyze(buildTrack(decodeLog(demo), vehicle));
  assert.ok(Math.abs(an.descentRate - 4.9) < 0.5, `descent rate ${an.descentRate}`);
  // touchdown from pressure: within 1 s of the source (time after the restart is approximate)
  assert.ok(Math.abs(an.touchdown.t - demoTruth.events_s_from_power_on.landing) < 1.0, `touchdown ${an.touchdown.t}`);
  assert.ok(an.events.find((e) => e.key === 'landed').t > an.touchdown.t);
});

test('analysis: vertical speed uses one side of a break and is absent at 1 Hz', () => {
  const tr = buildTrack(decodeLog(demo), vehicle);
  const an = analyze(tr);
  // just after the restart the fit uses only samples after it, and agrees with its neighbours
  const first = tr.segments[1].start;
  assert.ok(Math.abs(an.vspeed[first] - an.vspeed[first + 10]) < 4);
  assert.ok(an.vspeed[first] < 0 && an.vspeed[first] > -40);
  // in the 1 Hz parts there are too few samples for a slope: none is invented
  assert.ok(Number.isNaN(an.vspeed[2]));
  assert.ok(Number.isNaN(an.vspeed[tr.n - 5]));
});

test('firmware sample: the .bin and the .csv of the firmware decoder give the same records', () => {
  // A log written by the flight firmware's own record packers (synthetic values), and the CSV its decoder wrote.
  const log = decodeLog(bytes('tests/fixtures/firmware-sample.bin'));
  const back = parseCsv(readFileSync(file('tests/fixtures/firmware-sample.csv'), 'utf8'));
  const rows = log.records.filter((r) => r.type !== 'header');
  assert.equal(rows.length, 118);
  assert.deepEqual(back.records, rows);
  assert.deepEqual(back.header, log.header);
  assert.equal(back.truncated, 7);
});

test('firmware sample: the GPS time record gives the UTC and the date; out of range is corrupt', () => {
  const log = decodeLog(bytes('tests/fixtures/firmware-sample.bin'));
  const times = log.records.filter((r) => r.type === 'time');
  assert.equal(times.length, 1);
  assert.equal(utcText(times[0]), '2031-05-04T13:07:59.250Z');
  assert.equal(times[0].read_t_ms, times[0].t_ms - 40);
  assert.equal(firstUtcDate(log), '2031-05-04');
  assert.equal(firstUtcDate(decodeLog(bytes('tests/fixtures/firmware-sample.bin').slice(0, 96))), null);
  // month 13 with a good CRC: the record is corrupt, never a date
  const raw = bytes('tests/fixtures/firmware-sample.bin').slice(times[0].offset, times[0].offset + 32);
  raw[10] = 13;
  const crc = crc16(raw.subarray(0, 30));
  raw[30] = crc & 0xff; raw[31] = crc >> 8;
  assert.equal(decodeLog(raw).records[0].type, 'corrupt');
});

test('firmware sample: an unknown GPS altitude is never a number, and the baro-fault flag is read', () => {
  const log = decodeLog(bytes('tests/fixtures/firmware-sample.bin'));
  const gps = log.records.filter((r) => r.type === 'gps');
  assert.deepEqual(gps.map((g) => g.alt_cm), [15025, ALT_UNKNOWN]);
  const tr = buildTrack(log, vehicle);
  assert.equal(tr.gps[0].alt, 150.25);
  assert.ok(Number.isNaN(tr.gps[1].alt));
  const hit = log.records.filter((r) => r.type === 'data' && r.flags & FLAG_BARO_FAULT);
  assert.deepEqual(hit.map((r) => r.pressure_pa), [0]);
  let seen = 0;
  for (const r of log.records) if (r.type === 'data') seen |= r.flags;
  for (let b = 0; b < 8; b++) if (seen >> b & 1) assert.ok(FLAG_NAMES[1 << b], 'flag bit ' + b + ' has a name');
});

// The flight firmware's state machine and packers with no baro reading (synthetic; the Python tests read the same
// files): launch at 2 s, an at-rest LANDED at 55 s that carries flag bit 5 (provisional) until 180 s after launch.
const mark = bytes('tests/fixtures/firmware-landed-mark.bin');

test('provisional LANDED: the .bin and the .csv of the firmware decoder give the same records, bit 5 named', () => {
  const log = decodeLog(mark);
  const back = parseCsv(readFileSync(file('tests/fixtures/firmware-landed-mark.csv'), 'utf8'));
  assert.deepEqual(back.records, log.records.filter((r) => r.type !== 'header'));
  assert.equal(FLAG_LANDED_PROVISIONAL, 0x20);
  assert.equal(FLAG_NAMES[FLAG_LANDED_PROVISIONAL], 'landed_provisional');
  const marked = log.records.filter((r) => r.type === 'data' && r.flags & FLAG_LANDED_PROVISIONAL);
  assert.deepEqual([...new Set(marked.map((r) => r.state))], [4]);
  assert.deepEqual([marked[0].t_ms, marked.at(-1).t_ms], [55000, 181000]);
});

test('provisional LANDED: the landing is the first LANDED record without the mark, not the first LANDED', () => {
  const an = analyze(buildTrack(decodeLog(mark), vehicle));
  assert.equal(an.hasBaro, false);
  assert.equal(an.touchdown, null);
  const prov = an.events.filter((e) => e.key === 'landed_provisional');
  assert.deepEqual(prov.map((e) => e.t), [55]);
  assert.equal(prov[0].label, 'Landing inferred (provisional)');
  assert.deepEqual(an.events.filter((e) => e.key === 'landed').map((e) => e.t), [182]);
  assert.deepEqual(an.landed && [an.landed.t, an.landed.atRestT], [182, 55]);
  assert.ok(an.events.findIndex((e) => e.key === 'landed_provisional') < an.events.findIndex((e) => e.key === 'landed'));
});

test('provisional LANDED: back to DESCENT on a baro reading, then a landing by the baro', () => {
  const log = decodeLog(mark);
  for (const r of log.records) {
    if (r.type !== 'data') continue;
    if (r.t_ms >= 60000 && r.t_ms < 70000) { r.state = 3; r.flags &= ~FLAG_LANDED_PROVISIONAL; }
    else if (r.t_ms >= 70000) r.flags &= ~FLAG_LANDED_PROVISIONAL;
  }
  const an = analyze(buildTrack(log, vehicle));
  assert.deepEqual(an.events.filter((e) => e.key === 'landed_provisional').map((e) => e.t), [55]);
  assert.deepEqual([an.landed.t, an.landed.atRestT], [70, null]);
});

test('provisional LANDED: a file that ends while it is provisional has no landing', () => {
  const log = decodeLog(mark);
  log.records = log.records.filter((r) => r.type !== 'data' || r.t_ms < 182000);
  const an = analyze(buildTrack(log, vehicle));
  assert.equal(an.landed, null);
  assert.ok(!an.events.some((e) => e.key === 'landed'));
  assert.equal(an.events.filter((e) => e.key === 'landed_provisional').length, 1);
  assert.equal(an.flightEndT, null); // the flight view runs to the end of the file, touchdown estimate or not
});

test('provisional LANDED: the flight view ends at the final landing, else at the touchdown', () => {
  assert.equal(analyze(buildTrack(decodeLog(mark), vehicle)).flightEndT, 182);
  const an = analyze(buildTrack(decodeLog(demo), vehicle));
  assert.equal(an.flightEndT, an.landed.t);
  assert.equal(an.landed.atRestT, null);
});

test('provisional LANDED: a revoked one keeps the touchdown as the end; one still open at the end does not', () => {
  // the demo flight with no final LANDED, and a provisional LANDED in its descent that went back to DESCENT
  const log = decodeLog(demo);
  const data = log.records.filter((r) => r.type === 'data');
  for (const r of data) if (r.state === 4) r.state = 3;
  const descent = data.filter((r) => r.state === 3);
  for (const r of descent.slice(5, 8)) { r.state = 4; r.flags |= FLAG_LANDED_PROVISIONAL; }
  let an = analyze(buildTrack(log, vehicle));
  assert.equal(an.landed, null);
  assert.ok(an.touchdown);
  assert.equal(an.events.filter((e) => e.key === 'landed_provisional').length, 1);
  assert.equal(an.flightEndT, an.touchdown.t);
  // the file ends in a provisional LANDED: the flight view runs to the end of the file
  const last = data.at(-1);
  last.state = 4; last.flags |= FLAG_LANDED_PROVISIONAL;
  an = analyze(buildTrack(log, vehicle));
  assert.ok(an.touchdown);
  assert.equal(an.flightEndT, null);
});

test('provisional LANDED: revoked after the touchdown estimate, file ends in DESCENT: the flight view is not cut at the touchdown', () => {
  const log = decodeLog(demo);
  const data = log.records.filter((r) => r.type === 'data');
  for (const r of data) if (r.state === 4) r.state = 3;
  const td = analyze(buildTrack(log, vehicle)).touchdown;
  assert.ok(td);
  const after = data.filter((r) => r.state === 3 && r.t_ms / 1000 > td.t + 1);
  assert.ok(after.length > 6);
  for (const r of after.slice(1, 4)) { r.state = 4; r.flags |= FLAG_LANDED_PROVISIONAL; }
  const an = analyze(buildTrack(log, vehicle));
  assert.equal(an.landed, null);
  assert.equal(an.events.filter((e) => e.key === 'landed_provisional').length, 1);
  assert.equal(an.flightEndT, null);
});

test('provisional LANDED: a restart after the provisional landing is not a revocation: the touchdown still ends the flight view', () => {
  const log = decodeLog(demo);
  const data = log.records.filter((r) => r.type === 'data');
  for (const r of data) if (r.state === 4) r.state = 3;
  const td = analyze(buildTrack(log, vehicle)).touchdown;
  const after = data.filter((r) => r.state === 3 && r.t_ms / 1000 > td.t + 1);
  for (const r of after.slice(1, 4)) { r.state = 4; r.flags |= FLAG_LANDED_PROVISIONAL; }
  for (const r of after.slice(4)) r.state = 0; // rebooted into PAD
  const an = analyze(buildTrack(log, vehicle));
  assert.equal(an.landed, null);
  assert.equal(an.flightEndT, an.touchdown.t);
});

test('provisional LANDED: a run that starts before the touchdown estimate and is revoked after it: the flight view is not cut at the touchdown', () => {
  const log = decodeLog(demo);
  const data = log.records.filter((r) => r.type === 'data');
  for (const r of data) if (r.state === 4) r.state = 3;
  const tr0 = buildTrack(log, vehicle);
  const td = analyze(tr0).touchdown;
  assert.equal(tr0.n, data.length); // one track sample per data record
  for (const r of data.slice(td.index - 2, td.index + 2)) { r.state = 4; r.flags |= FLAG_LANDED_PROVISIONAL; }
  assert.equal(data[td.index + 2].state, 3); // back to DESCENT after the estimate
  const tr = buildTrack(log, vehicle);
  const an = analyze(tr);
  assert.equal(an.touchdown.t, td.t);
  assert.ok(an.events.find((e) => e.key === 'landed_provisional').t < td.t);
  assert.equal(an.landed, null);
  assert.equal(an.flightEndT, null);
});

test('provisional LANDED: revoked after the touchdown estimate, then a restart into PAD: the flight view ends before the restart', () => {
  const log = decodeLog(demo);
  const data = log.records.filter((r) => r.type === 'data');
  for (const r of data) if (r.state === 4) r.state = 3;
  const td = analyze(buildTrack(log, vehicle)).touchdown;
  for (const r of data.slice(td.index + 100, td.index + 103)) { r.state = 4; r.flags |= FLAG_LANDED_PROVISIONAL; }
  const reboot = data.slice(td.index + 2000); // the clock starts again and the board boots into PAD
  const shift = reboot[0].t_ms - 100;
  for (const r of reboot) { r.t_ms -= shift; r.state = 0; }
  const tr = buildTrack(log, vehicle);
  const an = analyze(tr);
  assert.equal(tr.segments.length, 3);
  const iBoot = tr.segments[2].start;
  assert.equal(tr.state[iBoot], 0);
  assert.equal(an.landed, null);
  assert.equal(an.touchdown.t, td.t);
  assert.equal(an.flightEndT, tr.t[iBoot - 1]);
  assert.ok(an.flightEndT > td.t && an.flightEndT < tr.t[tr.n - 1]);
});

test('replay list: provisional landing rows are notes, and many of them do not push an event out', () => {
  const an = analyze(buildTrack(decodeLog(mark), vehicle));
  const rows = eventRows(an);
  assert.deepEqual(rows.filter((r) => r.note).map((r) => r.title), ['Landing inferred (provisional)']);
  assert.ok(rows.filter((r) => !r.note).every((r) => r.title !== 'Landing inferred (provisional)'));
  const many = rows.concat(Array.from({ length: 300 }, (_, i) => ({ ...rows.find((r) => r.note), t: 100 + i })));
  const shown = pickRows(many, 200);
  assert.equal(shown.rows.length, 200);
  for (const r of rows.filter((x) => !x.note)) assert.ok(shown.rows.includes(r));
});

test('provisional LANDED: no landing time is carried across missing records', () => {
  const log = decodeLog(mark);
  log.records = log.records.filter((r) => r.type !== 'data' || r.t_ms < 59000 || r.t_ms > 61000);
  const an = analyze(buildTrack(log, vehicle));
  assert.deepEqual([an.landed.t, an.landed.atRestT], [182, 62]);
  assert.deepEqual(an.events.filter((e) => e.key === 'landed_provisional').map((e) => e.t), [55, 62]);
});

// Several power-ups in one file, all made up: each is a boot record, then records on a clock that starts again.
const bootRecord = (boot_count) => ({
  type: 'boot', offset: 0, t_ms: 90, reset_reason: 1, resumed_state: 0, boot_count, since_launch_ms: NOT_IN_FLIGHT, pad_pressure_pa: 0,
});
const atRest = (boot_count, state, pressure_pa, seconds) => [
  bootRecord(boot_count),
  ...Array.from({ length: seconds }, (_, k) => ({
    type: 'data', offset: 0, t_ms: 100 + 1000 * k, state, flags: 0, accel: [0, 1025, 0], gyro: [1, 1, 1], pressure_pa, temp_c_x100: 2000, vbat_mv: 4000, seq: k,
  })),
];
/** The demo flight (it restarts at ejection) as the third of five power-ups; the others are at other pressures. */
function fivePowerUps() {
  const log = decodeLog(demo);
  const p0 = demoTruth.pad_pressure_pa;
  log.records = [
    ...atRest(1, 4, p0 + 900, 40), ...atRest(2, 0, p0 + 400, 60), bootRecord(3), ...log.records, ...atRest(5, 0, p0 - 6000, 50), ...atRest(6, 4, p0 - 6000, 20),
  ];
  return log;
}

/** The analysis with every time counted from the launch. */
function fromLaunch(an) {
  const at = (x) => x && { ...x, t: x.t - an.tLaunch, index: undefined };
  return {
    pad: an.padPressure, apogee: at(an.apogee), touchdown: at(an.touchdown), landed: at(an.landed), end: an.flightEndT - an.tLaunch,
    boost: at(an.peakBoost), speed: at(an.maxSpeed), descentRate: an.descentRate,
    events: an.events.filter((e) => e.key !== 'restart').map(at),
  };
}

/** Equal, numbers to 0.01: on another clock offset a sample at the edge of a fit window can fall outside it. */
function near(a, b, path = '') {
  if (typeof b === 'number') assert.ok(Math.abs(a - b) < 0.01, `${path}: ${a} vs ${b}`);
  else if (b && typeof b === 'object') {
    assert.deepEqual(Object.keys(a), Object.keys(b), path);
    for (const k of Object.keys(b)) near(a[k], b[k], `${path}.${k}`);
  } else assert.equal(a, b, path);
}

test('several power-ups: the top, the landing and the flight time are those of the power-up with the launch', () => {
  const alone = analyze(buildTrack(decodeLog(demo), vehicle));
  const tr = buildTrack(fivePowerUps(), vehicle);
  const an = analyze(tr);
  assert.equal(tr.segments.length, 6); // five power-ups, one of them with a restart in flight
  near(fromLaunch(an), fromLaunch(alone));
  assert.ok(Math.abs(an.apogee.alt - demoTruth.apogee_m) < 1.0);
  const flight = [tr.segments[2], tr.segments[3]];
  assert.ok(an.tLaunch > tr.t[flight[0].start] && an.landed.index < flight[1].end);
  assert.ok(an.touchdown.index >= flight[1].start); // the part after the restart belongs to the flight
});

test('several power-ups: a restart in flight without its boot record stays part of the flight', () => {
  const log = fivePowerUps();
  log.records = log.records.filter((r) => r.type !== 'boot' || r.since_launch_ms === NOT_IN_FLIGHT);
  const tr = buildTrack(log, vehicle);
  assert.equal(tr.segments.length, 6);
  const an = analyze(tr);
  assert.ok(an.touchdown.index >= tr.segments[3].start && an.landed.index >= tr.segments[3].start);
});

test('several power-ups: a flight resumed only after some PAD records without pressure stays one flight', () => {
  const log = fivePowerUps();
  const i = log.records.findIndex((r) => r.type === 'boot' && r.since_launch_ms !== NOT_IN_FLIGHT);
  Object.assign(log.records[i], { resumed_state: 0, since_launch_ms: NOT_IN_FLIGHT, pad_pressure_pa: 0 });
  for (const r of log.records.slice(i).filter((x) => x.type === 'data').slice(0, 30)) Object.assign(r, { state: 0, pressure_pa: 0 });
  const tr = buildTrack(log, vehicle);
  assert.equal(tr.state[tr.segments[3].start], 0);
  const an = analyze(tr);
  assert.ok(an.touchdown.index >= tr.segments[3].start && an.landed.index >= tr.segments[3].start);
});

test('several power-ups: a flight with no landing record does not take one from a later power-up', () => {
  const log = fivePowerUps();
  const first = log.records.findIndex((r) => r.state === 1);
  const last = log.records.findLastIndex((r) => r.type === 'boot' && r.boot_count === 5);
  for (const r of log.records.slice(first, last)) if (r.state === 4) r.state = 3;
  let an = analyze(buildTrack(log, vehicle));
  assert.equal(an.landed, null);
  assert.equal(an.flightEndT, an.touchdown.t);
  // cut in the air: no touchdown either, and the flight view ends with the flight's own records
  const descent = log.records.findIndex((r, k) => k > first && r.state === 3);
  log.records.splice(descent + 200, last - descent - 200);
  const tr = buildTrack(log, vehicle);
  an = analyze(tr);
  assert.deepEqual([an.landed, an.touchdown], [null, null]);
  assert.equal(an.flightEndT, tr.t[tr.segments.at(-2).start - 1]);
});

test('several power-ups: a second flight whose PAD records are lost is not part of the first', () => {
  const alone = analyze(buildTrack(decodeLog(demo), vehicle));
  const log = decodeLog(demo);
  const second = decodeLog(demo).records;
  for (const r of second) if (r.type === 'data') r.pressure_pa -= 3000; // it would read higher than the first
  log.records.push(bootRecord(3), ...second.slice(second.findIndex((r) => r.state === 1)));
  const an = analyze(buildTrack(log, vehicle));
  near(fromLaunch(an), fromLaunch(alone));
});

test('several power-ups: a flight that ends in a provisional landing ends the same with a power-up after it', () => {
  const log = decodeLog(demo);
  const data = log.records.filter((r) => r.type === 'data');
  const landed = data.filter((r) => r.state === 4);
  for (const r of landed) r.flags |= FLAG_LANDED_PROVISIONAL;
  log.records.push(...atRest(3, 0, demoTruth.pad_pressure_pa, 30));
  const tr = buildTrack(log, vehicle);
  const an = analyze(tr);
  assert.ok(an.touchdown);
  assert.equal(an.landed, null);
  assert.equal(an.flightEndT, tr.t[tr.segments.at(-1).start - 1]);
});

test('several power-ups: a restart that first shows a provisional LANDED, with no boot record, stays part of the flight', () => {
  const log = decodeLog(demo);
  const i = log.records.findIndex((r) => r.type === 'boot');
  const after = log.records.slice(i + 1);
  const landed = after.findIndex((r) => r.state === 4);
  for (const r of after.slice(landed, landed + 3)) if (r.type === 'data') r.flags |= FLAG_LANDED_PROVISIONAL;
  log.records = [...log.records.slice(0, i), ...after.slice(landed).map((r) => (r.type === 'data' ? { ...r, t_ms: r.t_ms - after[landed].t_ms } : r))];
  const tr = buildTrack(log, vehicle);
  assert.equal(tr.segments.length, 2);
  const an = analyze(tr);
  assert.ok(an.landed && an.landed.index > tr.segments[1].start);
});

test('several power-ups: a final LANDED after a clock reset and a provisional one is the landing, with no time carried over', () => {
  const log = decodeLog(demo);
  const data = log.records.filter((r) => r.type === 'data');
  const landed = data.filter((r) => r.state === 4);
  for (const r of landed.slice(0, 3)) r.flags |= FLAG_LANDED_PROVISIONAL;
  const t0 = landed[3].t_ms;
  for (const r of log.records.slice(log.records.indexOf(landed[3]))) r.t_ms -= t0;
  const tr = buildTrack(log, vehicle);
  assert.equal(tr.segments.length, 3);
  const an = analyze(tr);
  assert.deepEqual([an.landed.index, an.landed.atRestT], [tr.segments[2].start, null]);
  // with a boot record that says "not in flight" it is another power-up
  log.records.splice(log.records.indexOf(landed[3]), 0, bootRecord(3));
  assert.equal(analyze(buildTrack(log, vehicle)).landed, null);
});

test('a second launch after the landing, in the same power-up, does not change the numbers of the first flight', () => {
  const alone = analyze(buildTrack(decodeLog(demo), vehicle));
  const log = decodeLog(demo);
  const end = log.records.filter((r) => r.type === 'data').at(-1);
  const again = decodeLog(demo).records.filter((r) => r.type === 'data');
  const from = again.findIndex((r) => r.state === 1);
  const second = again.slice(from, from + 600); // the boost and some of the coast, higher and harder than the first
  log.records.push(...second.map((r, k) => ({
    ...r, t_ms: end.t_ms + 1000 + r.t_ms - second[0].t_ms, seq: (end.seq + 1 + k) % 65536, pressure_pa: r.pressure_pa - 3000, accel: r.accel.map((a) => Math.round(a * 1.5)),
  })));
  const tr = buildTrack(log, vehicle);
  assert.equal(tr.segments.length, 2);
  near(fromLaunch(analyze(tr)), fromLaunch(alone));
});

test('several power-ups: with no pressure on the pad, the pad pressure is the one the restart in flight saved', () => {
  const log = fivePowerUps();
  log.header = { ...log.header, pad_pressure_pa: demoTruth.pad_pressure_pa + 900 }; // written by the first power-up
  const from = log.records.findIndex((r) => r.type === 'boot' && r.boot_count === 3);
  const to = log.records.findIndex((r) => r.type === 'boot' && r.since_launch_ms !== NOT_IN_FLIGHT);
  for (const r of log.records.slice(from, to)) if (r.type === 'data') r.pressure_pa = 0;
  const an = analyze(buildTrack(log, vehicle));
  assert.equal(an.padPressure, log.records[to].pad_pressure_pa);
  assert.ok(an.apogee.alt > 100);
});

/** A header part 2 record (the firmware build commit) with a valid CRC. */
function buildRecord(text, parts = 3) {
  const b = new Uint8Array(32);
  b.set(enc('ARES'), 0);
  b[4] = 1; b[5] = 2; b[6] = parts;
  b.set(enc(text), 8);
  b[28] = 1; // type 1, header
  reseal(b, 0);
  return b;
}

test('header part 2 carries the firmware build commit', () => {
  const log = decodeLog(buildRecord('a1b2c3d+'));
  assert.equal(log.records[0].type, 'header');
  assert.equal(log.header.build, 'a1b2c3d+');
  assert.equal(decodeLog(buildRecord('0123456789abcdef0123')).header.build, '0123456789abcdef0123'); // 20: no terminator
  assert.equal(decodeLog(buildRecord('abc1234', 2)).header.build, 'abc1234'); // the part count byte is not checked
});

test('a bad or empty build record', () => {
  const bad = buildRecord('abc1234');
  bad[10] = 0x07;
  reseal(bad, 0);
  assert.equal(decodeLog(bad).records[0].type, 'corrupt');
  const empty = decodeLog(buildRecord(''));
  assert.equal(empty.records[0].type, 'header');
  assert.equal('build' in empty.header, false);
});

test('a log without part 2 has no build, and the csv line is read back', () => {
  assert.equal('build' in decodeLog(short).header, false);
  const text = readFileSync(file('tests/fixtures/short-flight.csv'), 'utf8');
  const known = parseCsv(text.replace('# truncated_bytes', '# build=a1b2c3d+\n# truncated_bytes'));
  assert.equal(known.header.build, 'a1b2c3d+');
  const unknown = parseCsv(text.replace('# truncated_bytes', '# build=unknown\n# truncated_bytes'));
  assert.equal('build' in unknown.header, false);
});
