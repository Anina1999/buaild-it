"""Versions, ranges, names and bodies (spec §3, §4; stage 2 Ecosystems and Versions)."""
import unittest

from app import validate
from app.catalog import Package
from app.validate import Invalid
from app.versions import key


class Versions(unittest.TestCase):
    """Cases written from the spec's text, ecosystem by ecosystem."""

    def accepts(self, kind, good, bad):
        for text in good:
            self.assertIsNotNone(key(kind, text), (kind, text))
        for text in bad:
            self.assertIsNone(key(kind, text), (kind, text))

    def chain(self, kind, *texts):
        """Each version strictly older than the next."""
        for older, newer in zip(texts, texts[1:]):
            self.assertLess(key(kind, older), key(kind, newer), (kind, older, newer))

    def same(self, kind, *texts):
        self.assertEqual(len({key(kind, t) for t in texts}), 1, (kind, texts))
        self.assertIsNotNone(key(kind, texts[0]))

    def test_plain(self):
        self.accepts("plain", ("0.0.0", "1.2.3", "999999999.0.10", "10.0.0"),
                     ("1.2", "1.2.3.4", "01.2.3", "1.02.3", "1.2.03", "1000000000.0.0", "v1.2.3",
                      "1.2.3 ", " 1.2.3", "1.2.3\n", "1.2.-3", "", "1..3", "١.٢.٣", None, 1, 1.2,
                      "1.2.3-rc1", "1.2.3+b"))
        self.chain("plain", "0.0.9", "0.1.0", "1.2.9", "1.3.0", "1.9.0", "1.10.0", "9.9.9", "10.0.0")

    def test_wren(self):
        self.accepts("wren", ("1.4.0", "1.4.0-rc.2", "1.4.0+exp.7", "1.4.0-rc.2+exp.7", "1.0.0-0",
                              "1.0.0-x-y.z--", "1.0.0+01.002", "1.0.0-a1b"),
                     ("1.4", "1.4.0-", "1.4.0-rc..2", "1.4.0+", "1.4.0-01", "1.4.0-rc.01",
                      "1.4.0-1234567890", "01.4.0", "1.4.0-rc_1", "1.4.0-é", "1.4.0+b+c"))
        # spec rule 3: a numeric identifier is newer than an alphanumeric one (unlike semver)
        self.chain("wren", "1.0.0-alpha", "1.0.0-alpha.beta", "1.0.0-alpha.1", "1.0.0-beta",
                   "1.0.0-beta.2", "1.0.0-beta.11", "1.0.0-rc.1", "1.0.0", "1.0.1-0", "1.0.1")
        self.chain("wren", "2.0.0-a", "2.0.0-z", "2.0.0-0", "2.0.0-1")
        self.chain("wren", "2.0.0-B", "2.0.0-a")                  # strings, character codes
        self.same("wren", "1.4.0", "1.4.0+exp.7", "1.4.0+1")
        self.same("wren", "1.4.0-rc.2", "1.4.0-rc.2+b")

    def test_heron(self):
        self.accepts("heron", ("2.0", "1.4.2", "1!0.3", "2.0rc1", "2.0.post3", "3.1.dev0", "1",
                               "1.2.3.4.5", "0!0", "2.0a0", "2.0b12"),
                     ("1.2.3.4.5.6", "2.0rc", "2.0.post", "2.0-rc1", "2.0rc1.post1", "01.0",
                      "1!", "!1.0", "2.0c1", "2.0.dev01", "v2.0", "2.0 ", "1.0.", ".1"))
        self.chain("heron", "1.0.dev0", "1.0a1", "1.0b1", "1.0rc1", "1.0", "1.0.post1", "1.0.1")
        self.chain("heron", "1.0a1", "1.0a2", "1.0a10")
        self.chain("heron", "9.0", "1!0.1")
        self.same("heron", "1.0", "1.0.0", "0!1.0", "1.0.0.0.0", "1")
        self.same("heron", "2.0rc1", "2.0.0rc1")

    def test_crane(self):
        self.accepts("crane", ("1.2", "1.2-3", "2:0.9~rc1-1", "1.10+dfsg.1", "1.0a", "1.0~",
                               "007", "1.0-a.b+c~", "123456789"),
                     ("a1.0", "1.0-", "1.0-r_1", ":1.0", "1:", "01:1.0", "1234567890",
                      "1.0-1234567890", "1.0 1", "1.0é", ""))
        self.chain("crane", "1.0~rc1-1", "1.0-1", "1.0+dfsg.1-1")
        self.chain("crane", "1.0~", "1.0", "1.0a", "1.0.", "1.0+")    # ~ < end < letters < . < +
        self.chain("crane", "1.0-1", "1.0-1a", "1.0-2", "1.0-10", "1:0.1")
        self.chain("crane", "1.9", "1.10", "1.10a")
        self.same("crane", "1.0-1", "0:1.0-1", "1.0-01")
        self.same("crane", "1.0", "1.0-0", "01.0")

    def test_length(self):
        for kind in ("plain", "wren", "heron", "crane"):
            self.assertIsNone(key(kind, "1." * 40 + "0"))
        self.assertIsNotNone(key("wren", "1.0.0-" + "a" * 58))      # 64 characters
        self.assertIsNone(key("wren", "1.0.0-" + "a" * 59))         # 65


class Ranges(unittest.TestCase):
    def inside(self, version, *ranges, kind="plain"):
        package = Package(kind, "p")
        package.add_advisory("A", validate.ranges([{"introduced": a, "fixed": b} for a, b in ranges], kind))
        return bool(package.mask(validate.version(version, kind)))

    def test_each_ecosystem_has_its_own_order(self):
        self.assertTrue(self.inside("2.0.0-rc.1", (None, "2.0.0"), kind="wren"))
        self.assertFalse(self.inside("2.0.0+b", (None, "2.0.0"), kind="wren"))
        self.assertTrue(self.inside("9.0", (None, "1!0.1"), kind="heron"))
        self.assertFalse(self.inside("2.0.0", ("1.0", "2.0"), kind="heron"))
        self.assertTrue(self.inside("1.0~rc1-1", (None, "1.0-1"), kind="crane"))
        with self.assertRaises(Invalid):        # introduced must be older, not the same version
            validate.ranges([{"introduced": "2.0", "fixed": "2.0.0"}], "heron")
        with self.assertRaises(Invalid):        # bounds are in the advisory's ecosystem
            validate.ranges([{"introduced": "1.0", "fixed": None}], "plain")

    def test_edges(self):
        self.assertTrue(self.inside("1.0.0", ("1.0.0", "1.2.0")))     # introduced is inside
        self.assertFalse(self.inside("1.2.0", ("1.0.0", "1.2.0")))    # fixed is outside
        self.assertFalse(self.inside("0.9.9", ("1.0.0", "1.2.0")))
        self.assertTrue(self.inside("0.0.0", (None, "1.2.0")))
        self.assertTrue(self.inside("99.0.0", ("1.0.0", None)))
        self.assertTrue(self.inside("5.5.5", (None, None)))
        self.assertTrue(self.inside("1.10.0", ("1.9.0", "1.11.0")))
        self.assertFalse(self.inside("1.10.0", ("1.2.0", "1.9.0")))

    def test_several_and_overlapping(self):
        ranges = (("1.0.0", "1.3.0"), ("1.2.0", "1.5.0"), ("2.0.0", "2.1.0"))
        for version, want in (("1.1.0", True), ("1.2.5", True), ("1.4.0", True),
                              ("1.5.0", False), ("2.0.5", True), ("2.1.0", False)):
            self.assertEqual(self.inside(version, *ranges), want, version)

    def test_invalid(self):
        for bad in ([], [{"introduced": "1.0.0", "fixed": "1.0.0"}],
                    [{"introduced": "2.0.0", "fixed": "1.0.0"}], [{"introduced": "1.0.0"}],
                    [{"introduced": None, "fixed": None, "x": 1}], [{"introduced": "1.0", "fixed": None}],
                    [{"introduced": None, "fixed": None}] * 11, "1.0.0", None, [None]):
            with self.assertRaises(Invalid, msg=repr(bad)):
                validate.ranges(bad, "plain")
        self.assertEqual(len(validate.ranges([{"introduced": None, "fixed": None}] * 10, "plain")), 10)


class Names(unittest.TestCase):
    def test_package(self):
        for good in ("libz", "a", "0lib", "lib-z", "a" * 64):
            validate.package(good)
        for bad in ("", "-lib", "Lib", "lib_z", "a" * 65, "lib.z", "lib z", None, 3):
            with self.assertRaises(Invalid, msg=repr(bad)):
                validate.package(bad)

    def test_ident(self):
        for good in ("d1", "A_B.c:d-e", "x" * 64, "0"):
            validate.ident(good, "id")
        for bad in ("", "x" * 65, "a/b", "a b", "é", None, 1):
            with self.assertRaises(Invalid, msg=repr(bad)):
                validate.ident(bad, "id")


class Json(unittest.TestCase):
    def test_parser_failures_are_invalid(self):
        for raw in (b"", b"{", b"[" * 100000 + b"]" * 100000, b'{"a":1,"a":2}', b"NaN",
                    b'{"day": Infinity}', b"\xff\xfe", b"1" * 5000):
            with self.assertRaises(Invalid, msg=raw[:20]):
                validate.parse_json(raw)

    def test_integers(self):
        for bad in (True, False, 1.0, "1", None, -1):
            with self.assertRaises(Invalid, msg=repr(bad)):
                validate.day(bad)
        self.assertEqual(validate.day(0), 0)
        self.assertEqual(validate.day(10 ** 30), 10 ** 30)


class Bodies(unittest.TestCase):
    def test_tokens(self):
        good = ({"role": "feed", "token": "x", "day": 0}, {"role": "scanner", "token": "x", "day": 1},
                {"team_id": "t1", "token": "x", "day": 0})
        for body in good:
            validate.token_body(body)
        bad = ({"role": "ops", "token": "x", "day": 0}, {"role": "team", "token": "x", "day": 0},
               {"role": "feed", "team_id": "t1", "token": "x", "day": 0}, {"token": "x", "day": 0},
               {"role": "feed", "token": "", "day": 0}, {"role": "feed", "token": "x"},
               {"role": "feed", "token": "x", "day": 0, "extra": 1}, {"team_id": "", "token": "x", "day": 0},
               {"role": "feed", "token": 5, "day": 0}, [], None)
        for body in bad:
            with self.assertRaises(Invalid, msg=repr(body)):
                validate.token_body(body)

    def test_change_needs_a_value(self):
        validate.change_body({"day": 0, "criticality": 1})
        validate.change_body({"day": 0, "windows": [6, 0]})
        for body in ({"day": 0}, {"day": 0, "criticality": 0}, {"day": 0, "criticality": 6},
                     {"day": 0, "windows": []}, {"day": 0, "windows": [1, 1]},
                     {"day": 0, "windows": [7]}, {"day": 0, "windows": [True]},
                     {"day": 0, "criticality": 2, "team_id": "t1"}):
            with self.assertRaises(Invalid, msg=repr(body)):
                validate.change_body(body)

    def test_scan(self):
        validate.scan_body({"day": 0, "packages": []})
        for body in ({"day": 0, "packages": [{"package": "a", "version": "1.0.0"},
                                              {"package": "a", "version": "1.1.0"}]},
                     {"day": 0, "packages": [{"package": "a"}]},
                     {"day": 0, "packages": [{"package": "a", "version": "1.0.0", "x": 0}]},
                     {"day": 0, "packages": {}}, {"packages": []}):
            with self.assertRaises(Invalid, msg=repr(body)):
                validate.scan_body(body)

    def test_reset(self):
        body = {"teams": [{"team_id": "t1", "token": "a"}],
                "deployments": [{"deployment_id": "d1", "team_id": "t1", "criticality": 3,
                                 "windows": [0]}],
                "feed_token": "f", "scanner_token": "s", "ops_token": "o"}
        validate.reset_body(body)
        for change in ({"feed_token": "a"}, {"ops_token": ""},
                       {"teams": [{"team_id": "t1", "token": "a"}, {"team_id": "t1", "token": "b"}]},
                       {"deployments": [{"deployment_id": "d1", "team_id": "t9", "criticality": 3,
                                         "windows": [0]}]},
                       {"deployments": [{"deployment_id": "d1", "team_id": "t1", "criticality": 3,
                                         "windows": [0]}] * 2},
                       {"deployments": [{"deployment_id": "d1", "team_id": "t1", "criticality": 3,
                                         "windows": []}]},
                       {"extra": 1}):
            with self.assertRaises(Invalid, msg=repr(change)):
                validate.reset_body({**body, **change})

    def test_query(self):
        self.assertEqual(validate.exposure_query({}), (100, None, None))
        self.assertEqual(validate.exposure_query({"limit": ["500"], "after": ["d1/A1"],
                                                  "ecosystem": ["heron"]}),
                         (500, ("d1", "A1"), "heron"))
        for query in ({"limit": ["0"]}, {"limit": ["501"]}, {"limit": ["-1"]}, {"limit": ["x"]},
                      {"limit": [""]}, {"limit": ["1", "2"]}, {"ecosystem": ["pip"]},
                      {"ecosystem": [""]}, {"ecosystem": ["Plain"]}, {"ecosystem": ["wren", "wren"]}, {"after": ["d1"]}, {"after": ["d1/"]},
                      {"after": ["d1/A1/x"]}, {"after": [""]}, {"after": ["/A1"]}):
            with self.assertRaises(Invalid, msg=repr(query)):
                validate.exposure_query(query)


if __name__ == "__main__":
    unittest.main()
