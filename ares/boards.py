"""Which boards the helper may open: an allowlist of USB serial numbers.

The helper opens a port only when the USB serial number of the device on it is in the local
allowlist (config/boards.local.json, not tracked). Everything else is refused: an unlisted
serial, a device with no serial, an empty or missing allowlist. COM numbers and device paths
are never an identity: they change between plug-ins, so the port is looked up by serial
immediately before it is opened, and no interface takes a port name.

A "never" list in the same file names serials that are refused even if they are also in
the allowlist (for a board in service that must not be disturbed).
"""
import json
import pathlib
import re

CONFIG = pathlib.Path(__file__).resolve().parent.parent / "config" / "boards.local.json"
_SERIAL = re.compile(r"^[0-9A-Z]{6,32}$")


class Refused(Exception):
    """The helper will not open this board, with the reason."""


def normalise(serial):
    """A USB serial number in one spelling: upper case, no separators. None when empty."""
    if not serial or not str(serial).isascii():     # upper() would turn some letters into ASCII
        return None
    s = re.sub(r"[-:\s]", "", str(serial)).upper()
    return s or None


def hint(serial):
    """The last 4 characters of a serial, for display. The full serial is never shown."""
    s = normalise(serial)
    return ("..." + s[-4:]) if s else "none"


class Allowlist:
    def __init__(self, boards=(), never=(), problem=None):
        self.problem = problem
        self.entries = []          # [{"id", "serial", "label"}]
        self.never = set()
        for n in never:
            s = normalise(n)
            if not s or not _SERIAL.match(s):
                raise ValueError("a 'never' entry is not a serial number (exact serials only)")
            self.never.add(s)
        seen = set()
        for i, b in enumerate(boards):
            s = normalise(b.get("serial"))
            if not s or not _SERIAL.match(s):
                raise ValueError("board %d: 'serial' must be the exact USB serial (letters and digits)" % i)
            if s in seen:
                raise ValueError("board %d: serial listed twice" % i)
            seen.add(s)
            self.entries.append({"id": "b%d" % i, "serial": s, "label": str(b.get("label") or "board %d" % i)})

    @classmethod
    def load(cls, path=CONFIG):
        """Read the local allowlist. A missing or broken file gives an empty list (refuse all)."""
        path = pathlib.Path(path)
        if not path.is_file():
            return cls(problem="No allowlist: copy config/boards.example.json to config/boards.local.json "
                               "and enter the USB serial of your board.")
        try:
            cfg = json.loads(path.read_text("utf-8"))
            return cls(cfg.get("boards", []), cfg.get("never", []))
        except OSError as e:
            return cls(problem="The allowlist file cannot be read, so every board is refused: %s"
                               % type(e).__name__)
        except (ValueError, AttributeError, TypeError) as e:
            return cls(problem="The allowlist file is not valid, so every board is refused: %s" % e)

    def entry(self, board_id):
        for e in self.entries:
            if e["id"] == board_id:
                return e
        raise Refused("unknown board id")

    def check(self, serial):
        """The allowlist entry for a serial, or raise Refused."""
        s = normalise(serial)
        if s is None:
            raise Refused("the device has no USB serial number")
        if s in self.never:
            raise Refused("this board is on the never-open list")
        for e in self.entries:
            if e["serial"] == s:      # the whole serial, never a part of it
                return e
        raise Refused("this serial is not on the allowlist")


def system_ports():
    """The serial ports of this machine as (device, serial) pairs. Needs pyserial."""
    from serial.tools import list_ports
    return [(p.device, p.serial_number) for p in list_ports.comports()]


def scan(allow, ports):
    """What is plugged in. Returns (present, refused): present is a list of allowlist entries
    with their current device; refused is a list of display hints for the other ports."""
    present, refused = [], []
    for device, serial in ports:
        try:
            e = allow.check(serial)
            present.append({**e, "device": device})
        except Refused as why:
            refused.append({"hint": hint(serial), "reason": str(why)})
    return present, refused


def locate(allow, board_id, ports):
    """The current device of an allowlisted board, or None when it is not plugged in.
    Raises Refused when the id is unknown or the board is on the never-open list."""
    entry = allow.entry(board_id)
    allow.check(entry["serial"])
    for device, serial in ports:
        if normalise(serial) == entry["serial"]:
            return device
    return None
