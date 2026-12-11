"""The local helper: a small web server on 127.0.0.1 that serves the page, a live event
stream, and the commands that touch the USB port.

It listens on the loopback address only. There is no option to listen elsewhere.
Requests must name this server in their Host header (so a hostile web page cannot reach it
through a DNS trick), and commands must carry a header that only this page sends.
"""
import json
import mimetypes
import pathlib
import queue
import re
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import boards, link, vehicle

ROOT = pathlib.Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
DATA = ROOT / "data"
BIND = "127.0.0.1"                      # loopback only, on purpose: do not make this an option
STREAM_WRITE_S = 5.0                    # an event stream write blocked this long (the page stopped reading) closes it
_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")
_TYPES = {".js": "text/javascript", ".mjs": "text/javascript", ".json": "application/json",
          ".css": "text/css", ".html": "text/html; charset=utf-8", ".svg": "image/svg+xml",
          ".woff2": "font/woff2", ".bin": "application/octet-stream", ".csv": "text/csv",
          ".png": "image/png", ".txt": "text/plain; charset=utf-8", ".md": "text/plain; charset=utf-8"}


class App:
    def __init__(self, allow, session, hub, web_dir=WEB, data_dir=DATA, ports=boards.system_ports,
                 demo=False):
        self.allow, self.session, self.hub = allow, session, hub
        self.web_dir, self.data_dir = pathlib.Path(web_dir), pathlib.Path(data_dir)
        self.ports, self.demo = ports, demo

    def overview(self):
        """What the page shows about boards: labels and 4-character hints, never a full serial."""
        try:
            present, refused = boards.scan(self.allow, self.ports())
            problem = self.allow.problem
        except Exception as e:
            present, refused, problem = [], [], "Cannot list serial ports: %s" % e
        return {
            "status": self.session.status(), "demo": self.demo, "problem": problem,
            "boards": [{"id": b["id"], "label": b["label"], "hint": boards.hint(b["serial"])} for b in present],
            "refused": refused, "allowlisted": len(self.allow.entries),
        }

    def files(self):
        out = []
        if self.data_dir.is_dir():
            for p in sorted(self.data_dir.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
                if p.is_file() and p.suffix in (".bin", ".csv") and _SAFE_NAME.match(p.name):
                    out.append({"name": p.name, "bytes": p.stat().st_size, "modified": int(p.stat().st_mtime)})
        return out


def make_handler(app, port):
    allowed_hosts = {"127.0.0.1:%d" % port, "localhost:%d" % port}
    origins = {"http://" + h for h in allowed_hosts}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "ares-1"
        timeout = 10.0      # seconds a request may sit silent; the event stream clears it

        def log_message(self, *args):       # quiet: the terminal shows the address once
            pass

        # ---- helpers ----
        def _send(self, code, body=b"", ctype="text/plain; charset=utf-8", extra=()):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")          # no other page may frame this one
            self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
            for k, v in extra:
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, obj, code=200):
            self._send(code, json.dumps(obj).encode("utf-8"), "application/json")

        def _host_ok(self):
            if self.headers.get("Host", "") in allowed_hosts:
                return True
            self._send(403, b"This server answers only as 127.0.0.1 or localhost.\n")
            return False

        def _file(self, base, rel):
            base = base.resolve()
            try:
                path = (base / rel).resolve()
                path.relative_to(base)
            except (ValueError, OSError):
                return self._send(404, b"Not found.\n")
            if path.is_dir():
                path = path / "index.html"
            if not path.is_file():
                return self._send(404, b"Not found.\n")
            ctype = _TYPES.get(path.suffix.lower()) or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            self._send(200, path.read_bytes(), ctype)

        # ---- routes ----
        def do_GET(self):
            if not self._host_ok():
                return
            path = self.path.split("?", 1)[0]
            if path == "/api/status":
                return self._json(app.overview())
            if path == "/api/saved":
                return self._json({"files": app.files()})
            if path == "/api/events":
                return self._events()
            if path.startswith("/data/"):
                name = path[6:]
                if not _SAFE_NAME.match(name):
                    return self._send(404, b"Not found.\n")
                return self._file(app.data_dir, name)
            if path.startswith("/api/"):
                return self._send(404, b"Not found.\n")
            return self._file(app.web_dir, path.lstrip("/") or "index.html")

        do_HEAD = do_GET

        def do_POST(self):
            # Take the request body off the connection first, so that a refused request
            # cannot leave bytes behind that would be read as the next request.
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if not 0 <= length <= 4096 or self.headers.get("Transfer-Encoding"):
                self.close_connection = True
                return self._send(400, b"Bad request.\n")
            raw = self.rfile.read(length)
            if not self._host_ok():
                return
            origin = self.headers.get("Origin")
            if self.headers.get("X-Ares") != "1" or (origin is not None and origin not in origins):
                return self._send(403, b"Commands are accepted only from this page.\n")
            try:
                body = json.loads(raw or b"{}")
            except ValueError:
                body = None
            if not isinstance(body, dict):
                return self._json({"ok": False, "message": "Bad request."}, 400)
            path = self.path.split("?", 1)[0]
            try:
                if path == "/api/connect":
                    # Only an id from the allowlist is accepted. There is no way to name a port.
                    entry = app.session.connect(str(body.get("board", "")))
                    return self._json({"ok": True, "label": entry["label"]})
                if path == "/api/disconnect":
                    app.session.disconnect()
                    return self._json({"ok": True})
                if path == "/api/download":
                    app.session.request_download(int(body.get("index", 0)))
                    return self._json({"ok": True})
                if path == "/api/list":
                    app.session.request_list()
                    return self._json({"ok": True})
                if path == "/api/record":
                    if not isinstance(body.get("on"), bool):
                        raise ValueError("on must be true or false")
                    app.session.record(body["on"])
                    return self._json({"ok": True})
            except boards.Refused as why:
                return self._json({"ok": False, "message": "Refused: %s." % why}, 403)
            except (ValueError, TypeError):
                return self._json({"ok": False, "message": "Bad request."}, 400)
            return self._send(404, b"Not found.\n")

        def _events(self):
            """Server-sent events: status, samples, download progress."""
            if self.command == "HEAD":
                # the headers of the stream only, never the stream. No Content-Length: on a HEAD it would describe
                # the body of a GET, and the stream has no length
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                return
            self.connection.settimeout(None)   # the stream is long-lived; the 1 s keep-alive finds a gone page
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            # a page that stops reading fills the socket and blocks the write: a timeout ends the stream instead
            self.connection.settimeout(STREAM_WRITE_S)
            q = app.hub.subscribe()
            try:
                self._event("status", app.session.status())
                while True:
                    try:
                        item = q.get(timeout=1.0)
                    except queue.Empty:
                        self.wfile.write(b": alive\n\n")   # also finds out that the page has gone
                        self.wfile.flush()
                        continue
                    if item is link.Hub.ENDED:   # the page fell behind and was dropped: say so, and close
                        self._event("ended", {"message": "The page fell behind the helper. Reconnecting."})
                        return                  # the browser connects again and gets the current status
                    self._event(*item)
            except OSError:
                pass
            finally:
                app.hub.unsubscribe(q)

        def _event(self, event, data):
            self.wfile.write(("event: %s\ndata: %s\n\n" % (event, json.dumps(data))).encode("utf-8"))
            self.wfile.flush()

    return Handler


def build(port=8765, demo=False, allow=None, ports=None, opener=None, data_dir=DATA, web_dir=WEB):
    """Create the server and its session (not yet started). Returns (httpd, app)."""
    veh = vehicle.load()
    hub = link.Hub()
    if demo:
        from . import fakeboard
        demo_log = (web_dir / "demo" / "synthetic-flight.bin")
        log = demo_log.read_bytes() if demo_log.is_file() else b""
        allow = boards.Allowlist([{"serial": "DEMO00", "label": "simulated board"}])
        ports = lambda: [("demo", "DEMO00")]
        # the demo log counts as a launch file, so the list shows the marks and a download is acknowledged
        opener = lambda device: fakeboard.FakeBoard(veh, log, files=[(log, True)] if log else None)
    else:
        allow = allow if allow is not None else boards.Allowlist.load()
        ports = ports or boards.system_ports
        opener = opener or link.open_port
    session = link.Session(hub, allow, veh, data_dir, ports=ports, opener=opener, synthetic=demo)
    app = App(allow, session, hub, web_dir=web_dir, data_dir=data_dir, ports=ports, demo=demo)
    httpd = ThreadingHTTPServer((BIND, port), make_handler(app, port))
    httpd.daemon_threads = True
    if port == 0:  # tests: the system picked a port, so the handler must know it
        httpd.RequestHandlerClass = make_handler(app, httpd.server_address[1])
    return httpd, app


def main(args):
    try:
        httpd, app = build(args.port, args.demo)
    except OSError as e:
        print("Cannot start on port %d: %s" % (args.port, e))
        return 2
    app.session.start()
    url = "http://%s:%d/" % (BIND, httpd.server_address[1])
    print("ares-1 helper on %s  (Ctrl+C stops it)" % url)
    if args.demo:
        print("Demo: a simulated board. All data is synthetic.")
        app.session.connect("b0")
    else:
        if app.allow.problem:
            print(app.allow.problem)
        present, refused = boards.scan(app.allow, app.ports())
        if len(present) == 1:
            app.session.connect(present[0]["id"])
            print("Connecting to %s (%s)." % (present[0]["label"], boards.hint(present[0]["serial"])))
        elif not present:
            print("No allowlisted board is plugged in. %d other port(s) refused." % len(refused))
    if not args.no_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        app.session.stop()
        app.session.join(timeout=2)
        httpd.server_close()
    return 0
