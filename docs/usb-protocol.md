# USB serial protocol

Status: **proposal, version 1.** This is how a board talks to the ares-1 helper over its USB serial port: live IMU samples, and the download of a stored flight log. The reference code is `ares/protocol.py`; `ares/fakeboard.py` is a simulated board that speaks it.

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
| `F` | `index, size, crc32` | one stored file (answer to `list`) |
| `K` | `list` | end of the file list |
| `B` | `index, size, crc32` | start of a dump |
| `D` | `offset, hex` | up to 32 bytes of the file |
| `E` | `index, size` | end of one dump request |
| `X` | `code, text` | the board refused a command |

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

## Commands to the board

One command per line, ended with LF. No checksum: a damaged command gives an `X` line or no answer, and the helper asks again.

| Command | Answer |
|---|---|
| `info` | one `A` line |
| `list` | one `F` line per stored file, then `K,list` |
| `dump <index>` | `B`, then `D` lines for the whole file, then `E` |
| `dump <index> <offset> <length>` | `B`, then `D` lines for that byte range, then `E` |

Numbers in commands are decimal. The file with index 0 is the newest.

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

The helper writes the file as `flight-<date>-<time>.bin` and a decoded `.csv` beside it. It never replaces a file that exists.

## Refusals

| Code | Meaning |
|---|---|
| `unknown` | unknown command |
| `badarg` | wrong arguments |
| `nofile` | no file with that index |
| `range` | offset and length are outside the file |
| `busy` | too many requests are waiting |
| `refused` | the firmware will not run on this board |

## Open questions for the flight firmware

1. The real flight computer will keep several flights. Is "index 0 is the newest" the right order, and should `F` carry the flight number from the log header?
2. Should a dump stop the 100 Hz stream while it runs, or may both share the port as they do here?
3. Is a delete command wanted, or does the firmware keep the last flights and drop the oldest by itself?
