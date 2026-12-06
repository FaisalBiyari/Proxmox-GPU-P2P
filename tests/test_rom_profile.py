# SPDX-License-Identifier: MIT
"""Offline tests for the exact firmware profile compiler."""
import copy
import importlib.util
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("profile", ROOT / "scripts/compile-rom-profile.py")
p = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(p)
FIXTURE = json.loads((ROOT / "tests/fixtures/synthetic-rom-profile.json").read_text())


class ProfileTests(unittest.TestCase):
    def test_fixture(self):
        text = p.render(FIXTURE)
        self.assertIn("#define P2P_PROFILE_ENABLED 1", text)
        self.assertIn("0xc0000000000ULL", text)
        self.assertEqual(text, p.render(FIXTURE))

    def test_count(self):
        for count in (0, 1, 9):
            bad = {**FIXTURE, "gpus": FIXTURE["gpus"][:count] if count < 2 else FIXTURE["gpus"] * 4 + FIXTURE["gpus"][:1]}
            with self.assertRaises(ValueError):
                p.parse(bad)

    def test_identity_bus_and_bar(self):
        for key, value in (("bus", 3), ("vendor", 0xffff), ("device", 0),
                           ("class", 0x0200), ("db_bar", 1)):
            bad = copy.deepcopy(FIXTURE)
            bad["gpus"][0][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                p.parse(bad)

    def test_sizes_addresses(self):
        for key, value in (("size0", 0), ("db_size", 3), ("bar0", "0xc0000000001"),
                           ("doorbell", "0xc0000000000"), ("hi", "0xc0800000000")):
            bad = copy.deepcopy(FIXTURE)
            bad["gpus"][0][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                p.parse(bad)

    def test_overlap(self):
        bad = copy.deepcopy(FIXTURE)
        bad["gpus"][1]["lo"] = bad["gpus"][0]["lo"]
        with self.assertRaises(ValueError):
            p.parse(bad)

    def test_hole(self):
        for changes in ({"hole_size": 0}, {"hole_size": 3 << 30}, {"hole_start": 1},
                        {"hole_size": 1 << 64}, {"hole_start": "0xffffffffffffffff"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                p.parse({**FIXTURE, **changes})

    def test_schema(self):
        for changes in ({"version": True}, {"version": 2}, {"extra": 0}, {"hole_start": True}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                p.parse({**FIXTURE, **changes})
        with self.assertRaises(ValueError):
            p.no_duplicates([("x", 1), ("x", 2)])


if __name__ == "__main__":
    unittest.main()
