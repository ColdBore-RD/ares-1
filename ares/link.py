"""The serial session: one thread that owns the USB port of one allowlisted board.

It reads protocol lines, hands IMU samples to the event hub in small batches, lists the
stored files and runs a download when asked, records a live session when asked, and keeps
one honest status. It sends `list`, `dump` and `ack` only when asked: on a flight computer
those commands pause the flight log.
When the board goes away the status says so at once: old values are never presented as live.
"""
import datetime
import pathlib
import queue
import threading
import time

from . import boards, csvio, logformat as lf, lora, protocol as pr
from .crc import crc32

SILENT_AFTER_S = 0.5       # no valid sample for this long: the stream is called silent
IDENTIFY_S = 7.0           # a board that has said nothing yet gets this long: a LoRa receiver reports every 5 s
BATCH_S = 0.03             # samples are sent to the page about 30 times per second
DUMP_QUIET_S = 1.0         # a dump with no line for this long is treated as ended
LIST_WAIT_S = 15.0         # a list with no line for this long is asked for again (the board computes each CRC-32 first)
LIST_TRIES = 4             # a list is shown only when it is proven whole (see _list_end); else it is asked for again
ACK_WAIT_S = 2.0           # an ack with no answer for this long is sent again
ACK_TRIES = 3              # after that the file is reported as not marked
ACK_REFUSALS = ("badarg", "nofile", "crc", "flags", "busy", "unknown")   # the `X` lines that answer an ack
PAD_LINES = {"P": pr.parse_pad, "Q": pr.parse_self_test, "T": pr.parse_transition, "W": pr.parse_warning}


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
    """Fan-out of events to the connected pages. A page that stops reading is dropped: its queue
    then ends with ENDED, so that its stream closes and the browser connects again."""

    ENDED = ("ended", None)        # the last item of a dropped page's queue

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
                self._drop(q)

    def _drop(self, q):
        """Stop sending to this queue and end it with ENDED, making room for it if needed."""
        with self._lock:
            if q not in self._subs:
                return                 # already dropped by another publisher
            self._subs.discard(q)
        while True:
            try:
                q.put_nowait(self.ENDED)
                return
            except queue.Full:
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass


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


def log_name(log, data, vehicle_id):
    """The name stem of a downloaded log: <date>_<vehicle>_f<flight_id>_<crc32 hex8>. The date is the
    GPS UTC date of the log's first time record (the board has no clock); a log without one has no
    date part, and one without a header has "fx" for the flight. The CRC-32 lets a later check prove
    the file unchanged."""
    flight = log["header"].get("flight_id")
    stem = "%s_%s_%08X" % (vehicle_id, "fx" if flight is None else "f%d" % flight, crc32(data))
    date = lf.first_utc_date(log)
    return "%s_%s" % (date, stem) if date else stem


def save_download(data_dir, data, vehicle):
    """Write a downloaded log as new .bin and .csv files named by log_name. Existing files are never
    replaced: the same bytes under that name already are this download (kept as they are); other
    bytes there make a new name (-2, -3...). Returns (bin path, csv path, decoded log)."""
    data_dir = pathlib.Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    log = lf.decode(data)
    stem = log_name(log, data, vehicle.id)
    same = data_dir / (stem + ".bin")
    if same.exists() and same.read_bytes() == data and same.with_suffix(".csv").exists():
        return same, same.with_suffix(".csv"), log
    bin_path = unique_path(data_dir, stem, ".bin", also=(".csv",))
    with open(bin_path, "xb") as f:               # "x": fail instead of overwriting
        f.write(data)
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
        self._ls_request = False
        self._rec_request = None
        self._ready = None             # the entry whose connection takes requests, once it has reported its status
        self._readings_of = None       # the entry whose connection the readings (samples, rate, sketch...) came from
        self._status = {"link": "idle", "message": "Not connected.", "board": None}
        self._reset_counters()

    # ---- commands (any thread) ----
    def connect(self, board_id):
        """Hold this board open. Only an allowlist id is accepted: never a port name."""
        entry = self.allow.entry(board_id)        # raises Refused for anything not listed
        self.allow.check(entry["serial"])         # raises Refused for a never-open board
        with self._lock:
            if self._target is not entry:
                cleared = self._clear_requests()
                self._target = entry
                # Set and published under the lock, so that it cannot overwrite a newer report of the new connection.
                # The readings of the board before are not this board's: none are shown until it reports.
                self._report_cleared(*cleared)
                self.hub.publish("status", self._status_locked("connecting", "Connecting to the board."))
        return entry

    def disconnect(self):
        with self._lock:
            self._target = None
            cleared = self._clear_requests()
        self._report_cleared(*cleared)

    def _clear_requests(self):
        """Forget requests not yet taken by the board thread (call with the lock held): a request
        belongs to the connection it was made on and is never sent to a board connected later.
        Requests are refused from now until the next connection is ready (see _ready).
        Returns the download, list and recording-start requests that were forgotten."""
        self._ready = None
        cleared = (self._dl_request, self._ls_request, self._rec_request is True)
        self._dl_request = None
        self._ls_request = False
        self._rec_request = None
        return cleared

    def _report_cleared(self, dl_request, ls_request, rec_start=False):
        """Tell the page that a request it made will not be sent, so that it is not left waiting."""
        if rec_start:
            self.hub.publish("recording", {"state": "error",
                                           "message": "No recording was made: the connection to the board ended."})
        if dl_request is not None:
            self.hub.publish("download", {"state": "error",
                                          "message": "Download failed: the connection to the board ended."})
        if ls_request:
            self.hub.publish("files", {"state": "error",
                                       "message": "The connection to the board ended before the file list arrived."})

    # A board is connected in these states. "downloading" stays shown until the next status update (up to 0.25 s
    # after a download ends), so a request then is taken: the board thread answers "busy" if one is still running.
    CONNECTED = ("streaming", "silent", "downloading")

    def _check_ready(self):
        """Refuse a request unless the connection of the chosen board is ready (call with the lock held). The status
        alone is not enough: it still shows the previous connection until the new one reports."""
        if self._ready is None or self._ready is not self._target or self._status["link"] not in self.CONNECTED:
            raise boards.Refused("no board is connected")

    def request_download(self, index=0):
        with self._lock:
            self._check_ready()
            self._dl_request = int(index)

    def request_list(self):
        """Ask the board which files it holds. The answer arrives as a "files" event."""
        with self._lock:
            self._check_ready()
            self._ls_request = True

    def record(self, on):
        """Start or stop recording. Starting is refused until the connection is ready, like a download."""
        with self._lock:
            if on:
                self._check_ready()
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
        self.pad_seen = False          # a `P` line came: a flight computer
        self.receiver_seen = False     # a receiver's plain text came: before its first frame there is no `L` line
        self.info = {}
        self.imu = None
        self.rate_hz = None
        self._rate_ref = None
        self._batch = []
        self._dl = None
        self._ls = None                # a list in progress
        self._ack = None               # an ack waiting for its answer
        self._files = {}               # the last file list of this connection, by index
        self._rec = None
        self.radio = lora.Tracker(None)   # a receiver's packets: counted per connection

    def _set(self, link, message, entry=None, **extra):
        """Set and publish the status. With `entry` (the board thread's own reports), only while that board is still
        the chosen one: a connection that is ending never reports for the board chosen after it. Its first connected
        report makes the connection ready for requests. Published under the lock, so that pages get the statuses in
        the order they were set (Hub.publish takes only its own lock)."""
        with self._lock:
            if entry is not None and self._target is not entry:
                return
            if entry is not None and link in self.CONNECTED:
                self._ready = entry
            old = self._status
            new = self._status_locked(link, message, **extra)
            if new != old:
                self.hub.publish("status", new)

    # the board's readings in a status, all unknown: for a board whose connection has not given any
    NO_READINGS = {"sketch": None, "rate_hz": None, "samples": None, "bad_lines": None, "seq_gaps": None,
                   "imu": None, "recording": None}

    def _status_locked(self, link, message, **extra):
        """Make the status the current one and return it (call with the lock held). The readings are shown only
        under the board they came from; for a board chosen since, they are unknown until its connection opens."""
        target = self._target
        if target is None or self._readings_of is not target:
            extra = {**self.NO_READINGS, **extra}
        new = {"link": link, "message": message, "synthetic": self.synthetic,
               "board": ({"id": target["id"], "label": target["label"],
                          "hint": boards.hint(target["serial"])} if target else None),
               "sketch": self.info.get("sketch"), "rate_hz": self.rate_hz, "samples": self.samples,
               "bad_lines": self.bad_lines, "seq_gaps": self.seq_gaps, "imu": self.imu,
               "recording": self._rec["name"] if self._rec else None, **extra}
        self._status = new
        return new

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
            with self._lock:
                self._readings_of = entry
            try:
                self._serve(port, entry)
            except OSError:
                self._set("unplugged", "The board was unplugged.", entry)
                self._stop_evt.wait(0.3)
            except Exception as e:      # a bug or a hostile line: say so, and let go of the port
                self.disconnect()
                self._set("error", "Stopped after an internal error (%s). Connect again." % type(e).__name__)
                self._stop_evt.wait(1.0)
            finally:
                with self._lock:
                    cleared = self._clear_requests()
                self._drop_pending()
                self._report_cleared(*cleared)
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
                ls_request, self._ls_request = self._ls_request, False
                rec_request, self._rec_request = self._rec_request, None
            busy = self._dl is not None or self._ls is not None or self._ack is not None
            if ls_request and busy:
                self.hub.publish("files", {"state": "error", "message": "Busy with the board: try again."})
            elif ls_request:
                self._ls = {"files": [], "at": self.clock(), "prev": None, "tries": 1, "again": False,
                            "heard": False, "count": False}
                port.write(b"list\n")
                busy = True
            if dl_request is not None and busy:
                self.hub.publish("download", {"state": "error", "message": "Busy with the board: try again."})
            elif dl_request is not None:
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
            ls = self._ls
            if ls is not None and (ls["again"] or now - ls["at"] > LIST_WAIT_S):
                if ls["tries"] < LIST_TRIES:
                    ls.update(files=[], at=now, tries=ls["tries"] + 1, again=False, count=False)
                    port.write(b"list\n")
                else:
                    self._ls = None
                    self.hub.publish("files", {"state": "error", "message": (
                        "The file list arrived damaged each time: nothing is shown. Try again." if ls["heard"]
                        else "The board did not answer the list command.")})
            elif ls is not None and ls["count"] == "ask":
                ls["count"] = "wait"                # the list ended: ask the board how many files it holds
                port.write(b"info\n")
            ack = self._ack
            if ack is not None and now - ack["at"] > ACK_WAIT_S:
                if ack["tries"] < ACK_TRIES:
                    ack.update(at=now, tries=ack["tries"] + 1)
                    port.write(ack["command"])
                else:
                    self._end_ack("none", "The board did not answer: it may not have marked the file as downloaded.")
            if self._batch and now - last_pub >= BATCH_S:
                self.hub.publish("samples", {"s": self._batch})
                self._batch, last_pub = [], now
            if now - last_status >= 0.25:
                last_status = now
                since = now - (self.last_sample_at if self.last_sample_at is not None else opened)
                if self._dl is not None:
                    self._set("downloading", "Downloading the flight log.", entry)
                elif since > SILENT_AFTER_S:
                    self.rate_hz = None
                    # What the board is decides, not what its info line holds: the flight sketch gives an `odr` too
                    # (its log's). A board that has sent a sample on this connection is one that should stream.
                    if self.samples:
                        self._set("silent", "Connected, but the board sends no valid samples.", entry)
                    elif self.radio.last_rx_ms is not None or self.receiver_seen:   # a ground receiver
                        self._set("silent", "Connected to a LoRa receiver. It sends no IMU samples.", entry, by_design=True)
                    elif self.pad_seen or self.info.get("sketch") == "flight":
                        self._set("silent", "Connected to the flight computer. It sends status, not live samples.", entry,
                                  by_design=True)
                    elif self.info and "odr" not in self.info and self.imu in (None, "ok"):
                        # a sketch with no IMU stream; one that reports an IMU fault stays a warning
                        self._set("silent", "Connected. This firmware sends no live samples.", entry, by_design=True)
                    elif not self.info and self.imu is None and now - opened <= IDENTIFY_S:
                        # a damaged line does not end the wait: the port can open in the middle of one
                        self._set("silent", "Connected. Waiting for the board to say what it is.", entry, waiting=True)
                    else:
                        self._set("silent", "Connected, but the board sends no valid samples.", entry)
                else:
                    self._set("streaming", "Live.", entry)

    def _line(self, raw, now):
        raw = raw.strip()
        if not raw:
            return
        fields = pr.parse(raw)
        if fields is None:
            if raw.startswith(b"GND "):
                self.receiver_seen = True
            elif b"*" in raw:                       # looked like a protocol line: count it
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
        elif kind == "A" and len(fields) >= 2 and fields[1] == "ack":
            # the answer to `ack`, not an info line
            if self._ack is not None and fields[2:] == [str(self._ack["index"]), "ok"]:
                self._end_ack("marked", "The board marked the file as downloaded.")
        elif kind == "A" and len(fields) >= 2 and fields[1] == "warn":
            # a warning of the flight computer, shown like a `W` line: not an info line
            value = pr.parse_warn_notice(fields)
            if value is None:
                self.bad_lines += 1
            else:
                self.hub.publish("pad", {"kind": "W", **value})
        elif kind == "A":
            info = pr.parse_info(fields)
            self.info = info or self.info
            if info is not None and self._ls is not None and self._ls["count"] == "wait":
                self._list_end(info, now)
        elif kind == "F" and self._ls is not None:
            entry = pr.parse_file(fields)
            if entry is None:
                self.bad_lines += 1
            else:
                self._ls["files"].append(entry)
                self._ls["at"] = now
                self._ls["heard"] = True
        elif kind == "K" and self._ls is not None and fields[1:] == ["list"]:
            ls = self._ls
            ls["heard"] = True
            if [f["index"] for f in ls["files"]] != list(range(len(ls["files"]))):
                ls["again"] = True                  # a file line is missing in the middle
            else:
                ls["count"], ls["at"] = "ask", now
        elif kind == "X" and self._ls is not None:
            self._ls = None
            self.hub.publish("files", {"state": "error",
                                       "message": "The board refused the list command: %s." % ",".join(fields[1:])})
        elif kind == "X" and self._ack is not None and self._dl is None and fields[1:2] and fields[1] in ACK_REFUSALS:
            self._end_ack("refused", "The board did not mark the file as downloaded (%s)." % ",".join(fields[1:]))
        elif kind == "S" and len(fields) >= 3:
            self.imu = {"0": "ok", "1": "not found", "2": "fault"}.get(fields[2], fields[2])
        elif kind == "L":
            # A ground receiver's line for one LoRa frame (ares/lora.py). The laptop holds no key: it
            rx = lora.parse_fields(fields)
            if rx is None:
                self.bad_lines += 1
            else:
                packet, reason = self.radio.feed(rx)
                self.hub.publish("radio", self.radio.event(rx, packet, reason))
        elif kind in PAD_LINES:
            # The flight computer's own status: passed on as it came, each line on its own. The page
            # decides what is current (a value with no new `P` line for a while is stale, not kept).
            value = PAD_LINES[kind](fields)
            if value is None:
                self.bad_lines += 1
            else:
                self.pad_seen = self.pad_seen or kind == "P"
                self.hub.publish("pad", {"kind": kind, **value})
        if self._dl is not None and kind in ("B", "D", "E", "X"):
            self._dl["rx"].feed(fields)
            self._dl["last"] = now

    # ---- download ----
    def _start_download(self, port, index):
        listed = self._files.get(index)
        expect = (listed["size"], int(listed["crc32"], 16)) if listed else None
        self._dl = {"rx": pr.DumpReceiver(index, expect), "index": index, "last": self.clock(), "stuck": 0,
                    "left": None, "progress": 0.0, "want_ends": 1}
        self.hub.publish("download", {"state": "running", "index": index, "received": 0, "size": None})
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
        if not rx.error and rx.size is None and dl["stuck"] < 3:
            # the line with the size was lost (damaged on the wire), so every data line after it was dropped:
            # ask for the whole file again
            dl["stuck"] += 1
            rx.ends, dl["want_ends"], dl["last"] = 0, 1, now
            port.write(b"dump %d\n" % dl["index"])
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
        # Every byte arrived, the CRC-32 matched and the files are written: tell the board, so
        # that it knows this file is safe on the laptop. Only now, and only with that CRC.
        command = b"ack %d %08X\n" % (dl["index"], rx.crc32)
        self._ack = {"index": dl["index"], "at": now, "tries": 1, "command": command}
        port.write(command)
        self.hub.publish("download", {
            "state": "done", "index": dl["index"], "bin": bin_path.name, "csv": csv_path.name, "bytes": len(data),
            "records": len(log["records"]), "failed_checks": bad, "lines": rx.lines,
            "repeated_lines": rx.duplicates, "synthetic": self.synthetic})

    def _list_end(self, info, now):
        """Decide whether the list just received is whole. A line that failed its checksum is
        dropped, so an answer could lack a file, and a missing file must never go unnoticed.
        The indexes already run 0, 1, 2 ... without a hole. The board's `info` line says how
        many files it holds (`files=`): the list is shown when the count is the same. A
        firmware without that count is asked twice, and both answers must be equal."""
        ls = self._ls
        files = ls["files"]
        try:
            whole = int(info["files"]) == len(files) if "files" in info else ls["prev"] == files
        except ValueError:
            whole = False
        if whole:
            self._ls = None
            self._files = {f["index"]: f for f in files}
            self.hub.publish("files", {"state": "done", "files": files})
        else:
            ls["prev"], ls["again"] = files, True

    def _drop_pending(self):
        """The port closed with a command unanswered: say so, so that the page is not left waiting."""
        if self._dl is not None:
            self._dl = None
            self.hub.publish("download", {"state": "error",
                                          "message": "Download failed: the connection to the board ended."})
        if self._ls is not None:
            self._ls = None
            self.hub.publish("files", {"state": "error",
                                       "message": "The connection to the board ended before the file list arrived."})
        if self._ack is not None:
            self._end_ack("none", "The connection to the board ended before it answered: "
                                  "it may not have marked the file as downloaded.")

    def _end_ack(self, state, message):
        ack, self._ack = self._ack, None
        if state == "marked" and ack["index"] in self._files:
            self._files[ack["index"]]["downloaded"] = True
        self.hub.publish("ack", {"state": state, "index": ack["index"], "message": message})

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
