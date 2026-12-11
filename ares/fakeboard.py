"""A simulated board for the demo and the tests: it speaks the USB protocol of
docs/usb-protocol.md through the same calls the helper makes on a real serial port.

It streams IMU lines at about 104 Hz for a board that someone tilts by hand (a fixed
script of movements), and it serves one stored flight log to the `list` and `dump` commands.
With `files` it stands in for a flight computer that keeps several logs: `list` marks each
file as a launch or not and as downloaded or not, and `ack` sets the downloaded mark.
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
                 damage_every=0, stream=True, files=None, pad=False, damage_headers=0):
        self.vehicle = vehicle
        # `files`: [(bytes, launch)] with the newest first, for a board that keeps marks.
        self.marks = files is not None
        self.files = ([{"data": bytes(d), "launch": bool(launch), "downloaded": False} for d, launch in files]
                      if self.marks else [{"data": bytes(log)}] if log else [])
        self.acks = []                       # (index, crc text, accepted) of every ack command
        self.log = bytes(log)
        self.clock = clock
        self.rng = random.Random(seed)
        self.sketch = sketch
        self.damage_every = damage_every     # for tests: spoil every n-th line
        self.damage_headers = damage_headers  # for tests: spoil the size line (B) of the first n dump answers
        self.stream = stream
        # `pad`: the status lines of the peregrine-1 flight sketch (P once a second; Q, T and W once),
        # with a failed GPS check and a log in download mode, so that every warning has something to show.
        self.pad = pad
        self.pad_sent = 0                    # P lines produced so far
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
    def _send(self, body, spoil=False):
        line = pr.frame(body)
        self.lines += 1
        if spoil or (self.damage_every and self.lines % self.damage_every == 0):
            mid = len(line) // 2
            line = line[:mid] + ("0" if line[mid] != "0" else "1") + line[mid + 1:]
        self.out += line.encode("ascii") + b"\r\n"

    def _command(self, text):
        parts = text.split()
        if not parts:
            return
        if parts[0] == "info":
            self._send("A,%s,1,odr=104,afs=32,gfs=2000,frame=sensor,files=%d,synthetic=1"
                       % (self.sketch, len(self.files)))
        elif parts[0] == "list":
            for i, f in enumerate(self.files):
                body = "F,%d,%d,%08X" % (i, len(f["data"]), crc32(f["data"]))
                if self.marks:
                    body += ",%s,%s" % ("L" if f["launch"] else "B", "D" if f["downloaded"] else "N")
                self._send(body)
            self._send("K,list")
        elif parts[0] == "ack" and self.marks:
            try:
                index, crc = int(parts[1]), int(parts[2], 16)
            except (IndexError, ValueError):
                return self._send("X,badarg,ack takes an index and a CRC-32 in hex")
            if not 0 <= index < len(self.files):
                self.acks.append((index, parts[2], False))
                return self._send("X,nofile,no such file")
            ok = crc == crc32(self.files[index]["data"])
            self.acks.append((index, parts[2], ok))
            if not ok:
                return self._send("X,crc,the CRC is not this file's: not marked downloaded")
            self.files[index]["downloaded"] = True
            self._send("A,ack,%d,ok" % index)
        elif parts[0] == "dump":
            try:
                if len(parts) not in (2, 4):
                    raise ValueError("dump <index> or dump <index> <offset> <length>")
                index = int(parts[1])
                start = int(parts[2]) if len(parts) == 4 else 0
                if not 0 <= index < len(self.files):
                    return self._send("X,nofile,no such file")
                log = self.files[index]["data"]
                length = int(parts[3]) if len(parts) == 4 else len(log)
            except ValueError:
                return self._send("X,badarg,dump takes numbers")
            if start < 0 or length < 0 or start + length > len(log):
                return self._send("X,range,outside the file")
            spoil = self.damage_headers > 0
            self.damage_headers -= spoil
            self._send("B,%d,%d,%08X" % (index, len(log), crc32(log)), spoil)
            for off in range(start, start + length, 32):
                chunk = log[off:min(off + 32, start + length)]
                self._send("D,%08X,%s" % (off, chunk.hex().upper()))
            self._send("E,%d,%d" % (index, len(log)))
        else:
            self._send("X,unknown,unknown command")

    def _produce_pad(self):
        due = int(self.clock() - self.t0) + 1          # one P line at once, then one a second
        while self.pad_sent < due:
            n = self.pad_sent
            t_ms = n * 1000
            if n == 0:
                self._send("T,BOOT,PAD,%d,0" % t_ms)
                self._send("W,storage,1 undownloaded launch file(s) kept; download them, or logging stops when flash fills")
            if n == 2:
                self._send("Q,%d,16,gps" % t_ms)       # 0x10: no GPS fix yet
            self._send("P,%d,PAD,0,0,0,4012,%d,0,0,1,download,3,5480,1,12,15,0,%d,0,%d,0,on"
                       % (t_ms, 100 * n, -1 if n < 2 else 16, n))
            self.pad_sent += 1

    def _produce(self):
        """Queue the IMU lines (and the status lines of a `pad` board) that are due by now."""
        if self.pad:
            self._produce_pad()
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
