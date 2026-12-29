# USB serial protocol

Status: **version 1, in use.** The flight firmware speaks it as written here, with the lines and commands marked "flight firmware" below. This is how a board talks to the ares-1 helper over its USB serial port: live IMU samples, and the download of a stored flight log. The reference code is `ares/protocol.py`; `ares/fakeboard.py` is a simulated board that speaks it.

The port runs at 115200 baud, 8 data bits, no parity. The helper opens it with DTR and RTS low, because on a board with a native USB port those lines can reset the chip.

## Lines from the board

Every line is

```
<body>*<CRC>
```

followed by CR LF or LF. The body is ASCII; its fields are separated by commas and the first field is the line type. `<CRC>` is the CRC-16/CCITT-FALSE of the body (polynomial 0x1021, start 0xFFFF; check value 0x29B1 for `123456789`), written as 4 upper-case hex digits. A line is at most 200 characters.

The helper drops a line whose checksum is wrong and counts it. It never uses a part of a damaged line. Anything that is not a line of this form (boot messages, debug text) is ignored.

A board must never wait for the host. If a line does not fit in the transmit buffer, the board drops the whole line and counts it.

| Type | Fields | Meaning |
|---|---|---|
| `I` | `seq, t_us, ax, ay, az, gx, gy, gz, temp` | one IMU sample |
| `S` | `uptime_ms, imu, reinits, read_errors, dropped` | status, once per second |
| `A` | `sketch, proto, key=value ...` | answer to `info` |
| `F` | `index, size, crc32` or `index, size, crc32, launch, downloaded` | one stored file (answer to `list`) |
| `K` | `list` | end of the file list |
| `B` | `index, size, crc32` | start of a dump |
| `D` | `offset, hex` | up to 32 bytes of the file |
| `E` | `index, size` | end of one dump request |
| `X` | `code, text` | the board refused a command |

A firmware may send other line types of its own. The flight firmware (not published) sends `P`, `Q`, `T` and `W`, which the helper reads and shows in the Live view (below), and `C` (the restart snapshot was cleared), which it checks like every line and does not use.

### Flight computer status lines: `P`, `Q`, `T`, `W`

```
P,61000,PAD,0,1,9,4012,6100,0,3,1,logging,3,5480,1,12,15,0,0,1,57,0*0000
Q,2000,16,gps*0000
T,PAD,BOOST,61230,12*0000
W,storage,1 undownloaded launch file(s) kept; download them, or logging stops when flash fills*0000
```

- `P`, once a second: `t_ms, state, baro (0 ok, 1 fault), gps_fix (0/1), sats, vbat_mv, records, dropped_by_storage, late_ticks, reset_reason, log, file, free_kb, arm (1: room for a flight), longest_flash_write_ms, longest_tick_gap_ms, bench_s_left, self_test, go (0/1), lora_sent, lora_errors, ap`. `state` is the flight state (`PAD`, `BOOST`, `COAST`, `DESCENT`, `LANDED`); `log` is the log state (for example `logging`, `download`: stopped while a host reads the files, `full`: no room left). `self_test` is -1 while the boot self-test is pending, else its failed-check bits now (0: all pass): 0x01 `imu_id`, 0x02 `imu_1g`, 0x04 `baro_id`, 0x08 `baro_kpa`, 0x10 `gps`, 0x20 `lora`, 0x40 `storage_low`, 0x80 `battery_low`, or `battery_high` when `vbat_mv` is above 4300: no single-cell pack reads that, so the voltage sense wiring is at fault (the same byte as in the LoRa packet). `ap` is the state of the board's Wi-Fi access point for the log download, a word of letters: `on`, or why it is off (`notready`, `flight`, `closed`, `battery`, `brownout`, `nopass`). Firmware from before this field sends 21 values; the helper reads both, and the `pad` event then has no `ap`. A line with fewer than 21 or more than 22 values is a bad line.
- `Q`, once when the boot self-test is done: `t_ms, failed-check bits, pass` or the names of the failed checks joined by `+`.
- `T`, at each state change: `from, to, t_ms, agl_dm` (height above the pad in decimetres).
- `W`: `topic, text`. The text may hold commas: it is the rest of the line.

The helper passes each line to the page as a `pad` event. The Live view shows the flight state, the log state (`download` and `full` as warnings), the free flash, the arm check, the self-test with the failed checks by name, and the last warning; the access point state stands under the log state when the line has it. A value is shown only while `P` lines arrive: 3 s without one and every value is marked stale, not kept. A line of these types that cannot be read is counted as a bad line and shows nothing.

### `L`: a ground receiver's frame

A ground receiver (its firmware is not published) prints `L,<rx_ms>,<verdict>,<rssi_x10>,<snr_x10>,<frame hex>` for every LoRa frame it received (`ares/lora.py` holds the rules). The helper holds a receiver open like any board on the allowlist and passes each line to the page as a `radio` event. The receiver also prints plain text lines that start with `GND `, its status among them: the helper takes from them only that this board is a receiver, so one that has heard no frame yet is not shown as a board without samples. `<verdict>` is `ok`, or why the receiver rejected the frame: `length`, `type`, `tag`, `replay` or `radio`.

The laptop holds no LoRa key, so it cannot tell an authentic frame from a forged one: it trusts the receiver's verdict, and the trust boundary is the receiver. The one frame it refuses itself is one whose tag verifies under the public test key (32 bytes of `0x5A`, which authenticates nothing): it is counted under the reason `testkey` and never shown as authentic, whatever verdict the line carries, because a receiver built with that key says `ok` to a rocket built the same way.

The Radio panel shows, from frames that count only, seq and packets lost, the flight state, the self-test (`pending` until the packet says it is done) with the failed checks by name, the battery, RSSI and SNR, and the last position with its age (`>=` for 254 s or more), and "none" before the first position. A position is shown only from a packet that carries one: a fix age other than 255, and not latitude 0, longitude 0 or outside the globe; such a packet still counts, and the position shown before it stays. A rejected frame shows as a reject with its reason and changes nothing else; a gap in `seq` shows as a gap and a new `boot` as a restart. After 7 s without a frame that counts, the state, self-test, battery and signal cells turn grey and say "stale: no packet for N s" in place of their notes, so an old go is not shown. The helper serves 127.0.0.1 only: on launch day the phone talks to the rocket, and the laptop is for later.

### `I`: IMU sample

```
I,4711,123456789,-12,1015,34,5,-3,2,-256*1A2B
```

- `seq`: 0 to 65535, plus one for every sample the board read. A step that is not +1 tells the helper that samples were lost.
- `t_us`: the board's microsecond clock when the sample was ready (32 bits, wraps after about 71 minutes). The helper measures the sample rate with this clock, not with its own.
- `ax ay az`, `gx gy gz`: raw int16 counts in the **sensor's** axes. The helper applies the scale factors and the axis mapping of the vehicle profile.
- `temp`: the sensor's raw temperature count.

(The checksum in the examples on this page is not real.)

### `S`: status

`imu` is 0 (running), 1 (no sensor answers) or 2 (the sensor answers but is not usable; the board is setting it up again). `reinits` counts how often the board had to set the sensor up again, `read_errors` counts failed reads, `dropped` counts lines the board could not send.

### `A`: information

```
A,imu_stream,1,odr=104,afs=32,gfs=2000,frame=sensor,files=0*0000
```

`sketch` names the firmware, `proto` is the protocol version (1). Keys in use: `odr` (Hz), `afs` (accelerometer full scale, g), `gfs` (gyro full scale, degrees per second), `frame` (`sensor` or `rocket`), `files` (stored logs), `synthetic=1` (the board serves made-up data).

An `A` line whose second field is a word and not a firmware name with a version is a notice, not an answer to `info`: `A,ack,<index>,ok` (below), and on the flight firmware `A,log,resumed,<idle|launch>`, `A,warn,...` and `A,bench,...`. The helper does not take these as information about the board. It passes `A,warn,<topic>,<text>` to the page like a `W` line, so the Live view shows it as the last warning.

### `F`: one stored file

```
F,0,3815,7D0239B9,L,N*0000
```

`size` is in bytes, `crc32` is the CRC-32 of the whole file as 8 hex digits. The flight firmware adds two marks: `L` (the file holds a launch) or `B` (it does not: a bench or pad file), and `D` (a host confirmed the download with `ack`) or `N` (not yet). A board that keeps no marks sends the first three values only; the helper then shows the marks as not known and does not guess them.

## Commands to the board

One command per line, ended with LF. No checksum: a damaged command gives an `X` line or no answer, and the helper asks again.

| Command | Answer |
|---|---|
| `info` | one `A` line |
| `list` | one `F` line per stored file, then `K,list` |
| `dump <index>` | `B`, then `D` lines for the whole file, then `E` |
| `dump <index> <offset> <length>` | `B`, then `D` lines for that byte range, then `E` |
| `ack <index> <crc32>` | `A,ack,<index>,ok`, or an `X` line (flight firmware) |

Numbers in commands are decimal; the CRC-32 of `ack` is 8 hex digits. The file with index 0 is the newest.

A line that fails its checksum is dropped, so a single answer to `list` could lack a file. The helper shows a list only when it is proven whole: the indexes run 0, 1, 2 and so on without a hole, and their number equals `files=` of an `info` answer asked right after the list (a firmware without `files=` is asked for the list twice, and both answers must be equal). Otherwise it asks again, up to four times in all, and then shows no list.

The helper sends `list`, `dump` and `ack` only when the user asks for a list or a download, never on its own: the flight firmware stops writing its log at the first of these commands, so that the files do not change while they are read. It starts the log again by itself 30 seconds after the last command or dump line (`A,log,resumed,idle`), or at once when it detects a launch (`A,log,resumed,launch`), and it refuses the three commands in flight (`X,busy`). A file that was acknowledged is not changed afterwards: when the log starts again on the ground it goes on in a new file, so the indexes of an earlier list move by one. The helper refuses a download when the file at that index is not the one it listed, and asks for a new list.

## Download

```
host:   dump 0
board:  B,0,42144,7D0239B9*....
board:  D,00000000,41524553010002000100...*....
board:  D,00000020,...*....
        ...
board:  E,0,42144*....
```

- `B` gives the size of the file in bytes and its CRC-32 (the one used by zip and PNG; check value 0xCBF43926 for `123456789`), as 8 hex digits.
- `D` gives the byte offset as 8 hex digits and up to 32 bytes as upper-case hex.
- The helper puts every valid `D` line at its offset. After `E`, or when the board has been quiet for one second, it asks again for every range it does not have (`dump <index> <offset> <length>`, many requests in one pass). It stops after three passes that bring nothing new.
- The helper refuses a file that is announced as larger than 16 MiB, and it takes offsets and data only as plain hex digits (no sign, no spaces).
- The download is good only when every byte has arrived **and** the CRC-32 of the whole file equals the one in the `B` line. Otherwise nothing is saved.
- Two valid lines that disagree about the same bytes, or a second `B` line with another size or CRC, end the download with an error.

- When the user chose the file from a list, the helper also compares the size and CRC-32 of the `B` line with the listed ones. If they differ (the board restarted or logged again, so the index now means another file), nothing is saved and the helper asks for a new list.

The helper writes the file as `<date>_<vehicle>_f<flight_id>_<crc32>.bin` and a decoded `.csv` beside it: the date is the GPS UTC date of the log's first time record (no date part without one, as the board has no clock), `flight_id` is from the header (`fx` without one), and the CRC-32 (8 hex digits) lets a later check prove the file unchanged. It never replaces a file that exists: the same bytes under that name are kept as they are, other bytes get `-2`, `-3` and so on.

## Confirming a download

```
host:   ack 0 7D0239B9
board:  A,ack,0,ok*....
```

After the two files are written, and only then, the helper sends `ack` with the index and the CRC-32 it verified. The flight firmware compares that CRC with its own for the file and marks the file as downloaded; a file with a launch that has no such mark is never cleared to make room. `dump` alone never sets the mark. The helper sends `ack` again when no answer comes (three times in all; the board's answer to a repeated `ack` is the same). It reports the answer: marked, refused (with the board's reason; a firmware without `ack` answers `X,unknown`), or no answer. A refused or missing `ack` leaves the saved files valid: only the board's mark is missing.

## Refusals

| Code | Meaning |
|---|---|
| `unknown` | unknown command |
| `badarg` | wrong arguments |
| `nofile` | no file with that index |
| `range` | offset and length are outside the file |
| `busy` | too many requests are waiting; on the flight firmware also: not in flight or in a bench run |
| `crc` | `ack`: the CRC is not this file's, so it is not marked |
| `flags` | `ack`: the mark could not be stored |
| `refused` | the firmware will not run on this board |

## Questions that were open, and how the flight firmware answered them

1. Several flights: index 0 is the newest. `F` does not carry the flight number; it is in the header record of the file (`flight_id`).
2. A dump and the live lines share the port. The flight firmware does not write its log during a download (see "Commands to the board").
3. There is no delete command. The firmware keeps the last launches by itself and never clears a launch that was not confirmed with `ack`.
