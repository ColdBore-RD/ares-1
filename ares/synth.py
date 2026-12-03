"""Synthetic flight generator: a made-up flight written as a real log file.

It needs no hardware and no private data, so anyone can run the demo and the tests.
The flight is a simple point-mass simulation (generic motor curve, drag, parachute, wind)
with a prescribed attitude (weathercock, roll from fin cant, coning, swing under the
parachute). Sensor noise, bias, quantisation and range limits are added, then a model of
the planned logger writes the records: 1 Hz on the pad, a 1 s pre-launch buffer, 100 Hz for
the high-rate window, then 1 Hz. A power bounce at ejection restarts the logger.

Positions are metres from a pad placed at latitude 0, longitude 0. Nothing here is a
measurement of a real rocket.

    python -m ares synth --out web/demo/synthetic-flight.bin
    python -m ares synth --profile short --out short.bin
    python -m ares synth --trajectory my-sim.csv --out from-sim.bin
"""
import hashlib
import json
import math
import pathlib
import random

from . import logformat as lf
from . import vehicle as vehicle_mod

G0 = 9.80665
RHO = 1.2
P0_PAD = 99200.0          # pad pressure, Pa
PAD_MSL_M = 120.0         # pad height above sea level for the fake GPS
M_PER_DEG = 111320.0

PROFILES = {
    # A flight of about one minute with the full 2-minute high-rate window.
    "demo": {
        "mass_kg": 0.300, "prop_kg": 0.036, "burn_s": 2.45, "delay_s": 7.0,
        "thrust": [(0.0, 0.0), (0.25, 33.0), (0.5, 11.0), (2.3, 11.0), (2.45, 0.0)],
        "pad_s": 20.0, "high_rate_s": 120.0, "tail_s": 60.0,
    },
    # A short hop with a short high-rate window: small enough to store in a test sketch.
    "short": {
        "mass_kg": 0.220, "prop_kg": 0.012, "burn_s": 1.0, "delay_s": 3.2,
        "thrust": [(0.0, 0.0), (0.15, 24.0), (0.3, 7.0), (0.9, 7.0), (1.0, 0.0)],
        "pad_s": 3.0, "high_rate_s": 12.0, "tail_s": 8.0,
    },
}
COMMON = {
    "cd_area_m2": 0.6 * math.pi * 0.02075 ** 2, "chute_cd_area_m2": 0.19,
    "rod_m": 1.0, "rod_lean_deg": 1.5, "wind_m_s": 2.0,
    "roll_rad_per_m": 0.11, "coning_deg": 2.0, "swing_deg": 22.0,
    "restart": True, "stall": True,
    "accel_noise_g": 0.004, "gyro_noise_dps": 0.05, "gyro_bias_dps": (0.42, -0.27, 0.16),
    "baro_noise_pa": 3.0,
}


# ---- small vector and quaternion helpers (quaternion = (w, x, y, z), body to world) ----
def v_add(a, b): return (a[0] + b[0], a[1] + b[1], a[2] + b[2])
def v_sub(a, b): return (a[0] - b[0], a[1] - b[1], a[2] - b[2])
def v_mul(a, k): return (a[0] * k, a[1] * k, a[2] * k)
def v_dot(a, b): return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
def v_len(a): return math.sqrt(v_dot(a, a))


def v_cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def v_unit(a):
    n = v_len(a)
    return (a[0] / n, a[1] / n, a[2] / n)


def q_mul(a, b):
    return (a[0] * b[0] - a[1] * b[1] - a[2] * b[2] - a[3] * b[3],
            a[0] * b[1] + a[1] * b[0] + a[2] * b[3] - a[3] * b[2],
            a[0] * b[2] - a[1] * b[3] + a[2] * b[0] + a[3] * b[1],
            a[0] * b[3] + a[1] * b[2] - a[2] * b[1] + a[3] * b[0])


def q_conj(q): return (q[0], -q[1], -q[2], -q[3])


def q_unit(q):
    n = math.sqrt(sum(c * c for c in q))
    return tuple(c / n for c in q)


def q_rot(q, v):
    """Rotate vector v by quaternion q."""
    r = q_mul(q_mul(q, (0.0, v[0], v[1], v[2])), q_conj(q))
    return (r[1], r[2], r[3])


def q_from_two(a, b):
    """The smallest rotation that takes unit vector a to unit vector b."""
    d = v_dot(a, b)
    if d < -0.999999:
        axis = v_unit(v_cross(a, (1.0, 0.0, 0.0) if abs(a[0]) < 0.9 else (0.0, 1.0, 0.0)))
        return (0.0, axis[0], axis[1], axis[2])
    c = v_cross(a, b)
    return q_unit((1.0 + d, c[0], c[1], c[2]))


def q_rotvec(q):
    """Rotation vector (axis times angle, radians) of a quaternion."""
    if q[0] < 0:
        q = tuple(-c for c in q)
    s = math.sqrt(q[1] ** 2 + q[2] ** 2 + q[3] ** 2)
    if s < 1e-12:
        return (2.0 * q[1], 2.0 * q[2], 2.0 * q[3])
    k = 2.0 * math.atan2(s, q[0]) / s
    return (q[1] * k, q[2] * k, q[3] * k)


def _interp(points, x):
    if x <= points[0][0]:
        return points[0][1]
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return points[-1][1]


def read_trajectory(path):
    """A trajectory CSV: columns time (s), altitude (m), vertical velocity (m/s), axial proper
    acceleration (m/s2). Lines that start with # and a header line are skipped. Time starts at
    ignition. Returns a list of 4-tuples."""
    rows = []
    for line in pathlib.Path(path).read_text("utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            t, alt, vel, acc = (float(x) for x in line.split(",")[:4])
        except ValueError:
            continue
        rows.append((t, alt, vel, acc))
    if len(rows) < 10:
        raise ValueError("trajectory needs at least 10 rows of: t, altitude, velocity, acceleration")
    return rows


def _table_at(rows, step_s, t):
    """Linear interpolation in a trajectory table with a fixed time step."""
    x = t / step_s
    i = int(x)
    if i >= len(rows) - 1:
        return rows[-1][1:], True
    f = x - i
    a, b = rows[i], rows[i + 1]
    return tuple(a[k] + (b[k] - a[k]) * f for k in (1, 2, 3)), False


def build_truth(p, rng, table=None):
    """Fly the flight. Returns (samples, events): one sample per 10 ms with position, velocity,
    attitude, specific force and angular rate in rocket axes; event times in seconds from
    power-on."""
    dt, sub = 0.001, 10
    gvec = (0.0, 0.0, -G0)
    lean = 0.0 if table else math.radians(p["rod_lean_deg"])
    rod = (math.sin(lean), 0.0, math.cos(lean))
    wind = (p["wind_m_s"], 0.0, 0.0)
    pos, vel = (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)
    n = rod
    q = q_from_two((0.0, 0.0, 1.0), rod)
    phase, ev = "pad", {}
    t_ign = p["pad_s"]
    t_end = t_ign + p["high_rate_s"] + p["tail_s"] + 2.0
    step_s = (table[1][0] - table[0][0]) if table else 0.0
    cone_phase, land_dir = rng.uniform(0, 2 * math.pi), rng.uniform(0, 2 * math.pi)
    t_exit = None
    axial_override = None
    samples = []
    q_s, v_s = q, vel
    apogee = 0.0

    for k in range(1, int(round(t_end / dt)) + 1):
        t = k * dt
        tb = t - t_ign
        axial_override = None
        if phase == "pad" and tb >= 0:
            phase = "ascent"
            ev["ignition"] = t
        if phase == "ascent" and table:
            (alt, vz, acc), ended = _table_at(table, step_s, tb)
            pos, vel = (0.0, 0.0, alt), (0.0, 0.0, vz)
            t_exit = t_exit or t
            axial_override = acc
            if "burnout" not in ev and tb > 0.3 and acc < 0:
                ev["burnout"] = t
            if "apogee" not in ev and tb > 0.5 and vz <= 0:
                ev["apogee"] = t
            if "apogee" in ev and (t - ev["apogee"] >= 1.0 or ended):
                phase, ev["ejection"] = "descent", t
        elif phase == "ascent":
            burn = min(max(tb / p["burn_s"], 0.0), 1.0)
            mass = p["mass_kg"] - p["prop_kg"] * burn
            vr = v_sub(vel, wind)
            force = v_add(v_add(v_mul(n, _interp(p["thrust"], tb)),
                                v_mul(vr, -0.5 * RHO * p["cd_area_m2"] * v_len(vr))), v_mul(gvec, mass))
            if t_exit is None and v_dot(pos, rod) < p["rod_m"]:
                along = v_dot(force, rod) / mass
                if along < 0 and v_dot(vel, rod) <= 0:
                    along = 0.0  # the rocket rests on the pad until thrust exceeds its weight
                acc3 = v_mul(rod, along)
            else:
                t_exit = t_exit or t
                acc3 = v_mul(force, 1.0 / mass)
            vel = v_add(vel, v_mul(acc3, dt))
            pos = v_add(pos, v_mul(vel, dt))
            if "burnout" not in ev and tb >= p["burn_s"]:
                ev["burnout"] = t
            if "apogee" not in ev and t_exit and vel[2] <= 0:
                ev["apogee"] = t
            if tb >= p["burn_s"] + p["delay_s"]:
                phase, ev["ejection"] = "descent", t
        elif phase == "descent":
            td = t - ev["ejection"]
            if table:
                (alt, vz, _acc), ended = _table_at(table, step_s, tb)
                vx = vel[0] + (wind[0] - vel[0]) * dt / 1.5
                vel = (vx, 0.0, vz)
                pos = (pos[0] + vx * dt, 0.0, alt)
                landed = ended or (alt <= 0.0 and td > 0.5)
            else:
                mass = p["mass_kg"] - p["prop_kg"]
                area = p["cd_area_m2"] + min(1.0, td / 0.6) * p["chute_cd_area_m2"]
                vr = v_sub(vel, wind)
                acc3 = v_add(v_mul(vr, -0.5 * RHO * area * v_len(vr) / mass), gvec)
                vel = v_add(vel, v_mul(acc3, dt))
                pos = v_add(pos, v_mul(vel, dt))
                landed = pos[2] <= 0.0 and td > 0.5
            if landed:
                phase, ev["landing"] = "landing", t
                pos = (pos[0], pos[1], 0.0)
        elif phase == "landing":
            vel = v_add(vel, v_mul(vel, -dt / 0.02))  # the ground stops the rocket in about 20 ms
            pos = (pos[0] + vel[0] * dt, pos[1] + vel[1] * dt, 0.0)
            if v_len(vel) < 0.02:
                vel, phase = (0.0, 0.0, 0.0), "landed"
        apogee = max(apogee, pos[2])

        # ---- attitude: where the nose points, and roll about the nose ----
        roll_rate = 0.0
        if phase == "ascent" and t_exit:
            vr = v_sub(vel, wind) if not table else vel
            if v_len(vr) > 2.0:
                n = v_unit(v_add(n, v_mul(v_sub(v_unit(vr), n), dt / 0.12)))
            roll_rate = p["roll_rad_per_m"] * v_dot(vel, n)
        elif phase == "descent":
            td = t - ev["ejection"]
            th = math.radians(p["swing_deg"]) * math.exp(-td / 25.0) * math.sin(2 * math.pi * 0.55 * td)
            psi = 0.5 * td
            d = (math.sin(th) * math.cos(psi), math.sin(th) * math.sin(psi), -math.cos(th))
            if v_dot(n, d) < -0.95:
                d = v_unit(v_add(d, (0.6, 0.2, 0.0)))  # turn over sideways, not through zero
            n = v_unit(v_add(n, v_mul(v_sub(d, n), dt / 0.35)))
            roll_rate = 0.4 + 1.5 * math.exp(-td / 8.0)
        elif phase in ("landing", "landed"):
            tl = t - ev["landing"]
            if tl < 1.0:
                d = v_unit((math.cos(land_dir), math.sin(land_dir), 0.04))
                if v_dot(n, d) < -0.95:
                    d = v_unit(v_add(d, (0.0, 0.0, 0.5)))
                n = v_unit(v_add(n, v_mul(v_sub(d, n), dt / 0.12)))
                roll_rate = 2.0 * math.exp(-tl / 0.2)
        n_eff = n
        if phase == "ascent" and t_exit:
            amp = math.radians(p["coning_deg"]) * math.exp(-(t - t_exit) / 1.2)
            e1 = v_unit(v_cross(n, (0.0, 1.0, 0.0)))
            e2 = v_cross(n, e1)
            ang = 2 * math.pi * 3.2 * (t - t_exit) + cone_phase
            n_eff = v_unit(v_add(n, v_add(v_mul(e1, amp * math.cos(ang)), v_mul(e2, amp * math.sin(ang)))))
        q = q_mul(q_from_two(q_rot(q, (0.0, 0.0, 1.0)), n_eff), q)
        if roll_rate:
            half = 0.5 * roll_rate * dt
            q = q_mul(q, (math.cos(half), 0.0, 0.0, math.sin(half)))
        q = q_unit(q)

        if k % sub == 0:
            span = dt * sub
            w = v_mul(q_rotvec(q_mul(q_conj(q_s), q)), 1.0 / span)
            if axial_override is not None:
                f = (0.0, 0.0, axial_override)
            else:
                f = q_rot(q_conj(q), v_sub(v_mul(v_sub(vel, v_s), 1.0 / span), gvec))
            if "ejection" in ev and 0.0 <= t - ev["ejection"] < 0.03:
                pulse = math.sin(math.pi * (t - ev["ejection"]) / 0.03)
                f = v_add(f, (4.0 * G0 * pulse, -2.0 * G0 * pulse, 15.0 * G0 * pulse))
            samples.append({"t": t, "pos": pos, "vel": vel, "q": q, "f": f, "w": w, "phase": phase})
            q_s, v_s = q, vel
    ev["apogee_m"] = apogee
    return samples, ev


class _StateModel:
    """Stand-in for the flight state machine, so the log's state field changes as a real
    one would: from sensor values, with detection delays. It is not the firmware."""

    def __init__(self):
        self.state = 0
        self.run = 0
        self.t_launch = None
        self.pad_alt = None
        self.pad_sum, self.pad_n = 0.0, 0
        self.win = []
        self.max_avg = -1e9
        self.still = []

    def update(self, t, axial_g, alt_m):
        self.win.append(alt_m)
        if len(self.win) > 10:
            self.win.pop(0)
        avg = sum(self.win) / len(self.win)
        if self.state == 0:
            self.pad_sum, self.pad_n = self.pad_sum + alt_m, self.pad_n + 1
            self.run = self.run + 1 if axial_g > 2.5 else 0
            if self.run >= 4:
                self.state, self.t_launch = 1, t - 0.04
                self.pad_alt = self.pad_sum / self.pad_n
                self.run = 0
        elif self.state == 1:
            self.run = self.run + 1 if axial_g < 0 else 0
            if self.run >= 5 or t - self.t_launch > 4.0:
                self.state, self.run = 2, 0
        elif self.state == 2:
            self.max_avg = max(self.max_avg, avg)
            if avg < self.max_avg - 2.0 or t - self.t_launch > 20.0:
                self.state = 3
        elif self.state == 3:
            self.still.append(avg)
            if len(self.still) > 500:
                self.still.pop(0)
            if (len(self.still) == 500 and max(self.still) - min(self.still) < 1.0
                    and t - self.t_launch > 10.0):
                self.state = 4
        return self.state


def pressure_at(alt_m, p0=P0_PAD):
    """Standard-atmosphere pressure at a height above the pad."""
    return p0 * (1.0 - alt_m / 44330.77) ** 5.25588


def altitude_from(pressure_pa, p0=P0_PAD):
    return 44330.77 * (1.0 - (pressure_pa / p0) ** 0.190263)


def write_log(samples, ev, p, rng, veh):
    """Sensor model and logger model. Returns (file bytes, truth dict)."""
    a_lsb, g_lsb = veh.accel_g_per_lsb, veh.gyro_dps_per_lsb
    bias = p["gyro_bias_dps"]
    # The logger measures the gyro offset on the pad; its estimate is close, not exact.
    gyro_offset = tuple(int(round(b / g_lsb)) for b in veh.to_sensor(bias))
    out = bytearray(lf.pack_header({
        "fw": (0, 1, 0), "flight_id": 1, "gyro_offset": gyro_offset, "source_flags": lf.SOURCE_SYNTHETIC,
        "pad_pressure_pa": int(round(P0_PAD)), "pad_temp_c_x100": 2400,
        "accel_ug_per_lsb": int(round(a_lsb * 1e6)), "gyro_udps_per_lsb": int(round(g_lsb * 1e6)),
    }))
    sm = _StateModel()
    clamp = lambda x: max(-32768, min(32767, int(round(x))))
    counts = {"data": 0, "gps": 0, "boot": 0, "corrupt": 0}
    transitions, corrupt_offsets = [], []
    ring = []
    seq = gps_seq = 0
    boot_t = 0.0              # truth time at which the board's millisecond clock read 0
    boots = 1
    pressure = int(round(P0_PAD))
    snap = None               # (truth time, state, since_launch_s) of the last snapshot
    fw_launch_t = None        # launch time as the firmware believes it
    cut = None                # (t_cut, t_first_record) of the power bounce
    stall = None
    gps_ok_from = 6.0
    need_reset_flag = False
    prev_state = 0
    t_ej = ev.get("ejection")
    t_cut = t_ej + 0.02 if (p["restart"] and t_ej is not None) else None
    t_stall = t_ej + 6.0 if (p["stall"] and t_ej is not None) else None

    for i, s in enumerate(samples):
        t = s["t"]
        ascent_power = s["phase"] == "ascent" and "burnout" in ev and t < ev["burnout"]
        # accelerometer and gyro, rocket axes, then to the sensor frame and to counts
        a_sig = p["accel_noise_g"] + (0.25 if ascent_power else 0.0) + (0.03 if s["phase"] == "descent" else 0.0)
        g_sig = p["gyro_noise_dps"] + (3.0 if ascent_power else 0.0)
        acc_g = tuple(c / G0 + rng.gauss(0.0, a_sig) for c in s["f"])
        gyr = tuple(math.degrees(c) + b + rng.gauss(0.0, g_sig) for c, b in zip(s["w"], bias))
        acc_raw = tuple(clamp(c / a_lsb) for c in veh.to_sensor(acc_g))
        gyr_raw = tuple(clamp(c / g_lsb) for c in veh.to_sensor(gyr))
        if i % 2 == 0:  # the barometer gives a new value every 20 ms
            pressure = int(round(pressure_at(s["pos"][2]) + rng.gauss(0.0, p["baro_noise_pa"])))
        temp = int(round((24.0 - 0.002 * s["pos"][2] + rng.gauss(0.0, 0.02)) * 100))
        vbat = int(round(4050 - 0.35 * t + rng.gauss(0.0, 3.0)))

        # power bounce at ejection: nothing is logged while the board restarts
        if t_cut is not None and cut is None and t >= t_cut:
            # the record being written when power fails is torn: its second half stays erased
            torn = bytearray(lf.pack_data(int(round((t - boot_t) * 1000)), sm.state, 0, acc_raw,
                                          gyr_raw, pressure, temp, vbat, seq))
            torn[16:] = b"\xff" * 16
            corrupt_offsets.append(len(out))
            out += torn
            counts["corrupt"] += 1
            boot_t = t + 0.20                    # power is back; the millisecond clock restarts
            cut = (t, boot_t + 0.18)             # the logger writes again 180 ms after boot
            boots += 1
            since = snap[2] if snap else None
            out += lf.pack_boot(180, 1, snap[1] if snap else 0, boots,
                                int(round(since * 1000)) if since is not None else lf.NOT_IN_FLIGHT,
                                int(round(P0_PAD)))
            counts["boot"] += 1
            if snap:
                sm.state = snap[1]
                sm.max_avg, sm.win, sm.still = -1e9, [], []
                fw_launch_t = boot_t - snap[2]   # late by the gap and by the snapshot's age
                sm.t_launch = fw_launch_t
            seq, need_reset_flag = 0, True
            gps_ok_from = t + 5.0
            ring = []
        if cut and t < cut[1]:
            continue
        if t_stall is not None and stall is None and t >= t_stall:
            stall = (t, t + 0.07)                # one flash write that takes 70 ms
        if stall and stall[0] <= t < stall[1]:
            continue

        alt = altitude_from(pressure)
        axial_g = veh.to_rocket(acc_raw)[2] * a_lsb
        state = sm.update(t, axial_g, alt)
        if state != prev_state:
            transitions.append({"t_s": round(t, 3), "state": lf.STATES[state]})
            if state == 1:
                fw_launch_t = sm.t_launch
            prev_state = state
            snap = (t, state, t - fw_launch_t) if fw_launch_t is not None else None
        elif snap and state in (1, 2, 3) and t - snap[0] >= 1.0:
            snap = (t, state, t - fw_launch_t)

        gps_fix = t >= gps_ok_from and not ("ignition" in ev and ev["ignition"] <= t < ev.get("apogee", 1e9) + 2.0)
        t_ms = int(round((t - boot_t) * 1000))
        flags = (lf.FLAG_GPS_FIX if gps_fix else 0)
        rec = (t_ms, state, flags, acc_raw, gyr_raw, pressure, temp, vbat)

        def put(r):
            nonlocal seq, need_reset_flag
            fl = r[2] | (lf.FLAG_RESET if need_reset_flag else 0)
            need_reset_flag = False
            out.extend(lf.pack_data(r[0], r[1], fl, r[3], r[4], r[5], r[6], r[7], seq))
            seq += 1
            counts["data"] += 1

        high_rate = fw_launch_t is not None and t - fw_launch_t < p["high_rate_s"]
        if state == 0:
            # The last second stays in memory. A 1 Hz pad record is written when it leaves
            # that buffer, so the file stays in time order when the buffer is written at launch.
            ring.append((i, rec))
            if len(ring) > 100:
                old_i, old_rec = ring.pop(0)
                if old_i % 100 == 0:
                    put(old_rec)
        elif high_rate:
            if ring:  # launch was just detected: write the pre-launch buffer first
                for _i, r in ring:
                    put(r)
                ring = []
            put(rec)
        elif i % 100 == 0:
            put(rec)

        if i % 100 == 37 and gps_fix:
            e, nth = s["pos"][0] + rng.gauss(0, 1.5), s["pos"][1] + rng.gauss(0, 1.5)
            speed = math.hypot(s["vel"][0], s["vel"][1])
            course = math.degrees(math.atan2(s["vel"][0], s["vel"][1])) % 360.0 if speed > 0.3 else 0.0
            out += lf.pack_gps(t_ms, int(round(nth / M_PER_DEG * 1e7)), int(round(e / M_PER_DEG * 1e7)),
                               int(round((PAD_MSL_M + s["pos"][2] + rng.gauss(0, 3.0)) * 100)),
                               rng.randint(7, 11), 1, rng.randint(90, 160), int(round(speed * 100)),
                               int(round(course * 100)), gps_seq)
            gps_seq += 1
            counts["gps"] += 1

    peak = max(samples, key=lambda s: v_len(s["f"]) if s["phase"] == "ascent" else 0.0)
    ign = ev.get("ignition", 0.0)
    truth = {
        "synthetic": True,
        "note": "Made-up flight from the ares-1 generator. Not a measurement of a real rocket.",
        "events_s_from_power_on": {k: round(v, 3) for k, v in ev.items() if k != "apogee_m"},
        "events_s_from_ignition": {k: round(v - ign, 3) for k, v in ev.items()
                                   if k not in ("apogee_m", "ignition")},
        "apogee_m": round(ev["apogee_m"], 2),
        "max_speed_m_s": round(max(v_len(s["vel"]) for s in samples), 2),
        "peak_boost_accel_g": round(v_len(peak["f"]) / G0, 2),
        "logged_state_changes": transitions,
        "restart": ({"cut_s": round(cut[0], 3), "first_record_s": round(cut[1], 3)} if cut else None),
        "stall": ({"from_s": round(stall[0], 3), "to_s": round(stall[1], 3)} if stall else None),
        "corrupt_offsets": corrupt_offsets,
        "records": counts,
        "noise": {"baro_pa": p["baro_noise_pa"], "baro_m": round(p["baro_noise_pa"] / 11.7, 2),
                  "accel_g": p["accel_noise_g"], "gyro_dps": p["gyro_noise_dps"]},
        "gyro_bias_dps_rocket_axes": list(bias),
        # where the nose truly points (world axes, Z up) every half second of the ascent
        "attitude_checks": [{"t_s": round(s["t"], 2), "nose": [round(c, 3) for c in q_rot(s["q"], (0.0, 0.0, 1.0))]}
                            for s in samples[::50] if ign <= s["t"] < ev.get("ejection", 0.0)],
        "pad_pressure_pa": P0_PAD,
        "bytes": len(out),
        "sha256": hashlib.sha256(bytes(out)).hexdigest(),
    }
    return bytes(out), truth


def generate(profile="demo", seed=1, trajectory=None, overrides=None):
    """Build one synthetic flight. Returns (file bytes, truth dict)."""
    p = {**COMMON, **PROFILES[profile], **(overrides or {})}
    rng = random.Random(seed)
    table = read_trajectory(trajectory) if trajectory else None
    samples, ev = build_truth(p, rng, table)
    data, truth = write_log(samples, ev, p, rng, vehicle_mod.load())
    truth["profile"], truth["seed"] = profile, seed
    truth["source"] = "trajectory table" if table else "built-in simulation"
    return data, truth


def main(args):
    data, truth = generate(args.profile, args.seed, args.trajectory,
                           {"restart": not args.no_restart, "stall": not args.no_restart})
    out = pathlib.Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    out.with_suffix(".truth.json").write_bytes((json.dumps(truth, indent=1) + "\n").encode("utf-8"))
    e = truth["events_s_from_ignition"]
    print("wrote %s: %d bytes, %s" % (out.name, len(data), truth["records"]))
    print("apogee %.1f m at %.2f s, landing at %.1f s after ignition"
          % (truth["apogee_m"], e.get("apogee", 0), e.get("landing", 0)))
    return 0
