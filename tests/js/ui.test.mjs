import test from 'node:test';
import assert from 'node:assert/strict';

import { ICON, drawCells } from '../../web/js/ui.js';
import { PadState } from '../../web/js/pad.js';
import { RadioState } from '../../web/js/radio.js';

/** Stand-in elements, made when asked for: text and a class list, all that drawCells touches. */
function page() {
  const nodes = {};
  globalThis.document = {
    getElementById: (id) => (nodes[id] ||= {
      textContent: '', classes: new Set(),
      classList: { toggle(name, on) { if (on) nodes[id].classes.add(name); else nodes[id].classes.delete(name); } },
    }),
  };
  return nodes;
}
const packet = (flagNames) => ({
  verdict: 'ok', rssi_dbm: -90, snr_db: 6, rejected: {}, lost: 0, receiver_restarts: 0, gap: 0, restart: false, position: null,
  packet: { seq: 1, boot: 1, state_name: 'PAD', vbat_mv: 3950, sats: 9, flag_names: flagNames, failed_checks: [] },
});

test('a cell with level off is grey, and no longer once it is good again', () => {
  const nodes = page();
  drawCells('pad', { log: { text: 'pending', level: 'off', note: '' } });
  assert.ok(nodes['pad-log'].classes.has('off'));
  drawCells('pad', { log: { text: 'on', level: 'good', note: 'x' } });
  assert.ok(!nodes['pad-log'].classes.has('off'));
  assert.equal(nodes['pad-log'].textContent, 'on');
  assert.equal(nodes['pad-log-note'].textContent, 'x');
});

test('a warning keeps its icon and is not grey', () => {
  const nodes = page();
  drawCells('pad', { log: { text: 'full', level: 'warn', note: '' } });
  assert.equal(nodes['pad-log'].textContent, `${ICON.warn} full`);
  assert.ok(!nodes['pad-log'].classes.has('off'));
});

test('radio panel: pending is grey, pass is not, and a stale pass is grey until the next packet', () => {
  const nodes = page();
  const r = new RadioState();
  const grey = (now) => {
    drawCells('radio', r.view(now).cells);
    return ['state', 'test', 'battery', 'signal'].filter((n) => nodes[`radio-${n}`].classes.has('off'));
  };
  r.feed(packet([]), 0);
  assert.deepEqual(grey(0), ['test']);
  r.feed(packet(['self_test_done', 'go']), 1000);
  assert.deepEqual(grey(1000), []);
  assert.deepEqual(grey(9000), ['state', 'test', 'battery', 'signal']);
  assert.equal(nodes['radio-test'].textContent, 'pass');
  assert.equal(nodes['radio-test-note'].textContent, 'stale: no packet for 8 s');
  r.feed(packet(['self_test_done', 'go']), 9500);
  assert.deepEqual(grey(9500), []);
});

test('flight computer panel: without a status line every cell is grey', () => {
  const nodes = page();
  const cells = new PadState().view(0, true).cells;
  drawCells('pad', cells);
  for (const name of Object.keys(cells)) assert.ok(nodes[`pad-${name}`].classes.has('off'), name);
});
