import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

import { PadState, STALE_PAD_MS, checkNames } from '../../web/js/pad.js';

const P = (over = {}) => ({
  kind: 'P', t_ms: 1000, state: 'PAD', log: 'logging', file: 3, free_kb: 5480, arm_ok: 1, self_test: 0, go: 1, ...over,
});

test('the panel shows the flight computer status while P lines arrive', () => {
  const s = new PadState();
  s.feed({ kind: 'T', from: 'BOOT', to: 'PAD', t_ms: 0, agl_m: 0 }, 0);
  s.feed(P(), 100);
  const v = s.view(1100, true);
  assert.equal(v.stale, false);
  assert.equal(v.cells.state.text, 'PAD');
  assert.match(v.cells.state.note, /BOOT → PAD/);
  assert.equal(v.cells.log.text, 'logging');
  assert.equal(v.cells.log.level, 'good');
  assert.equal(v.cells.log.note, 'file 3');   // a line from older firmware: no access point state
  s.feed(P({ ap: 'closed' }), 200);
  assert.equal(s.view(1100, true).cells.log.note, 'file 3 · Wi-Fi closed');
  assert.equal(v.cells.free.text, '5480 kB');
  assert.equal(v.cells.arm.text, 'ok');
  assert.equal(v.cells.test.text, 'pass');
  assert.equal(v.cells.warn.text, 'none');
});

test('download and full are warnings; a failed self-test names its checks', () => {
  const s = new PadState();
  for (const log of ['download', 'full']) {
    s.feed(P({ log, self_test: 0x11, go: 0, arm_ok: 0 }), 0);
    const v = s.view(10, true);
    assert.equal(v.cells.log.level, 'warn', log);
    assert.equal(v.cells.test.text, 'imu_id, gps');
    assert.equal(v.cells.test.level, 'warn');
    assert.match(v.cells.test.note, /no go/);
    assert.equal(v.cells.arm.level, 'warn');
  }
  s.feed(P({ self_test: -1 }), 0);
  assert.equal(s.view(10, true).cells.test.text, 'pending');
  s.feed({ kind: 'Q', t_ms: 2000, failed: 16, text: 'gps' }, 0);
  s.feed({ kind: 'W', topic: 'storage', text: '1 file kept; download them, or logging stops' }, 0);
  assert.match(s.view(10, true).cells.test.note, /boot: gps/);
  assert.match(s.view(10, true).cells.warn.note, /download them, or logging stops/);
  assert.deepEqual(checkNames(0x80 | 0x40), ['storage_low', 'battery_low']);
  assert.deepEqual(checkNames(0), []);
});

// the same rows are checked against ares/lora.py in tests/test_lora.py
test('the battery check is named with the voltage: battery_high above 4300 mV', () => {
  const rows = JSON.parse(readFileSync(new URL('../fixtures/check-names.json', import.meta.url), 'utf8'));
  assert.ok(rows.length >= 6);
  for (const [bits, vbat, names] of rows) assert.deepEqual(checkNames(bits, vbat), names, `${bits} at ${vbat} mV`);
  const s = new PadState();
  s.feed(P({ self_test: 0x80, go: 0, vbat_mv: 6258 }), 0);
  assert.equal(s.view(10, true).cells.test.text, 'battery_high');
});

test('after 3 s without a P line every value is stale, not kept', () => {
  const s = new PadState();
  s.feed(P({ log: 'full' }), 0);
  assert.equal(s.view(STALE_PAD_MS, true).stale, false);
  const v = s.view(STALE_PAD_MS + 1, true);
  assert.equal(v.stale, true);
  assert.match(v.why, /Stale/);
  for (const c of Object.values(v.cells)) assert.equal(c.text, '–');
  // other lines do not keep it fresh: only P does
  s.feed({ kind: 'T', from: 'PAD', to: 'BOOST', t_ms: 5000, agl_m: 0 }, STALE_PAD_MS + 2);
  assert.equal(s.view(STALE_PAD_MS + 3, true).stale, true);
  // a closed connection is stale at once
  s.feed(P(), 10000);
  assert.equal(s.view(10001, false).stale, true);
  // a board that never sent one says so
  assert.match(new PadState().view(0, true).why, /no status lines/);
});
