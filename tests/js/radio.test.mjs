import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

import { RadioState, STALE_RADIO_MS, positionCell } from '../../web/js/radio.js';

const ok = (seq, over = {}, extra = {}) => ({
  rx_ms: seq * 1000, verdict: 'ok', rssi_dbm: -90.5, snr_db: 6.2, rejected: {}, lost: 0, receiver_restarts: 0,
  position: null, gap: 0, restart: false,
  packet: {
    boot: 2, seq, state: 0, state_name: 'PAD', vbat_mv: 4012, sats: 7, self_test: 0, failed_checks: [],
    flag_names: ['self_test_done', 'go'], ...over,
  },
  ...extra,
});

test('before the first position the panel says none; values come from packets that counted', () => {
  const r = new RadioState();
  r.feed(ok(1), 0);
  const v = r.view(1500);
  assert.equal(v.cells.position.text, 'none');
  assert.equal(v.cells.state.text, 'PAD');
  assert.equal(v.cells.test.text, 'pass');
  assert.equal(v.cells.test.note, 'go');
  assert.equal(v.cells.battery.text, '4.01 V');
  assert.equal(v.cells.signal.text, '-90.5 dBm');
  assert.match(v.cells.packets.note, /1 s ago/);
});

test('a reject is shown with its reason and changes nothing else', () => {
  const r = new RadioState();
  r.feed(ok(1, {}, { position: { lat_e7: 11, lon_e7: 22, age_s: 1, at_least: false } }), 0);
  r.feed({ ...ok(2, { state_name: 'BOOST' }), verdict: 'tag', packet: undefined, rejected: { tag: 1 },
    position: { lat_e7: 99, lon_e7: 99, age_s: 0, at_least: false } }, 100);
  const v = r.view(200);
  assert.equal(v.cells.reject.text, 'tag');
  assert.match(v.cells.reject.note, /tag 1/);
  assert.equal(v.cells.state.text, 'PAD');
  assert.equal(v.cells.position.text, '0.000001, 0.000002');
});

test('7 s after the last packet that counts, an old go is not shown as good', () => {
  assert.equal(STALE_RADIO_MS, 7000);
  const r = new RadioState();
  r.feed(ok(1, {}, { position: { lat_e7: 11, lon_e7: 22, age_s: 1, at_least: false } }), 0);
  assert.equal(r.view(7000).cells.test.level, 'good');
  r.feed({ ...ok(2), verdict: 'tag', packet: undefined, rejected: { tag: 1 } }, 6000);   // a reject keeps nothing fresh
  const c = r.view(9500).cells;
  for (const name of ['state', 'test', 'battery', 'signal']) {
    assert.equal(c[name].level, 'off', name);
    assert.equal(c[name].note, 'stale: no packet for 9 s', name);
  }
  assert.deepEqual(c.position, positionCell({ lat_e7: 11, lon_e7: 22, age_s: 1, at_least: false }, 9));   // its own age rule
  r.feed(ok(3), 10000);
  assert.equal(r.view(10000).cells.test.note, 'go');
});

test('before the self-test is done the panel says pending, not pass', () => {
  const r = new RadioState();
  r.feed(ok(1, { flag_names: [] }), 0);
  const c = r.view(0).cells;
  assert.equal(c.test.text, 'pending');
  assert.equal(c.test.level, 'off');
});

test('the battery cell warns for a low and for an impossibly high reading', () => {
  const level = (vbat, flags) => {
    const r = new RadioState();
    r.feed(ok(1, { vbat_mv: vbat, flag_names: ['self_test_done', ...flags] }), 0);
    return r.view(0).cells.battery.level;
  };
  assert.equal(level(4300, []), 'good');
  assert.equal(level(4301, []), 'warn');
  assert.equal(level(3400, ['low_batt']), 'warn');
});

test('a gap is said as a gap, a new boot as a restart', () => {
  const r = new RadioState();
  r.feed(ok(1), 0);
  r.feed(ok(5, {}, { gap: 3, lost: 3 }), 10);
  r.feed(ok(0, { boot: 3 }, { restart: true, lost: 3 }), 20);
  const v = r.view(30);
  assert.deepEqual(v.events.map((e) => e.text), ['gap: 3 packet(s) lost before seq 5', 'flight computer restarted (boot 3)']);
  assert.equal(v.cells.packets.level, 'warn');
  assert.match(v.cells.packets.note, /3 lost · boot 3/);
});

test('a failed self-test names its checks; the age grows and reads >= at 254 s', () => {
  const r = new RadioState();
  r.feed(ok(1, { failed_checks: ['imu_id', 'storage_low'], flag_names: ['self_test_done'] }), 0);
  const v = r.view(0);
  assert.equal(v.cells.test.text, 'imu_id, storage_low');
  assert.equal(v.cells.test.note, 'no go');
  const pos = { lat_e7: 12345, lon_e7: -1, age_s: 250, at_least: false }; // synthetic, near 0,0
  assert.equal(positionCell(pos, 3).note, 'age 253 s');
  assert.equal(positionCell(pos, 4).note, 'age >= 254 s');
  assert.equal(positionCell({ ...pos, age_s: 5, at_least: true }, 0).note, 'age >= 5 s');
});

test('a frame made with the public test key is named as such, never shown as authentic', () => {
  const r = new RadioState();
  r.feed({ ...ok(1), verdict: 'testkey', packet: undefined, rejected: { testkey: 1 } }, 0);
  const v = r.view(1000);
  assert.equal(v.cells.reject.text, 'test key');
  assert.equal(v.cells.reject.level, 'critical');
  assert.match(v.cells.reject.note, /public test key: not for the field · 1 s ago · all: testkey 1/);
  assert.equal(v.cells.state.text, '–');
  assert.equal(v.cells.position.text, 'none');
});

// tests/fixtures/rx-events.json is what ares/lora.py (Tracker.event) makes of the receiver lines in
// tests/fixtures/rx-lines.txt; tests/test_lora.py fails when it is stale. Here the page reads the same events.
test('the events the helper makes from the fixture lines are what the panel shows', () => {
  const events = JSON.parse(readFileSync(new URL('../fixtures/rx-events.json', import.meta.url), 'utf8'));
  assert.equal(events.length, 11);
  const r = new RadioState();
  const wantEvents = [];
  let last = null;
  let reject = null;
  for (const e of events) {
    r.feed(e, e.rx_ms);
    const v = r.view(e.rx_ms);
    if (e.verdict === 'ok') {
      last = e;
      if (e.restart) wantEvents.push(`flight computer restarted (boot ${e.packet.boot})`);
      else if (e.gap > 0) wantEvents.push(`gap: ${e.gap} packet(s) lost before seq ${e.packet.seq}`);
    } else {
      reject = e.verdict;
    }
    assert.equal(v.cells.reject.text, reject ?? 'none');
    assert.equal(v.cells.packets.text, `seq ${last.packet.seq}`);
    assert.equal(v.cells.state.text, last.packet.state_name);
    assert.deepEqual(v.events.map((x) => x.text), wantEvents);
    // the position cell is made from the position of the newest line that counted, aged by the time since
    assert.deepEqual(v.cells.position, positionCell(last.position, Math.floor((e.rx_ms - last.rx_ms) / 1000)));
  }
  assert.equal(r.heard, events.length);
  assert.ok(events.some((e) => e.restart) && events.some((e) => e.gap > 0), 'the fixture covers a restart and a gap');
  assert.ok(new Set(events.map((e) => e.verdict)).size >= 4, 'the fixture covers several verdicts');
});
