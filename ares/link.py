"""The serial session: one thread that owns the USB port of one allowlisted board.

It reads protocol lines, hands IMU samples to the event hub in small batches, runs a
download when asked, records a live session when asked, and keeps one honest status.
When the board goes away the status says so at once: old values are never presented as live.
"""
import datetime
import pathlib
import queue
import threading
import time

from . import boards, csvio, logformat as lf, protocol as pr

SILENT_AFTER_S = 0.5       # no valid sample for this long: the stream is called silent
BATCH_S = 0.03             # samples are sent to the page about 30 times per second
DUMP_QUIET_S = 1.0         # a dump with no line for this long is treated as ended


def open_port(device):
    """Open a serial port without touching the reset lines.

    DTR and RTS are set low before the port opens: on boards with a native USB port,
    opening with them asserted can reset the chip or leave it in its download mode."""
    import serial
    port = serial.Serial()
    port.port = device
    port.baudrate = 115200
    port.timeout = 0.02
    port.write_timeout = 1.0
    port.dtr = False
    port.rts = False
    port.open()
    return port


class Hub:
    """Fan-out of events to the connected pages. A page that stops reading is dropped."""

    def __init__(self):
        self._subs = set()
        self._lock = threading.Lock()

    def subscribe(self):
        q = queue.Queue(maxsize=400)
        with self._lock:
            self._subs.add(q)
        return q

    def unsubscribe(self, q):
        with self._lock:
            self._subs.discard(q)

    def publish(self, event, data):
        with self._lock:
            subs = list(self._subs)
        for q in subs:
            try:
                q.put_nowait((event, data))
            except queue.Full:
                self.unsubscribe(q)


def unique_path(folder, stem, suffix, also=()):
    """A path that does not exist yet: stem.suffix, then stem-2.suffix, and so on.
    The same name with each suffix in `also` must be free too."""
    folder = pathlib.Path(folder)
    n = 1
    while True:
        path = folder / ("%s%s%s" % (stem, "" if n == 1 else "-%d" % n, suffix))
        if not path.exists() and not any(path.with_suffix(s).exists() for s in also):
            return path
        n += 1


def save_download(data_dir, data, vehicle, stamp=None, prefix="flight"):
    """Write a downloaded log as new .bin and .csv files. Existing files are never replaced.
    Returns (bin path, csv path, decoded log)."""
    data_dir = pathlib.Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    stamp = stamp or datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    bin_path = unique_path(data_dir, "%s-%s" % (prefix, stamp), ".bin", also=(".csv",))
    with open(bin_path, "xb") as f:               # "x": fail instead of overwriting
        f.write(data)
    log = lf.decode(data)
    csv_path = bin_path.with_suffix(".csv")
    with open(csv_path, "x", encoding="utf-8", newline="\n") as f:
        f.write(csvio.to_csv(log, vehicle, bin_path.name))
    return bin_path, csv_path, log


class Session(threading.Thread):
    def __init__(self, hub, allow, vehicle, data_dir, ports=boards.system_ports, opener=open_port,
                 clock=time.monotonic, synthetic=False):
        super().__init__(daemon=True, name="ares-session")
        self.hub, self.allow, self.vehicle = hub, allow, vehicle
        self.data_dir = pathlib.Path(data_dir)
        self.ports, self.opener, self.clock = ports, opener, clock
        self.synthetic = synthetic
        self._lock = threading.Lock()
        self._stop_evt = threading.Event()
        self._target = None            # allowlist entry to hold open, or None
        self._dl_request = None
        self._rec_request = None
        self._status = {"link": "idle", "message": "Not connected.", "board": None}
        self._reset_counters()

    # ---- commands (any thread) ----
    def connect(self, board_id):
        """Hold this board open. Only an allowlist id is accepted: never a port name."""
        entry = self.allow.entry(board_id)        # raises Refused for anything not listed
        self.allow.check(entry["serial"])         # raises Refused for a never-open board
        with self._lock:
            self._target = entry
        return entry

    def disconnect(self):
        with self._lock:
            self._target = None

    def request_download(self, index=0):
        with self._lock:
            if self._status["link"] not in ("streaming", "silent"):
                raise boards.Refused("no board is connected")
            self._dl_request = int(index)

    def record(self, on):
        with self._lock:
            self._rec_request = bool(on)

    def status(self):
        with self._lock:
            return dict(self._status)

    def stop(self):
        self._stop_evt.set()

    # ---- the thread ----
    def _reset_counters(self):
        self.bad_lines = self.seq_gaps = self.samples = 0
        self.last_seq = None
        self.last_sample_at = None
        self.info = {}
        self.imu = None
        self.rate_hz = None
        self._rate_ref = None
        self._batch = []
        self._dl = None
        self._rec = None

    def _set(self, link, message, **extra):
        with self._lock:
            target = self._target
            new = {"link": link, "message": message, "synthetic": self.synthetic,
                   "board": ({"id": target["id"], "label": target["label"],
                              "hint": boards.hint(target["serial"])} if target else None),
                   "sketch": self.info.get("sketch"), "rate_hz": self.rate_hz, "samples": self.samples,
                   "bad_lines": self.bad_lines, "seq_gaps": self.seq_gaps, "imu": self.imu,
                   "recording": self._rec["name"] if self._rec else None, **extra}
            changed = new != self._status
            self._status = new
        if changed:
            self.hub.publish("status", new)

    def run(self):
        was_open = False
        while not self._stop_evt.is_set():
            with self._lock:
                entry = self._target
            if entry is None:
                was_open = False
                self._set("idle", "Not connected.")
                self._stop_evt.wait(0.1)
                continue
            try:
                device = boards.locate(self.allow, entry["id"], self.ports())
            except boards.Refused as why:
                self.disconnect()
                self._set("refused", "Refused: %s." % why)
                continue
            except Exception as e:  # the port list itself failed
                self._set("error", "Cannot list serial ports: %s" % e)
                self._stop_evt.wait(1.0)
                continue
            if device is None:
                self._set("unplugged", "The board was unplugged." if was_open
                          else "The board is not plugged in.")
                self._stop_evt.wait(0.5)
                continue
            try:
                port = self.opener(device)
            except Exception as e:
                text = str(e)
                if isinstance(e, PermissionError) or "PermissionError" in text or "denied" in text.lower():
                    self._set("busy", "The port is in use by another program. Close it there.")
                else:
                    self._set("error", "Cannot open the port: %s" % text)
                self._stop_evt.wait(1.0)
                continue
            was_open = True
            self._reset_counters()
            try:
                self._serve(port, entry)
            except OSError:
                self._set("unplugged", "The board was unplugged.")
                self._stop_evt.wait(0.3)
            except Exception as e:      # a bug or a hostile line: say so, and let go of the port
                self.disconnect()
                self._set("error", "Stopped after an internal error (%s). Connect again." % type(e).__name__)
                self._stop_evt.wait(1.0)
            finally:
                self._close_recording()
                self.rate_hz = self.imu = None      # values of a closed port are not current
                try:
                    port.close()
                except Exception:
                    pass
        self._set("idle", "Stopped.")

    def _serve(self, port, entry):
        now = self.clock()
        opened = last_pub = last_status = now
        port.write(b"info\n")
        buf = b""
        while not self._stop_evt.is_set():
            with self._lock:
                if self._target is not entry:
                    return
                dl_request, self._dl_request = self._dl_request, None
                rec_request, self._rec_request = self._rec_request, None
            if dl_request is not None and self._dl is None:
                self._start_download(port, dl_request)
            if rec_request is not None:
                self._start_recording() if rec_request else self._close_recording()
            chunk = port.read(4096)
            now = self.clock()
            if chunk:
                buf += chunk
                lines = buf.split(b"\n")
                buf = lines.pop()
                if len(buf) > 4 * pr.MAX_LINE:
                    buf = b""                       # no line end in sight: noise
                    self.bad_lines += 1
                for line in lines:
                    self._line(line, now)
            if self._dl is not None:
                self._download_step(port, now)
            if self._batch and now - last_pub >= BATCH_S:
                self.hub.publish("samples", {"s": self._batch})
                self._batch, last_pub = [], now
            if now - last_status >= 0.25:
                last_status = now
                since = now - (self.last_sample_at if self.last_sample_at is not None else opened)
                if self._dl is not None:
                    self._set("downloading", "Downloading the flight log.")
                elif since > SILENT_AFTER_S:
                    self.rate_hz = None
                    if self.info and "odr" not in self.info:   # a sketch with no IMU stream
                        self._set("silent", "Connected. This firmware sends no live samples.")
                    else:
                        self._set("silent", "Connected, but the board sends no valid samples.")
                else:
                    self._set("streaming", "Live.")

    def _line(self, raw, now):
        raw = raw.strip()
        if not raw:
            return
        fields = pr.parse(raw)
        if fields is None:
            if b"*" in raw:                         # looked like a protocol line: count it
                self.bad_lines += 1
            return
        kind = fields[0]
        if kind == "I":
            s = pr.parse_sample(fields)
            if s is None:
                self.bad_lines += 1
                return
            seq, t_us, acc, gyr, temp = s
            if self.last_seq is not None and (seq - self.last_seq) & 0xFFFF != 1:
                self.seq_gaps += 1
            self.last_seq = seq
            self.samples += 1
            self.last_sample_at = now
            # rate from the board's own clock, over about one second
            if self._rate_ref is None or (t_us - self._rate_ref[0]) & 0xFFFFFFFF > 3_000_000:
                self._rate_ref = (t_us, self.samples)
            else:
                span = (t_us - self._rate_ref[0]) & 0xFFFFFFFF
                if span >= 1_000_000:
                    self.rate_hz = round((self.samples - self._rate_ref[1]) * 1e6 / span, 1)
                    self._rate_ref = (t_us, self.samples)
            self._batch.append([seq, t_us, *acc, *gyr, temp])
            if self._rec:
                self._record_sample(seq, t_us, acc, gyr, temp)
        elif kind == "A":
            self.info = pr.parse_info(fields) or self.info
        elif kind == "S" and len(fields) >= 3:
            self.imu = {"0": "ok", "1": "not found", "2": "fault"}.get(fields[2], fields[2])
        if self._dl is not None and kind in ("B", "D", "E", "X"):
            self._dl["rx"].feed(fields)
            self._dl["last"] = now

    # ---- download ----
    def _start_download(self, port, index):
        self._dl = {"rx": pr.DumpReceiver(index), "index": index, "last": self.clock(), "stuck": 0,
                    "left": None, "progress": 0.0, "want_ends": 1}
        self.hub.publish("download", {"state": "running", "received": 0, "size": None})
        port.write(b"dump %d\n" % index)

    def _download_step(self, port, now):
        dl = self._dl
        rx = dl["rx"]
        if now - dl["progress"] > 0.2 and rx.size:
            dl["progress"] = now
            self.hub.publish("download", {"state": "running", "size": rx.size,
                                          "received": rx.size - sum(n for _o, n in rx.missing(1 << 30))})
        # a pass is over when the board has sent an end line for every request, or goes quiet
        if not (rx.error or rx.ends >= dl["want_ends"] or now - dl["last"] > DUMP_QUIET_S):
            return
        missing = rx.missing()
        left = sum(n for _o, n in missing)
        if not rx.error and rx.size is not None and missing:
            dl["stuck"] = dl["stuck"] + 1 if left == dl["left"] else 0
            dl["left"] = left
            if dl["stuck"] < 3:
                # ask again for every missing range in one pass
                ask = missing[:200]
                rx.ends, dl["want_ends"], dl["last"] = 0, len(ask), now
                port.write(b"".join(b"dump %d %d %d\n" % (dl["index"], off, n) for off, n in ask))
                return
        data, why = rx.result()
        self._dl = None
        if data is None:
            self.hub.publish("download", {"state": "error", "message": "Download failed: %s." % why})
            return
        try:
            bin_path, csv_path, log = save_download(self.data_dir, data, self.vehicle)
        except OSError as e:
            self.hub.publish("download", {"state": "error", "message": "Cannot write the files: %s" % e})
            return
        bad = sum(1 for r in log["records"] if r["type"] == "corrupt")
        self.hub.publish("download", {
            "state": "done", "bin": bin_path.name, "csv": csv_path.name, "bytes": len(data),
            "records": len(log["records"]), "failed_checks": bad, "lines": rx.lines,
            "repeated_lines": rx.duplicates, "synthetic": self.synthetic})

    # ---- recording a live session ----
    def _start_recording(self):
        if self._rec:
            return
        self.data_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        path = unique_path(self.data_dir, "live-%s" % stamp, ".bin")
        f = open(path, "xb")
        v = self.vehicle
        f.write(lf.pack_header({"accel_ug_per_lsb": int(round(v.accel_g_per_lsb * 1e6)),
                                "gyro_udps_per_lsb": int(round(v.gyro_dps_per_lsb * 1e6)),
                                "log_rate_hz": 104, "axes_frame": lf.AXES_SENSOR,
                                "source_flags": lf.SOURCE_LIVE | (lf.SOURCE_SYNTHETIC if self.synthetic else 0)}))
        self._rec = {"file": f, "path": path, "name": path.name, "t0": None, "wraps": 0, "last": 0, "n": 0}

    def _record_sample(self, seq, t_us, acc, gyr, temp_raw):
        rec = self._rec
        if rec["t0"] is None:
            rec["t0"] = t_us
        if t_us < rec["last"]:
            rec["wraps"] += 1                       # the 32-bit microsecond counter wrapped
        rec["last"] = t_us
        t_ms = ((rec["wraps"] << 32) + t_us - rec["t0"]) // 1000
        imu = self.vehicle.profile["imu"]
        temp = int(round((imu.get("temp_offset_c", 25) + temp_raw / imu.get("temp_lsb_per_c", 256)) * 100))
        temp = max(-32768, min(32767, temp))
        # pressure 0 and battery 0 mean "not measured" in a live recording
        rec["file"].write(lf.pack_data(t_ms, 0, 0, acc, gyr, 0, temp, 0, seq))
        rec["n"] += 1

    def _close_recording(self):
        rec, self._rec = self._rec, None
        if not rec:
            return
        rec["file"].close()
        try:
            log = lf.decode(rec["path"].read_bytes())
            with open(rec["path"].with_suffix(".csv"), "x", encoding="utf-8", newline="\n") as f:
                f.write(csvio.to_csv(log, self.vehicle, rec["name"]))
        except OSError:
            pass
        self.hub.publish("recording", {"state": "saved", "bin": rec["name"], "samples": rec["n"],
                                       "synthetic": self.synthetic})
