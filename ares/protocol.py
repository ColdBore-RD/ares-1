"""USB serial line protocol (specification: docs/usb-protocol.md).

Every line from the board is `<body>*<CRC>`: the body is ASCII, fields separated by commas,
the first field is the line type, and CRC is CRC-16/CCITT-FALSE of the body as 4 upper-case
hex digits. A line that fails the check is dropped and counted, never used.
"""
import re

from .crc import crc16, crc32

MAX_LINE = 200


def frame(body):
    """Add the checksum to a line body."""
    return "%s*%04X" % (body, crc16(body.encode("ascii")))


def parse(line):
    """Fields of a valid line, or None. Accepts str or bytes, with or without line ending."""
    if isinstance(line, bytes):
        try:
            line = line.decode("ascii")
        except UnicodeDecodeError:
            return None
    line = line.strip("\r\n")
    if len(line) < 6 or len(line) > MAX_LINE or line[-5] != "*":
        return None
    body, tail = line[:-5], line[-4:]
    try:
        if not _CRC_TEXT.fullmatch(tail) or int(tail, 16) != crc16(body.encode("ascii")):
            return None
    except (ValueError, UnicodeEncodeError):
        return None
    return body.split(",")


def parse_sample(fields):
    """An `I` line as (seq, t_us, [ax, ay, az], [gx, gy, gz], temp_raw), or None."""
    if len(fields) != 10 or fields[0] != "I":
        return None
    try:
        v = [int(x) for x in fields[1:]]
    except ValueError:
        return None
    if not (0 <= v[0] <= 0xFFFF and 0 <= v[1] <= 0xFFFFFFFF):
        return None
    if any(not -32768 <= x <= 32767 for x in v[2:]):
        return None
    return v[0], v[1], v[2:5], v[5:8], v[8]


def parse_info(fields):
    """An `A` line as {"sketch": ..., "proto": n, key: value, ...}, or None."""
    if len(fields) < 3 or fields[0] != "A":
        return None
    try:
        info = {"sketch": fields[1], "proto": int(fields[2])}
    except ValueError:
        return None
    for item in fields[3:]:
        key, sep, value = item.partition("=")
        if sep:
            info[key] = value
    return info


def parse_file(fields):
    """An `F` line as {"index", "size", "crc32", "launch", "downloaded"}, or None.

    The older form has 4 fields: then "launch" and "downloaded" are None (not known), never guessed."""
    if len(fields) not in (4, 6) or fields[0] != "F":
        return None
    if not (_DEC.fullmatch(fields[1]) and _DEC.fullmatch(fields[2]) and _CRC32_TEXT.fullmatch(fields[3])):
        return None
    out = {"index": int(fields[1]), "size": int(fields[2]), "crc32": fields[3].upper(),
           "launch": None, "downloaded": None}
    if len(fields) == 6:
        if fields[4] not in ("L", "B") or fields[5] not in ("D", "N"):
            return None
        out["launch"], out["downloaded"] = fields[4] == "L", fields[5] == "D"
    return out


# ---- the flight computer's own status lines (peregrine-1 firmware/flight/flight.ino, header comment) ----
PAD_FIELDS = ("t_ms", "state", "baro_fault", "gps_fix", "sats", "vbat_mv", "records", "dropped", "late_ticks",
              "reset_reason", "log", "file", "free_kb", "arm_ok", "max_write_ms", "max_gap_ms", "bench_s_left",
              "self_test", "go", "lora_sent", "lora_errors", "ap")
_PAD_TEXT = {"state", "log", "ap"}
_PAD_OPTIONAL = 1   # the last field(s) a line may leave out: firmware from before `ap` sends 21 values
_WORD = re.compile(r"[A-Za-z_]{1,16}")
_SIGNED = re.compile(r"-?[0-9]{1,12}")


def parse_pad(fields):
    """A `P` line (once a second) as a dict of PAD_FIELDS, or None. `self_test` is -1 while the
    boot self-test is pending, else the failed-check bits (0: every check passes). `ap` is the state
    of the board's Wi-Fi access point, a word; a line from older firmware has 21 values and then the
    dict has no `ap`."""
    count = len(fields) - 1
    if not len(PAD_FIELDS) - _PAD_OPTIONAL <= count <= len(PAD_FIELDS) or fields[0] != "P":
        return None
    out = {}
    for name, value in zip(PAD_FIELDS, fields[1:]):
        if name in _PAD_TEXT:
            if not _WORD.fullmatch(value):
                return None
            out[name] = value
        elif name == "self_test":
            if not _SIGNED.fullmatch(value) or not -1 <= int(value) <= 0xFF:
                return None
            out[name] = int(value)
        else:
            if not _DEC.fullmatch(value):
                return None
            out[name] = int(value)
    return out


def parse_self_test(fields):
    """A `Q` line (the boot self-test is done) as {"t_ms", "failed", "text"}, or None.
    `text` is "pass" or the names of the failed checks joined by "+"."""
    if len(fields) != 4 or fields[0] != "Q" or not _DEC.fullmatch(fields[1]) or not _DEC.fullmatch(fields[2]):
        return None
    if not re.fullmatch(r"[a-z0-9_+]{1,120}", fields[3]) or int(fields[2]) > 0xFF:
        return None
    return {"t_ms": int(fields[1]), "failed": int(fields[2]), "text": fields[3]}


def parse_transition(fields):
    """A `T` line (a state change) as {"from", "to", "t_ms", "agl_m"}, or None."""
    if len(fields) != 5 or fields[0] != "T" or not _WORD.fullmatch(fields[1]) or not _WORD.fullmatch(fields[2]):
        return None
    if not _DEC.fullmatch(fields[3]) or not _SIGNED.fullmatch(fields[4]):
        return None
    return {"from": fields[1], "to": fields[2], "t_ms": int(fields[3]), "agl_m": int(fields[4]) / 10}


def parse_warning(fields):
    """A `W` line as {"topic", "text"}, or None. The text may hold commas: it is the rest of the line."""
    if len(fields) < 3 or fields[0] != "W" or not _WORD.fullmatch(fields[1]):
        return None
    text = ",".join(fields[2:])
    if not text or any(ord(c) < 32 for c in text):
        return None
    return {"topic": fields[1], "text": text}


def parse_warn_notice(fields):
    """An `A,warn,<topic>,<text>` line as parse_warning gives it, or None."""
    return parse_warning(["W"] + fields[2:]) if fields[:2] == ["A", "warn"] else None


_CRC_TEXT = re.compile(r"[0-9A-F]{4}")          # exactly as the spec writes it
_HEX = re.compile(r"[0-9A-Fa-f]+")
_DEC = re.compile(r"[0-9]{1,12}")
_CRC32_TEXT = re.compile(r"[0-9A-Fa-f]{8}")
MAX_FILE = 16 * 1024 * 1024                    # a larger announced size is refused, not allocated


class DumpReceiver:
    """Collects one file from `B`, `D` and `E` lines. No input or output of its own.

    feed() takes parsed fields. After the `E` line (or a timeout decided by the caller),
    missing() lists the byte ranges to ask for again. result() returns the bytes only when
    every byte arrived and the size and CRC-32 match what the board announced."""

    def __init__(self, index, expect=None):
        self.index = index
        self.expect = expect       # (size, crc32) from the file list, or None: the file must still be that one
        self.size = None
        self.crc32 = None
        self.data = None
        self.have = None
        self.ended = False
        self.ends = 0              # `E` lines seen
        self.error = None
        self.lines = self.duplicates = self.rejected = 0

    def feed(self, fields):
        if self.error or not fields:
            return
        try:
            kind = fields[0]
            if kind == "B" and len(fields) == 4:
                if not (_DEC.fullmatch(fields[1]) and _DEC.fullmatch(fields[2]) and _CRC32_TEXT.fullmatch(fields[3])):
                    raise ValueError("not plain numbers")
                index, size, crc = int(fields[1]), int(fields[2]), int(fields[3], 16)
                if index != self.index:
                    self.rejected += 1
                elif not 0 <= size <= MAX_FILE:
                    self.error = "the board announced a file of %d bytes; the limit is %d" % (size, MAX_FILE)
                elif self.size is None and self.expect is not None and (size, crc) != self.expect:
                    self.error = ("the file at this index is not the one that was listed (the board logs again "
                                  "30 s after the last command, so its files can change): list the files again")
                elif self.size is None:
                    self.size, self.crc32 = size, crc
                    self.data, self.have = bytearray(size), bytearray(size)
                elif (size, crc) != (self.size, self.crc32):
                    self.error = "the board announced a different file on the second pass"
            elif kind == "D" and len(fields) == 3 and self.size is not None:
                if not _HEX.fullmatch(fields[1]) or not _HEX.fullmatch(fields[2]):
                    raise ValueError("not hex")       # no sign, no spaces
                offset, chunk = int(fields[1], 16), bytes.fromhex(fields[2])
                if not chunk or offset + len(chunk) > self.size:
                    self.rejected += 1
                    return
                self.lines += 1
                span = slice(offset, offset + len(chunk))
                if all(self.have[span]):
                    self.duplicates += 1
                    if bytes(self.data[span]) != chunk:
                        self.error = "two valid lines disagree at offset %d" % offset
                    return
                if any(self.have[span]) and any(
                        h and d != c for h, d, c in zip(self.have[span], self.data[span], chunk)):
                    self.error = "two valid lines disagree at offset %d" % offset
                    return
                self.data[span] = chunk
                self.have[span] = b"\x01" * len(chunk)
            elif kind == "E" and len(fields) == 3 and int(fields[1]) == self.index:
                self.ended = True
                self.ends += 1
            elif kind == "X":
                self.error = "the board refused: " + ",".join(fields[1:])
        except (ValueError, OverflowError):
            self.rejected += 1

    def missing(self, max_chunk=4096):
        """Byte ranges not yet received, as (offset, length), each at most max_chunk long."""
        if self.size is None:
            return []
        out, n = [], self.size
        i = self.have.find(b"\x00")
        while i != -1:
            end = self.have.find(b"\x01", i)        # the end of this run of missing bytes
            end = n if end == -1 else end
            while i < end:
                out.append((i, min(max_chunk, end - i)))
                i += max_chunk
            i = self.have.find(b"\x00", end)
        return out

    def result(self):
        """(bytes, None) when complete and verified, else (None, reason)."""
        if self.error:
            return None, self.error
        if self.size is None:
            return None, "the board did not answer the dump command"
        gaps = self.missing()
        if gaps:
            return None, "%d bytes missing in %d ranges" % (sum(g[1] for g in gaps), len(gaps))
        got = crc32(bytes(self.data))
        if got != self.crc32:
            return None, "file CRC-32 is %08X, the board announced %08X" % (got, self.crc32)
        return bytes(self.data), None
