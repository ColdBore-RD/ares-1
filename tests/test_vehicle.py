"""The axis mapping of the Peregrine-1 profile. These are the same cases as the host test of
the firmware's own mapping, so the two cannot drift apart unnoticed."""
import json
import pathlib
import unittest

from ares import vehicle


class PeregrineAxes(unittest.TestCase):
    def setUp(self):
        self.v = vehicle.load("peregrine-1")

    def test_matrix_table(self):
        # M[rocket][sensor]: sensor +X -> rocket -X, sensor +Y -> rocket +Z, sensor +Z -> rocket +Y
        want = [[-1, 0, 0], [0, 0, 1], [0, 1, 0]]
        unit = [(1, 0, 0), (0, 1, 0), (0, 0, 1)]
        for s in range(3):
            r = self.v.to_rocket(unit[s])
            for k in range(3):
                self.assertEqual(r[k], want[k][s], "sensor axis %d to rocket axis %d" % (s, k))

    def test_determinant_is_plus_one(self):
        m = self.v.matrix
        det = (m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1])
               - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0])
               + m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0]))
        self.assertEqual(det, 1)

    def test_boost_and_flat_readings(self):
        self.assertEqual(self.v.to_rocket((0.0, 1.0, 0.0)), (0.0, 0.0, 1.0))  # +1 g on sensor Y is rocket Z
        self.assertEqual(self.v.to_rocket((0.0, 0.0, 1.0)), (0.0, 1.0, 0.0))  # +1 g on sensor Z is rocket Y

    def test_inverse(self):
        v = (0.25, -3.5, 12.0)
        self.assertEqual(self.v.to_sensor(self.v.to_rocket(v)), v)

    def test_raw_counts_do_not_overflow(self):
        self.assertEqual(self.v.to_rocket((-32768, 1024, -7)), (32768, -7, 1024))

    def test_a_mirror_is_refused(self):
        bad = {"id": "x", "imu": {"sensor_to_rocket": [[1, 0, 0], [0, 0, 1], [0, 1, 0]],
                                  "accel_g_per_lsb": 1, "gyro_dps_per_lsb": 1}}
        with self.assertRaises(ValueError):
            vehicle.Vehicle(bad)


class RotationCheck(unittest.TestCase):
    """The same fixture as the JavaScript test: a rotation that is not axis-aligned is accepted, a reflection is not."""

    def test_fixture(self):
        cases = json.loads((pathlib.Path(__file__).parent / "fixtures" / "rotations.json").read_text("utf-8"))
        profile = lambda m: {"id": "x", "imu": {"sensor_to_rocket": m, "accel_g_per_lsb": 1, "gyro_dps_per_lsb": 1}}
        self.assertTrue(cases["accepted"] and cases["refused"])
        # a case the old exact check (determinant == 1) refused, so the fixture guards the tolerance
        self.assertTrue(any(vehicle._det3(c["sensor_to_rocket"]) != 1 for c in cases["accepted"]))
        for case in cases["accepted"]:
            v = vehicle.Vehicle(profile(case["sensor_to_rocket"]))
            back = v.to_sensor(v.to_rocket((0.25, -3.5, 12.0)))
            for got, want in zip(back, (0.25, -3.5, 12.0)):
                self.assertAlmostEqual(got, want, places=9, msg=case["name"])
        for case in cases["refused"]:
            with self.assertRaises(ValueError, msg=case["name"]):
                vehicle.Vehicle(profile(case["sensor_to_rocket"]))
        nan = [[float("nan"), 0, 0], [0, 1, 0], [0, 0, 1]]
        with self.assertRaises(ValueError):
            vehicle.Vehicle(profile(nan))


class SharedCases(unittest.TestCase):
    """tests/fixtures/vehicle-vectors.json is also read by tests/js/shared.test.mjs, so vehicle.py
    and web/js/vehicle.js map every case the same way."""

    def test_shared_vectors(self):
        f = json.loads((pathlib.Path(__file__).parent / "fixtures" / "vehicle-vectors.json").read_text("ascii"))
        vehicles = {k: vehicle.Vehicle(p) for k, p in f["profiles"].items()}
        for c in f["cases"]:
            v = vehicles[c["profile"]]
            self.assertEqual(list(v.to_rocket(c["sensor"])), c["rocket"], c)
            self.assertEqual(list(v.to_sensor(c["rocket"])), c["sensor"], c)
        for k, s in f["scales"].items():
            self.assertEqual((vehicles[k].accel_g_per_lsb, vehicles[k].gyro_dps_per_lsb),
                             (s["accel_g_per_lsb"], s["gyro_dps_per_lsb"]))
        for bad in f["refused"]:
            with self.assertRaises(ValueError, msg=bad["id"]):
                vehicle.Vehicle(bad)


if __name__ == "__main__":
    unittest.main()
