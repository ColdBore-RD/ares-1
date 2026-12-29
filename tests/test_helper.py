"""The USB helper, tested with a fake port list and fake serial input. No hardware, no pyserial."""
import http.client
import json
import pathlib
import socket
import sys
import tempfile
import threading
import time
import types
import unittest
import unittest.mock

from ares import boards, fakeboard, link, logformat as lf, protocol as pr, server, synth, vehicle
from ares.crc import crc32

LISTED = "0123456789AB"          # fake serials: nothing here is a real board
OTHER = "BA9876543210"
NEVER = "FEDCBA987654"
VEH = vehicle.load()


def spelled(serial, sep):
    """The serial with a separator between byte pairs, as some systems report it."""
    return sep.join(serial[i:i + 2] for i in range(0, len(serial), 2))


def wait_for(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


class AllowlistRules(unittest.TestCase):
    def setUp(self):
        self.allow = boards.Allowlist([{"serial": LISTED, "label": "bench"}], never=[NEVER])

    def test_listed_serial_in_any_spelling(self):
        for spelling in (LISTED, LISTED.lower(), spelled(LISTED, ":"), spelled(LISTED, "-").lower(), " " + LISTED + " "):
            self.assertEqual(self.allow.check(spelling)["label"], "bench")

    def test_every_unlisted_serial_is_refused(self):
        for serial in (OTHER, NEVER, LISTED + "0", LISTED[:-1], "X" + LISTED, LISTED[::-1], "", None,
                       "*", ".*", LISTED + "\n" + OTHER):
            with self.assertRaises(boards.Refused, msg=repr(serial)):
                self.allow.check(serial)

    def test_empty_missing_and_broken_allowlist_refuse_everything(self):
        with tempfile.TemporaryDirectory() as tmp:
            broken = pathlib.Path(tmp) / "broken.json"
            broken.write_text("{ not json", "utf-8")
            for allow in (boards.Allowlist(), boards.Allowlist.load(pathlib.Path(tmp) / "absent.json"),
                          boards.Allowlist.load(broken)):
                self.assertEqual(allow.entries, [])
                with self.assertRaises(boards.Refused):
                    allow.check(LISTED)
            self.assertIn("allowlist", boards.Allowlist.load(broken).problem)

    def test_a_serial_must_be_ascii(self):
        # upper() turns some non-ASCII letters into ASCII ones: such a serial must not match
        allow = boards.Allowlist([{"serial": "SS0123"}])
        for claimed in ("\u00df0123", "\u017f\u017f0123"):
            self.assertIsNone(boards.normalise(claimed))
            with self.assertRaises(boards.Refused):
                allow.check(claimed)
        self.assertEqual(allow.check("ss0123")["serial"], "SS0123")

    def test_an_allowlist_that_cannot_be_read_refuses_everything(self):
        with tempfile.TemporaryDirectory() as d:      # a folder where the file should be
            path = pathlib.Path(d) / "boards.local.json"
            real_read = pathlib.Path.read_text

            def denied(self, *a, **k):
                raise PermissionError(13, "denied")
            path.write_text("{}", "utf-8")
            pathlib.Path.read_text = denied
            try:
                allow = boards.Allowlist.load(path)
            finally:
                pathlib.Path.read_text = real_read
            self.assertEqual(allow.entries, [])
            self.assertIn("cannot be read", allow.problem)

    def test_never_list_wins_over_the_allowlist(self):
        allow = boards.Allowlist([{"serial": NEVER, "label": "in service"}], never=[NEVER])
        with self.assertRaises(boards.Refused):
            allow.check(NEVER)
        with self.assertRaises(boards.Refused):
            boards.locate(allow, "b0", [("COM1", NEVER)])

    def test_patterns_are_not_serials(self):
        for bad in ("*", "0123*", "", "AB CD", "a.b"):
            with self.assertRaises(ValueError, msg=bad):
                boards.Allowlist([{"serial": bad}])
        with self.assertRaises(ValueError):
            boards.Allowlist([{"serial": LISTED}, {"serial": LISTED.lower()}])

    def test_scan_and_locate_use_the_serial_not_the_port_name(self):
        ports = [("COM3", OTHER), ("COM9", spelled(LISTED, ":")), ("COM4", None), ("COM5", NEVER)]
        present, refused = boards.scan(self.allow, ports)
        self.assertEqual([(p["id"], p["device"]) for p in present], [("b0", "COM9")])
        self.assertEqual(len(refused), 3)
        self.assertEqual(boards.locate(self.allow, "b0", ports), "COM9")
        self.assertIsNone(boards.locate(self.allow, "b0", [("COM9", OTHER)]))
        for bad_id in ("COM3", "b1", "", "b0 ", OTHER, "../b0"):
            with self.assertRaises(boards.Refused, msg=bad_id):
                boards.locate(self.allow, bad_id, ports)

    def test_display_hint_never_holds_the_whole_serial(self):
        self.assertEqual(boards.hint(spelled(LISTED, ":")), "...89AB")
        self.assertEqual(boards.hint(None), "none")


class OpenPort(unittest.TestCase):
    def test_reset_lines_are_low_before_the_port_opens(self):
        events = []

        class FakeSerial:
            def __setattr__(self, key, value):
                events.append((key, value))
                object.__setattr__(self, key, value)

            def open(self):
                events.append(("open", None))

        fake = types.ModuleType("serial")
        fake.Serial = FakeSerial
        saved = sys.modules.get("serial")
        sys.modules["serial"] = fake
        try:
            link.open_port("COM9")
        finally:
            if saved is None:
                del sys.modules["serial"]
            else:
                sys.modules["serial"] = saved
        names = [e[0] for e in events]
        self.assertLess(names.index("dtr"), names.index("open"))
        self.assertLess(names.index("rts"), names.index("open"))
        self.assertIn(("dtr", False), events)
        self.assertIn(("rts", False), events)
        self.assertEqual(names[-1], "open")


class ScriptedPort:
    """Serial input from a list: bytes to return, or an exception to raise."""

    def __init__(self, script):
        self.script = list(script)
        self.written = b""
        self.closed = False

    def read(self, size):
        if not self.script:
            time.sleep(0.005)
            return b""
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def write(self, data):
        self.written += data

    def close(self):
        self.closed = True


def sample_line(seq, t_us=None):
    return (pr.frame("I,%d,%d,1,1000,2,3,4,5,-256" % (seq, seq * 9615 if t_us is None else t_us)) + "\r\n").encode()


class SessionCase(unittest.TestCase):
    def start(self, opener, ports=None, allow=None, tmp=None):
        self.hub = link.Hub()
        self.q = self.hub.subscribe()
        self.tmp = tmp or tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        allow = allow or boards.Allowlist([{"serial": LISTED, "label": "bench"}])
        self.ports = ports if ports is not None else [("COM9", LISTED)]
        self.session = link.Session(self.hub, allow, VEH, self.tmp.name, ports=lambda: list(self.ports),
                                    opener=opener)
        self.session.start()
        self.addCleanup(self.stop)
        return self.session

    def stop(self):
        self.session.stop()
        self.session.join(timeout=3)

    def events(self, name):
        out = []
        while not self.q.empty():
            event, data = self.q.get_nowait()
            if event == name:
                out.append(data)
        return out

    def link_is(self, state, timeout=5.0):
        return wait_for(lambda: self.session.status()["link"] == state, timeout)


class SessionBehaviour(SessionCase):
    def test_connect_refuses_what_is_not_on_the_allowlist(self):
        opened = []
        s = self.start(lambda device: opened.append(device) or ScriptedPort([]),
                       ports=[("COM3", OTHER), ("COM9", LISTED)])
        for bad in ("b1", "COM3", OTHER, "", "b00"):
            with self.assertRaises(boards.Refused, msg=bad):
                s.connect(bad)
        time.sleep(0.2)
        self.assertEqual(opened, [])                      # nothing was opened
        s.connect("b0")
        self.assertTrue(wait_for(lambda: opened))
        self.assertEqual(opened[0], "COM9")               # the port with the listed serial, by serial

    def test_port_is_found_again_by_serial_when_its_name_changes(self):
        opened = []
        s = self.start(lambda device: opened.append(device) or ScriptedPort([OSError("gone")]))
        s.connect("b0")
        self.assertTrue(wait_for(lambda: len(opened) >= 1))
        self.ports[:] = [("COM9", OTHER), ("COM12", LISTED)]   # replugged: new name, and COM9 is now another board
        self.assertTrue(wait_for(lambda: "COM12" in opened))
        time.sleep(0.8)
        self.assertNotIn("COM9", opened[opened.index("COM12"):])

    def test_samples_bad_lines_and_sequence_gaps(self):
        good = [sample_line(i) for i in range(5)]
        damaged = good[2][:10] + b"9" + good[2][11:]
        script = [good[0] + good[1], damaged, b"boot text without a checksum\r\n", good[3][:20], good[3][20:],
                  sample_line(7), b"I,1,2,3*ZZZZ\r\n"]
        s = self.start(lambda device: ScriptedPort(script))
        s.connect("b0")
        self.assertTrue(wait_for(lambda: s.samples == 4))
        self.assertEqual(s.bad_lines, 2)                  # the damaged line and the bad checksum
        self.assertEqual(s.seq_gaps, 2)                   # 1 -> 3 (damaged line lost) and 3 -> 7
        time.sleep(0.1)
        seqs = [row[0] for batch in self.events("samples") for row in batch["s"]]
        self.assertEqual(seqs, [0, 1, 3, 7])
        self.assertTrue(wait_for(lambda: s.status()["board"]))
        self.assertEqual(s.status()["board"]["hint"], "...89AB")

    def test_silence_is_reported_not_hidden(self):
        s = self.start(lambda device: ScriptedPort([sample_line(0)]))
        s.connect("b0")
        self.assertTrue(self.link_is("streaming"))
        self.assertTrue(self.link_is("silent", 3.0))
        self.assertIsNone(s.status()["rate_hz"])

    def test_unplugged(self):
        s = self.start(lambda device: ScriptedPort([sample_line(0), OSError("device removed")]))
        s.connect("b0")
        self.assertTrue(wait_for(lambda: s.samples >= 1))
        self.ports[:] = []
        self.assertTrue(self.link_is("unplugged"))
        self.assertIn("unplugged", s.status()["message"])

    def test_busy_port(self):
        def opener(device):
            raise PermissionError(13, "Access is denied.")
        s = self.start(opener)
        s.connect("b0")
        self.assertTrue(self.link_is("busy"))
        self.assertIn("another program", s.status()["message"])

    def test_rate_from_the_board_clock(self):
        script = [b"".join(sample_line(i) for i in range(k, k + 26)) for k in range(0, 260, 26)]
        s = self.start(lambda device: ScriptedPort(script))
        s.connect("b0")
        self.assertTrue(wait_for(lambda: s.rate_hz is not None))
        self.assertAlmostEqual(s.rate_hz, 104.0, delta=0.2)


class Download(SessionCase):
    LOG = synth.generate("short", seed=2)[0]

    def run_download(self, **board):
        s = self.start(lambda device: fakeboard.FakeBoard(VEH, self.LOG, **board))
        s.connect("b0")
        self.assertTrue(self.link_is("streaming"))
        s.request_download(0)
        done = []
        self.assertTrue(wait_for(lambda: done.extend(
            e for e in self.events("download") if e["state"] != "running") or done, 20))
        return done[0]

    def test_download_is_byte_identical_and_makes_a_csv(self):
        result = self.run_download()
        self.assertEqual(result["state"], "done", result)
        folder = pathlib.Path(self.tmp.name)
        self.assertEqual((folder / result["bin"]).read_bytes(), self.LOG)
        text = (folder / result["csv"]).read_text("utf-8")
        self.assertTrue(text.startswith("# ares-1 flight log csv 1"))
        self.assertEqual(result["failed_checks"], 1)      # the record torn by the simulated restart
        self.assertTrue(self.link_is("streaming"))        # the live stream goes on afterwards

    def test_damaged_lines_are_asked_for_again(self):
        result = self.run_download(damage_every=7)
        self.assertEqual(result["state"], "done", result)
        self.assertEqual((pathlib.Path(self.tmp.name) / result["bin"]).read_bytes(), self.LOG)

    def test_a_damaged_size_line_asks_for_the_whole_file_again(self):
        result = self.run_download(damage_headers=1)
        self.assertEqual(result["state"], "done", result)
        self.assertEqual((pathlib.Path(self.tmp.name) / result["bin"]).read_bytes(), self.LOG)

    def test_a_size_line_damaged_every_time_gives_an_error_not_a_file(self):
        result = self.run_download(damage_headers=10)
        self.assertEqual(result["state"], "error", result)

    def test_a_list_right_after_a_download_is_taken(self):
        # the link still shows "downloading" until its next status update (up to 0.25 s after a download ends);
        # a request then is taken, not refused. A session that is not started keeps the status set here.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        s = link.Session(link.Hub(), boards.Allowlist([{"serial": LISTED, "label": "bench"}]), VEH, tmp.name,
                         ports=lambda: [], opener=lambda device: None)
        s._target = s._ready = s.allow.entry("b0")     # a connection that has reported, as the board thread sets it
        s._status = dict(s._status, link="downloading")
        s.request_list()
        s.request_download(0)
        s._status = dict(s._status, link="idle")
        with self.assertRaises(boards.Refused):
            s.request_list()

    def test_a_board_with_no_log_gives_an_error_not_a_file(self):
        s = self.start(lambda device: fakeboard.FakeBoard(VEH, b""))
        s.connect("b0")
        self.assertTrue(self.link_is("streaming"))
        s.request_download(0)
        done = []
        self.assertTrue(wait_for(lambda: done.extend(self.events("download")) or
                                 [e for e in done if e["state"] == "error"], 10))
        self.assertEqual(list(pathlib.Path(self.tmp.name).iterdir()), [])

    def test_download_needs_a_connection(self):
        s = self.start(lambda device: ScriptedPort([]))
        with self.assertRaises(boards.Refused):
            s.request_download(0)

    def test_files_are_never_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = link.save_download(tmp, self.LOG, VEH)
            stem = link.log_name(lf.decode(self.LOG), self.LOG, VEH.id)
            self.assertEqual(a[0].name, stem + ".bin")
            self.assertEqual(link.save_download(tmp, self.LOG, VEH)[0], a[0])   # the same download: kept
            # other bytes under that name (damaged on disk, say) are never replaced
            a[0].write_bytes(self.LOG[:320])
            b = link.save_download(tmp, self.LOG, VEH)
            self.assertEqual(b[0].name, stem + "-2.bin")
            self.assertEqual(a[0].read_bytes(), self.LOG[:320])
            self.assertEqual(b[0].read_bytes(), self.LOG)
            self.assertEqual(len(list(pathlib.Path(tmp).iterdir())), 4)

    def test_log_name(self):
        head = lf.pack_header({"fw": (1, 0, 0), "flight_id": 7})
        rec = lf.pack_time(500, 460, 2031, 5, 4, 13, 7, 59, 250)
        data = head + rec
        self.assertEqual(link.log_name(lf.decode(data), data, "peregrine-1"),
                         "2031-05-04_peregrine-1_f7_%08X" % crc32(data))
        self.assertEqual(link.log_name(lf.decode(head), head, "peregrine-1"), "peregrine-1_f7_%08X" % crc32(head))
        self.assertEqual(link.log_name(lf.decode(rec), rec, "peregrine-1"),
                         "2031-05-04_peregrine-1_fx_%08X" % crc32(rec))


class FilesAndAck(SessionCase):
    """A board that keeps several logs with launch and downloaded marks."""
    OLD = synth.generate("short", seed=3)[0]
    NEW = synth.generate("short", seed=4)[0][:3200]

    def board(self, **kw):
        self.fake = fakeboard.FakeBoard(VEH, files=[(self.NEW, False), (self.OLD, True)], **kw)
        s = self.start(lambda device: self.fake)
        s.connect("b0")
        self.assertTrue(self.link_is("streaming"))
        return s

    def wait_event(self, name, timeout=20):
        """The next event of this name that is not progress. Events of other names are kept for later."""
        kept = self.__dict__.setdefault("kept", [])

        def take():
            while not self.q.empty():
                kept.append(self.q.get_nowait())
            for i, (event, data) in enumerate(kept):
                if event == name and data.get("state") != "running":
                    del kept[i]
                    return [data]
            return []
        got = []
        self.assertTrue(wait_for(lambda: got.extend(take()) or got, timeout), name)
        return got[0]

    def test_nothing_is_asked_of_the_board_until_the_user_asks(self):
        port = ScriptedPort([sample_line(i) for i in range(30)])
        s = self.start(lambda device: port)
        s.connect("b0")
        self.assertTrue(self.link_is("streaming"))
        time.sleep(0.4)
        self.assertEqual(port.written, b"info\n")       # no list, dump or ack on its own

    def test_list_shows_size_checksum_and_marks(self):
        s = self.board()
        s.request_list()
        files = self.wait_event("files")
        self.assertEqual(files["state"], "done", files)
        self.assertEqual([(f["index"], f["size"], f["launch"], f["downloaded"]) for f in files["files"]],
                         [(0, len(self.NEW), False, False), (1, len(self.OLD), True, False)])
        self.assertEqual(files["files"][1]["crc32"], "%08X" % crc32(self.OLD))

    def test_old_list_lines_leave_the_marks_unknown(self):
        s = self.start(lambda device: fakeboard.FakeBoard(VEH, self.OLD))
        s.connect("b0")
        self.assertTrue(self.link_is("streaming"))
        s.request_list()
        files = self.wait_event("files")
        self.assertEqual([(f["size"], f["launch"], f["downloaded"]) for f in files["files"]],
                         [(len(self.OLD), None, None)])

    def test_a_verified_download_is_acknowledged_and_the_board_marks_it(self):
        s = self.board()
        s.request_list()
        self.wait_event("files")
        s.request_download(1)
        done = self.wait_event("download")
        self.assertEqual((done["state"], done["index"]), ("done", 1), done)
        self.assertEqual((pathlib.Path(self.tmp.name) / done["bin"]).read_bytes(), self.OLD)
        ack = self.wait_event("ack")
        self.assertEqual((ack["state"], ack["index"]), ("marked", 1), ack)
        self.assertEqual(self.fake.acks, [(1, "%08X" % crc32(self.OLD), True)])
        s.request_list()
        self.assertEqual([f["downloaded"] for f in self.wait_event("files")["files"]], [False, True])

    def test_a_failed_download_is_never_acknowledged(self):
        s = self.board()
        s.request_download(5)                             # no such file
        self.assertEqual(self.wait_event("download")["state"], "error")
        time.sleep(0.3)
        self.assertEqual(self.fake.acks, [])
        self.assertEqual([d for e, d in self.kept if e == "ack"] + self.events("ack"), [])

    def test_a_board_without_ack_says_so(self):
        s = self.start(lambda device: fakeboard.FakeBoard(VEH, self.OLD))
        s.connect("b0")
        self.assertTrue(self.link_is("streaming"))
        s.request_download(0)
        self.assertEqual(self.wait_event("download")["state"], "done")
        ack = self.wait_event("ack")
        self.assertEqual(ack["state"], "refused", ack)
        self.assertEqual(s.info.get("sketch"), "demo_board")   # the answer did not replace the info line

    def test_a_file_that_changed_since_the_list_is_not_downloaded(self):
        s = self.board()
        s.request_list()
        self.wait_event("files")
        self.fake.files.insert(0, {"data": self.OLD[:640], "launch": False, "downloaded": False})  # a restart
        s.request_download(1)
        result = self.wait_event("download")
        self.assertEqual(result["state"], "error", result)
        self.assertIn("list the files again", result["message"])
        self.assertEqual(list(pathlib.Path(self.tmp.name).iterdir()), [])
        self.assertEqual(self.fake.acks, [])

    def test_a_connection_that_ends_leaves_no_command_waiting(self):
        port = ScriptedPort([sample_line(i) for i in range(30)])
        s = self.start(lambda device: port)
        s.connect("b0")
        self.assertTrue(self.link_is("streaming"))
        s.request_list()
        self.assertTrue(wait_for(lambda: b"list\n" in port.written))
        self.ports[:] = []
        port.script.append(OSError("device removed"))
        files = self.wait_event("files")
        self.assertEqual(files["state"], "error", files)
        self.assertIn("connection", files["message"])

    def test_list_needs_a_connection(self):
        s = self.start(lambda device: ScriptedPort([]))
        with self.assertRaises(boards.Refused):
            s.request_list()

    def test_a_list_with_a_lost_line_never_hides_a_file(self):
        # every 3rd line from the board is damaged, so some answers lack an F line or their end line
        wait, link.LIST_WAIT_S = link.LIST_WAIT_S, 0.5
        self.addCleanup(setattr, link, "LIST_WAIT_S", wait)
        s = self.board(damage_every=3)
        s.request_list()
        files = self.wait_event("files", 30)
        if files["state"] == "done":                       # shown only when complete
            self.assertEqual([f["size"] for f in files["files"]], [len(self.NEW), len(self.OLD)])
        else:
            self.assertIn("damaged", files["message"])

    def test_list_and_ack_get_through_damaged_lines(self):
        wait, link.LIST_WAIT_S = link.LIST_WAIT_S, 0.5
        self.addCleanup(setattr, link, "LIST_WAIT_S", wait)
        # no live stream: the damaged lines are then the same on every run, not a matter of timing
        s = self.board(damage_every=7, stream=False)
        s.request_list()
        files = self.wait_event("files", 30)
        self.assertEqual([f["size"] for f in files["files"]], [len(self.NEW), len(self.OLD)])
        s.request_download(1)
        self.assertEqual(self.wait_event("download", 60)["state"], "done")
        self.assertEqual(self.wait_event("ack", 30)["state"], "marked")
        self.assertTrue(self.fake.files[1]["downloaded"])


class CuePort(ScriptedPort):
    """Sends samples until cued, then waits in read() (`waiting` is set) and raises OSError when `go`
    is set, or returns nothing if `quiet` is set: a board unplugged in the middle of a read."""

    def __init__(self):
        super().__init__([])
        self.cue, self.waiting, self.go, self.quiet = (threading.Event() for _ in range(4))
        self.seq = 0

    def read(self, size):
        if not self.cue.is_set():
            time.sleep(0.005)
            self.seq += 1
            return sample_line(self.seq)
        self.waiting.set()
        self.go.wait(5)
        if self.quiet.is_set():
            return b""
        raise OSError("device removed")


class StaleRequests(SessionCase):
    """A request belongs to the connection it was made on: it is never sent to a board connected later."""

    def opener(self, *ports):
        self.made = list(ports)
        return lambda device: self.made.pop(0) if self.made else ScriptedPort([])

    def told(self):
        out = []
        while not self.q.empty():
            event, data = self.q.get_nowait()
            if event in ("download", "files", "recording"):
                out.append((event, data["state"]))
        return sorted(out)

    def ask_while_reading(self, s, first):
        s.connect("b0")
        self.assertTrue(self.link_is("streaming"))
        first.cue.set()
        self.assertTrue(first.waiting.wait(5))        # the board thread is inside read(): nothing is taken now
        s.request_list()
        s.request_download(0)
        s.record(True)

    def test_a_request_is_not_sent_to_the_board_that_connects_after_an_unplug(self):
        first, second = CuePort(), ScriptedPort([sample_line(i) for i in range(30)])
        s = self.start(self.opener(first, second))
        self.ask_while_reading(s, first)
        first.go.set()                                # the port fails before the request is taken
        self.assertTrue(wait_for(lambda: not self.made))
        self.assertTrue(self.link_is("streaming"))
        time.sleep(0.3)
        self.assertEqual(first.written, b"info\n")
        self.assertEqual(second.written, b"info\n")   # no dump, no list
        self.assertFalse(s.status()["recording"])
        self.assertEqual(self.told(), [("download", "error"), ("files", "error"), ("recording", "error")])   # the page is told

    def test_a_request_is_not_sent_to_another_board(self):
        first, second = CuePort(), ScriptedPort([sample_line(i) for i in range(30)])
        allow = boards.Allowlist([{"serial": LISTED, "label": "bench"}, {"serial": OTHER, "label": "spare"}])
        s = self.start(self.opener(first, second), ports=[("COM9", LISTED), ("COM3", OTHER)], allow=allow)
        self.ask_while_reading(s, first)
        s.connect("b1")
        first.quiet.set()
        first.go.set()
        self.assertTrue(wait_for(lambda: not self.made))
        self.assertTrue(self.link_is("streaming"))
        time.sleep(0.3)
        self.assertEqual(second.written, b"info\n")   # no dump, no list
        self.assertFalse(s.status()["recording"])
        self.assertEqual(self.told(), [("download", "error"), ("files", "error"), ("recording", "error")])   # the page is told

    def test_a_board_chosen_after_another_shows_none_of_its_readings(self):
        allow = boards.Allowlist([{"serial": LISTED, "label": "bench"}, {"serial": OTHER, "label": "spare"}])
        s = self.start(lambda device: ScriptedPort([sample_line(i) for i in range(30)]), allow=allow)
        s.connect("b0")
        self.assertTrue(wait_for(lambda: s.status()["samples"]))
        s.connect("b1")                               # not plugged in
        self.assertTrue(self.link_is("unplugged"))
        st = s.status()
        self.assertEqual(st["board"]["id"], "b1")
        self.assertEqual([st[k] for k in ("samples", "rate_hz", "sketch", "recording")], [None] * 4)


    def test_a_request_is_refused_until_the_newly_chosen_board_is_ready(self):
        first, second = CuePort(), ScriptedPort([sample_line(i) for i in range(30)])
        opening, release = threading.Event(), threading.Event()

        def opener(device):
            if device == "COM9":
                return first
            opening.set()
            release.wait(5)                           # the new port takes its time to open
            return second
        allow = boards.Allowlist([{"serial": LISTED, "label": "bench"}, {"serial": OTHER, "label": "spare"}])
        s = self.start(opener, ports=[("COM9", LISTED), ("COM3", OTHER)], allow=allow)
        s.connect("b0")
        self.assertTrue(self.link_is("streaming"))
        self.assertTrue(wait_for(lambda: s.status()["samples"]))
        s.connect("b1")
        st = s.status()
        self.assertEqual((st["link"], st["board"]["id"]), ("connecting", "b1"))   # not the old board's "streaming"
        self.assertIsNone(st["samples"])              # nor the old board's readings under the new board's name
        with self.assertRaises(boards.Refused):
            s.request_download(0)                     # at once, before the old connection has ended
        self.assertTrue(opening.wait(5))
        for ask in (s.request_download, s.request_list, lambda: s.record(True)):
            with self.assertRaises(boards.Refused):
                ask()                                 # while the new port opens
        s.record(False)                               # stopping is never refused
        release.set()
        self.assertTrue(self.link_is("streaming"))
        s.request_list()                              # the new connection has reported: requests are taken
        self.assertTrue(wait_for(lambda: b"list\n" in second.written))
        self.assertNotIn(b"dump", second.written)


class HubQueue(unittest.TestCase):
    def test_a_page_that_stops_reading_is_dropped_and_its_queue_ends(self):
        hub = link.Hub()
        q = hub.subscribe()
        for i in range(450):
            hub.publish("samples", {"i": i})
        items = []
        while not q.empty():
            items.append(q.get_nowait())
        self.assertIs(items[-1], link.Hub.ENDED)
        self.assertEqual(len(items), 400)
        self.assertEqual([d["i"] for _e, d in items[:-1]], list(range(1, 400)))
        hub.publish("samples", {"i": 450})
        self.assertTrue(q.empty())                    # nothing more after the end


class Recording(SessionCase):
    def test_bin_and_csv_names_are_free_together(self):
        with tempfile.TemporaryDirectory() as d:
            (pathlib.Path(d) / "flight-x.csv").write_text("kept", "utf-8")     # a .csv with no .bin
            path = link.unique_path(d, "flight-x", ".bin", also=(".csv",))
            self.assertEqual(path.name, "flight-x-2.bin")

    def test_live_recording_is_a_log_file(self):
        s = self.start(lambda device: fakeboard.FakeBoard(VEH))
        s.connect("b0")
        self.assertTrue(self.link_is("streaming"))
        s.record(True)
        self.assertTrue(wait_for(lambda: s.status()["recording"]))
        time.sleep(0.6)
        s.record(False)
        saved = []
        self.assertTrue(wait_for(lambda: saved.extend(self.events("recording")) or saved))
        folder = pathlib.Path(self.tmp.name)
        log = lf.decode((folder / saved[0]["bin"]).read_bytes())
        rows = [r for r in log["records"] if r["type"] == "data"]
        self.assertEqual(log["header"]["source_flags"], lf.SOURCE_LIVE)
        self.assertEqual(len(rows), saved[0]["samples"])
        self.assertGreater(len(rows), 30)
        self.assertTrue(all(r["pressure_pa"] == 0 for r in rows))      # not measured
        self.assertTrue(all((b["seq"] - a["seq"]) & 0xFFFF == 1 for a, b in zip(rows, rows[1:])))
        self.assertEqual(sorted(p.suffix for p in folder.iterdir()), [".bin", ".csv"])


class Server(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.ports = [("COM3", OTHER), ("COM9", LISTED)]
        allow = boards.Allowlist([{"serial": LISTED, "label": "bench"}])
        cls.httpd, cls.app = server.build(port=0, allow=allow, ports=lambda: list(cls.ports),
                                          opener=lambda device: fakeboard.FakeBoard(VEH),
                                          data_dir=cls.tmp.name)
        cls.port = cls.httpd.server_address[1]
        cls.app.session.start()
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.app.session.stop()
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.tmp.cleanup()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        h = {"Host": "127.0.0.1:%d" % self.port}
        h.update(headers or {})
        conn.request(method, path, body=json.dumps(body) if body is not None else None, headers=h)
        res = conn.getresponse()
        data = res.read()
        conn.close()
        return res.status, data

    def post(self, path, body, **headers):
        return self.request("POST", path, body, {"X-Ares": "1", "Content-Type": "application/json", **headers})

    def test_listens_on_loopback_only(self):
        self.assertEqual(self.httpd.server_address[0], "127.0.0.1")
        self.assertEqual(server.BIND, "127.0.0.1")

    def test_serves_the_page_and_blocks_path_tricks(self):
        self.assertEqual(self.request("GET", "/vehicles/peregrine-1.json")[0], 200)
        for path in ("/../ares/server.py", "/..%2f..%2fLICENSE", "/data/../LICENSE", "/data/..%5Cx",
                     "/data/.hidden", "/api/nothing"):
            self.assertEqual(self.request("GET", path)[0], 404, path)

    def test_other_host_names_are_refused(self):
        for host in ("example.org", "127.0.0.1:1", "attacker.example:%d" % self.port):
            self.assertEqual(self.request("GET", "/api/status", headers={"Host": host})[0], 403, host)

    def test_commands_need_the_page_header_and_origin(self):
        self.assertEqual(self.request("POST", "/api/disconnect", {})[0], 403)
        self.assertEqual(self.post("/api/disconnect", {}, Origin="http://example.org")[0], 403)
        self.assertEqual(self.post("/api/disconnect", {}, Origin="http://127.0.0.1:%d" % self.port)[0], 200)

    def test_no_other_page_may_frame_this_one(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", "/", headers={"Host": "127.0.0.1:%d" % self.port})
        res = conn.getresponse()
        res.read()
        conn.close()
        self.assertEqual(res.getheader("X-Frame-Options"), "DENY")
        self.assertEqual(res.getheader("Content-Security-Policy"), "frame-ancestors 'none'")

    def test_chunked_bodies_and_loose_values_are_refused(self):
        self.assertEqual(self.post("/api/disconnect", {}, **{"Transfer-Encoding": "chunked"})[0], 400)
        for on in ("false", "true", 1, None):
            self.assertEqual(self.post("/api/record", {"on": on})[0], 400, on)

    def test_connect_takes_only_an_allowlist_id(self):
        for board in ("COM3", "COM9", OTHER, LISTED, "b1", "", None, 0, ["b0"]):
            status, data = self.post("/api/connect", {"board": board})
            self.assertEqual(status, 403, repr(board))
        status, _ = self.post("/api/connect", {"board": "b0"})
        self.assertEqual(status, 200)
        self.assertTrue(wait_for(lambda: self.app.session.status()["link"] == "streaming"))
        self.post("/api/disconnect", {})

    def test_list_is_a_command_for_a_connected_board(self):
        self.assertTrue(wait_for(lambda: self.app.session.status()["link"] == "idle"))
        self.assertEqual(self.post("/api/list", {})[0], 403)
        self.assertEqual(self.post("/api/connect", {"board": "b0"})[0], 200)
        self.assertTrue(wait_for(lambda: self.app.session.status()["link"] == "streaming"))
        self.assertEqual(self.post("/api/list", {})[0], 200)
        self.post("/api/disconnect", {})
        self.assertTrue(wait_for(lambda: self.app.session.status()["link"] == "idle"))

    def test_no_response_shows_a_whole_serial(self):
        status, data = self.request("GET", "/api/status")
        self.assertEqual(status, 200)
        text = data.decode()
        info = json.loads(text)
        self.assertEqual([b["hint"] for b in info["boards"]], ["...89AB"])
        self.assertEqual(len(info["refused"]), 1)
        for serial in (LISTED, OTHER):
            self.assertNotIn(serial, text)
            self.assertNotIn(serial.lower(), text.lower())
        self.assertNotIn("COM", text)                     # no port names either

    def test_event_stream_delivers_status_and_samples(self):
        self.post("/api/connect", {"board": "b0"})
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", "/api/events", headers={"Host": "127.0.0.1:%d" % self.port})
        res = conn.getresponse()
        self.assertEqual(res.getheader("Content-Type"), "text/event-stream")
        seen = set()
        end = time.monotonic() + 5
        while time.monotonic() < end and not {"status", "samples"} <= seen:
            line = res.fp.readline().decode().strip()
            if line.startswith("event: "):
                seen.add(line[7:])
        conn.close()
        self.assertTrue({"status", "samples"} <= seen, seen)
        self.post("/api/disconnect", {})

    def test_head_on_the_event_stream_answers_at_once(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("HEAD", "/api/events", headers={"Host": "127.0.0.1:%d" % self.port})
        res = conn.getresponse()
        self.assertEqual((res.status, res.getheader("Content-Type"), res.read()), (200, "text/event-stream", b""))
        self.assertIsNone(res.getheader("Content-Length"))   # a GET's stream has no length to describe
        conn.close()
        # http.client reads no body after a HEAD even if one is sent: read the raw bytes, to the end
        before = set(self.app.hub._subs)
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        sock.sendall(b"HEAD /api/events HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n\r\n" % self.port)
        got = b""
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                break
            got += chunk
        sock.close()
        self.assertTrue(got.endswith(b"\r\n\r\n"), got)         # the headers, then the connection closes
        self.assertNotIn(b"event:", got)
        self.assertEqual(set(self.app.hub._subs), before)          # no stream was started

    def test_a_silent_request_is_dropped_and_the_stream_is_not(self):
        handler = self.httpd.RequestHandlerClass
        self.assertEqual(handler.timeout, 10.0)
        handler.timeout = 0.5
        try:
            # a body announced and never sent: the server closes the connection instead of waiting for ever
            sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
            sock.sendall(("POST /api/record HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nX-Ares: 1\r\n"
                          "Content-Length: 100\r\n\r\n" % self.port).encode())
            start = time.monotonic()
            self.assertEqual(sock.recv(1024), b"")
            self.assertLess(time.monotonic() - start, 4)
            sock.close()
            # the event stream outlives the timeout: it still delivers after three times as long
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
            conn.request("GET", "/api/events", headers={"Host": "127.0.0.1:%d" % self.port})
            res = conn.getresponse()
            end = time.monotonic() + 1.5
            while time.monotonic() < end:
                self.assertTrue(res.fp.readline())
            conn.close()
        finally:
            handler.timeout = 10.0


    def test_a_page_that_falls_behind_is_closed_and_gets_status_again(self):
        hub = self.app.hub
        before = set(hub._subs)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("GET", "/api/events", headers={"Host": "127.0.0.1:%d" % self.port})
        res = conn.getresponse()
        self.assertTrue(wait_for(lambda: hub._subs - before))
        (q,) = hub._subs - before
        big = "x" * 16384
        for _ in range(20000):                        # the page reads nothing: the socket, then the queue fill up
            if q not in hub._subs:
                break
            hub.publish("filler", {"x": big})
        self.assertNotIn(q, hub._subs)
        ended, last, end = False, None, time.monotonic() + 15
        while not ended and time.monotonic() < end:   # what was sent arrives, then the stream ends
            line = res.fp.readline()
            ended = not line
            if line.startswith(b"event: "):
                last = line.decode().strip()
        conn.close()
        self.assertTrue(ended, "the stream of a dropped page stayed open")
        self.assertEqual(last, "event: ended")        # the page is told why, so that it shows reconnecting
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", "/api/events", headers={"Host": "127.0.0.1:%d" % self.port})
        res = conn.getresponse()
        self.assertEqual(res.fp.readline().decode().strip(), "event: status")
        conn.close()


    def test_a_page_that_stops_reading_does_not_hold_its_stream_open(self):
        # a write the page never reads blocks once the socket is full; the stream must end on its own, before the
        # queue fills up and well before the page reads again
        hub = self.app.hub
        before = set(hub._subs)
        sock = socket.socket()
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        sock.connect(("127.0.0.1", self.port))
        self.addCleanup(sock.close)
        with unittest.mock.patch.object(server, "STREAM_WRITE_S", 0.5):     # read when the stream starts
            sock.sendall(b"GET /api/events HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n\r\n" % self.port)
            self.assertTrue(wait_for(lambda: hub._subs - before))
        (q,) = hub._subs - before
        big = {"x": "x" * (1 << 20)}
        for _ in range(100):                          # 100 MB, far more than the socket holds; far fewer than 400 items
            hub.publish("filler", big)
        self.assertTrue(wait_for(lambda: q not in hub._subs, 5), "the stream of a page that stopped reading stayed open")


class FlightComputerStatus(SessionCase):
    """The P, Q, T and W lines of the flight sketch reach the page as `pad` events"""

    def test_a_simulated_flight_computer_sends_the_four_lines(self):
        s = self.start(lambda device: fakeboard.FakeBoard(VEH, sketch="flight", stream=False, pad=True))
        s.connect("b0")
        got = []
        self.assertTrue(wait_for(lambda: got.extend(self.events("pad")) or
                                 {"P", "Q", "T", "W"} <= {e["kind"] for e in got}, 6.0))
        p = [e for e in got if e["kind"] == "P"][-1]
        self.assertEqual((p["state"], p["log"], p["free_kb"], p["arm_ok"]), ("PAD", "download", 5480, 1))
        q = next(e for e in got if e["kind"] == "Q")
        self.assertEqual((q["failed"], q["text"]), (16, "gps"))
        w = next(e for e in got if e["kind"] == "W")
        self.assertIn("download them, or logging stops", w["text"])      # the comma did not cut it
        t = next(e for e in got if e["kind"] == "T")
        self.assertEqual((t["from"], t["to"]), ("BOOT", "PAD"))
        self.assertEqual(s.bad_lines, 0)
        self.assertEqual(s.status()["link"], "silent")                   # no IMU stream: said so, not hidden
        self.assertTrue(s.status()["by_design"])                         # and it is not a fault
        self.assertIn("flight computer", s.status()["message"])

    def test_a_flight_sketch_with_an_odr_in_its_info_is_not_a_fault(self):
        # its info line gives the IMU rate of the log (`odr`), as a streaming sketch gives the rate of its stream
        s = self.start(lambda device: ScriptedPort([(pr.frame("A,flight,1,part=3,odr=104") + "\r\n").encode()]))
        s.connect("b0")
        self.assertTrue(wait_for(lambda: s.status().get("by_design")))
        self.assertEqual(s.status()["link"], "silent")
        self.assertIn("flight computer", s.status()["message"])

    def test_status_lines_alone_name_a_flight_computer(self):
        # the answer to `info` was lost, and the `P` line came
        board = fakeboard.FakeBoard(VEH, sketch="flight", stream=False, pad=True)
        real = board._command
        board._command = lambda text: None if text == "info" else real(text)
        s = self.start(lambda device: board)
        s.connect("b0")
        self.assertTrue(wait_for(lambda: s.status().get("by_design")))
        self.assertIsNone(s.status()["sketch"])
        self.assertIn("flight computer", s.status()["message"])

    def test_a_receiver_that_has_heard_no_frame_is_not_a_fault(self):
        s = self.start(lambda device: ScriptedPort([b"GND status radio=0 rx=0 bad=0 last_rx=never\r\n"]))
        s.connect("b0")
        self.assertTrue(wait_for(lambda: s.status().get("by_design")))
        self.assertIn("LoRa receiver", s.status()["message"])
        self.assertEqual(s.bad_lines, 0)

    def test_a_board_that_has_said_nothing_yet_is_waited_for_and_then_a_fault(self):
        self.assertGreater(link.IDENTIFY_S, 5.0)                         # a receiver's status comes every 5 s
        with unittest.mock.patch.object(link, "IDENTIFY_S", 1.5):
            s = self.start(lambda device: ScriptedPort([b"5,62,0102AB*1234\r\n"]))    # the end of a line cut by the opening
            s.connect("b0")
            self.assertTrue(wait_for(lambda: s.status().get("waiting")))
            self.assertEqual(s.bad_lines, 1)
            self.assertFalse(s.status().get("by_design"))
            self.assertTrue(wait_for(lambda: "no valid samples" in s.status()["message"], 4.0))
            self.assertFalse(s.status().get("waiting"))

    def test_a_sketch_without_an_odr_is_a_fault_only_when_it_reports_an_imu_fault(self):
        info = (pr.frame("A,some_sketch,1,files=1") + "\r\n").encode()
        for imu, by_design in ((None, True), ("0", True), ("1", False), ("2", False)):
            with self.subTest(imu=imu):
                script = [info] + ([(pr.frame("S,1000,%s,0,0,0" % imu) + "\r\n").encode()] if imu else [])
                s = self.start(lambda device: ScriptedPort(list(script)))
                s.connect("b0")
                self.assertTrue(self.link_is("silent"))
                self.assertEqual(bool(s.status().get("by_design")), by_design)
                self.stop()

    def test_a_streaming_sketch_that_stops_or_never_starts_is_a_fault(self):
        info = (pr.frame("A,imu_stream,1,part=1,odr=104") + "\r\n").encode()
        for script in ([info, sample_line(0), sample_line(1)], [info]):
            with self.subTest(lines=len(script)):
                s = self.start(lambda device: ScriptedPort(list(script)))
                s.connect("b0")
                self.assertTrue(self.link_is("silent"))
                self.assertFalse(s.status().get("by_design"))
                self.assertIn("no valid samples", s.status()["message"])
                self.stop()

    def test_a_warn_notice_reaches_the_page_as_a_warning(self):
        lines = ("A,warn,baro_lost,the sensor stopped answering: go is 0 until it is back; check its wiring",
                 "A,warn,landed_inferred,rest,no baro reading", "A,log,resumed,idle", "A,warn,baro_lost")
        s = self.start(lambda device: ScriptedPort([(pr.frame(x) + "\r\n").encode() for x in lines]))
        s.connect("b0")
        got = []
        self.assertTrue(wait_for(lambda: got.extend(self.events("pad")) or len(got) >= 2))
        self.assertTrue(wait_for(lambda: s.bad_lines == 1))              # the one with no text
        got.extend(self.events("pad"))
        self.assertEqual(got, [
            {"kind": "W", "topic": "baro_lost", "text": "the sensor stopped answering: go is 0 until it is back; check its wiring"},
            {"kind": "W", "topic": "landed_inferred", "text": "rest,no baro reading"}])

    def test_a_status_line_that_cannot_be_read_is_counted_not_shown(self):
        script = [(pr.frame("P,1000,PAD,0") + "\r\n").encode(), (pr.frame("T,PAD") + "\r\n").encode()]
        s = self.start(lambda device: ScriptedPort(script))
        s.connect("b0")
        self.assertTrue(wait_for(lambda: s.bad_lines == 2))
        time.sleep(0.1)
        self.assertEqual(self.events("pad"), [])


class ReceiverLines(SessionCase):
    """A ground receiver held open like any allowlisted board: each `L` line becomes a `radio` event."""

    def test_receiver_lines_reach_the_page(self):
        import struct
        from ares import lora

        def lline(rx_ms, seq, verdict="ok", **kw):
            v = dict(type=1, boot=2, seq=seq, state=0, lat_e7=0, lon_e7=0, gps_alt_m=0, baro_agl_m=0, sats=7,
                     vbat_mv=4000, flags=0, self_test=0, fix_age_s=255)
            v.update(kw)
            data = struct.pack("<BHHBiihhBHBBB", *[v[k] for k in lora.FIELDS]) + bytes(8)
            return (pr.frame("L,%d,%s,-905,62,%s" % (rx_ms, verdict, data.hex().upper())) + "\r\n").encode()

        script = [lline(1000, 1), lline(2000, 4, fix_age_s=2, lat_e7=5, lon_e7=6), lline(3000, 5, "replay"),
                  (pr.frame("L,4000,ok,-905") + "\r\n").encode()]
        s = self.start(lambda device: ScriptedPort(script))
        s.connect("b0")
        self.assertTrue(wait_for(lambda: s.bad_lines == 1))            # the short L line
        got = []
        self.assertTrue(wait_for(lambda: got.extend(self.events("radio")) or len(got) == 3))
        self.assertEqual([e["verdict"] for e in got], ["ok", "ok", "replay"])
        self.assertEqual((got[1]["gap"], got[1]["lost"], got[1]["position"]["lat_e7"]), (2, 2, 5))
        self.assertEqual(got[0]["rssi_dbm"], -90.5)
        self.assertTrue(self.link_is("silent"))
        self.assertIn("LoRa receiver", s.status()["message"])
        self.assertTrue(s.status()["by_design"])


class DemoMode(unittest.TestCase):
    def test_demo_uses_only_the_simulated_board(self):
        with tempfile.TemporaryDirectory() as tmp:
            httpd, app = server.build(port=0, demo=True, data_dir=tmp)
            try:
                self.assertTrue(app.session.synthetic)
                self.assertEqual(app.ports(), [("demo", "DEMO00")])
                self.assertEqual([e["label"] for e in app.allow.entries], ["simulated board"])
            finally:
                httpd.server_close()


if __name__ == "__main__":
    unittest.main()
