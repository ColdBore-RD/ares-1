"""The USB helper, tested with a fake port list and fake serial input. No hardware, no pyserial."""
import http.client
import json
import pathlib
import sys
import tempfile
import threading
import time
import types
import unittest

from ares import boards, fakeboard, link, logformat as lf, protocol as pr, server, synth, vehicle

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
            a = link.save_download(tmp, self.LOG, VEH, stamp="20260101-120000")
            b = link.save_download(tmp, self.LOG[:320], VEH, stamp="20260101-120000")
            self.assertEqual(a[0].name, "flight-20260101-120000.bin")
            self.assertEqual(b[0].name, "flight-20260101-120000-2.bin")
            self.assertEqual(a[0].read_bytes(), self.LOG)
            self.assertEqual(len(list(pathlib.Path(tmp).iterdir())), 4)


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
