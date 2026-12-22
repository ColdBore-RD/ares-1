// The flight computer's own status lines on the pad (P, Q, T, W and `A,warn`; docs/usb-protocol.md,
// "Flight computer status lines"). No page code here, so the tests run it in node.
// A value is shown only while P lines arrive: after STALE_PAD_MS without one, everything is
// marked stale and no value is kept on screen as if it were current.

export const STALE_PAD_MS = 3000;

// The failed-check bits of the self-test (the same byte the LoRa packet carries).
export const CHECK_NAMES = {
  0x01: 'imu_id', 0x02: 'imu_1g', 0x04: 'baro_id', 0x08: 'baro_kpa', 0x10: 'gps',
  0x20: 'lora', 0x40: 'storage_low', 0x80: 'battery_low',
};
// No single-cell pack reads above this: the voltage sense wiring is at fault. The battery bit is set for that too.
export const BATTERY_MAX_MV = 4300;
const LOG_WARN = new Set(['download', 'full']);

/** Names of the set bits, lowest first; a bit with no name is "bit<n>", never dropped. The battery bit is
 *  "battery_high" above BATTERY_MAX_MV, else "battery_low" (ares/lora.py check_names has the same rule;
 *  tests/fixtures/check-names.json keeps the two equal). */
export function checkNames(bits, vbatMv) {
  const out = [];
  for (let i = 0; i < 8; i++) if (bits & (1 << i)) out.push(CHECK_NAMES[1 << i] || `bit${i}`);
  return vbatMv > BATTERY_MAX_MV ? out.map((n) => (n === 'battery_low' ? 'battery_high' : n)) : out;
}

export class PadState {
  constructor() {
    this.reset();
  }

  reset() {
    this.p = null; // the last P line
    this.pAt = null; // page time (ms) it arrived
    this.q = null; // the boot self-test result (Q)
    this.t = null; // the last state change (T)
    this.w = null; // the last warning (W, or A,warn: the helper sends both as kind W)
  }

  /** One `pad` event from the helper, at page time nowMs. */
  feed(d, nowMs) {
    if (d.kind === 'P') {
      this.p = d;
      this.pAt = nowMs;
    } else if (d.kind === 'Q') this.q = d;
    else if (d.kind === 'T') this.t = d;
    else if (d.kind === 'W') this.w = d;
  }

  /** What the panel shows at page time nowMs: {seen, stale, why, cells}. Each cell is
   *  {text, level, note} with level 'good', 'warn', 'critical' or 'off'. Stale: every cell is '–'. */
  view(nowMs, connected) {
    const seen = this.p !== null;
    const age = seen ? nowMs - this.pAt : Infinity;
    const stale = !connected || age > STALE_PAD_MS;
    const blank = { text: '–', level: 'off', note: '' };
    const names = ['state', 'log', 'free', 'arm', 'test', 'warn'];
    if (stale) {
      const why = !connected ? 'Not connected.'
        : seen ? `Stale: no status line for ${Math.floor(age / 1000)} s.` : 'This board sends no status lines.';
      return { seen, stale, why, cells: Object.fromEntries(names.map((n) => [n, blank])) };
    }
    const p = this.p;
    const t = this.t;
    const st = p.self_test;
    const failed = st > 0 ? checkNames(st, p.vbat_mv) : [];
    const cells = {
      state: { text: p.state, level: 'good', note: t ? `last change ${t.from} → ${t.to}` : '' },
      // `ap` (the Wi-Fi access point state) is missing in a line from older firmware
      log: { text: p.log, level: LOG_WARN.has(p.log) ? 'warn' : 'good', note: `file ${p.file}` + (p.ap ? ` · Wi-Fi ${p.ap}` : '') },
      free: { text: `${p.free_kb} kB`, level: 'good', note: '' },
      arm: { text: p.arm_ok ? 'ok' : 'not ok', level: p.arm_ok ? 'good' : 'warn', note: 'room for a flight' },
      test: {
        text: st < 0 ? 'pending' : st === 0 ? 'pass' : failed.join(', '),
        level: st < 0 ? 'off' : st === 0 ? 'good' : 'warn',
        note: (p.go ? 'go' : 'no go') + (this.q ? ` · boot: ${this.q.text.split('+').join(', ')}` : ''),
      },
      warn: this.w ? { text: this.w.topic, level: 'warn', note: this.w.text } : { text: 'none', level: 'good', note: '' },
    };
    return { seen, stale, why: '', cells };
  }
}
