"""The radio path: the line a ground receiver sends to the laptop, and the packet in it.

A ground receiver prints one line for every frame it received from the flight computer:

    L,<rx_ms>,<verdict>,<rssi_x10>,<snr_x10>,<frame hex>*<CRC>

with the checksum of the USB protocol (docs/usb-protocol.md). The frame is the 32 bytes as
received: 24 bytes of values and an 8-byte tag (HMAC-SHA256 under a key that the flight
computer and the receiver share, first 8 bytes). `verdict` is the receiver's decision: "ok",
or why it rejected the frame ("length", "type", "tag", "replay", "radio").

Rules of this module (the same as the receiver's):
- Values and a position are taken only from a frame with verdict "ok" that is 32 bytes of
  type 1 and whose counter (boot, seq) is greater than the last accepted one. The laptop
  holds no key and trusts the receiver's verdict (Tracker(None)).
- The one exception: a frame whose tag verifies under the public test key (TEST_KEY) is
  rejected as "testkey", whatever verdict the line carries. A receiver built with that key
  says "ok" to a rocket built the same way, and that key must never fly.
- A frame that fails changes nothing: not the shown position, not the counter.
- A position is shown only when a packet carries one: fix_age_s is not 255 and the position
  is plausible (not latitude 0, longitude 0, and inside the globe; carries_position). Such a
  packet is still accepted and counted; the position shown before it stays. Nothing is
  filled in: before the first one, there is no position.
- `rx_ms` is the receiver's own clock, from its power-on. When it goes backwards the receiver
  restarted: the time between its last line and its restart is not known, so the shown
  position keeps the age it had at that last line, as a lower bound ("at least"). A restart
  is seen only this way: the line carries no restart count.
"""
import hashlib
import hmac
import struct

from . import protocol as pr

PACKET_SIZE = 32
BODY_SIZE = 24
TYPE_FLIGHT = 1
FIX_AGE_NONE = 255        # no position since the flight computer started
FIX_AGE_MAX = 254         # 254 s or more

_BODY = struct.Struct("<BHHBiihhBHBBB")
FIELDS = ("type", "boot", "seq", "state", "lat_e7", "lon_e7", "gps_alt_m", "baro_agl_m", "sats",
          "vbat_mv", "flags", "self_test", "fix_age_s")

FLAG_NAMES = {0x01: "gps_fix", 0x02: "low_batt", 0x04: "self_test_done", 0x08: "go"}
CHECK_NAMES = {0x01: "imu_id", 0x02: "imu_1g", 0x04: "baro_id", 0x08: "baro_kpa", 0x10: "gps",
               0x20: "lora", 0x40: "storage_low", 0x80: "battery_low"}
CHECK_BATTERY = 0x80
BATTERY_MAX_MV = 4300     # no single-cell pack reads above this: the voltage sense wiring is at fault
VERDICTS = ("ok", "length", "type", "tag", "replay", "radio")   # what a receiver may send
TEST_KEY = bytes([0x5A]) * 32   # the flight firmware's public test key: it authenticates nothing
LAT_E7_MAX = 900000000
LON_E7_MAX = 1800000000
STATE_NAMES = {0: "PAD", 1: "BOOST", 2: "COAST", 3: "DESCENT", 4: "LANDED"}   # flight::State


def bit_names(value, names):
    """Names of the set bits, lowest first. A bit with no name is "bit<n>", never dropped."""
    return [names.get(1 << i, "bit%d" % i) for i in range(8) if value & (1 << i)]


def check_names(bits, vbat_mv):
    """Names of the failed self-test checks. The battery bit is set below the floor and for an impossibly high
    reading, so its name needs the voltage: "battery_high" above BATTERY_MAX_MV, else "battery_low".
    web/js/pad.js has the same rule; tests/fixtures/check-names.json keeps the two equal."""
    high = bits & CHECK_BATTERY and vbat_mv > BATTERY_MAX_MV
    return bit_names(bits, {**CHECK_NAMES, CHECK_BATTERY: "battery_high"} if high else CHECK_NAMES)


def parse_line(line):
    """An `L` line as {"rx_ms", "verdict", "rssi_dbm", "snr_db", "frame"}, or None."""
    return parse_fields(pr.parse(line))


def parse_fields(fields):
    """The same from the fields of a line whose checksum was already checked."""
    if fields is None or len(fields) != 6 or fields[0] != "L":
        return None
    _l, rx_ms, verdict, rssi, snr, hexed = fields
    if not pr._DEC.fullmatch(rx_ms) or verdict not in VERDICTS:
        return None
    try:
        rssi_x10, snr_x10 = _int(rssi), _int(snr)
        frame = bytes.fromhex(hexed) if hexed else b""
    except ValueError:
        return None
    if (hexed and not pr._HEX.fullmatch(hexed)) or len(frame) > 64:
        return None
    return {"rx_ms": int(rx_ms), "verdict": verdict, "rssi_dbm": rssi_x10 / 10, "snr_db": snr_x10 / 10,
            "rssi_x10": rssi_x10, "snr_x10": snr_x10, "frame": frame}


def _int(text):
    body = text[1:] if text.startswith("-") else text
    if not pr._DEC.fullmatch(body):
        raise ValueError(text)
    return int(text)


def decode(frame):
    """The raw fields of a 32-byte flight packet, or None for another length or type.
    This does not check the tag: see tag_ok and Tracker."""
    if len(frame) != PACKET_SIZE or frame[0] != TYPE_FLIGHT:
        return None
    return dict(zip(FIELDS, _BODY.unpack_from(frame)))


def position_plausible(lat_e7, lon_e7):
    """A position a GPS can give: not latitude 0, longitude 0 (what an unwritten or zeroed value
    reads as) and inside the globe."""
    return (not (lat_e7 == 0 and lon_e7 == 0) and -LAT_E7_MAX <= lat_e7 <= LAT_E7_MAX
            and -LON_E7_MAX <= lon_e7 <= LON_E7_MAX)


def carries_position(packet):
    """The packet carries a position that may be shown: it says it has one (a fix age) and the
    position is plausible."""
    return packet["fix_age_s"] != FIX_AGE_NONE and position_plausible(packet["lat_e7"], packet["lon_e7"])


def tag_ok(frame, key):
    """Whether the last 8 bytes are the tag of the first 24 under this key.

    The laptop holds no key, so this has one use outside the tests: spotting a frame made with
    the public test key (Tracker.feed). The tests also use it to check tags themselves."""
    if len(frame) != PACKET_SIZE:
        return False
    want = hmac.new(bytes(key), frame[:BODY_SIZE], hashlib.sha256).digest()[:PACKET_SIZE - BODY_SIZE]
    return hmac.compare_digest(want, frame[BODY_SIZE:])


def _test_key_frame(frame):
    """A flight packet whose tag verifies under the public test key."""
    return len(frame) == PACKET_SIZE and frame[0] == TYPE_FLIGHT and tag_ok(frame, TEST_KEY)


class Tracker:
    """Which packets count, and the one position that may be shown."""

    def __init__(self, key=None, allow_test_key=False):
        # key: None (the laptop: trust the receiver's verdict, refuse test-key frames), or 32 bytes
        # (a test: check every tag under this key and nothing else). allow_test_key: with no key,
        # take test-key frames like any other (a test that replays lines made with that key).
        self.key = key
        self.allow_test_key = allow_test_key
        self.counter = None
        self.position = None           # {"lat_e7", "lon_e7", "age_at_rx_s", "rx_ms", "at_least"} or None
        self.rejected = {}             # reason -> count
        self.last_rx_ms = None         # the receiver's clock at the last line of any verdict
        self.receiver_restarts = 0
        self.lost = 0                  # packets missing between accepted ones of the same boot (gaps in seq)
        self.gap = 0                   # packets missing just before the last accepted one
        self.restart = False           # the last accepted packet began a new boot of the flight computer

    def _clock(self, rx_ms):
        """Every line carries the receiver's clock. A value below the last one: the receiver restarted."""
        if self.last_rx_ms is not None and rx_ms < self.last_rx_ms:
            self.receiver_restarts += 1
            p = self.position
            if p is not None:
                p["age_at_rx_s"] += max(0, self.last_rx_ms - p["rx_ms"]) // 1000
                p["rx_ms"] = rx_ms
                p["at_least"] = True
        self.last_rx_ms = rx_ms

    def feed(self, rx):
        """Take one parsed line. Returns (packet, None) when it counts, else (None, reason)."""
        self._clock(rx["rx_ms"])
        reason = None
        packet = None
        if self.key is None and not self.allow_test_key and _test_key_frame(rx["frame"]):
            reason = "testkey"
        elif rx["verdict"] != "ok":
            reason = rx["verdict"]
        else:
            packet = decode(rx["frame"])
            if packet is None:
                reason = "length" if len(rx["frame"]) != PACKET_SIZE else "type"
            elif self.key is not None and not tag_ok(rx["frame"], self.key):
                reason = "tag"
            elif self.counter is not None and (packet["boot"] << 16 | packet["seq"]) <= self.counter:
                reason = "replay"
        if reason:
            self.rejected[reason] = self.rejected.get(reason, 0) + 1
            return None, reason
        prev = self.counter
        self.gap, self.restart = 0, False
        if prev is not None and packet["boot"] != prev >> 16:
            self.restart = True        # a new boot starts its own seq: no gap is counted across it
        elif prev is not None:
            self.gap = packet["seq"] - (prev & 0xFFFF) - 1
            self.lost += self.gap
        self.counter = packet["boot"] << 16 | packet["seq"]
        if carries_position(packet):
            self.position = {"lat_e7": packet["lat_e7"], "lon_e7": packet["lon_e7"],
                             "age_at_rx_s": packet["fix_age_s"], "rx_ms": rx["rx_ms"],
                             "at_least": packet["fix_age_s"] >= FIX_AGE_MAX}
        return packet, None

    def event(self, rx, packet, reason):
        """What the page gets for one line: the verdict, the signal, and (for a packet that counts)
        its values with names, the gap before it, a restart, and the position that may be shown."""
        out = {"rx_ms": rx["rx_ms"], "verdict": "ok" if packet else reason, "rssi_dbm": rx["rssi_dbm"],
               "snr_db": rx["snr_db"], "rejected": dict(self.rejected), "lost": self.lost,
               "receiver_restarts": self.receiver_restarts, "position": self.shown(rx["rx_ms"])}
        if packet:
            out["packet"] = {**packet, "state_name": STATE_NAMES.get(packet["state"], "state%d" % packet["state"]),
                             "flag_names": bit_names(packet["flags"], FLAG_NAMES),
                             "failed_checks": check_names(packet["self_test"], packet["vbat_mv"])}
            out["gap"], out["restart"] = self.gap, self.restart
        return out

    def shown(self, now_ms):
        """The position that may be shown at receiver time now_ms, with its age, or None.
        "at_least" is true when the age is a lower bound (the packet said 254 s or more, or the
        receiver restarted since)."""
        p = self.position
        if p is None:
            return None
        waited = max(0, now_ms - p["rx_ms"])
        return {"lat_e7": p["lat_e7"], "lon_e7": p["lon_e7"], "age_s": p["age_at_rx_s"] + waited // 1000,
                "at_least": p["at_least"]}
