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


if __name__ == "__main__":
    unittest.main()
