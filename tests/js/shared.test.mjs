// Cases shared with the Python tests (tests/fixtures/*.json), so the two implementations of each cannot drift apart.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

import { crc16, crc32 } from '../../web/js/crc.js';
import { Vehicle } from '../../web/js/vehicle.js';

const fixture = (name) => JSON.parse(readFileSync(new URL(`../fixtures/${name}`, import.meta.url), 'utf8'));
const bytes = (hex) => Uint8Array.from(hex.match(/../g) ?? [], (h) => parseInt(h, 16));

test('crc16 and crc32 give the vectors of crc-vectors.json', () => {
  const { vectors } = fixture('crc-vectors.json');
  assert.ok(vectors.length >= 5);
  for (const v of vectors) {
    assert.equal(crc16(bytes(v.hex)), v.crc16, `crc16 of ${v.hex}`);
    assert.equal(crc32(bytes(v.hex)), v.crc32, `crc32 of ${v.hex}`);
  }
});

test('the vehicle maps the vectors of vehicle-vectors.json, and refuses what is not a rotation', () => {
  const f = fixture('vehicle-vectors.json');
  const vehicles = Object.fromEntries(Object.entries(f.profiles).map(([k, p]) => [k, new Vehicle(p)]));
  for (const c of f.cases) {
    const v = vehicles[c.profile];
    assert.deepEqual(v.toRocket(c.sensor), c.rocket, `${c.profile} ${c.sensor} to rocket`);
    assert.deepEqual(v.toSensor(c.rocket), c.sensor, `${c.profile} ${c.rocket} to sensor`);
  }
  for (const [k, s] of Object.entries(f.scales)) {
    assert.equal(vehicles[k].accelGPerLsb, s.accel_g_per_lsb);
    assert.equal(vehicles[k].gyroDpsPerLsb, s.gyro_dps_per_lsb);
  }
  for (const bad of f.refused) assert.throws(() => new Vehicle(bad), /rotation/, bad.id);
});
