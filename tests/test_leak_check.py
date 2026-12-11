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
        self.assertEqual(rules(J(["192", ".168", ".1.20"])), ["IP address"])
        self.assertEqual(rules(J(["10", ".0.0", ".5"])), ["IP address"])
        self.assertEqual(rules(J(["100", ".101", ".1.1"])), ["IP address"])
        self.assertEqual(rules(J(["a public one: 93.184", ".216.34"])), ["IP address"])
        self.assertEqual(rules(J(["203.0", ".113.9:8080"])), ["IP address"])
        self.assertEqual(rules("127.0.0.1 and 0.0.0.0 and 8.8.8.8 and version 10.0.26200 and 1.2.3"), [])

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


class History(unittest.TestCase):
    """A leak that was committed and then deleted is still in the history that a push publishes."""

    def git(self, root, *args):
        import subprocess
        subprocess.run(["git", "-C", str(root), "-c", "commit.gpgsign=false", "-c", "core.hooksPath=",
                        "-c", "user.name=Test", "-c", "user.email=test@invalid", *args],
                       check=True, capture_output=True)

    def test_deleted_file_and_tag_message_are_found(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            self.git(root, "init", "-q")
            (root / "note.txt").write_text(J(["host at 198.51", ".100.7\n"]), "utf-8")
            self.git(root, "add", "note.txt")
            self.git(root, "commit", "-q", "-m", "add a note")
            self.git(root, "rm", "-q", "note.txt")
            (root / "ok.txt").write_text("nothing here\n", "utf-8")
            self.git(root, "add", "ok.txt")
            self.git(root, "commit", "-q", "-m", "remove the note")
            self.git(root, "tag", "-a", "v0", "-m", J(["built in /ho", "me/", "someone"]))
            hits, versions = leak_check.history_hits(["zz-private-term"], root)
            found = sorted((where.split("@")[0], rule) for where, _line, rule, _found in hits)
            self.assertEqual(found, [("note.txt", "IP address"), ("tag messages", "home path")])
            self.assertEqual(versions, 2)

    def test_identity_is_checked_against_private_terms_only(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            self.git(root, "init", "-q")
            (root / "ok.txt").write_text("nothing here\n", "utf-8")
            self.git(root, "add", "ok.txt")
            self.git(root, "commit", "-q", "-m", "first")
            self.assertEqual(leak_check.history_hits([], root)[0], [])      # the address alone passes
            hits, _ = leak_check.history_hits(["test@invalid"], root)
            self.assertEqual({where for where, *_ in hits}, {"commit identity"})

    def test_accepted_identity_is_left_out_of_the_identity_check_only(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            self.git(root, "init", "-q")
            (root / "ok.txt").write_text("nothing here\n", "utf-8")
            self.git(root, "add", "ok.txt")
            self.git(root, "commit", "-q", "-m", "mentions test@invalid")
            hits, _ = leak_check.history_hits(["test@invalid"], root, allowed_identities=["test <test@invalid>"])
            self.assertEqual({where for where, *_ in hits}, {"commit messages"})
            hits, _ = leak_check.history_hits(["test@invalid"], root, allowed_identities=["other <x@invalid>"])
            self.assertIn("commit identity", {where for where, *_ in hits})

    def test_allowed_identities_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = pathlib.Path(d) / "allow.txt"
            path.write_text("# comment\nSomeone <A@INVALID>\n\n", "utf-8")
            self.assertEqual(leak_check.load_allowed_identities(path), {"someone <a@invalid>"})
            self.assertEqual(leak_check.load_allowed_identities(pathlib.Path(d) / "absent.txt"), set())


if __name__ == "__main__":
    unittest.main()
