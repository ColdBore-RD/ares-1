# Flight log format

Status: **version 1, in use.** The 32-byte data record is the one the Kestrel v1 flight computer logs; its layout is fixed. The other parts of this page (record types, header, GPS, boot record, CSV) began as ares-1's proposal; the flight firmware now writes exactly these records. A file written by the flight firmware's own code is kept in `tests/fixtures/firmware-sample.bin` with the CSV that the firmware's decoder makes of it, and both readers here are tested against the pair. The reference code is `ares/logformat.py` and `web/js/logformat.js`; both are tested against the same files.

## File

A log file is a sequence of 32-byte records with nothing between them. All numbers are little-endian. A file whose length is not a multiple of 32 was cut short: a reader keeps the whole records and reports the extra bytes.

Every record ends the same way:

| Bytes | Type | Field |
|---|---|---|
| 28-29 | uint16 | record type: 0 data, 1 header, 2 GPS, 3 boot, 4 time |
| 30-31 | uint16 | CRC-16 of bytes 0 to 29 |

The CRC is CRC-16/CCITT-FALSE: polynomial 0x1021, start value 0xFFFF, no bit reflection, no final XOR. The check value for the ASCII text `123456789` is 0x29B1. A record of 32 zero bytes and a record of 32 0xFF bytes (erased flash) both fail this check, so an unwritten slot is never read as data.

A reader must treat each 32-byte slot on its own:

- A slot that fails its CRC, or has an unknown type, is a **corrupt record**. Its fields are never used. The reader keeps its position so that it can show where data is missing.
- Records are in the order they were written. A reader must not sort them.

## Data record (type 0)

This is the layout the flight computer logs at 100 Hz.

| Bytes | Type | Field | Unit and meaning |
|---|---|---|---|
| 0-3 | uint32 | `t_ms` | milliseconds since power-on (restarts at 0 after a restart) |
| 4 | uint8 | `state` | 0 PAD, 1 BOOST, 2 COAST, 3 DESCENT, 4 LANDED |
| 5 | uint8 | `flags` | see below |
| 6-11 | int16 x 3 | `ax ay az` | accelerometer, raw counts |
| 12-17 | int16 x 3 | `gx gy gz` | gyro, raw counts |
| 18-21 | uint32 | `pressure_pa` | pascal; 0 means "not measured" |
| 22-23 | int16 | `temp_c_x100` | 0.01 degrees C |
| 24-25 | uint16 | `vbat_mv` | millivolt; 0 means "not measured" |
| 26-27 | uint16 | `seq` | counts data records, wraps at 65536 |
| 28-29 | uint16 | type | 0 |
| 30-31 | uint16 | CRC-16 | |

Python `struct` format: `<IBBhhhhhhIhHHHH`.

Bytes 28-29 are the field that the flight firmware's requirements call `reserved`. A data record has 0 there, so a file of data records alone is valid in both readings.

Flags:

| Bit | Name | Meaning |
|---|---|---|
| 0 | RESET | the first data record after a restart |
| 1 | GPS_FIX | the GPS had a fix when the record was written |
| 2 | LOW_BATT | the battery was below its limit, or was not measured (`vbat_mv` is 0) |
| 3 | IMU_FAULT | the IMU values of this record are not usable |
| 4 | BARO_FAULT | no new pressure reading for this record (`pressure_pa` is 0) |
| 5 | LANDED_PROVISIONAL | the state is LANDED, but the flight computer inferred it with no pressure reading (the IMU at rest) and the rocket may still be in the air; set only with state 4 |

Bits 6 and 7 are spare and 0. A reader that does not know a bit keeps it in `flags` as it is.

A LANDED with bit 5 is provisional: the flight firmware sets it while such a landing is under 180 s after the launch. Then it becomes final (the bit goes, the state stays LANDED), or a pressure reading comes back and the state goes back to DESCENT. The landing is the first LANDED record without bit 5, so a calm descent that looked like rest is not cut short. When that record ends a run of provisional LANDED records, the landing time is the start of the run; a restart or missing records end a run, since what happened in the gap is not known. A file can end while the LANDED is still provisional; it then has no landing, and the viewer's flight view runs to the end of the file.

The raw counts are in the **sensor's** axes unless the header says otherwise. The scale factors are in the header; without a header a reader uses the values of the vehicle profile (for the LSM6DSO32 at +/-32 g and 2000 dps: 976 micro-g and 70000 micro-degrees per second for one count). An int16 at +32767 or -32768 means the sensor was at the end of its range. Zeros on all six axes mean the IMU gave no data.

A sequence number that does not follow the one before it means that records are missing. A reader shows this; it does not fill the hole.

## Header (type 1)

Two or three records, written once at the start of a file. All begin with the same 8 bytes. Parts 0 and 1 are always there; part 2 (the firmware build commit) is there when the firmware was built with one, and an older file has only two.

| Bytes | Type | Field |
|---|---|---|
| 0-3 | char x 4 | magic `ARES` |
| 4 | uint8 | format version, 1 |
| 5 | uint8 | part number: 0, 1 or 2 |
| 6 | uint8 | number of parts: 2, or 3 when part 2 is present. A reader does not check it |

Part 0 (`<4sBBBBBBHHHIHBBBBBBHH`):

| Bytes | Type | Field | Meaning |
|---|---|---|---|
| 7-9 | uint8 x 3 | firmware version | major, minor, patch |
| 10-11 | uint16 | `flight_id` | counts flights on this board |
| 12-13 | uint16 | `imu_odr_hz` | IMU output data rate |
| 14-15 | uint16 | `accel_ug_per_lsb` | micro-g for one count |
| 16-19 | uint32 | `gyro_udps_per_lsb` | micro-degrees per second for one count |
| 20-21 | uint16 | `log_rate_hz` | data record rate in flight |
| 22 | uint8 | `slow_rate_hz` | data record rate on the pad and after the flight |
| 23 | uint8 | `axes_frame` | 0: counts are in sensor axes; 1: already in rocket axes |
| 24 | uint8 | `baro_osr_p` | barometer pressure oversampling |
| 25 | uint8 | `baro_iir` | barometer filter coefficient |
| 26 | uint8 | `baro_rate_hz` | barometer sample rate |
| 27 | uint8 | `source_flags` | bit 0: synthetic data; bit 1: a live recording made by the helper; 0: a flight computer's log |
| 28-31 | | type 1, CRC-16 | |

Part 1 (`<4sBBBBhhhhhhIhHHH`):

| Bytes | Type | Field | Meaning |
|---|---|---|---|
| 7 | uint8 | reserved | 0 |
| 8-13 | int16 x 3 | `accel_offset` | raw counts, sensor axes; a reader subtracts them |
| 14-19 | int16 x 3 | `gyro_offset` | raw counts, sensor axes; a reader subtracts them |
| 20-23 | uint32 | `pad_pressure_pa` | pressure on the pad; 0 if not known |
| 24-25 | int16 | `pad_temp_c_x100` | temperature on the pad |
| 26-27 | uint16 | reserved | 0 |
| 28-31 | | type 1, CRC-16 | |

Part 2 (`<4sBBBB20sHH`):

| Bytes | Type | Field | Meaning |
|---|---|---|---|
| 7 | uint8 | reserved | 0 |
| 8-27 | char x 20 | `build` | the firmware's git commit as printable ASCII with no spaces (a short hash, and `+` at the end when the tree had uncommitted changes), NUL padded; all 20 bytes are text when it is 20 characters long. All NUL means not recorded |
| 28-31 | | type 1, CRC-16 | |

A log without part 2 has no build: a viewer shows `unknown`. A part 2 with anything but printable ASCII before its first NUL is a corrupt record.

A header record with a wrong magic, an unknown version or an unknown part number is a corrupt record. A reader that finds no header still reads the file, with the scale factors of the vehicle profile and zero offsets, and says so.

`source_flags` exists so that a viewer can label made-up data. The generator in this repository sets bit 0 in every file it writes.

## GPS record (type 2)

One per fix, about once per second (`<IiiiBBHHHHHHH`).

| Bytes | Type | Field | Unit |
|---|---|---|---|
| 0-3 | uint32 | `t_ms` | as in the data record |
| 4-7 | int32 | `lat_e7` | degrees x 10^7 |
| 8-11 | int32 | `lon_e7` | degrees x 10^7 |
| 12-15 | int32 | `alt_cm` | centimetres above mean sea level; -2147483648 (0x80000000) means "not known" |
| 16 | uint8 | `sats` | satellites used |
| 17 | uint8 | `fix` | 0 none, 2 2D, 3 3D |
| 18-19 | uint16 | `hdop_x100` | |
| 20-21 | uint16 | `speed_cm_s` | ground speed |
| 22-23 | uint16 | `course_cdeg` | 0.01 degrees |
| 24-25 | uint16 | `seq` | counts GPS records |
| 26-27 | uint16 | reserved | 0 |
| 28-31 | | type 2, CRC-16 | |

A GPS record places the launch site. Treat a real log as private: every position in this repository is synthetic and lies within a few hundred metres of latitude 0, longitude 0.

## Boot record (type 3)

Written once after every start of the processor, before the first data record of that boot (`<IBBHII12xHH`).

| Bytes | Type | Field | Meaning |
|---|---|---|---|
| 0-3 | uint32 | `t_ms` | time of writing, on the new clock |
| 4 | uint8 | `reset_reason` | the value the processor reports (for the ESP32: `esp_reset_reason()`) |
| 5 | uint8 | `resumed_state` | the flight state the firmware continued in |
| 6-7 | uint16 | `boot_count` | 1 for the first boot of a flight |
| 8-11 | uint32 | `since_launch_ms` | the last saved time since launch; 0xFFFFFFFF when not in flight |
| 12-15 | uint32 | `pad_pressure_pa` | the saved pad pressure; 0 if none |
| 16-27 | | reserved | 0 |
| 28-31 | | type 3, CRC-16 | |

After a restart the millisecond clock starts again, so the time of the records after it is not known exactly. `since_launch_ms` is the value the firmware saved before it lost power; it does not include the time the processor was off. A reader puts the later records at the latest of "just after the last record before the restart" and "launch time + `since_launch_ms`", and marks every time after the restart as approximate. A reader also treats a clock that goes backward, with or without a boot record, as a restart.

A file can hold several power-ups. The viewer's numbers are those of the one with the first BOOST record: the pad pressure comes from its PAD records before that BOOST, and the landing is looked for after it, in the same power-up. A restart belongs to the flight before it when its boot record has a `since_launch_ms`, when its first state other than PAD is COAST, DESCENT or a provisional LANDED, or when it has no boot record and starts in BOOST, or in LANDED right after a provisional LANDED. Any other restart is a new power-up.

## Time record (type 4)

The GPS receiver's UTC date and time, so a log can be tied to its launch day (`<IIHBBBBBxH10xHH`). The flight computer writes one in each boot's part of a file, at the first valid RMC sentence (status A) after it starts logging; a log from a unit that never had a fix has none.

| Bytes | Type | Field | Meaning |
|---|---|---|---|
| 0-3 | uint32 | `t_ms` | time of writing, on the same clock as the data records (keeps the file in time order) |
| 4-7 | uint32 | `read_t_ms` | the clock when the receiver's sentence was read: the UTC below is the time at `read_t_ms` |
| 8-9 | uint16 | `year` | 2000 to 2099 |
| 10 | uint8 | `month` | 1 to 12 |
| 11 | uint8 | `day` | 1 to 31 |
| 12 | uint8 | `hour` | 0 to 23 |
| 13 | uint8 | `minute` | 0 to 59 |
| 14 | uint8 | `second` | 0 to 60 |
| 15 | | reserved | 0 |
| 16-17 | uint16 | `ms` | 0 to 999 |
| 18-27 | | reserved | 0 |
| 28-31 | | type 4, CRC-16 | |

A time record with a field out of its range is a corrupt record. A reader that knows UTC at `read_t_ms` may put a UTC time on every record of the same boot; after a restart it waits for that boot's own time record.

## Order of records while logging

The firmware keeps the last second of 100 Hz records in memory on the pad and writes them when it detects the launch. For the file to stay in time order, the 1 Hz pad records are written when they are one second old (when they leave that buffer), not when they are sampled. A reader does not depend on this; the generator in this repository follows it.

## What a reader must report

| Finding | How to detect it |
|---|---|
| failed check | CRC wrong, unknown type, bad header |
| restart | boot record, RESET flag after the first record, or `t_ms` going backward |
| records missing | `seq` does not follow |
| hole in time | one long step (over 15 ms) between two records inside a run of 100 Hz records, when it is over 100 ms or `seq` does not follow |
| late sample (a note, not a problem) | the same long step, up to and including 100 ms, with `seq` following and no record failing its check in it: one tick held up (a flash write); no record is missing, so the plot is not broken there |
| repeated record | same `seq` and `t_ms` as the record before |
| file cut short | length not a multiple of 32 |
| sensor at its limit | a raw count of +32767 or -32768 |
| IMU gave no data | IMU_FAULT flag, or zeros on all six axes |
| landing inferred, provisional (a note) | LANDED with LANDED_PROVISIONAL: not the landing; the landing is the first LANDED record without the flag |

None of these is repaired or filled in. The ares-1 viewer lists each one and draws each problem on the time axis.

## CSV

`python -m ares decode FILE.bin` and every download write a `.csv` next to the `.bin`. The CSV holds the same records, so the viewer shows the same flight from either file.

- Line 1 is `# ares-1 flight log csv 1`.
- Lines that begin with `#` hold `key=value`: `source`, `vehicle`, `has_header`, `truncated_bytes`, `build` (the commit from header part 2, or `unknown`), and one `header.<field>` line for every header field (a list is written with spaces between its numbers).
- Then one line of column names, then one row per record in file order. Header records give no row.

| Column | Rows | Meaning |
|---|---|---|
| `type` | all | `data`, `gps`, `boot`, `time` or `corrupt` |
| `offset` | all | byte offset of the record in the `.bin` |
| `t_ms`, `seq` | data, gps, (boot and time: `t_ms`) | as logged |
| `state`, `flags` | data | as logged (numbers) |
| `ax_raw` ... `gz_raw` | data | raw counts as logged |
| `pressure_pa`, `temp_c`, `vbat_v` | data | pascal, degrees C, volt |
| `accel_x_g` ... `gyro_z_dps` | data | rocket axes, offsets removed; for people and spreadsheets |
| `lat_deg`, `lon_deg`, `gps_alt_m`, `sats`, `fix`, `hdop`, `speed_m_s`, `course_deg` | gps | `gps_alt_m` is empty when the altitude is not known |
| `reset_reason`, `resumed_state`, `boot_count`, `since_launch_ms`, `pad_pressure_pa` | boot | |
| `utc`, `utc_read_t_ms` | time | ISO 8601 UTC with milliseconds (`2031-05-04T13:07:59.250Z`) and the clock it belongs to |

A program that reads the CSV back uses the raw columns and computes the derived ones again, so rounding in the file cannot change a result.

## Axes

Rocket axes: +Z along the rocket toward the nose, +Y out of the component side of the flight computer board, +X completes the right-handed set. How the sensor's axes map to these depends on how the sensor is mounted, so it belongs to the vehicle profile (`web/vehicles/<id>.json`, `sensor_to_rocket`), not to the file format.

## Open questions for the flight firmware

1. Settled: the flight firmware uses the `reserved` field of bytes 28-29 as the record type, as written here.
2. Should the header hold a board identity? This proposal leaves it out on purpose: a log can then be shared without naming hardware.
3. Should a live recording of the helper get its own format version instead of a `source_flags` bit?
