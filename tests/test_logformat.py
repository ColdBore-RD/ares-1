import json
import pathlib
import struct
import unittest

from ares import csvio, logformat as lf, vehicle
from ares.crc import crc16, crc32


def col_of(name):
    return csvio.COLUMNS.index(name)


def sample_file():
    out = bytearray(lf.pack_header({"fw": (1, 2, 3), "flight_id": 7, "gyro_offset": (6, -4, 2),
                                    "source_flags": lf.SOURCE_SYNTHETIC,
                                    "pad_pressure_pa": 99200, "pad_temp_c_x100": 2412}))
    for i in range(5):
        out += lf.pack_data(1000 + 10 * i, 1, lf.FLAG_GPS_FIX, (100 + i, -200, 1024),
                            (-3, 4, 32767), 99000 - i, 2400, 4011, i)
    out += lf.pack_gps(1040, 12, -34, 12345, 9, 1, 110, 250, 9000, 0)
    out += lf.pack_boot(180, 1, 3, 2, 9000, 99200)
    out += lf.pack_time(1050, 1010, 2031, 5, 4, 13, 7, 59, 250)
    return bytes(out)


class Crc(unittest.TestCase):
    def test_check_values(self):
        self.assertEqual(crc16(b"123456789"), 0x29B1)
        self.assertEqual(crc32(b"123456789"), 0xCBF43926)

    def test_shared_vectors(self):
        """The same file is read by tests/js/shared.test.mjs, so crc.py and crc.js agree."""
        path = pathlib.Path(__file__).parent / "fixtures" / "crc-vectors.json"
        vectors = json.loads(path.read_text("ascii"))["vectors"]
        self.assertGreaterEqual(len(vectors), 5)
        for v in vectors:
            data = bytes.fromhex(v["hex"])
            self.assertEqual(crc16(data), v["crc16"], v["hex"])
            self.assertEqual(crc32(data), v["crc32"], v["hex"])

    def test_erased_and_zero_records_fail(self):
        # an all-zero record (dead sensor bus, zeroed memory) and erased flash are never valid
        for fill in (b"\x00", b"\xff"):
            self.assertEqual(lf.unpack(fill * 32)["type"], "corrupt")


class RoundTrip(unittest.TestCase):
    def test_every_record_type(self):
        log = lf.decode(sample_file())
        kinds = [r["type"] for r in log["records"]]
        self.assertEqual(kinds, ["header", "header"] + ["data"] * 5 + ["gps", "boot", "time"])
        self.assertEqual(log["truncated"], 0)
        h = log["header"]
        self.assertEqual((h["fw"], h["flight_id"], h["gyro_offset"]), ((1, 2, 3), 7, (6, -4, 2)))
        self.assertEqual((h["accel_ug_per_lsb"], h["gyro_udps_per_lsb"]), (976, 70000))
        self.assertEqual(h["source_flags"], lf.SOURCE_SYNTHETIC)
        d = log["records"][4]
        self.assertEqual((d["t_ms"], d["state"], d["flags"], d["seq"]), (1020, 1, 2, 2))
        self.assertEqual((d["accel"], d["gyro"]), ((102, -200, 1024), (-3, 4, 32767)))
        self.assertEqual((d["pressure_pa"], d["temp_c_x100"], d["vbat_mv"]), (98998, 2400, 4011))
        g = log["records"][7]
        self.assertEqual((g["lat_e7"], g["lon_e7"], g["alt_cm"], g["sats"]), (12, -34, 12345, 9))
        b = log["records"][8]
        self.assertEqual((b["reset_reason"], b["resumed_state"], b["boot_count"],
                          b["since_launch_ms"]), (1, 3, 2, 9000))
        u = log["records"][9]
        self.assertEqual((u["t_ms"], u["read_t_ms"]), (1050, 1010))
        self.assertEqual(lf.utc_text(u), "2031-05-04T13:07:59.250Z")
        self.assertEqual(lf.first_utc_date(log), "2031-05-04")
        self.assertIsNone(lf.first_utc_date(lf.decode(sample_file()[:64])))

    def test_time_record_is_the_decided_layout(self):
        # uint32 t_ms, uint32 read_t_ms, uint16 year, uint8 month, day, hour, minute, second, pad,
        # uint16 ms, 10 reserved, uint16 type 4, uint16 crc
        rec = lf.pack_time(7, 5, 2030, 12, 31, 23, 59, 60, 999)
        self.assertEqual(len(rec), 32)
        f = struct.unpack("<IIHBBBBBBH10sHH", rec)
        self.assertEqual(f[:10], (7, 5, 2030, 12, 31, 23, 59, 60, 0, 999))
        self.assertEqual((f[10], f[11]), (bytes(10), 4))

    def test_time_out_of_range_is_corrupt(self):
        for fields in ((1999, 1, 1, 0, 0, 0, 0), (2031, 13, 1, 0, 0, 0, 0), (2031, 1, 0, 0, 0, 0, 0),
                       (2031, 1, 1, 24, 0, 0, 0), (2031, 1, 1, 0, 60, 0, 0), (2031, 1, 1, 0, 0, 61, 0),
                       (2031, 1, 1, 0, 0, 0, 1000)):
            r = lf.unpack(lf.pack_time(0, 0, *fields))
            self.assertEqual((r["type"], r.get("why")), ("corrupt", "time out of range"), fields)

    def test_data_record_is_the_decided_layout(self):
        # uint32 t_ms, uint8 state, uint8 flags, int16 x6, uint32 pressure, int16 temp,
        # uint16 vbat, uint16 seq, uint16 (type, 0 for data), uint16 crc: 32 bytes
        rec = lf.pack_data(0x01020304, 2, 5, (1, 2, 3), (4, 5, 6), 101325, -150, 3700, 0xBEEF)
        self.assertEqual(len(rec), 32)
        f = struct.unpack("<IBB6hIhHHHH", rec)
        self.assertEqual(f[:12], (0x01020304, 2, 5, 1, 2, 3, 4, 5, 6, 101325, -150, 3700))
        self.assertEqual(f[12:14], (0xBEEF, 0))
        self.assertEqual(f[14], crc16(rec[:30]))


class Damage(unittest.TestCase):
    def test_one_flipped_bit_spoils_only_its_record(self):
        data = bytearray(sample_file())
        data[2 * 32 + 9] ^= 0x10
        kinds = [r["type"] for r in lf.decode(bytes(data))["records"]]
        self.assertEqual(kinds, ["header", "header", "corrupt"] + ["data"] * 4 + ["gps", "boot", "time"])

    def test_every_single_bit_flip_in_a_record_is_caught(self):
        rec = lf.pack_data(123456, 2, 0, (1, 2, 3), (4, 5, 6), 99000, 2400, 4000, 77)
        for bit in range(32 * 8):
            bad = bytearray(rec)
            bad[bit // 8] ^= 1 << (bit % 8)
            self.assertEqual(lf.unpack(bytes(bad))["type"], "corrupt", "bit %d" % bit)

    def test_truncated_file(self):
        data = sample_file()
        log = lf.decode(data[:-11])
        self.assertEqual(log["truncated"], 21)
        self.assertEqual(len(log["records"]), len(data) // 32 - 1)
        self.assertEqual(lf.decode(b"")["records"], [])

    def test_unknown_type_and_bad_header(self):
        rec = bytearray(lf.pack_data(0, 0, 0, (0, 0, 1), (0, 0, 0), 1, 0, 0, 0))
        rec[28] = 9
        rec[30:] = struct.pack("<H", crc16(bytes(rec[:30])))
        self.assertEqual(lf.unpack(bytes(rec))["why"], "type 9")
        head = bytearray(lf.pack_header({})[:32])
        head[0:4] = b"NOPE"
        head[30:] = struct.pack("<H", crc16(bytes(head[:30])))
        self.assertEqual(lf.unpack(bytes(head))["why"], "magic")

    def test_duplicated_record_is_kept_in_file_order(self):
        # the decoder reports what the file holds; the track builder marks the duplicate
        data = sample_file()
        dup = data[:3 * 32] + data[2 * 32:3 * 32] + data[3 * 32:]
        seqs = [r["seq"] for r in lf.decode(dup)["records"] if r["type"] == "data"]
        self.assertEqual(seqs, [0, 0, 1, 2, 3, 4])


class Csv(unittest.TestCase):
    def test_rows_and_axes(self):
        text = csvio.to_csv(lf.decode(sample_file()), vehicle.load(), "sample.bin")
        lines = text.splitlines()
        meta = [x for x in lines if x.startswith("#")]
        self.assertIn("# header.fw=1 2 3", meta)
        self.assertIn("# header.gyro_offset=6 -4 2", meta)
        rows = [x.split(",") for x in lines if not x.startswith("#")]
        self.assertEqual(rows[0], csvio.COLUMNS)
        self.assertTrue(all(len(r) == len(csvio.COLUMNS) for r in rows))
        self.assertEqual([r[0] for r in rows[1:]], ["data"] * 5 + ["gps", "boot", "time"])
        self.assertEqual(rows[-1][col_of("utc")], "2031-05-04T13:07:59.250Z")
        self.assertEqual(rows[-1][col_of("utc_read_t_ms")], "1010")
        col = {name: i for i, name in enumerate(csvio.COLUMNS)}
        first = rows[1]
        # raw stays in the sensor frame; the g columns are rocket axes: x = -sensor x,
        # y = sensor z, z = sensor y
        self.assertEqual((first[col["ax_raw"]], first[col["ay_raw"]], first[col["az_raw"]]),
                         ("100", "-200", "1024"))
        self.assertAlmostEqual(float(first[col["accel_x_g"]]), -100 * 0.000976, places=3)
        self.assertAlmostEqual(float(first[col["accel_y_g"]]), 1024 * 0.000976, places=3)
        self.assertAlmostEqual(float(first[col["accel_z_g"]]), -200 * 0.000976, places=3)
        # gyro offset (6, -4, 2) is removed before the mapping: sensor (-9, 8, 32765)
        self.assertAlmostEqual(float(first[col["gyro_x_dps"]]), 9 * 0.07, places=3)
        self.assertAlmostEqual(float(first[col["gyro_z_dps"]]), 8 * 0.07, places=3)

    def test_corrupt_row(self):
        data = bytearray(sample_file())
        data[3 * 32] ^= 1
        rows = [x.split(",") for x in csvio.to_csv(lf.decode(bytes(data)), vehicle.load()).splitlines()
                if not x.startswith("#")]
        self.assertEqual(rows[2][:2], ["corrupt", "96"])


class FirmwareSample(unittest.TestCase):
    """A log written by the flight firmware's own record packers (a copy of its decoder sample;
    every value in it is synthetic). The .csv beside it is what the firmware's own decoder writes."""

    def setUp(self):
        base = pathlib.Path(__file__).parent / "fixtures"
        self.log = lf.decode((base / "firmware-sample.bin").read_bytes())
        self.csv = (base / "firmware-sample.csv").read_text(encoding="utf-8")

    def test_csv_equals_the_firmware_decoder(self):
        text = csvio.to_csv(self.log, vehicle.load(), "sample.bin")
        self.assertEqual(text.splitlines(), self.csv.splitlines())

    def test_record_kinds(self):
        kinds = [r["type"] for r in self.log["records"]]
        self.assertEqual([kinds.count(k) for k in ("header", "boot", "data", "gps", "time", "corrupt")],
                         [3, 2, 112, 2, 1, 1])
        self.assertEqual(self.log["truncated"], 7)
        self.assertEqual(self.log["header"]["build"], "a1b2c3d+")

    def test_altitude_not_known_is_empty(self):
        gps = [r for r in self.log["records"] if r["type"] == "gps"]
        self.assertEqual((gps[0]["lat_e7"], gps[0]["lon_e7"], gps[0]["alt_cm"]), (12345, -67890, 15025))
        self.assertEqual(gps[1]["alt_cm"], lf.ALT_UNKNOWN)
        rows = [x.split(",") for x in self.csv.splitlines() if x.startswith("gps,")]
        col = csvio.COLUMNS.index("gps_alt_m")
        self.assertEqual([r[col] for r in rows], ["150.25", ""])

    def test_baro_fault_flag(self):
        hit = [r for r in self.log["records"] if r["type"] == "data" and r["flags"] & lf.FLAG_BARO_FAULT]
        self.assertEqual([(r["pressure_pa"], r["flags"]) for r in hit], [(0, lf.FLAG_LOW_BATT | lf.FLAG_BARO_FAULT)])

    def test_every_flag_bit_in_the_samples_has_a_name(self):
        seen = 0
        mark = lf.decode((pathlib.Path(__file__).parent / "fixtures" / "firmware-landed-mark.bin").read_bytes())
        for r in self.log["records"] + mark["records"]:
            if r["type"] == "data":
                seen |= r["flags"]
        self.assertEqual(seen, sum(lf.FLAG_NAMES))      # the two samples together set every defined bit
        self.assertTrue(all(seen >> b & 1 == 0 or (1 << b) in lf.FLAG_NAMES for b in range(8)))


class FirmwareLandedMark(unittest.TestCase):
    """A log written by the flight firmware's state machine and record packers with no baro reading (synthetic):
    an at-rest LANDED 55 s after power-on, provisional (flag bit 5) until 180 s after the launch at 2 s. The .csv
    beside it is what the firmware's own decoder writes; the JavaScript tests read the same two files."""

    def setUp(self):
        base = pathlib.Path(__file__).parent / "fixtures"
        self.log = lf.decode((base / "firmware-landed-mark.bin").read_bytes())
        self.csv = (base / "firmware-landed-mark.csv").read_text(encoding="utf-8")
        self.data = [r for r in self.log["records"] if r["type"] == "data"]

    def test_csv_equals_the_firmware_decoder(self):
        text = csvio.to_csv(self.log, vehicle.load(), "landed-mark.bin")
        self.assertEqual(text.splitlines(), self.csv.splitlines())

    def test_the_mark_is_read_and_named(self):
        self.assertEqual(lf.FLAG_LANDED_PROVISIONAL, 0x20)
        self.assertEqual(lf.FLAG_NAMES[lf.FLAG_LANDED_PROVISIONAL], "landed_provisional")
        marked = [r for r in self.data if r["flags"] & lf.FLAG_LANDED_PROVISIONAL]
        self.assertTrue(marked)
        self.assertEqual({r["state"] for r in marked}, {lf.STATE_LANDED})
        self.assertEqual((marked[0]["t_ms"], marked[-1]["t_ms"]), (55000, 181000))

    def test_landing_is_the_first_landed_record_without_the_mark(self):
        first = next(r for r in self.data if r["t_ms"] == 182000)
        self.assertEqual(first["state"], lf.STATE_LANDED)
        self.assertEqual(lf.landing(self.data), {"t_ms": 182000, "offset": first["offset"], "provisional_t_ms": 55000})

    def test_landing_after_a_baro_reading_came_back(self):
        # The provisional LANDED goes back to DESCENT (a baro reading), then LANDED by the baro: the landing is
        # that LANDED, and no at-rest time is given for it.
        recs = [dict(r) for r in self.data]
        for r in recs:
            if 60000 <= r["t_ms"] < 70000:
                r["state"], r["flags"] = 3, r["flags"] & ~lf.FLAG_LANDED_PROVISIONAL
            elif r["t_ms"] >= 70000:
                r["flags"] &= ~lf.FLAG_LANDED_PROVISIONAL
        self.assertEqual(lf.landing(recs)["t_ms"], 70000)
        self.assertIsNone(lf.landing(recs)["provisional_t_ms"])

    def test_no_landing_time_across_missing_records_or_a_restart(self):
        gap = [r for r in self.data if not 59000 <= r["t_ms"] <= 61000]
        self.assertEqual(lf.landing(gap)["provisional_t_ms"], 62000)
        restart = [dict(r) for r in self.data]
        for r in restart:
            if r["t_ms"] == 100000:
                r["flags"] |= lf.FLAG_RESET
        self.assertEqual(lf.landing(restart)["provisional_t_ms"], 100000)
        boot_at = next(i for i, r in enumerate(self.data) if r["t_ms"] == 100000)
        booted = self.data[:boot_at] + [{"type": "boot"}] + self.data[boot_at:]
        self.assertEqual(lf.landing(booted)["provisional_t_ms"], 100000)
        self.assertEqual(lf.landing(self.data[:5] + [{"type": "boot"}] + self.data[5:])["provisional_t_ms"], 55000)

    def test_no_final_landing(self):
        self.assertIsNone(lf.landing([r for r in self.data if r["t_ms"] < 182000]))
        self.assertIsNone(lf.landing([]))


class BuildCommit(unittest.TestCase):
    """Header part 2: the firmware build commit (issue 1)."""

    def header_log(self, build):
        return lf.decode(lf.pack_header({"fw": (0, 3, 0), "build": build}))

    def test_three_header_records_carry_the_commit(self):
        raw = lf.pack_header({"fw": (0, 3, 0), "build": "a1b2c3d+"})
        self.assertEqual(len(raw), 3 * lf.RECORD_SIZE)
        self.assertEqual([raw[i * 32 + 6] for i in range(3)], [3, 3, 3])
        log = lf.decode(raw)
        self.assertEqual([r["type"] for r in log["records"]], ["header"] * 3)
        self.assertEqual(log["header"]["build"], "a1b2c3d+")
        self.assertEqual(log["header"]["fw"], (0, 3, 0))

    def test_twenty_characters_fit_with_no_terminator(self):
        text = "0123456789abcdef0123"
        self.assertEqual(self.header_log(text)["header"]["build"], text)

    def test_twenty_one_characters_are_refused(self):
        with self.assertRaises(ValueError):
            lf.pack_header({"build": "x" * 21})
        for bad in ("a b", "café"):
            with self.assertRaises((ValueError, UnicodeEncodeError)):
                lf.pack_header({"build": bad})

    def test_text_after_the_terminator_is_ignored(self):
        rec = bytearray(lf.pack_header({"build": "abc1234"})[64:])
        rec[8 + 10] = ord("z")                      # past the NUL that ends "abc1234"
        rec[30:32] = struct.pack("<H", crc16(bytes(rec[:30])))
        self.assertEqual(lf.unpack(bytes(rec))["build"], "abc1234")

    def test_a_non_printable_commit_is_a_corrupt_record(self):
        rec = bytearray(lf.pack_header({"build": "abc1234"})[64:])
        rec[8 + 2] = 0x07
        rec[30:32] = struct.pack("<H", crc16(bytes(rec[:30])))
        self.assertEqual(lf.unpack(bytes(rec))["type"], "corrupt")

    def test_an_empty_commit_means_not_recorded(self):
        rec = bytearray(lf.pack_header({"build": "abc1234"})[64:])
        rec[8:28] = bytes(20)
        rec[30:32] = struct.pack("<H", crc16(bytes(rec[:30])))
        r = lf.unpack(bytes(rec))
        self.assertEqual((r["type"], r["part"], "build" in r), ("header", 2, False))

    def test_a_log_without_part_two_has_no_build_and_reads_as_unknown(self):
        log = lf.decode(sample_file())
        self.assertNotIn("build", log["header"])
        text = csvio.to_csv(log, vehicle.load("peregrine-1"), "old.bin")
        self.assertIn("# build=unknown\n", text)

    def test_the_csv_names_the_commit(self):
        raw = lf.pack_header({"build": "a1b2c3d"}) + lf.pack_data(0, 0, 0, (0, 0, 0), (0, 0, 0), 0, 0, 0, 0)
        text = csvio.to_csv(lf.decode(raw), vehicle.load("peregrine-1"), "new.bin")
        self.assertIn("# build=a1b2c3d\n", text)
        self.assertNotIn("# build=unknown", text)

    def test_a_file_with_no_header_reads_as_unknown(self):
        raw = lf.pack_data(0, 0, 0, (0, 0, 0), (0, 0, 0), 0, 0, 0, 0)
        text = csvio.to_csv(lf.decode(raw), vehicle.load("peregrine-1"), "bare.bin")
        self.assertIn("# build=unknown\n", text)


if __name__ == "__main__":
    unittest.main()
