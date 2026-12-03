import struct
import unittest

from ares import csvio, logformat as lf, vehicle
from ares.crc import crc16, crc32


def sample_file():
    out = bytearray(lf.pack_header({"fw": (1, 2, 3), "flight_id": 7, "gyro_offset": (6, -4, 2),
                                    "source_flags": lf.SOURCE_SYNTHETIC,
                                    "pad_pressure_pa": 99200, "pad_temp_c_x100": 2412}))
    for i in range(5):
        out += lf.pack_data(1000 + 10 * i, 1, lf.FLAG_GPS_FIX, (100 + i, -200, 1024),
                            (-3, 4, 32767), 99000 - i, 2400, 4011, i)
    out += lf.pack_gps(1040, 12, -34, 12345, 9, 1, 110, 250, 9000, 0)
    out += lf.pack_boot(180, 1, 3, 2, 9000, 99200)
    return bytes(out)


class Crc(unittest.TestCase):
    def test_check_values(self):
        self.assertEqual(crc16(b"123456789"), 0x29B1)
        self.assertEqual(crc32(b"123456789"), 0xCBF43926)

    def test_erased_and_zero_records_fail(self):
        # an all-zero record (dead sensor bus, zeroed memory) and erased flash are never valid
        for fill in (b"\x00", b"\xff"):
            self.assertEqual(lf.unpack(fill * 32)["type"], "corrupt")


class RoundTrip(unittest.TestCase):
    def test_every_record_type(self):
        log = lf.decode(sample_file())
        kinds = [r["type"] for r in log["records"]]
        self.assertEqual(kinds, ["header", "header"] + ["data"] * 5 + ["gps", "boot"])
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
        self.assertEqual(kinds, ["header", "header", "corrupt"] + ["data"] * 4 + ["gps", "boot"])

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
        self.assertEqual([r[0] for r in rows[1:]], ["data"] * 5 + ["gps", "boot"])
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


if __name__ == "__main__":
    unittest.main()
