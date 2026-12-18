"""Versions, ranges, names and bodies (spec §3, §4)."""
import unittest

from app import validate
from app.catalog import Package
from app.validate import Invalid


class Versions(unittest.TestCase):
    def test_grammar(self):
        for good in ("0.0.0", "1.2.3", "999999999.0.10", "10.0.0"):
            self.assertIsNotNone(validate.parse_version(good), good)
        for bad in ("1.2", "1.2.3.4", "01.2.3", "1.02.3", "1.2.03", "1000000000.0.0", "v1.2.3",
                    "1.2.3 ", " 1.2.3", "1.2.3\n", "1.2.-3", "", "1..3", "١.٢.٣", None, 1, 1.2,
                    ["1.2.3"], "1.2.3-rc1", "1.2.3+b"):
            self.assertIsNone(validate.parse_version(bad), repr(bad))

    def test_numeric_order(self):
        v = validate.version
        self.assertLess(v("1.9.0"), v("1.10.0"))
        self.assertLess(v("1.2.9"), v("1.3.0"))
        self.assertLess(v("0.0.9"), v("0.1.0"))
        self.assertLess(v("9.9.9"), v("10.0.0"))


class Ranges(unittest.TestCase):
    def inside(self, version, *ranges):
        package = Package("p")
        package.add_advisory("A", validate.ranges([{"introduced": a, "fixed": b} for a, b in ranges]))
        return bool(package.mask(validate.version(version)))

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
                validate.ranges(bad)
        self.assertEqual(len(validate.ranges([{"introduced": None, "fixed": None}] * 10)), 10)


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
        self.assertEqual(validate.exposure_query({}), (100, None))
        self.assertEqual(validate.exposure_query({"limit": ["500"], "after": ["d1/A1"]}),
                         (500, ("d1", "A1")))
        for query in ({"limit": ["0"]}, {"limit": ["501"]}, {"limit": ["-1"]}, {"limit": ["x"]},
                      {"limit": [""]}, {"limit": ["1", "2"]}, {"after": ["d1"]}, {"after": ["d1/"]},
                      {"after": ["d1/A1/x"]}, {"after": [""]}, {"after": ["/A1"]}):
            with self.assertRaises(Invalid, msg=repr(query)):
                validate.exposure_query(query)


if __name__ == "__main__":
    unittest.main()
