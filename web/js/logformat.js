// Flight log decoder: fixed 32-byte records, little-endian. Specification: docs/log-format.md.
// The same decoder exists in Python (ares/logformat.py); both follow the specification.
import { crc16 } from './crc.js';

export const RECORD_SIZE = 32;
export const FORMAT_VERSION = 1;
export const REC_DATA = 0, REC_HEADER = 1, REC_GPS = 2, REC_BOOT = 3;
export const STATES = ['PAD', 'BOOST', 'COAST', 'DESCENT', 'LANDED'];
export const FLAG_RESET = 0x01, FLAG_GPS_FIX = 0x02, FLAG_LOW_BATT = 0x04, FLAG_IMU_FAULT = 0x08;
export const AXES_SENSOR = 0, AXES_ROCKET = 1;
export const NOT_IN_FLIGHT = 0xffffffff;
export const SOURCE_SYNTHETIC = 0x01, SOURCE_LIVE = 0x02; // header source flags; 0 = a flight computer's log

export const DEFAULT_HEADER = Object.freeze({
  fw: [0, 0, 0], flight_id: 0, imu_odr_hz: 104, accel_ug_per_lsb: 976, gyro_udps_per_lsb: 70000,
  log_rate_hz: 100, slow_rate_hz: 1, axes_frame: AXES_SENSOR, baro_osr_p: 16, baro_iir: 16,
  baro_rate_hz: 50, accel_offset: [0, 0, 0], gyro_offset: [0, 0, 0], pad_pressure_pa: 0,
  pad_temp_c_x100: 0, source_flags: 0,
});

/** One 32-byte record. A record that fails its check is {type: 'corrupt'}: its fields are never used. */
export function unpack(bytes, view, o) {
  if (crc16(bytes, o, o + 30) !== view.getUint16(o + 30, true)) return { type: 'corrupt', offset: o, why: 'crc' };
  const kind = view.getUint16(o + 28, true);
  const i16 = (k) => view.getInt16(o + k, true);
  if (kind === REC_DATA) {
    return {
      type: 'data', offset: o, t_ms: view.getUint32(o, true), state: bytes[o + 4], flags: bytes[o + 5],
      accel: [i16(6), i16(8), i16(10)], gyro: [i16(12), i16(14), i16(16)],
      pressure_pa: view.getUint32(o + 18, true), temp_c_x100: i16(22),
      vbat_mv: view.getUint16(o + 24, true), seq: view.getUint16(o + 26, true),
    };
  }
  if (kind === REC_GPS) {
    return {
      type: 'gps', offset: o, t_ms: view.getUint32(o, true), lat_e7: view.getInt32(o + 4, true),
      lon_e7: view.getInt32(o + 8, true), alt_cm: view.getInt32(o + 12, true), sats: bytes[o + 16],
      fix: bytes[o + 17], hdop_x100: view.getUint16(o + 18, true), speed_cm_s: view.getUint16(o + 20, true),
      course_cdeg: view.getUint16(o + 22, true), seq: view.getUint16(o + 24, true),
    };
  }
  if (kind === REC_BOOT) {
    return {
      type: 'boot', offset: o, t_ms: view.getUint32(o, true), reset_reason: bytes[o + 4],
      resumed_state: bytes[o + 5], boot_count: view.getUint16(o + 6, true),
      since_launch_ms: view.getUint32(o + 8, true), pad_pressure_pa: view.getUint32(o + 12, true),
    };
  }
  if (kind === REC_HEADER) {
    if (String.fromCharCode(bytes[o], bytes[o + 1], bytes[o + 2], bytes[o + 3]) !== 'ARES') {
      return { type: 'corrupt', offset: o, why: 'magic' };
    }
    if (bytes[o + 4] !== FORMAT_VERSION) return { type: 'corrupt', offset: o, why: 'version ' + bytes[o + 4] };
    const part = bytes[o + 5];
    if (part === 0) {
      return {
        type: 'header', offset: o, part, format_version: bytes[o + 4],
        fw: [bytes[o + 7], bytes[o + 8], bytes[o + 9]], flight_id: view.getUint16(o + 10, true),
        imu_odr_hz: view.getUint16(o + 12, true), accel_ug_per_lsb: view.getUint16(o + 14, true),
        gyro_udps_per_lsb: view.getUint32(o + 16, true), log_rate_hz: view.getUint16(o + 20, true),
        slow_rate_hz: bytes[o + 22], axes_frame: bytes[o + 23], baro_osr_p: bytes[o + 24],
        baro_iir: bytes[o + 25], baro_rate_hz: bytes[o + 26], source_flags: bytes[o + 27],
      };
    }
    if (part === 1) {
      return {
        type: 'header', offset: o, part, accel_offset: [i16(8), i16(10), i16(12)],
        gyro_offset: [i16(14), i16(16), i16(18)], pad_pressure_pa: view.getUint32(o + 20, true),
        pad_temp_c_x100: i16(24),
      };
    }
    return { type: 'corrupt', offset: o, why: 'header part ' + part };
  }
  return { type: 'corrupt', offset: o, why: 'type ' + kind };
}

/**
 * Decode a whole file (ArrayBuffer or Uint8Array).
 * Returns {header, records, truncated}: every 32-byte slot gives one record, in file order.
 */
export function decodeLog(input) {
  const bytes = input instanceof Uint8Array ? input : new Uint8Array(input);
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const whole = bytes.length - (bytes.length % RECORD_SIZE);
  const records = [];
  const header = {};
  for (let o = 0; o < whole; o += RECORD_SIZE) {
    const rec = unpack(bytes, view, o);
    records.push(rec);
    if (rec.type === 'header') {
      for (const [k, v] of Object.entries(rec)) if (!['type', 'offset', 'part'].includes(k)) header[k] = v;
    }
  }
  return { header, records, truncated: bytes.length - whole, format: 'bin' };
}
