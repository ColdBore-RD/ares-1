"""Leak check: stop content that names a person, a machine or a place from entering the repository.

    python tools/leak_check.py FILE...           check these files
    python tools/leak_check.py --all             check every file that git tracks
    python tools/leak_check.py --commit-msg FILE check a commit message
    python tools/leak_check.py --history         check every commit: all file versions, messages,
                                                 author and committer names, tags, ref names

Two kinds of rule:
  1. Generic patterns (below): hardware addresses, user-profile paths, private network
     names, IP addresses, email addresses, map coordinates.
  2. Private terms: exact strings listed in tools/leak-terms.local.txt, one per line.
     That file is not tracked. tools/leak-terms.example.txt shows the layout.

Accepted commit identities: exact "Name <address>" lines in tools/leak-allow-identities.local.txt
(not tracked) are left out of the identity check, for example the identity GitHub writes on the
merge commits of its merge button. Only the commit identity check reads this file; a term found
anywhere else is still a hit.

Limits: names of people and machines, and serial numbers written without separators, are
found only through the private terms, so only on a machine that has that file. CI runs the
generic patterns alone. A coordinate with fewer than four decimals is not found.

Generic patterns are skipped for the paths in GENERIC_EXCLUDED. Private terms are checked
everywhere, including those paths and binary files. There is no inline "allow" comment.

Exit status: 0 clean, 1 at least one hit, 2 could not run (git failed).
"""
import argparse
import pathlib
import re
import struct
import subprocess
import sys
import zlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
TERMS_FILE = ROOT / "tools" / "leak-terms.local.txt"
ALLOW_IDENTITIES_FILE = ROOT / "tools" / "leak-allow-identities.local.txt"

# Paths (prefixes, forward slashes) where the generic patterns are not applied, and why.
GENERIC_EXCLUDED = {
    "web/vendor/three/": "minified third-party code: its numeric constants match the coordinate "
                         "pattern; private terms are still checked",
}

_OCTET = r"(?:25[0-5]|2[0-4]\d|1?\d?\d)"
GENERIC = [
    # Colon- or dash-separated only: a bare 12-digit hex pattern would match hex fixtures.
    ("hardware address", r"(?<![0-9A-Fa-f:-])(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}(?![0-9A-Fa-f:-])"),
    ("drive path", r"(?<![A-Za-z0-9])[A-Za-z]:[\\/](?![/\s])"),
    ("home path", r"/home/[a-z_][\w.-]*|/Users/[A-Za-z]"),
    ("private network name", r"\.ts\.net\b|\btail[0-9a-f]{5,8}\b|\.local\b(?=[:/])|[.]lan\b"),
    # Every dotted quad except the loopback address, the all-zero address and one well-known
    # public resolver (8.8.8.8), which names nobody's machine.
    ("IP address", r"(?<![\d.])(?!(?:127\.0\.0\.1|0\.0\.0\.0|8\.8\.8\.8)(?![\d.]))%s\.%s\.%s\.%s(?![\d.])"
                   % ((_OCTET,) * 4)),
    ("email address", r"[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,}\b"),
]
_COORD_PAIR = re.compile(r"(?<![\d.])(-?\d{1,3}\.\d{4,})\s*[,;]\s*(-?\d{1,3}\.\d{4,})(?!\d)")
_COORD_LABEL = re.compile(r"\b(lat|lon|lng|latitude|longitude)\w*[\"']?\s*[:=]\s*(-?\d{1,3}\.\d{3,})", re.I)
_COORD_E7 = re.compile(r"\b(?:lat|lon)_e7[\"']?\s*[:=]\s*(-?\d{8,10})\b", re.I)
_RULES = [(label, re.compile(rx)) for label, rx in GENERIC]


def load_terms(path=TERMS_FILE):
    """Private terms, lower-cased. An absent file means no private terms (as in CI)."""
    if not path.is_file():
        return []
    out = []
    for line in path.read_text("utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            out.append(line.lower())
    return out


def load_allowed_identities(path=ALLOW_IDENTITIES_FILE):
    """Accepted commit identities, exact "Name <address>" lines, lower-cased."""
    return set(load_terms(path))


def png_text(data):
    """The metadata chunks of a PNG as text (pixel data is skipped)."""
    out, i = [], 8
    while i + 8 <= len(data):
        size, kind = struct.unpack(">I4s", data[i:i + 8])
        body = data[i + 8:i + 8 + size]
        if kind in (b"tEXt", b"iTXt", b"eXIf", b"tIME"):
            out.append(body)
        elif kind == b"zTXt":
            key, _, rest = body.partition(b"\0")
            try:
                out += [key, zlib.decompress(rest[1:])]
            except zlib.error:
                out.append(rest)
        i += 12 + size
    return b"\n".join(out).decode("latin-1").replace("\0", " ")


def _near_origin(lat, lon):
    return abs(lat) < 1.0 and abs(lon) < 1.0


def generic_hits(text):
    """Yield (line, rule, match) for every generic pattern found in text."""
    def line_of(pos):
        return text.count("\n", 0, pos) + 1

    for label, rx in _RULES:
        for m in rx.finditer(text):
            yield line_of(m.start()), label, m.group(0)
    # Coordinates: any plausible latitude/longitude that is not within one degree of 0,0.
    # Synthetic positions in this repository stay near 0,0 so that they pass.
    for m in _COORD_PAIR.finditer(text):
        a, b = float(m.group(1)), float(m.group(2))
        if abs(a) <= 90 and abs(b) <= 180 and not _near_origin(a, b):
            yield line_of(m.start()), "coordinates", m.group(0)
    for m in _COORD_LABEL.finditer(text):
        if abs(float(m.group(2))) >= 1.0:
            yield line_of(m.start()), "coordinates", m.group(0)
    for m in _COORD_E7.finditer(text):
        if abs(int(m.group(1))) >= 10_000_000:
            yield line_of(m.start()), "coordinates", m.group(0)


def term_hits(data, terms):
    """Yield (line, rule, match) for every private term found in bytes (case-insensitive)."""
    low = data.lower()
    for term in terms:
        needle = term.encode("utf-8")
        start = 0
        while True:
            pos = low.find(needle, start)
            if pos < 0:
                break
            yield data.count(b"\n", 0, pos) + 1, "private term", term
            start = pos + len(needle)


def excluded(rel):
    return any(rel.startswith(prefix) for prefix in GENERIC_EXCLUDED)   # "path@commit" too


def check_bytes(rel, data, terms):
    """All hits for one file. rel is the path inside the repository, forward slashes."""
    hits = list(term_hits(rel.encode("utf-8"), terms))
    hits += list(term_hits(data, terms))
    if data.startswith(b"\x89PNG"):
        text = png_text(data)
    elif b"\0" in data[:8192]:
        text = ""  # other binary: private terms only
    else:
        text = data.decode("utf-8", "replace")
    if not excluded(rel):
        hits += list(generic_hits(rel))
        hits += list(generic_hits(text))
    return [(rel, line, rule, found) for line, rule, found in hits]


def check_text(where, text, terms):
    hits = list(generic_hits(text)) + list(term_hits(text.encode("utf-8"), terms))
    return [(where, line, rule, found) for line, rule, found in hits]


def mask(found):
    """Enough of the match to find it, without printing the whole value into a log."""
    return found if len(found) <= 4 else found[:3] + "..." + found[-1:]


def _git(*args, root=None):
    return subprocess.run(["git", "-C", str(root or ROOT), *args], check=True, capture_output=True,
                          text=True, encoding="utf-8").stdout


def history_hits(terms, root=None, allowed_identities=None):
    """Hits in everything a push would publish: every version of every file in every commit,
    commit and tag messages, ref names, and (private terms only) author and committer names.
    Returns (hits, number of file versions read)."""
    root = root or ROOT
    hits = check_text("commit messages", _git("log", "--all", "--format=%B", root=root), terms)
    hits += check_text("ref names", _git("for-each-ref", "--format=%(refname:short)", root=root), terms)
    hits += check_text("tag messages", _git("for-each-ref", "--format=%(contents)", "refs/tags", root=root), terms)
    # The commit identity is an address on purpose, so only the private terms apply to it.
    allowed = load_allowed_identities() if allowed_identities is None else set(allowed_identities)
    who = "\n".join(line for line in _git("log", "--all", "--format=%an <%ae>%n%cn <%ce>", root=root).splitlines()
                    if line.strip().lower() not in allowed)
    hits += [("commit identity", line, rule, found)
             for line, rule, found in term_hits(who.encode("utf-8"), terms)]
    blobs = {}
    for commit in _git("rev-list", "--all", root=root).split():
        for entry in _git("ls-tree", "-r", "-z", commit, root=root).split("\0"):
            meta, _, path = entry.partition("\t")
            parts = meta.split()
            if len(parts) == 3 and parts[1] == "blob":
                blobs.setdefault((parts[2], path), commit)
    for (sha, path), commit in sorted(blobs.items(), key=lambda kv: kv[0][1]):
        data = subprocess.run(["git", "-C", str(root), "cat-file", "blob", sha],
                              check=True, capture_output=True).stdout
        hits += check_bytes("%s@%s" % (path, commit[:7]), data, terms)
    return hits, len(blobs)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("files", nargs="*")
    ap.add_argument("--all", action="store_true", help="check every tracked file")
    ap.add_argument("--commit-msg", metavar="FILE", help="check a commit message file")
    ap.add_argument("--history", action="store_true", help="check commit messages and ref names")
    args = ap.parse_args(argv)
    terms = load_terms()
    hits = []

    files = list(args.files)
    if args.all:
        files += _git("ls-files", "-z").split("\0")
    seen = 0
    for name in files:
        if not name:
            continue
        path = pathlib.Path(name)
        if not path.is_absolute():
            path = ROOT / path
        if not path.is_file():
            continue
        try:
            rel = path.resolve().relative_to(ROOT).as_posix()
        except ValueError:
            rel = path.name
        seen += 1
        hits += check_bytes(rel, path.read_bytes(), terms)

    if args.commit_msg:
        hits += check_text("commit message", pathlib.Path(args.commit_msg).read_text("utf-8", "replace"), terms)
        try:
            hits += check_text("branch name", _git("symbolic-ref", "--short", "-q", "HEAD"), terms)
        except subprocess.CalledProcessError:
            pass                                   # detached HEAD (a rebase): no branch to name
    versions = 0
    if args.history:
        more, versions = history_hits(terms)
        hits += more

    for where, line, rule, found in hits:
        print(f"LEAK {where}:{line}  [{rule}]  {mask(found)}")
    note = "" if terms else " (no private term list on this machine)"
    past = f", {versions} file versions in history" if args.history else ""
    print(f"leak check: {seen} files{past}, {len(hits)} hits{note}")
    return 1 if hits else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except subprocess.CalledProcessError as e:
        print("leak check could not run: git %s failed" % " ".join(e.cmd[3:4]))
        sys.exit(2)
    except OSError as e:                       # git itself is missing
        print("leak check could not run: %s" % type(e).__name__)
        sys.exit(2)
