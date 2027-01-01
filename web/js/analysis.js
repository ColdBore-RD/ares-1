// Flight analysis on a Track: height above the pad from pressure, vertical speed, events,
// state bands and the headline numbers. Nothing is filled in across breaks.
import { STATES, FLAG_LANDED_PROVISIONAL, NOT_IN_FLIGHT } from './logformat.js';
import { G0 } from './vehicle.js';

/** Standard-atmosphere height (m) of pressure p above the level where the pressure is p0. */
export const altitudeFrom = (p, p0) => 44330.77 * (1 - Math.pow(p / p0, 0.190263));

function median(values) {
  const a = Float64Array.from(values).sort();
  return a.length ? a[a.length >> 1] : NaN;
}

/**
 * For each sample, the least-squares line through the samples within +/- half seconds,
 * without crossing a break. Gives the smoothed value and the slope. NaN where there are
 * fewer than minPoints samples in the window.
 */
function localFit(track, y, half, minPoints) {
  const n = track.n;
  const value = new Float32Array(n).fill(NaN);
  const slope = new Float32Array(n).fill(NaN);
  let lo = 0;
  let hi = 0;
  let lastBreak = 0;
  const breaksAfter = [];
  for (let i = 0; i < n; i++) if (track.brk[i]) breaksAfter.push(i);
  let bi = 0;
  for (let i = 0; i < n; i++) {
    while (bi < breaksAfter.length && breaksAfter[bi] <= i) lastBreak = breaksAfter[bi++];
    const nextBreak = bi < breaksAfter.length ? breaksAfter[bi] : n;
    const t0 = track.t[i];
    if (lo < lastBreak) lo = lastBreak;
    while (track.t[lo] < t0 - half) lo++;
    if (hi < i) hi = i;
    while (hi + 1 < nextBreak && track.t[hi + 1] <= t0 + half) hi++;
    let cnt = 0, st = 0, sy = 0, stt = 0, sty = 0;
    for (let k = lo; k <= hi; k++) {
      const v = y[k];
      if (Number.isNaN(v)) continue;
      const dt = track.t[k] - t0;
      cnt++; st += dt; sy += v; stt += dt * dt; sty += dt * v;
    }
    if (cnt < minPoints) continue;
    const den = cnt * stt - st * st;
    if (den < 1e-9) continue;
    const m = (cnt * sty - st * sy) / den;
    slope[i] = m;
    value[i] = (sy - m * st) / cnt;
  }
  return { value, slope };
}

const isProvisional = (track, i) => track.state[i] === 4 && (track.flags[i] & FLAG_LANDED_PROVISIONAL) !== 0;

/**
 * Did boot segment s resume a flight that began before the restart? Then it belongs to the power-up before it.
 * The boot record says so, or the state does: a fresh start logs PAD records before a BOOST, and never goes from
 * PAD straight to COAST or DESCENT (that is a resume that had to wait for a pressure reading). A leading BOOST counts
 * only without a boot record: with one that says "not in flight", the PAD records are lost. A provisional LANDED is a
 * flight that is not over, so a final LANDED right after one, with no boot record between them, is its landing.
 */
function resumesFlight(track, s) {
  const { boot, start, end } = track.segments[s];
  if (boot && boot.since_launch_ms !== NOT_IN_FLIGHT) return true;
  let i = start;
  while (i < end && track.state[i] === 0) i++;
  if (i === end) return false;
  const state = track.state[i];
  if (state === 1) return i === start && !boot;
  if (state === 4 && !isProvisional(track, i)) return i === start && !boot && start > 0 && isProvisional(track, start - 1);
  return true;
}

/**
 * The power-up that holds the first BOOST record, at index iLaunch: its samples [from, to), and the pad pressure that
 * a boot record of it saved (NaN without one). A file can hold several power-ups; a restart in flight is not a new one.
 */
function flightRange(track, iLaunch) {
  const segs = track.segments;
  let a = track.seg[iLaunch];
  let b = a;
  while (a > 0 && resumesFlight(track, a)) a--;
  while (b + 1 < segs.length && resumesFlight(track, b + 1)) b++;
  const saved = segs.slice(a, b + 1).find((s) => s.boot && s.boot.pad_pressure_pa > 0);
  return { from: segs[a].start, to: segs[b].end, savedPad: saved ? saved.boot.pad_pressure_pa : NaN };
}

/**
 * The numbers and events are those of the power-up that holds the launch. A file with no launch is taken whole.
 * The per-sample arrays and the state bands always cover the whole file.
 */
export function analyze(track) {
  const n = track.n;
  const out = {
    alt: new Float32Array(n).fill(NaN), altSmooth: null, vspeed: null, accMag: new Float32Array(n),
    events: [], bands: [], tLaunch: null, apogee: null, peakBoost: null, peakAny: null, maxSpeed: null,
    padPressure: NaN, descentRate: null, touchdown: null, landed: null, flightEndT: null, duration: n ? track.t[n - 1] - track.t[0] : 0, hasBaro: false,
  };
  if (!n) return out;

  const iLaunch = track.state.indexOf(1);
  let { from, to, savedPad } = iLaunch >= 0 ? flightRange(track, iLaunch) : { from: 0, to: n, savedPad: NaN };
  const flightFrom = Math.max(iLaunch, 0); // with a launch, nothing before it is part of the flight

  // pad pressure: the median over the PAD samples before the launch in its power-up (no launch: those of the first
  // boot), else the one a restart in flight saved, else the header value, which the first boot of the file wrote
  const pad = [];
  const padEnd = iLaunch >= 0 ? iLaunch : track.segments[0].end;
  for (let i = from; i < padEnd; i++) {
    if (track.state[i] === 0 && !Number.isNaN(track.pressure[i])) pad.push(track.pressure[i]);
  }
  let p0 = median(pad);
  if (Number.isNaN(p0)) p0 = savedPad;
  if (Number.isNaN(p0) && from === 0 && track.header.pad_pressure_pa > 0) p0 = track.header.pad_pressure_pa;
  if (Number.isNaN(p0)) p0 = median(Array.from(track.pressure.subarray(from, Math.min(to, from + 50))).filter((v) => !Number.isNaN(v)));
  out.padPressure = p0;
  for (let i = 0; i < n; i++) {
    if (!Number.isNaN(track.pressure[i]) && !Number.isNaN(p0)) {
      out.alt[i] = altitudeFrom(track.pressure[i], p0);
      out.hasBaro = true;
    }
    const a = track.acc;
    out.accMag[i] = track.bad[i] ? NaN : Math.hypot(a[3 * i], a[3 * i + 1], a[3 * i + 2]) / G0;
  }
  const fit = localFit(track, out.alt, 0.25, 8);
  out.altSmooth = fit.value;
  out.vspeed = fit.slope;

  // state bands and events from the logged state
  let start = 0;
  for (let i = 1; i <= n; i++) {
    if (i === n || track.state[i] !== track.state[start]) {
      out.bands.push({ state: STATES[track.state[start]] || '?', t0: track.t[start], t1: track.t[i - 1] });
      start = i;
    }
  }
  let iCoast = -1;
  for (let i = flightFrom; i < to && iCoast < 0; i++) if (track.state[i] === 2) iCoast = i;
  // The landing is the first LANDED record after the launch without the provisional flag (bit 5). A provisional LANDED
  // was inferred with no baro reading and the rocket may still have been in the air: each run of them is an event of
  // its own, and the run right before the landing (an at-rest landing that became final) gives its time. A break (a restart,
  // missing records) ends a run: what happened in it is not known, so no landing time is carried across it.
  let iLanded = -1;
  let iRun = -1;
  const provisional = [];
  const revoked = []; // where a run went straight back to DESCENT, with no restart or hole in between: the first DESCENT index
  for (let i = flightFrom; i < to && iLanded < 0; i++) {
    if (iRun >= 0 && !track.brk[i] && track.state[i] === 3) revoked.push(i);
    if (track.brk[i]) iRun = -1;
    if (track.state[i] !== 4) iRun = -1;
    else if (track.flags[i] & FLAG_LANDED_PROVISIONAL) {
      if (iRun < 0) provisional.push(iRun = i);
    } else iLanded = i;
  }
  // a second launch in the same power-up, after the landing, is another flight
  const iAgain = iLaunch >= 0 && iLanded >= 0 ? track.state.indexOf(1, iLanded) : -1;
  if (iAgain >= 0 && iAgain < to) to = iAgain;
  if (iLanded >= 0) out.landed = { t: track.t[iLanded], index: iLanded, atRestT: iRun >= 0 ? track.t[iRun] : null };
  if (iLaunch >= 0) {
    out.tLaunch = track.t[iLaunch];
    out.events.push({ key: 'launch', t: track.t[iLaunch], label: 'Launch' });
  }
  if (iCoast >= 0) out.events.push({ key: 'burnout', t: track.t[iCoast], label: 'Burnout' });

  // apogee: the highest smoothed height (the raw maximum is biased high by noise)
  let best = -1;
  for (let i = flightFrom; i < to; i++) {
    if (!Number.isNaN(fit.value[i]) && (best < 0 || fit.value[i] > fit.value[best])) best = i;
  }
  if (best >= 0 && iLaunch >= 0 && fit.value[best] > 2) {
    out.apogee = { t: track.t[best], alt: fit.value[best], index: best };
    out.events.push({ key: 'apogee', t: track.t[best], label: 'Apogee' });
  }
  // touchdown: the first moment after apogee when the rocket is near pad level and no longer
  // sinking. The logged LANDED state comes some seconds later, after the computer has seen
  // no movement for a while.
  if (out.apogee) {
    const low = Math.min(Math.max(3, 0.02 * out.apogee.alt), 0.5 * out.apogee.alt);
    for (let i = out.apogee.index; i < to; i++) {
      if (fit.value[i] < low && Math.abs(fit.slope[i]) < 1.0) {
        out.touchdown = { t: track.t[i], index: i };
        out.events.push({ key: 'touchdown', t: track.t[i], label: 'Touchdown' });
        break;
      }
    }
  }
  // Where the flight ends for the Replay view: the final landing, else the touchdown from pressure, else the last record
  // of the flight's power-up (null when that is the end of the file). The touchdown is not taken when its records end
  // while a landing is provisional, or when a provisional landing went back to DESCENT at or after the estimate (the
  // flight went on, so the estimate was early; the run may have started before it): the rest of the descent stays in
  // view.
  const endsProvisional = isProvisional(track, to - 1);
  const wentOn = out.touchdown !== null && revoked.some((i) => track.t[i] >= out.touchdown.t);
  if (out.landed) out.flightEndT = out.landed.t;
  else if (out.touchdown && !endsProvisional && !wentOn) out.flightEndT = out.touchdown.t;
  else if (to < n) out.flightEndT = track.t[to - 1];
  for (const i of provisional) out.events.push({ key: 'landed_provisional', t: track.t[i], label: 'Landing inferred (provisional)' });
  if (iLanded >= 0) out.events.push({ key: 'landed', t: track.t[iLanded], label: 'Landing detected' });
  for (const issue of track.issues) {
    if (issue.kind === 'restart') out.events.push({ key: 'restart', t: issue.t, label: 'Restart' });
  }
  out.events.sort((a, b) => a.t - b.t);

  // headline numbers
  for (let i = 0; i < n; i++) {
    const g = out.accMag[i];
    if (Number.isNaN(g)) continue;
    if (i < to && track.state[i] === 1 && (!out.peakBoost || g > out.peakBoost.g)) out.peakBoost = { t: track.t[i], g };
    if (!out.peakAny || g > out.peakAny.g) out.peakAny = { t: track.t[i], g };
    const v = fit.slope[i];
    if (i >= flightFrom && i < to && !Number.isNaN(v) && (!out.maxSpeed || v > out.maxSpeed.v)) out.maxSpeed = { t: track.t[i], v };
  }
  // descent rate: the median vertical speed in the lower half of the descent
  if (out.apogee) {
    const rates = [];
    for (let i = out.apogee.index; i < to; i++) {
      if (track.state[i] === 3 && out.altSmooth[i] < out.apogee.alt / 2 && !Number.isNaN(fit.slope[i])) rates.push(fit.slope[i]);
    }
    if (rates.length > 20) out.descentRate = -median(rates);
  }
  return out;
}
