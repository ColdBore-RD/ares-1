"""Flight log file format: fixed 32-byte records, little-endian. Specification: docs/log-format.md.

A file is a sequence of 32-byte records. Bytes 28-29 hold the record type and bytes 30-31
a CRC-16 over bytes 0-29. The data record is the layout the flight computer logs at 100 Hz.
"""
import struct

from .crc import crc16

RECORD_SIZE = 32
MAGIC = b"ARES"
FORMAT_VERSION = 1

REC_DATA, REC_HEADER, REC_GPS, REC_BOOT, REC_TIME = 0, 1, 2, 3, 4
TYPE_NAMES = {REC_DATA: "data", REC_HEADER: "header", REC_GPS: "gps", REC_BOOT: "boot", REC_TIME: "time"}

STATES = ["PAD", "BOOST", "COAST", "DESCENT", "LANDED"]
FLAG_RESET, FLAG_GPS_FIX, FLAG_LOW_BATT, FLAG_IMU_FAULT, FLAG_BARO_FAULT = 0x01, 0x02, 0x04, 0x08, 0x10
# Bit 5: a LANDED that the flight computer inferred with no baro reading and that may still be in the air
# (provisional). The landing is the first LANDED record without it. Bits 6 and 7 are spare.
FLAG_LANDED_PROVISIONAL = 0x20
FLAG_NAMES = {FLAG_RESET: "reset", FLAG_GPS_FIX: "gps_fix", FLAG_LOW_BATT: "low_batt",
              FLAG_IMU_FAULT: "imu_fault", FLAG_BARO_FAULT: "baro_fault",
              FLAG_LANDED_PROVISIONAL: "landed_provisional"}
STATE_LANDED = 4


def landing(records):
    """The landing in a log's data records: {"t_ms", "offset", "provisional_t_ms"} for the first LANDED record
    without the provisional flag, else None. provisional_t_ms is the time of the first record of the provisional
    LANDED run right before it (the at-rest landing that became final), else None. A restart (a boot record, the
    RESET flag, t_ms going backward) or missing records (seq not following) end the run: what happened in the gap
    is not known."""
    run, last = None, None
    for r in records:
        if r.get("type") == "boot":
            run = None
        if r.get("type") != "data":
            continue
        if last is not None and (r["flags"] & FLAG_RESET or r["t_ms"] < last["t_ms"]
                                 or r["seq"] != (last["seq"] + 1) & 0xFFFF):
            run = None
        last = r
        if r["state"] != STATE_LANDED:
            run = None
        elif r["flags"] & FLAG_LANDED_PROVISIONAL:
            if run is None:
                run = r["t_ms"]
        else:
            return {"t_ms": r["t_ms"], "offset": r["offset"], "provisional_t_ms": run}
    return None

AXES_SENSOR, AXES_ROCKET = 0, 1
SOURCE_SYNTHETIC, SOURCE_LIVE = 0x01, 0x02   # header source flags; 0 = a flight computer's log
NOT_IN_FLIGHT = 0xFFFFFFFF
ALT_UNKNOWN = -0x80000000                    # GPS record alt_cm: the receiver sent no altitude

_DATA = struct.Struct("<IBBhhhhhhIhHHHH")
_HEAD0 = struct.Struct("<4sBBBBBBHHHIHBBBBBBHH")
_HEAD1 = struct.Struct("<4sBBBBhhhhhhIhHHH")
_HEAD2 = struct.Struct("<4sBBBB20sHH")
BUILD_BYTES = 20                             # header part 2: the firmware build commit, ASCII, NUL padded
_GPS = struct.Struct("<IiiiBBHHHHHHH")
_BOOT = struct.Struct("<IBBHII12xHH")
_TIME = struct.Struct("<IIHBBBBBxH10xHH")
for _s in (_DATA, _HEAD0, _HEAD1, _HEAD2, _GPS, _BOOT, _TIME):
    assert _s.size == RECORD_SIZE


def _seal(body):
    """Put the CRC into the last two bytes of a 32-byte record."""
    return body[:30] + struct.pack("<H", crc16(body[:30]))


def pack_data(t_ms, state, flags, accel, gyro, pressure_pa, temp_c_x100, vbat_mv, seq):
    return _seal(_DATA.pack(t_ms & 0xFFFFFFFF, state, flags, *accel, *gyro, pressure_pa,
                            temp_c_x100, vbat_mv, seq & 0xFFFF, REC_DATA, 0))


def pack_header(h):
    """The header records from a dict (see DEFAULT_HEADER for the keys): two, or three when the dict
    has a "build" (the firmware build commit, up to BUILD_BYTES printable ASCII characters)."""
    h = {**DEFAULT_HEADER, **h}
    fw = h["fw"]
    build = h.get("build")
    parts = 3 if build else 2
    part0 = _HEAD0.pack(MAGIC, FORMAT_VERSION, 0, parts, fw[0], fw[1], fw[2], h["flight_id"],
                        h["imu_odr_hz"], h["accel_ug_per_lsb"], h["gyro_udps_per_lsb"],
                        h["log_rate_hz"], h["slow_rate_hz"], h["axes_frame"], h["baro_osr_p"],
                        h["baro_iir"], h["baro_rate_hz"], h["source_flags"], REC_HEADER, 0)
    part1 = _HEAD1.pack(MAGIC, FORMAT_VERSION, 1, parts, 0, *h["accel_offset"], *h["gyro_offset"],
                        h["pad_pressure_pa"], h["pad_temp_c_x100"], 0, REC_HEADER, 0)
    out = _seal(part0) + _seal(part1)
    if build:
        text = build.encode("ascii")
        if len(text) > BUILD_BYTES or not all(0x21 <= c <= 0x7E for c in text):
            raise ValueError("build must be 1 to %d printable ASCII characters, no spaces" % BUILD_BYTES)
        out += _seal(_HEAD2.pack(MAGIC, FORMAT_VERSION, 2, parts, 0, text, REC_HEADER, 0))
    return out


DEFAULT_HEADER = {
    "fw": (0, 0, 0), "flight_id": 0, "imu_odr_hz": 104, "accel_ug_per_lsb": 976,
    "gyro_udps_per_lsb": 70000, "log_rate_hz": 100, "slow_rate_hz": 1, "axes_frame": AXES_SENSOR,
    "baro_osr_p": 16, "baro_iir": 16, "baro_rate_hz": 50, "accel_offset": (0, 0, 0),
    "gyro_offset": (0, 0, 0), "pad_pressure_pa": 0, "pad_temp_c_x100": 0, "source_flags": 0,
}


def pack_gps(t_ms, lat_e7, lon_e7, alt_cm, sats, fix, hdop_x100, speed_cm_s, course_cdeg, seq):
    return _seal(_GPS.pack(t_ms & 0xFFFFFFFF, lat_e7, lon_e7, alt_cm, sats, fix, hdop_x100,
                           speed_cm_s, course_cdeg, seq & 0xFFFF, 0, REC_GPS, 0))


def pack_boot(t_ms, reset_reason, resumed_state, boot_count, since_launch_ms=NOT_IN_FLIGHT,
              pad_pressure_pa=0):
    return _seal(_BOOT.pack(t_ms & 0xFFFFFFFF, reset_reason, resumed_state, boot_count,
                            since_launch_ms, pad_pressure_pa, REC_BOOT, 0))


def pack_time(t_ms, read_t_ms, year, month, day, hour, minute, second, ms=0):
    """The UTC time record (type 4): the GPS receiver's date and time at read_t_ms."""
    return _seal(_TIME.pack(t_ms & 0xFFFFFFFF, read_t_ms & 0xFFFFFFFF, year, month, day, hour, minute,
                            second, ms, REC_TIME, 0))


def utc_text(r):
    """A time record's UTC as ISO 8601 with milliseconds, for example 2031-05-04T13:07:59.250Z."""
    return "%04d-%02d-%02dT%02d:%02d:%02d.%03dZ" % (r["year"], r["month"], r["day"], r["hour"],
                                                     r["minute"], r["second"], r["ms"])


def first_utc_date(log):
    """The UTC date (YYYY-MM-DD) of the first time record in a decoded log, or None."""
    for r in log["records"]:
        if r["type"] == "time":
            return utc_text(r)[:10]
    return None


def _time_ok(f):
    year, month, day, hour, minute, second, ms = f[2:9]
    return (2000 <= year <= 2099 and 1 <= month <= 12 and 1 <= day <= 31 and hour <= 23 and minute <= 59
            and second <= 60 and ms <= 999)


def unpack(rec, offset=0):
    """One 32-byte record as a dict. A record that fails its CRC, or has an unknown type or a
    bad header, comes back as {"type": "corrupt"}: its fields are never used."""
    if crc16(rec[:30]) != struct.unpack_from("<H", rec, 30)[0]:
        return {"type": "corrupt", "offset": offset, "why": "crc"}
    kind = struct.unpack_from("<H", rec, 28)[0]
    if kind == REC_DATA:
        f = _DATA.unpack(rec)
        return {"type": "data", "offset": offset, "t_ms": f[0], "state": f[1], "flags": f[2],
                "accel": f[3:6], "gyro": f[6:9], "pressure_pa": f[9], "temp_c_x100": f[10],
                "vbat_mv": f[11], "seq": f[12]}
    if kind == REC_GPS:
        f = _GPS.unpack(rec)
        return {"type": "gps", "offset": offset, "t_ms": f[0], "lat_e7": f[1], "lon_e7": f[2],
                "alt_cm": f[3], "sats": f[4], "fix": f[5], "hdop_x100": f[6], "speed_cm_s": f[7],
                "course_cdeg": f[8], "seq": f[9]}
    if kind == REC_BOOT:
        f = _BOOT.unpack(rec)
        return {"type": "boot", "offset": offset, "t_ms": f[0], "reset_reason": f[1],
                "resumed_state": f[2], "boot_count": f[3], "since_launch_ms": f[4],
                "pad_pressure_pa": f[5]}
    if kind == REC_TIME:
        f = _TIME.unpack(rec)
        if not _time_ok(f):
            return {"type": "corrupt", "offset": offset, "why": "time out of range"}
        return {"type": "time", "offset": offset, "t_ms": f[0], "read_t_ms": f[1], "year": f[2],
                "month": f[3], "day": f[4], "hour": f[5], "minute": f[6], "second": f[7], "ms": f[8]}
    if kind == REC_HEADER:
        if rec[:4] != MAGIC:
            return {"type": "corrupt", "offset": offset, "why": "magic"}
        version, part = rec[4], rec[5]
        if version != FORMAT_VERSION:
            return {"type": "corrupt", "offset": offset, "why": "version %d" % version}
        if part == 0:
            f = _HEAD0.unpack(rec)
            return {"type": "header", "offset": offset, "part": 0, "format_version": f[1],
                    "fw": (f[4], f[5], f[6]), "flight_id": f[7], "imu_odr_hz": f[8],
                    "accel_ug_per_lsb": f[9], "gyro_udps_per_lsb": f[10], "log_rate_hz": f[11],
                    "slow_rate_hz": f[12], "axes_frame": f[13], "baro_osr_p": f[14],
                    "baro_iir": f[15], "baro_rate_hz": f[16], "source_flags": f[17]}
        if part == 1:
            f = _HEAD1.unpack(rec)
            return {"type": "header", "offset": offset, "part": 1, "accel_offset": f[5:8],
                    "gyro_offset": f[8:11], "pad_pressure_pa": f[11], "pad_temp_c_x100": f[12]}
        if part == 2:
            f = _HEAD2.unpack(rec)
            text = f[5].split(b"\x00", 1)[0]
            if not all(0x21 <= c <= 0x7E for c in text):
                return {"type": "corrupt", "offset": offset, "why": "build text"}
            # an empty commit means "not recorded": the key stays out of the header
            return {"type": "header", "offset": offset, "part": 2, **({"build": text.decode("ascii")} if text else {})}
        return {"type": "corrupt", "offset": offset, "why": "header part %d" % part}
    return {"type": "corrupt", "offset": offset, "why": "type %d" % kind}


def decode(data):
    """Decode a whole file. Returns {"header": dict, "records": [...], "truncated": n}.

    Every 32-byte slot gives one record, in file order. A slot that fails its check stays in
    the list as a corrupt record, so a reader can show where data is missing.
    "truncated" is the number of bytes left over after the last whole record."""
    records, header = [], {}
    whole = len(data) - len(data) % RECORD_SIZE
    for offset in range(0, whole, RECORD_SIZE):
        rec = unpack(data[offset:offset + RECORD_SIZE], offset)
        records.append(rec)
        if rec["type"] == "header":
            header.update({k: v for k, v in rec.items() if k not in ("type", "offset", "part")})
    return {"header": header, "records": records, "truncated": len(data) - whole}
