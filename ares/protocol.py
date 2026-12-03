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

    def __init__(self, index):
        self.index = index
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
