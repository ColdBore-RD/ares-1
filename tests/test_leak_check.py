"""The leak check must catch planted samples. Samples are built at run time from pieces,
so that this file itself stays clean."""
import contextlib
import io
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "tools"))
import leak_check  # noqa: E402

J = "".join


def rules(text):
    return sorted({rule for _line, rule, _found in leak_check.generic_hits(text)})


class GenericPatterns(unittest.TestCase):
    def test_hardware_address_with_separators(self):
        self.assertEqual(rules(J(["serial AA", ":BB:CC", ":DD:EE:FF here"])), ["hardware address"])
        self.assertEqual(rules(J(["a4", "-cb-8f", "-00-11-22"])), ["hardware address"])

    def test_bare_hex_is_not_a_hardware_address(self):
        # CRC vectors and hex fixtures must pass: bare serials are the private-term list's job.
        self.assertEqual(rules("AABBCCDDEEFF 0123456789ABCDEF 29B1"), [])
        self.assertEqual(rules("2026-12-02 12:30:05"), [])

    def test_user_paths(self):
        self.assertEqual(rules(J(["C", ":", "\\", "Users", "\\", "someone"])), ["drive path"])
        self.assertEqual(rules(J(["/ho", "me/", "someone/x"])), ["home path"])
        self.assertEqual(rules(J(["/Us", "ers/", "someone"])), ["home path"])
        self.assertEqual(rules("http://127.0.0.1:8765/ and https://example.org/a"), [])

    def test_private_network(self):
        self.assertEqual(rules(J(["host.example", ".ts", ".net"])), ["private network name"])
        self.assertEqual(rules(J(["192", ".168", ".1.20"])), ["private IPv4"])
        self.assertEqual(rules(J(["10", ".0.0", ".5"])), ["private IPv4"])
        self.assertEqual(rules(J(["100", ".101", ".1.1"])), ["private IPv4"])
        self.assertEqual(rules("127.0.0.1 and 0.0.0.0 and 8.8.8.8 and version 10.0.26200"), [])

    def test_email(self):
        self.assertEqual(rules(J(["someone", "@", "example", ".org"])), ["email address"])
        self.assertEqual(rules("three@0.180.0 @fontsource/orbitron a@b.T @media"), [])

    def test_coordinates(self):
        self.assertEqual(rules(J(["at 48", ".85837, 2", ".29448"])), ["coordinates"])
        self.assertEqual(rules(J(["lat", "itude: -33", ".8568"])), ["coordinates"])
        self.assertEqual(rules(J(["lat", "_e7 = 488583700"])), ["coordinates"])
        # synthetic positions near 0,0 pass
        self.assertEqual(rules("0.00012, -0.00034 and lat: 0.0004 and lat_e7 = 1200"), [])


class PrivateTerms(unittest.TestCase):
    TERM = J(["0123", "ABCD", "4567"])

    def test_term_found_in_text_binary_and_file_name(self):
        terms = [self.TERM.lower()]
        self.assertTrue(leak_check.check_bytes("a.txt", b"serial " + self.TERM.encode(), terms))
        self.assertTrue(leak_check.check_bytes("a.bin", b"\0\1\2" + self.TERM.lower().encode() + b"\0", terms))
        self.assertTrue(leak_check.check_bytes("x-" + self.TERM + ".txt", b"clean", terms))
        self.assertEqual(leak_check.check_bytes("a.txt", b"clean", terms), [])

    def test_term_is_still_caught_in_every_excluded_path(self):
        terms = [self.TERM.lower()]
        self.assertTrue(leak_check.GENERIC_EXCLUDED)
        for prefix in leak_check.GENERIC_EXCLUDED:
            rel = prefix + "lib.min.js"
            body = J(["x=1;// ", "192", ".168", ".1.20 "]).encode()
            # the generic pattern is skipped there ...
            self.assertEqual(leak_check.check_bytes(rel, body, terms), [])
            # ... but a planted serial is not
            hits = leak_check.check_bytes(rel, body + self.TERM.encode(), terms)
            self.assertEqual([h[2] for h in hits], ["private term"])

    def test_terms_file_layout(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "terms.txt"
            path.write_text("# comment\n\n  " + self.TERM + "  \n", "utf-8")
            self.assertEqual(leak_check.load_terms(path), [self.TERM.lower()])
            self.assertEqual(leak_check.load_terms(pathlib.Path(tmp) / "absent.txt"), [])

    def test_png_metadata_is_checked(self):
        import struct
        import zlib

        def chunk(kind, body):
            return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

        png = b"\x89PNG\r\n\x1a\n" + chunk(b"tEXt", b"Author\0" + J(["someone", "@", "example", ".org"]).encode())
        self.assertEqual([h[2] for h in leak_check.check_bytes("shot.png", png, [])], ["email address"])


class CommandLine(unittest.TestCase):
    def test_exit_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            clean = pathlib.Path(tmp) / "clean.txt"
            clean.write_text("nothing to see\n", "utf-8")
            dirty = pathlib.Path(tmp) / "dirty.txt"
            dirty.write_text(J(["see ", "/ho", "me/", "someone\n"]), "utf-8")
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(leak_check.main([str(clean)]), 0)
                self.assertEqual(leak_check.main([str(dirty)]), 1)
            self.assertIn("[home path]", out.getvalue())


if __name__ == "__main__":
    unittest.main()
