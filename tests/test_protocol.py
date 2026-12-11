import random
import unittest

from ares import protocol as pr
from ares.crc import crc32


def dump_lines(data, index=0, chunk=32, start=0, length=None):
    """What a board sends for `dump <index> [<start> <length>]`."""
    end = len(data) if length is None else start + length
    yield pr.frame("B,%d,%d,%08X" % (index, len(data), crc32(data)))
    for off in range(start, end, chunk):
        yield pr.frame("D,%08X,%s" % (off, data[off:min(off + chunk, end)].hex().upper()))
    yield pr.frame("E,%d,%d" % (index, len(data)))


def receive(lines, index=0):
    rx = pr.DumpReceiver(index)
    for line in lines:
        rx.feed(pr.parse(line))
    return rx


DATA = bytes(random.Random(5).randrange(256) for _ in range(32 * 40 + 7))


class Framing(unittest.TestCase):
    def test_frame_and_parse(self):
        line = pr.frame("I,1,2000,1,2,3,4,5,6,7")
        self.assertEqual(pr.parse(line + "\r\n"), ["I", "1", "2000", "1", "2", "3", "4", "5", "6", "7"])
        self.assertEqual(pr.parse(line.encode()), pr.parse(line))

    def test_damage_is_rejected(self):
        line = pr.frame("I,1,2000,1,2,3,4,5,6,7")
        for i in range(len(line)):
            bad = line[:i] + ("0" if line[i] != "0" else "1") + line[i + 1:]
            self.assertIsNone(pr.parse(bad), bad)
        self.assertIsNone(pr.parse(line[:-1]))
        self.assertIsNone(pr.parse(line.lower()))
        self.assertIsNone(pr.parse(""))
        self.assertIsNone(pr.parse(b"\xff\xfe boot noise"))
        self.assertIsNone(pr.parse("x" * 500))

    def test_sample(self):
        ok = pr.parse(pr.frame("I,65535,4294967295,-32768,2,3,4,5,32767,-12"))
        self.assertEqual(pr.parse_sample(ok), (65535, 4294967295, [-32768, 2, 3], [4, 5, 32767], -12))
        for body in ("I,1,2,3", "I,1,2,a,2,3,4,5,6,7", "I,70000,2,1,2,3,4,5,6,7",
                     "I,1,2,40000,2,3,4,5,6,7", "S,1,2,1,2,3,4,5,6,7"):
            self.assertIsNone(pr.parse_sample(pr.parse(pr.frame(body))), body)

    def test_info(self):
        info = pr.parse_info(pr.parse(pr.frame("A,imu_stream,1,odr=104,frame=sensor")))
        self.assertEqual(info, {"sketch": "imu_stream", "proto": 1, "odr": "104", "frame": "sensor"})


class Dump(unittest.TestCase):
    def test_clean_transfer_is_byte_identical(self):
        rx = receive(dump_lines(DATA))
        self.assertTrue(rx.ended)
        self.assertEqual(rx.result(), (DATA, None))

    def test_corrupted_lines_leave_gaps_that_a_second_pass_fills(self):
        lines = list(dump_lines(DATA))
        lines[3] = lines[3][:12] + ("0" if lines[3][12] != "0" else "1") + lines[3][13:]
        lines[10] = lines[10][:-1]
        rx = receive(lines)
        self.assertEqual(rx.result()[0], None)
        self.assertEqual(rx.missing(), [(64, 32), (288, 32)])
        for off, length in rx.missing():
            for line in dump_lines(DATA, start=off, length=length):
                rx.feed(pr.parse(line))
        self.assertEqual(rx.result(), (DATA, None))

    def test_truncated_transfer(self):
        lines = list(dump_lines(DATA))[:20]
        rx = receive(lines)
        self.assertFalse(rx.ended)
        data, why = rx.result()
        self.assertIsNone(data)
        self.assertIn("missing", why)
        self.assertEqual(rx.missing(max_chunk=10000), [(19 * 32, len(DATA) - 19 * 32)])

    def test_duplicated_lines_are_harmless(self):
        lines = list(dump_lines(DATA))
        rx = receive(lines[:8] + lines[4:8] + lines[8:])
        self.assertEqual(rx.duplicates, 4)
        self.assertEqual(rx.result(), (DATA, None))

    def test_two_valid_lines_that_disagree_stop_the_transfer(self):
        lines = list(dump_lines(DATA))
        liar = pr.frame("D,%08X,%s" % (64, "00" * 32))
        rx = receive(lines[:6] + [liar] + lines[6:])
        self.assertIn("disagree", rx.result()[1])

    def test_wrong_crc32_wrong_size_and_out_of_range(self):
        lines = list(dump_lines(DATA))
        lines[0] = pr.frame("B,0,%d,%08X" % (len(DATA), crc32(DATA) ^ 1))
        self.assertIn("CRC-32", receive(lines).result()[1])
        rx = receive(dump_lines(DATA))
        rx.feed(pr.parse(pr.frame("D,%08X,AABB" % (len(DATA) - 1))))
        self.assertEqual(rx.rejected, 1)
        self.assertEqual(rx.result(), (DATA, None))

    def test_no_answer_and_refusal_and_other_file(self):
        self.assertIn("did not answer", pr.DumpReceiver(0).result()[1])
        rx = receive([pr.frame("X,nofile,no such file")])
        self.assertIn("refused", rx.result()[1])
        rx = receive(dump_lines(DATA, index=3), index=0)
        self.assertIn("did not answer", rx.result()[1])

    def test_noise_between_lines(self):
        lines = []
        for line in dump_lines(DATA):
            lines += [line, "boot: some debug text", ""]
        rx = pr.DumpReceiver(0)
        for line in lines:
            rx.feed(pr.parse(line))
        self.assertEqual(rx.result(), (DATA, None))


class FileList(unittest.TestCase):
    def test_a_file_line_with_marks(self):
        self.assertEqual(pr.parse_file(["F", "2", "3815", "0a1B2c3D", "L", "N"]),
                         {"index": 2, "size": 3815, "crc32": "0A1B2C3D", "launch": True, "downloaded": False})
        self.assertEqual(pr.parse_file(["F", "0", "64", "00000000", "B", "D"])["downloaded"], True)

    def test_the_older_line_leaves_the_marks_unknown(self):
        f = pr.parse_file(["F", "0", "64", "00000000"])
        self.assertIsNone(f["launch"])
        self.assertIsNone(f["downloaded"])

    def test_anything_else_is_not_a_file(self):
        for bad in (["F", "0", "64"], ["F", "0", "64", "00000000", "L"], ["F", "0", "64", "00000000", "X", "N"],
                    ["F", "0", "64", "00000000", "L", "Y"], ["F", "-1", "64", "00000000"],
                    ["F", "0", "0x40", "00000000"], ["F", "0", "64", "1234"], ["B", "0", "64", "00000000"]):
            self.assertIsNone(pr.parse_file(bad), bad)

    def test_a_dump_of_another_file_than_the_listed_one_is_an_error(self):
        rx = pr.DumpReceiver(0, expect=(64, 0x11111111))
        rx.feed(["B", "0", "64", "22222222"])
        self.assertIn("list the files again", rx.result()[1])


class Strictness(unittest.TestCase):
    """Lines from the port are untrusted input."""

    def test_checksum_text_is_exactly_four_upper_case_hex_digits(self):
        self.assertEqual(pr.crc16(b"Y,7"), 0x09FC)
        self.assertEqual(pr.parse("Y,7*09FC"), ["Y", "7"])
        for tail in ("9_FC", " 9FC", "+9FC", "09fc"):
            self.assertIsNone(pr.parse("Y,7*" + tail), tail)

    def test_an_absurd_file_size_is_an_error_not_an_allocation(self):
        for size in (pr.MAX_FILE + 1, 10 ** 12, 10 ** 30, -1):
            rx = pr.DumpReceiver(0)
            rx.feed(["B", "0", str(size), "00000000"])
            self.assertIsNone(rx.data, size)
            self.assertTrue(rx.error or rx.rejected, size)
            self.assertIsNone(rx.result()[0])

    def test_the_announce_line_takes_plain_numbers_only(self):
        for fields in (["B", "0", "1_0", "00000000"], ["B", "0", "8", "0x000000"], ["B", "0", " +8", "00000000"],
                       ["B", "0", "٥", "00000000"], ["B", "+0", "8", "00000000"]):
            rx = pr.DumpReceiver(0)
            rx.feed(fields)
            self.assertEqual((rx.size, rx.rejected), (None, 1), fields)

    def test_offsets_and_data_are_plain_hex(self):
        rx = pr.DumpReceiver(0)
        rx.feed(["B", "0", "8", "%08X" % crc32(bytes(8))])
        for fields in (["D", "-0", "00"], ["D", "+0", "00"], ["D", "0", "00 00"], ["D", " 0", "00"], ["D", "0", "0"]):
            rx.feed(fields)
        self.assertEqual((rx.lines, rx.rejected, rx.error), (0, 5, None))

    def test_missing_ranges_match_a_plain_scan(self):
        rnd = random.Random(7)
        for _ in range(50):
            size = rnd.randrange(0, 300)
            rx = pr.DumpReceiver(0)
            rx.feed(["B", "0", str(size), "00000000"])
            for i in range(size):
                if rnd.random() < 0.6:
                    rx.have[i] = 1
            chunk = rnd.choice((1, 7, 32, 4096))
            want, i = [], 0
            while i < size:
                if rx.have[i]:
                    i += 1
                    continue
                j = i
                while j < size and not rx.have[j] and j - i < chunk:
                    j += 1
                want.append((i, j - i))
                i = j
            self.assertEqual(rx.missing(chunk), want)


class FlightComputerStatusLines(unittest.TestCase):
    """The flight sketch's P, Q, T and W lines (peregrine-1 firmware/flight/flight.ino)."""
    P = "P,61000,PAD,0,1,9,4012,6100,0,3,1,download,3,5480,1,12,15,0,%s,1,57,0,on"

    def test_p_line_fields(self):
        p = pr.parse_pad((self.P % "16").split(","))
        self.assertEqual((p["t_ms"], p["state"], p["log"], p["file"], p["free_kb"], p["arm_ok"]),
                         (61000, "PAD", "download", 3, 5480, 1))
        self.assertEqual((p["self_test"], p["go"], p["lora_sent"], p["gps_fix"], p["sats"]), (16, 1, 57, 1, 9))
        self.assertEqual(pr.parse_pad((self.P % "-1").split(","))["self_test"], -1)   # pending
        self.assertEqual(p["ap"], "on")
        self.assertEqual(len(pr.PAD_FIELDS), 22)

    def test_p_line_of_older_firmware_has_no_access_point_state(self):
        old = (self.P % "16").split(",")[:-1]                  # 21 values
        p = pr.parse_pad(old)
        self.assertIsNotNone(p)
        self.assertNotIn("ap", p)
        self.assertEqual((p["lora_sent"], p["lora_errors"], p["go"]), (57, 0, 1))

    def test_every_access_point_state_is_a_word_the_parser_takes(self):
        for word in ("on", "notready", "flight", "closed", "battery", "brownout", "nopass"):
            line = (self.P % "0").split(",")[:-1] + [word]
            self.assertEqual(pr.parse_pad(line)["ap"], word)

    def test_p_line_refuses_what_it_cannot_read(self):
        good = (self.P % "0").split(",")
        self.assertIsNotNone(pr.parse_pad(good))
        for bad in (good[:-2], good + ["0"], good + ["on"], good[:-1] + ["0"], good[:-1] + ["on!"], good[:-1] + [""],
                    ["Q"] + good[1:], good[:2] + ["PAD!"] + good[3:],
                    good[:5] + ["-1"] + good[6:], good[:18] + ["-2"] + good[19:], good[:18] + ["256"] + good[19:],
                    good[:13] + ["5e3"] + good[14:]):
            self.assertIsNone(pr.parse_pad(bad), bad)

    def test_q_t_and_w_lines(self):
        self.assertEqual(pr.parse_self_test(["Q", "2000", "17", "imu_id+gps"]),
                         {"t_ms": 2000, "failed": 17, "text": "imu_id+gps"})
        self.assertEqual(pr.parse_self_test(["Q", "2000", "0", "pass"])["text"], "pass")
        self.assertIsNone(pr.parse_self_test(["Q", "2000", "0", "pass", "x"]))
        self.assertIsNone(pr.parse_self_test(["Q", "2000", "300", "pass"]))
        self.assertEqual(pr.parse_transition(["T", "PAD", "BOOST", "61230", "-3"]),
                         {"from": "PAD", "to": "BOOST", "t_ms": 61230, "agl_m": -0.3})
        self.assertIsNone(pr.parse_transition(["T", "PAD", "BOOST", "61230"]))
        # the warning text holds a comma: it is the rest of the line, not cut at the comma
        w = pr.parse_warning("W,storage,1 file(s) kept; download them, or logging stops".split(","))
        self.assertEqual(w, {"topic": "storage", "text": "1 file(s) kept; download them, or logging stops"})
        self.assertIsNone(pr.parse_warning(["W", "storage"]))
        self.assertIsNone(pr.parse_warning(["W", "storage", "bell\x07"]))


if __name__ == "__main__":
    unittest.main()
