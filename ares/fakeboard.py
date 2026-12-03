"""A simulated board for the demo and the tests: it speaks the USB protocol of
docs/usb-protocol.md through the same calls the helper makes on a real serial port.

It streams IMU lines at about 104 Hz for a board that someone tilts by hand (a fixed
script of movements), and it serves one stored flight log to the `list` and `dump` commands.
Everything it sends is synthetic.
"""
import math
import random
import time

from . import protocol as pr
from . import synth
from .crc import crc32

RATE_HZ = 104.0
G0 = 9.80665

# The script: (seconds, tilt about X in degrees, tilt about Y, turn about the vertical), held
# or moved to in that time. The board starts nose-up and comes back to it.
SCRIPT = [(3.0, 0, 0, 0), (1.5, 50, 0, 0), (1.0, 50, 0, 0), (1.5, 0, 0, 0), (1.0, 0, 0, 0),
          (1.5, 0, -45, 0), (1.0, 0, -45, 0), (1.5, 0, 0, 0), (1.0, 0, 0, 0),
          (3.0, 0, 0, 180), (1.5, 30, 20, 180), (2.0, 30, 20, 360), (1.5, 0, 0, 360), (2.0, 0, 0, 360)]
SCRIPT_S = sum(step[0] for step in SCRIPT)


def _pose(t):
    """Attitude of the scripted hand at time t (quaternion, rocket axes to world)."""
    t = t % SCRIPT_S
    prev = (0.0, 0.0, 0.0)
    for dur, ax, ay, yaw in SCRIPT:
        if t <= dur:
            f = 0.5 - 0.5 * math.cos(math.pi * t / dur)   # ease in and out
            a = [prev[i] + ((ax, ay, yaw)[i] - prev[i]) * f for i in range(3)]
            break
        t -= dur
        prev = (ax, ay, yaw)
    else:
        a = list(prev)
    rx, ry, rz = (math.radians(x) for x in a)
    qz = (math.cos(rz / 2), 0.0, 0.0, math.sin(rz / 2))
    qx = (math.cos(rx / 2), math.sin(rx / 2), 0.0, 0.0)
    qy = (math.cos(ry / 2), 0.0, math.sin(ry / 2), 0.0)
    return synth.q_mul(qz, synth.q_mul(qx, qy))


class FakeBoard:
    """Has the few serial-port methods the helper uses: read, write, close."""

    def __init__(self, vehicle, log=b"", clock=time.monotonic, seed=7, sketch="demo_board",
                 damage_every=0, stream=True):
        self.vehicle = vehicle
        self.log = bytes(log)
        self.clock = clock
        self.rng = random.Random(seed)
        self.sketch = sketch
        self.damage_every = damage_every     # for tests: spoil every n-th line
        self.stream = stream
        self.t0 = clock()
        self.sent = 0                        # samples produced so far
        self.out = bytearray()
        self.inbuf = b""
        self.lines = 0
        self.closed = False
        self.bias = (0.4, -0.3, 0.2)         # dps, rocket axes
        self._q = _pose(0.0)

    # ---- the serial-port face ----
    def read(self, size=4096):
        if self.closed:
            raise OSError("port is closed")
        self._produce()
        if not self.out:
            time.sleep(0.005)
        chunk = bytes(self.out[:size])
        del self.out[:size]
        return chunk

    def write(self, data):
        if self.closed:
            raise OSError("port is closed")
        self.inbuf += data
        while b"\n" in self.inbuf:
            line, self.inbuf = self.inbuf.split(b"\n", 1)
            self._command(line.decode("ascii", "replace").strip())
        return len(data)

    def close(self):
        self.closed = True

    # ---- behaviour ----
    def _send(self, body):
        line = pr.frame(body)
        self.lines += 1
        if self.damage_every and self.lines % self.damage_every == 0:
            mid = len(line) // 2
            line = line[:mid] + ("0" if line[mid] != "0" else "1") + line[mid + 1:]
        self.out += line.encode("ascii") + b"\r\n"

    def _command(self, text):
        parts = text.split()
        if not parts:
            return
        if parts[0] == "info":
            self._send("A,%s,1,odr=104,afs=32,gfs=2000,frame=sensor,files=%d,synthetic=1"
                       % (self.sketch, 1 if self.log else 0))
        elif parts[0] == "list":
            if self.log:
                self._send("F,0,%d,%08X" % (len(self.log), crc32(self.log)))
            self._send("K,list")
        elif parts[0] == "dump":
            try:
                if len(parts) not in (2, 4):
                    raise ValueError("dump <index> or dump <index> <offset> <length>")
                index = int(parts[1])
                start = int(parts[2]) if len(parts) == 4 else 0
                length = int(parts[3]) if len(parts) == 4 else len(self.log)
            except ValueError:
                return self._send("X,badarg,dump takes numbers")
            if index != 0 or not self.log:
                return self._send("X,nofile,no such file")
            if start < 0 or length < 0 or start + length > len(self.log):
                return self._send("X,range,outside the file")
            self._send("B,0,%d,%08X" % (len(self.log), crc32(self.log)))
            for off in range(start, start + length, 32):
                chunk = self.log[off:min(off + 32, start + length)]
                self._send("D,%08X,%s" % (off, chunk.hex().upper()))
            self._send("E,0,%d" % len(self.log))
        else:
            self._send("X,unknown,unknown command")

    def _produce(self):
        """Queue the IMU lines that are due by now."""
        if not self.stream:
            return
        due = int((self.clock() - self.t0) * RATE_HZ)
        if due - self.sent > 300:            # the reader was away: do not flood it
            self.sent = due - 300
        v = self.vehicle
        while self.sent < due:
            n = self.sent
            t = n / RATE_HZ
            q = _pose(t)
            w = synth.v_mul(synth.q_rotvec(synth.q_mul(synth.q_conj(self._q), q)), RATE_HZ)
            self._q = q
            f = synth.q_rot(synth.q_conj(q), (0.0, 0.0, 1.0))        # 1 g, rocket axes
            acc = tuple(c + self.rng.gauss(0, 0.003) for c in f)
            gyr = tuple(math.degrees(c) + b + self.rng.gauss(0, 0.06) for c, b in zip(w, self.bias))
            a = [int(round(c / v.accel_g_per_lsb)) for c in v.to_sensor(acc)]
            g = [int(round(c / v.gyro_dps_per_lsb)) for c in v.to_sensor(gyr)]
            self._send("I,%d,%d,%d,%d,%d,%d,%d,%d,%d" % (n & 0xFFFF, int(t * 1e6) & 0xFFFFFFFF, *a, *g, -256))
            if n % 104 == 0:
                self._send("S,%d,0,0,0,0" % int(t * 1000))
            self.sent += 1
