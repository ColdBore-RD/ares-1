// Reads the decoded-log CSV (docs/log-format.md, "CSV") back into the same record objects
// that the binary decoder gives. Only the raw columns are read: derived columns are
// computed again, so a .bin and its .csv give the same flight.
import { NOT_IN_FLIGHT, ALT_UNKNOWN } from './logformat.js';

const LIST_KEYS = new Set(['fw', 'accel_offset', 'gyro_offset']);

export function parseCsv(text) {
  const header = {};
  const records = [];
  let truncated = 0;
  let columns = null;
  let ok = false;
  for (const raw of text.split(/\r?\n/)) {
    const line = raw.trim();
    if (!line) continue;
    if (line.startsWith('#')) {
      const body = line.slice(1).trim();
      if (body.startsWith('ares-1 flight log csv')) ok = true;
      const eq = body.indexOf('=');
      if (eq < 0) continue;
      const key = body.slice(0, eq).trim();
      const value = body.slice(eq + 1).trim();
      if (key === 'truncated_bytes') truncated = Number(value) || 0;
      if (key === 'build' && value && value !== 'unknown') header.build = value;
      if (key.startsWith('header.')) {
        const name = key.slice(7);
        header[name] = LIST_KEYS.has(name) ? value.split(/\s+/).map(Number) : Number(value);
      }
      continue;
    }
    const cells = line.split(',');
    if (!columns) {
      columns = cells;
      continue;
    }
    const get = (name) => cells[columns.indexOf(name)];
    const int = (name) => parseInt(get(name), 10);
    const type = get('type');
    const offset = int('offset');
    if (type === 'data') {
      records.push({
        type, offset, t_ms: int('t_ms'), state: int('state'), flags: int('flags'),
        accel: [int('ax_raw'), int('ay_raw'), int('az_raw')], gyro: [int('gx_raw'), int('gy_raw'), int('gz_raw')],
        pressure_pa: int('pressure_pa'), temp_c_x100: Math.round(parseFloat(get('temp_c')) * 100),
        vbat_mv: Math.round(parseFloat(get('vbat_v')) * 1000), seq: int('seq'),
      });
    } else if (type === 'gps') {
      records.push({
        type, offset, t_ms: int('t_ms'), lat_e7: Math.round(parseFloat(get('lat_deg')) * 1e7),
        lon_e7: Math.round(parseFloat(get('lon_deg')) * 1e7),
        alt_cm: get('gps_alt_m') === '' ? ALT_UNKNOWN : Math.round(parseFloat(get('gps_alt_m')) * 100),
        sats: int('sats'), fix: int('fix'), hdop_x100: Math.round(parseFloat(get('hdop')) * 100),
        speed_cm_s: Math.round(parseFloat(get('speed_m_s')) * 100),
        course_cdeg: Math.round(parseFloat(get('course_deg')) * 100), seq: int('seq'),
      });
    } else if (type === 'boot') {
      const since = Number(get('since_launch_ms'));
      records.push({
        type, offset, t_ms: int('t_ms'), reset_reason: int('reset_reason'), resumed_state: int('resumed_state'),
        boot_count: int('boot_count'), since_launch_ms: Number.isFinite(since) ? since : NOT_IN_FLIGHT,
        pad_pressure_pa: int('pad_pressure_pa'),
      });
    } else if (type === 'time') {
      const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})\.(\d{3})Z$/.exec(get('utc') || '');
      if (m) {
        const [year, month, day, hour, minute, second, ms] = m.slice(1).map(Number);
        records.push({ type, offset, t_ms: int('t_ms'), read_t_ms: int('utc_read_t_ms'), year, month, day, hour, minute,
          second, ms });
      } else {
        records.push({ type: 'corrupt', offset, why: 'time' });
      }
    } else if (type === 'corrupt') {
      records.push({ type, offset, why: 'crc' });
    }
  }
  if (!ok || !columns) throw new Error('This is not an ares-1 flight log CSV (the first line must say so).');
  return { header, records, truncated, format: 'csv' };
}
