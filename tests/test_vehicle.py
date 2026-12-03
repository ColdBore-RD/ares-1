"""The axis mapping of the Peregrine-1 profile. These are the same cases as the host test of
the firmware's own mapping, so the two cannot drift apart unnoticed."""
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


if __name__ == "__main__":
    unittest.main()
