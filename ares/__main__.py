"""Command line: python -m ares [serve|synth|decode] ...

    python -m ares                  start the helper and open the page (same as "serve")
    python -m ares serve --demo     no hardware: a simulated board feeds the live view
    python -m ares synth --out F    write a synthetic flight log
    python -m ares decode F.bin     write F.csv next to a log file
"""
import argparse
import pathlib
import sys


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m ares", description="ares-1 flight data viewer")
    sub = ap.add_subparsers(dest="cmd")

    s = sub.add_parser("serve", help="start the local helper (default)")
    s.add_argument("--demo", action="store_true", help="use a simulated board (no hardware)")
    s.add_argument("--port", type=int, default=8765, help="TCP port on 127.0.0.1")
    s.add_argument("--no-browser", action="store_true", help="do not open the page")

    g = sub.add_parser("synth", help="write a synthetic flight log")
    g.add_argument("--out", required=True)
    g.add_argument("--profile", choices=["demo", "short"], default="demo")
    g.add_argument("--seed", type=int, default=1)
    g.add_argument("--trajectory", help="CSV: time, altitude, velocity, axial acceleration")
    g.add_argument("--no-restart", action="store_true", help="leave out the restart and the stall")

    d = sub.add_parser("decode", help="decode a .bin log to .csv")
    d.add_argument("file")
    d.add_argument("--vehicle", default="peregrine-1")

    args = ap.parse_args(argv if argv is not None else sys.argv[1:] or ["serve"])
    if args.cmd == "synth":
        from . import synth
        return synth.main(args)
    if args.cmd == "decode":
        from . import csvio, logformat, vehicle
        src = pathlib.Path(args.file)
        log = logformat.decode(src.read_bytes())
        dst = src.with_suffix(".csv")
        with open(dst, "x", encoding="utf-8", newline="\n") as f:  # never overwrite
            f.write(csvio.to_csv(log, vehicle.load(args.vehicle), src.name))
        bad = sum(1 for r in log["records"] if r["type"] == "corrupt")
        print("wrote %s: %d records, %d failed their check" % (dst.name, len(log["records"]), bad))
        return 0
    from . import server
    return server.main(args)


if __name__ == "__main__":
    sys.exit(main())
