// The radio panel: what a ground receiver heard from the flight computer, one `radio` event
// per frame (ares/lora.py, Tracker.event). No page code here, so the tests run it in node.
// Rules (the receiver's, kept here too):
// - Values and the position come only from frames that count (verdict "ok", new counter).
// - A rejected frame is shown as a reject with its reason and changes nothing else. A frame made
//   with the public test key ("testkey") is never authentic, whatever the receiver said.
// - A gap in seq is shown as a gap; a new boot as a restart. Nothing is drawn across them.
// - After STALE_RADIO_MS without a packet that counts, the values of the last one are old: state, self-test,
//   battery and signal keep their text, at level off, with the age in the note. The old "go" note is gone then.
// - Before the first position the panel says none. An age of 254 s or more is shown as ">=".

import { BATTERY_MAX_MV } from './pad.js';

export const AGE_MAX = 254;
export const STALE_RADIO_MS = 7000;

/** Reject reasons that need more than their code word. */
export const REJECT_TEXT = {
  testkey: { text: 'test key', level: 'critical', note: 'made with the public test key: not for the field' },
};

export class RadioState {
  constructor() {
    this.reset();
  }

  reset() {
    this.last = null; // the last event that counted
    this.lastAt = null; // page time (ms) it arrived
    this.reject = null; // the last rejected frame: {reason, at}
    this.events = []; // gaps and restarts, newest last: {text, at}
    this.heard = 0; // lines of any verdict
    this.latest = null; // the newest event of any verdict (for the counts)
  }

  /** One `radio` event from the helper, at page time nowMs. */
  feed(e, nowMs) {
    this.heard++;
    this.latest = e;
    if (e.verdict !== 'ok') {
      this.reject = { reason: e.verdict, at: nowMs };
      return;
    }
    const p = e.packet;
    if (e.restart) this._event(`flight computer restarted (boot ${p.boot})`, nowMs);
    else if (e.gap > 0) this._event(`gap: ${e.gap} packet(s) lost before seq ${p.seq}`, nowMs);
    this.last = e;
    this.lastAt = nowMs;
  }

  _event(text, at) {
    this.events.push({ text, at });
    if (this.events.length > 20) this.events.shift();
  }

  /** The panel at page time nowMs: {seen, cells, rejects, events}. Each cell is {text, level, note}. */
  view(nowMs) {
    const blank = { text: '–', level: 'off', note: '' };
    const e = this.last;
    const latest = this.latest;
    const rejects = latest ? Object.entries(latest.rejected).map(([r, n]) => `${r} ${n}`).join(', ') : '';
    let lastReject = { text: 'none', level: 'good', note: '' };
    if (this.reject) {
      const named = REJECT_TEXT[this.reject.reason] || { text: this.reject.reason, level: 'warn', note: '' };
      const when = `${Math.floor((nowMs - this.reject.at) / 1000)} s ago · all: ${rejects}`;
      lastReject = { text: named.text, level: named.level, note: named.note ? `${named.note} · ${when}` : when };
    }
    if (!e) {
      const cells = { packets: blank, state: blank, test: blank, battery: blank, signal: blank, reject: lastReject };
      cells.position = { text: 'none', level: 'off', note: 'no position received yet' };
      return { seen: this.heard > 0, cells, events: this.events.slice() };
    }
    const p = e.packet;
    const waited = Math.floor((nowMs - this.lastAt) / 1000);
    const failed = p.failed_checks;
    const tested = p.flag_names.includes('self_test_done');
    const batteryBad = p.flag_names.includes('low_batt') || p.vbat_mv > BATTERY_MAX_MV;
    const cells = {
      packets: { text: `seq ${p.seq}`, level: latest.lost ? 'warn' : 'good', note: `${latest.lost} lost · boot ${p.boot} · ${waited} s ago` },
      state: { text: p.state_name, level: 'good', note: p.flag_names.join(', ') },
      test: {
        text: !tested ? 'pending' : failed.length ? failed.join(', ') : 'pass',
        level: !tested ? 'off' : failed.length ? 'warn' : 'good',
        note: p.flag_names.includes('go') ? 'go' : 'no go',
      },
      battery: { text: p.vbat_mv ? `${(p.vbat_mv / 1000).toFixed(2)} V` : 'not measured', level: batteryBad ? 'warn' : 'good', note: `${p.sats} satellites` },
      signal: { text: `${e.rssi_dbm.toFixed(1)} dBm`, level: 'good', note: `SNR ${e.snr_db.toFixed(1)} dB` },
      position: positionCell(e.position, waited),
      reject: lastReject,
    };
    if (nowMs - this.lastAt > STALE_RADIO_MS) {
      for (const name of ['state', 'test', 'battery', 'signal']) {
        cells[name] = { text: cells[name].text, level: 'off', note: `stale: no packet for ${waited} s` };
      }
    }
    return { seen: true, cells, events: this.events.slice() };
  }
}

/** The shown position with its age, which grows while no new packet comes. */
export function positionCell(pos, waitedS) {
  if (!pos) return { text: 'none', level: 'off', note: 'no position received yet' };
  const age = pos.age_s + waitedS;
  const atLeast = pos.at_least || age >= AGE_MAX;
  return {
    text: `${(pos.lat_e7 / 1e7).toFixed(6)}, ${(pos.lon_e7 / 1e7).toFixed(6)}`,
    level: atLeast || age > 30 ? 'warn' : 'good',
    note: `age ${atLeast ? '>= ' : ''}${age} s`,
  };
}
