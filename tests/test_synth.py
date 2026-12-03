import json
import pathlib
import tempfile
import unittest

from ares import logformat as lf, synth, vehicle

ROOT = pathlib.Path(__file__).resolve().parent.parent
DEMO = ROOT / "web" / "demo" / "synthetic-flight.bin"


class ShortFlight(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data, cls.truth = synth.generate("short", seed=3)
        cls.log = lf.decode(cls.data)
        cls.rows = [r for r in cls.log["records"] if r["type"] == "data"]

    def test_same_seed_same_bytes(self):
        again, _ = synth.generate("short", seed=3)
        self.assertEqual(again, self.data)
        other, _ = synth.generate("short", seed=4)
        self.assertNotEqual(other, self.data)

    def test_file_structure(self):
        kinds = [r["type"] for r in self.log["records"]]
        self.assertEqual(kinds[:2], ["header", "header"])
        self.assertEqual(kinds.count("boot"), 1)
        self.assertEqual(kinds.count("corrupt"), 1)   # the record torn by the power bounce
        self.assertEqual(self.log["truncated"], 0)
        self.assertEqual(len(self.data) % 32, 0)

    def test_states_in_order(self):
        states = []
        for r in self.rows:
            if not states or states[-1] != r["state"]:
                states.append(r["state"])
        self.assertEqual(states, [0, 1, 2, 3])        # the short log ends before LANDED is declared

    def test_rates_pad_buffer_high_rate_then_slow(self):
        boot = next(i for i, r in enumerate(self.log["records"]) if r["type"] == "boot")
        first = [r for r in self.log["records"][:boot] if r["type"] == "data"]
        steps = [b["t_ms"] - a["t_ms"] for a, b in zip(first, first[1:])]
        launch = next(i for i, r in enumerate(first) if r["state"] == 1)
        self.assertIn(1000, steps[:3])                         # 1 Hz on the pad
        self.assertTrue(all(s == 10 for s in steps[launch:]))  # 100 Hz from launch
        # the pre-launch buffer: 100 Hz records before the first BOOST record
        pre = [s for s in steps[:launch] if s == 10]
        self.assertGreaterEqual(len(pre), 50)
        tail = [b["t_ms"] - a["t_ms"] for a, b in zip(self.rows[-4:], self.rows[-3:])]
        self.assertEqual(tail, [1000, 1000, 1000])             # 1 Hz at the end

    def test_restart_restarts_clock_and_sequence(self):
        recs = self.log["records"]
        b = next(i for i, r in enumerate(recs) if r["type"] == "boot")
        self.assertEqual(recs[b - 1]["type"], "corrupt")
        before = [r for r in recs[:b] if r["type"] == "data"][-1]
        after = next(r for r in recs[b:] if r["type"] == "data")
        self.assertLess(after["t_ms"], before["t_ms"])
        self.assertEqual(after["seq"], 0)
        self.assertTrue(after["flags"] & lf.FLAG_RESET)
        self.assertNotEqual(recs[b]["since_launch_ms"], lf.NOT_IN_FLIGHT)
        self.assertIn(recs[b]["resumed_state"], (2, 3))

    def test_apogee_from_pressure_matches_the_source(self):
        alt = [synth.altitude_from(r["pressure_pa"]) for r in self.rows]
        best = max(sum(alt[i:i + 10]) / 10 for i in range(len(alt) - 10))
        self.assertAlmostEqual(best, self.truth["apogee_m"], delta=1.0)

    def test_pad_reading_is_one_g_on_the_nose_axis(self):
        v = vehicle.load()
        a = [c * v.accel_g_per_lsb for c in v.to_rocket(self.rows[0]["accel"])]
        self.assertAlmostEqual(a[2], 1.0, delta=0.02)
        self.assertLess(abs(a[0]) + abs(a[1]), 0.08)

    def test_positions_are_fake(self):
        for r in self.log["records"]:
            if r["type"] == "gps":
                self.assertLess(abs(r["lat_e7"]), 100000)   # within 0.01 degree of 0,0
                self.assertLess(abs(r["lon_e7"]), 100000)


class Trajectory(unittest.TestCase):
    def test_trajectory_table_is_followed(self):
        # a made-up table: 2 s of 30 m/s2, then ballistic, then a 5 m/s descent
        rows, t, alt, vel = [], 0.0, 0.0, 0.0
        while True:
            if t < 2.0:
                acc = 30.0
            elif vel > -5.0 or alt > 400:
                acc = 0.0
            else:
                acc = 9.80665
            rows.append((t, max(alt, 0.0), vel, acc))
            vel += (acc - 9.80665) * 0.01
            vel = max(vel, -5.0)
            alt += vel * 0.01
            t += 0.01
            if t > 3 and alt <= 0:
                break
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "traj.csv"
            path.write_text("# made-up\nt,alt,vel,acc\n" + "".join(
                "%.2f,%.3f,%.3f,%.3f\n" % r for r in rows), "utf-8")
            data, truth = synth.generate("short", seed=1, trajectory=str(path),
                                         overrides={"high_rate_s": 30.0})
        self.assertEqual(truth["source"], "trajectory table")
        self.assertAlmostEqual(truth["apogee_m"], max(r[1] for r in rows), delta=0.5)
        recs = [r for r in lf.decode(data)["records"] if r["type"] == "data"]
        alt = [synth.altitude_from(r["pressure_pa"]) for r in recs]
        self.assertAlmostEqual(max(alt), truth["apogee_m"], delta=2.0)
        boost = [r for r in recs if r["state"] == 1]
        v = vehicle.load()
        mid = boost[len(boost) // 2]
        self.assertAlmostEqual(v.to_rocket(mid["accel"])[2] * v.accel_g_per_lsb, 30.0 / 9.80665, delta=0.9)


class CommittedDemo(unittest.TestCase):
    """The demo file in the repository must be what the generator makes."""

    def test_demo_matches_generator(self):
        self.assertTrue(DEMO.is_file(), "run: python -m ares synth --out web/demo/synthetic-flight.bin")
        truth = json.loads(DEMO.with_suffix(".truth.json").read_text("utf-8"))
        self.assertTrue(truth["synthetic"])
        have = lf.decode(DEMO.read_bytes())["records"]
        want = lf.decode(synth.generate("demo", seed=truth["seed"])[0])["records"]
        self.assertEqual(len(have), len(want))
        # one count of slack: the last bit of floating-point maths can differ between machines
        for a, b in zip(have, want):
            self.assertEqual(a["type"], b["type"])
            if a["type"] == "data":
                self.assertEqual((a["t_ms"], a["seq"], a["state"], a["flags"]),
                                 (b["t_ms"], b["seq"], b["state"], b["flags"]))
                for x, y in zip(a["accel"] + a["gyro"] + (a["pressure_pa"],),
                                b["accel"] + b["gyro"] + (b["pressure_pa"],)):
                    self.assertLessEqual(abs(x - y), 1)

    def test_demo_events(self):
        truth = json.loads(DEMO.with_suffix(".truth.json").read_text("utf-8"))
        rows = [r for r in lf.decode(DEMO.read_bytes())["records"] if r["type"] == "data"]
        states = []
        for r in rows:
            if not states or states[-1] != r["state"]:
                states.append(r["state"])
        self.assertEqual(states, [0, 1, 2, 3, 4])
        self.assertEqual([c["state"] for c in truth["logged_state_changes"]],
                         ["BOOST", "COAST", "DESCENT", "LANDED"])


if __name__ == "__main__":
    unittest.main()
