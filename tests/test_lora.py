"""The radio path: the receiver's line and the packet in it (ares/lora.py)."""
import json
import os
import pathlib
import struct
import unittest

from ares import lora, protocol as pr

FIXTURES = pathlib.Path(__file__).parent / "fixtures"
TEST_KEY = bytes([0x5A]) * 32          # the flight firmware's public test key: it authenticates nothing
FIELD_KEY = bytes([0x11]) * 32         # stands in for a real key, which the laptop never holds
OTHER_KEY = bytes([0x33]) * 32


def frame(key=FIELD_KEY, **fields):
    v = dict(type=1, boot=3, seq=0, state=0, lat_e7=0, lon_e7=0, gps_alt_m=0, baro_agl_m=0, sats=0, vbat_mv=0,
             flags=0, self_test=0, fix_age_s=255)
    v.update(fields)
    body = struct.pack("<BHHBiihhBHBBB", *[v[k] for k in lora.FIELDS])
    import hashlib
    import hmac
    return body + hmac.new(key, body, hashlib.sha256).digest()[:8]


def line(data, verdict="ok", rx_ms=1000, rssi_x10=-900, snr_x10=50):
    return pr.frame("L,%d,%s,%d,%d,%s" % (rx_ms, verdict, rssi_x10, snr_x10, data.hex().upper()))


class FirmwareFixture(unittest.TestCase):
    """Lines written by the flight firmware's own receiver code, and what its tracker made of them."""

    def canon(self, key, allow_test_key=False):
        tracker = lora.Tracker(key, allow_test_key=allow_test_key)
        out = []
        for text in (FIXTURES / "rx-lines.txt").read_text("ascii").splitlines():
            rx = lora.parse_line(text)
            self.assertIsNotNone(rx, text)
            packet, reason = tracker.feed(rx)
            row = [reason or "ok", str(rx["rx_ms"]), str(rx["rssi_x10"]), str(rx["snr_x10"]), str(len(rx["frame"]))]
            if packet:
                row += [str(packet[k]) for k in lora.FIELDS[1:10]]
                row += ["+".join(lora.bit_names(packet["flags"], lora.FLAG_NAMES)) or "-",
                        "+".join(lora.bit_names(packet["self_test"], lora.CHECK_NAMES)) or "-",
                        str(packet["fix_age_s"])]
            shown = tracker.shown(rx["rx_ms"])
            row.append("shown=none" if shown is None else "shown=%d,%d,%s%d" % (
                shown["lat_e7"], shown["lon_e7"], ">=" if shown["at_least"] else "", shown["age_s"]))
            out.append("|".join(row))
        return out

    def test_every_line_reads_as_the_firmware_read_it(self):
        want = (FIXTURES / "rx-lines.expect.txt").read_text("ascii").splitlines()
        self.assertEqual(len(want), 11)
        self.assertEqual(self.canon(TEST_KEY), want)          # the tag checked here again
        # the receiver's verdict trusted: these lines are made with the test key, so only with the opt-in
        self.assertEqual(self.canon(None, allow_test_key=True), want)
        refused = [row.split("|")[0] for row in self.canon(None)]
        self.assertEqual(refused[:4], ["testkey", "testkey", "tag", "testkey"])   # the forged frame stays a tag reject
        self.assertNotIn("ok", refused)                       # nothing from a test-key receiver counts

    def test_the_page_events_file_is_current(self):
        """tests/fixtures/rx-events.json is what Tracker.event makes of rx-lines.txt; the page's
        tests (tests/js/radio.test.mjs) replay that file through radio.js, so the two cannot drift.
        Run with ARES_WRITE_FIXTURES=1 to rewrite it after a deliberate change."""
        tracker = lora.Tracker(TEST_KEY)
        events = []
        for text in (FIXTURES / "rx-lines.txt").read_text("ascii").splitlines():
            rx = lora.parse_line(text)
            events.append(tracker.event(rx, *tracker.feed(rx)))
        want = json.dumps(events, indent=1) + "\n"
        path = FIXTURES / "rx-events.json"
        if os.environ.get("ARES_WRITE_FIXTURES") == "1":
            path.write_text(want, "ascii", newline="\n")
        self.assertTrue(path.exists(), "rx-events.json is missing: run with ARES_WRITE_FIXTURES=1")
        self.assertEqual(path.read_text("ascii"), want, "rx-events.json is stale: run with ARES_WRITE_FIXTURES=1")


class Rules(unittest.TestCase):
    def test_every_bit_has_a_name(self):
        self.assertEqual(lora.bit_names(0xFF, lora.CHECK_NAMES),
                         ["imu_id", "imu_1g", "baro_id", "baro_kpa", "gps", "lora", "storage_low", "battery_low"])
        self.assertEqual(lora.bit_names(0xFF, lora.FLAG_NAMES),
                         ["gps_fix", "low_batt", "self_test_done", "go", "bit4", "bit5", "bit6", "bit7"])
        self.assertEqual(lora.bit_names(0, lora.FLAG_NAMES), [])

    def test_the_battery_check_is_named_with_the_voltage(self):
        """tests/fixtures/check-names.json: [bits, vbat_mv, names]. tests/js/pad.test.mjs reads the same rows."""
        rows = json.loads((FIXTURES / "check-names.json").read_text("ascii"))
        self.assertGreaterEqual(len(rows), 6)
        for bits, vbat_mv, names in rows:
            self.assertEqual(lora.check_names(bits, vbat_mv), names, (bits, vbat_mv))

    def test_a_damaged_or_malformed_line_is_not_read(self):
        good = line(frame())
        self.assertIsNotNone(lora.parse_line(good))
        self.assertIsNone(lora.parse_line(good.replace("L,1000", "L,1001")))          # checksum
        for body in ("L,1000,ok,-900,50", "L,1000,fine,-900,50,00", "L,-1,ok,-900,50,00", "L,1000,ok,-9x,50,00",
                     "L,1000,ok,-900,50,0", "L,1000,ok,-900,50,zz", "M,1000,ok,-900,50,00",
                     "L,1000,ok,-900,50," + "00" * 65):
            self.assertIsNone(lora.parse_line(pr.frame(body)), body)

    def test_no_position_before_a_packet_carried_one(self):
        t = lora.Tracker(FIELD_KEY)
        packet, reason = t.feed(lora.parse_line(line(frame(seq=1, fix_age_s=255))))
        self.assertIsNone(reason)
        self.assertEqual(packet["seq"], 1)
        self.assertIsNone(t.shown(5000))                      # lat 0, lon 0 in the packet are not a position

    def test_a_bad_tag_shows_nothing_even_when_the_receiver_said_ok(self):
        t = lora.Tracker(FIELD_KEY)
        forged = frame(key=OTHER_KEY, seq=1, lat_e7=1234, lon_e7=5678, fix_age_s=0)
        self.assertEqual(t.feed(lora.parse_line(line(forged))), (None, "tag"))
        self.assertIsNone(t.shown(2000))
        self.assertEqual(t.rejected, {"tag": 1})
        good = frame(seq=1, lat_e7=11, lon_e7=22, fix_age_s=0)
        self.assertIsNone(t.feed(lora.parse_line(line(good)))[1])     # the forged frame did not move the counter
        self.assertEqual(t.shown(1000)["lat_e7"], 11)

    def test_a_rejected_line_changes_nothing(self):
        t = lora.Tracker()
        t.feed(lora.parse_line(line(frame(seq=5, lat_e7=11, lon_e7=22, fix_age_s=3), rx_ms=1000)))
        for verdict in ("tag", "replay", "length", "type", "radio"):
            other = frame(seq=9, lat_e7=99, lon_e7=99, fix_age_s=0)
            self.assertEqual(t.feed(lora.parse_line(line(other, verdict=verdict, rx_ms=2000))), (None, verdict))
        self.assertEqual(t.feed(lora.parse_line(line(frame(seq=5, lat_e7=77, fix_age_s=0), rx_ms=3000)))[1], "replay")
        self.assertEqual(t.feed(lora.parse_line(line(frame()[:31], rx_ms=3000)))[1], "length")
        self.assertEqual(t.feed(lora.parse_line(line(frame(type=2), rx_ms=3000)))[1], "type")
        shown = t.shown(4000)
        self.assertEqual((shown["lat_e7"], shown["lon_e7"], shown["age_s"], shown["at_least"]), (11, 22, 6, False))

    def test_an_old_fix_is_shown_with_its_age_as_a_lower_bound(self):
        t = lora.Tracker()
        t.feed(lora.parse_line(line(frame(seq=1, lat_e7=11, lon_e7=22, fix_age_s=254), rx_ms=1000)))
        shown = t.shown(11000)
        self.assertEqual((shown["age_s"], shown["at_least"]), (264, True))
        # a later packet with no position does not clear or renew the old one: it only grows older
        t.feed(lora.parse_line(line(frame(boot=4, seq=0, fix_age_s=255), rx_ms=20000)))
        self.assertEqual(t.shown(21000)["age_s"], 274)

    def test_a_receiver_restart_never_makes_a_position_look_newer(self):
        t = lora.Tracker()
        t.feed(lora.parse_line(line(frame(seq=1, lat_e7=11, lon_e7=22, fix_age_s=2), rx_ms=60000)))
        t.feed(lora.parse_line(line(frame(seq=2, fix_age_s=255), rx_ms=90000)))      # 30 s later, no new fix
        self.assertEqual((t.shown(90000)["age_s"], t.shown(90000)["at_least"]), (32, False))
        # the receiver restarts: its clock starts again, and the flight computer's counter goes on
        packet, reason = t.feed(lora.parse_line(line(frame(seq=3, fix_age_s=255), rx_ms=1500)))
        self.assertIsNone(reason)
        self.assertEqual(packet["seq"], 3)
        self.assertEqual(t.receiver_restarts, 1)
        shown = t.shown(4500)
        self.assertEqual((shown["lat_e7"], shown["age_s"], shown["at_least"]), (11, 35, True))
        # a rejected line after a restart moves the clock too, and still changes nothing else
        t = lora.Tracker()
        t.feed(lora.parse_line(line(frame(seq=1, lat_e7=11, lon_e7=22, fix_age_s=0), rx_ms=50000)))
        t.feed(lora.parse_line(line(frame(seq=9), verdict="tag", rx_ms=100)))
        self.assertEqual((t.shown(100)["age_s"], t.shown(100)["at_least"], t.counter), (0, True, 3 << 16 | 1))
        # a new fix after the restart is exact again
        t.feed(lora.parse_line(line(frame(seq=2, lat_e7=33, lon_e7=44, fix_age_s=1), rx_ms=2000)))
        self.assertEqual((t.shown(3000)["lat_e7"], t.shown(3000)["age_s"], t.shown(3000)["at_least"]), (33, 2, False))

    def test_a_test_key_frame_is_refused_whatever_the_verdict(self):
        t = lora.Tracker()
        for verdict in ("ok", "tag", "replay"):
            made = frame(key=TEST_KEY, seq=1, lat_e7=11, lon_e7=22, fix_age_s=0)
            self.assertEqual(t.feed(lora.parse_line(line(made, verdict=verdict))), (None, "testkey"))
        self.assertEqual(t.rejected, {"testkey": 3})
        self.assertIsNone(t.shown(2000))
        self.assertIsNone(t.counter)                          # it changed nothing
        self.assertIsNone(t.feed(lora.parse_line(line(frame(seq=1, lat_e7=11, lon_e7=22, fix_age_s=0))))[1])
        # only a frame whose tag verifies under the test key: a damaged one is still the receiver's to judge
        made = frame(key=TEST_KEY, seq=2)
        damaged = made[:-1] + bytes([made[-1] ^ 1])
        self.assertIsNone(t.feed(lora.parse_line(line(damaged)))[1])
        # a test that replays test-key lines opts in; a tracker given a key checks under that key only
        self.assertIsNone(lora.Tracker(allow_test_key=True).feed(lora.parse_line(line(frame(key=TEST_KEY))))[1])
        self.assertIsNone(lora.Tracker(TEST_KEY).feed(lora.parse_line(line(frame(key=TEST_KEY))))[1])

    def test_latitude_0_longitude_0_is_not_a_position(self):
        t = lora.Tracker()
        zero = frame(seq=1, lat_e7=0, lon_e7=0, fix_age_s=3)           # "a position, 3 s old", and it is 0, 0
        packet, reason = t.feed(lora.parse_line(line(zero, rx_ms=100)))
        self.assertIsNone(reason)                                      # accepted and counted
        self.assertEqual(packet["seq"], 1)
        self.assertIsNone(t.shown(100))
        self.assertEqual(t.feed(lora.parse_line(line(zero, rx_ms=200)))[1], "replay")   # and it moved the counter
        t.feed(lora.parse_line(line(frame(seq=2, lat_e7=4321, lon_e7=5, fix_age_s=2), rx_ms=300)))
        self.assertEqual(t.shown(300)["lat_e7"], 4321)            # a real position after it is shown
        t.feed(lora.parse_line(line(frame(seq=3, lat_e7=0, lon_e7=0, fix_age_s=0), rx_ms=1300)))
        shown = t.shown(1300)
        self.assertEqual((shown["lat_e7"], shown["age_s"]), (4321, 3))   # a later 0, 0 leaves it and its age
        t.feed(lora.parse_line(line(frame(seq=4, lat_e7=lora.LAT_E7_MAX + 1, lon_e7=5, fix_age_s=0), rx_ms=1400)))
        self.assertEqual(t.shown(1400)["lat_e7"], 4321)           # a latitude over 90 degrees is not shown either
        self.assertTrue(lora.position_plausible(0, 7))
        self.assertTrue(lora.position_plausible(-900000000, 1800000000))
        self.assertFalse(lora.position_plausible(0, 0))
        self.assertFalse(lora.position_plausible(5, -1800000001))
        self.assertFalse(lora.carries_position({"fix_age_s": lora.FIX_AGE_NONE, "lat_e7": 5, "lon_e7": 0}))

    def test_a_restart_of_the_flight_computer_is_accepted_and_its_old_frames_are_not(self):
        t = lora.Tracker()
        self.assertIsNone(t.feed(lora.parse_line(line(frame(boot=3, seq=40000))))[1])
        self.assertIsNone(t.feed(lora.parse_line(line(frame(boot=4, seq=0))))[1])
        self.assertEqual(t.feed(lora.parse_line(line(frame(boot=3, seq=50000))))[1], "replay")


class PageEvent(unittest.TestCase):
    """What the page gets for each line: a gap as a gap, a restart as a restart."""

    def feed(self, t, data, verdict="ok"):
        rx = lora.parse_line(line(data, verdict))
        return t.event(rx, *t.feed(rx))

    def test_gap_restart_and_reject(self):
        t = lora.Tracker()
        e = self.feed(t, frame(boot=3, seq=10, state=4, self_test=0x11, flags=0x0D, vbat_mv=3900))
        self.assertEqual((e["verdict"], e["gap"], e["restart"], e["lost"]), ("ok", 0, False, 0))
        self.assertEqual(e["packet"]["state_name"], "LANDED")
        self.assertEqual(e["packet"]["failed_checks"], ["imu_id", "gps"])
        self.assertEqual(e["packet"]["flag_names"], ["gps_fix", "self_test_done", "go"])
        self.assertIsNone(e["position"])                               # no fix in that packet: none, not 0,0
        high = lora.Tracker()
        self.assertEqual(self.feed(high, frame(self_test=0x80, vbat_mv=6258))["packet"]["failed_checks"], ["battery_high"])
        e = self.feed(t, frame(boot=3, seq=14, lat_e7=11, lon_e7=-22, fix_age_s=3))
        self.assertEqual((e["gap"], e["lost"]), (3, 3))
        self.assertEqual((e["position"]["lat_e7"], e["position"]["age_s"]), (11, 3))
        e = self.feed(t, frame(boot=3, seq=20, lat_e7=99), verdict="tag")
        self.assertEqual(e["verdict"], "tag")
        self.assertNotIn("packet", e)
        self.assertEqual(e["position"]["lat_e7"], 11)                  # the reject changed nothing
        self.assertEqual(e["rejected"], {"tag": 1})
        e = self.feed(t, frame(boot=4, seq=0))
        self.assertEqual((e["gap"], e["restart"], e["lost"]), (0, True, 3))   # no gap counted across a restart
        e = self.feed(t, frame(key=TEST_KEY, boot=4, seq=1, lat_e7=99, fix_age_s=0))
        self.assertEqual((e["verdict"], e["rejected"]["testkey"]), ("testkey", 1))
        self.assertNotIn("packet", e)
        self.assertEqual(e["position"]["lat_e7"], 11)


if __name__ == "__main__":
    unittest.main()
