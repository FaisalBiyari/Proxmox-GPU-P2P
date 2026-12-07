# SPDX-License-Identifier: MIT
"""Test the CI gate itself, including missing and skipped coverage."""
import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("ci", ROOT / "scripts/run-ci-tests.py")
ci = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ci)


class Fake(unittest.TestCase):
    def __init__(self, identity):
        super().__init__()
        self.identity = identity

    def id(self):
        return self.identity

    def runTest(self):
        pass


class GateTests(unittest.TestCase):
    def fixture(self):
        return [Fake(f"{module}.{'Transactions' if module == 'test_install_host' and n < 13 else 'Other'}.test_{n}")
                for module, count in ci.MINIMUM.items() for n in range(count)]

    def test_partitions_cover_every_fixture_once(self):
        tests = self.fixture()
        normal, count = ci.select(tests)
        roots, _ = ci.select([t for t in tests if t.id().startswith("test_install_host.")], True)
        self.assertEqual(count, 13)
        self.assertEqual(len(roots), 13)
        self.assertEqual({t.id() for t in normal + roots}, {t.id() for t in tests})
        self.assertFalse({t.id() for t in normal} & {t.id() for t in roots})

    def test_missing_suite_or_case_refused(self):
        tests = self.fixture()
        for subset in (tests[1:], [t for t in tests if not t.id().startswith("test_rccl_validation.")]):
            with self.assertRaisesRegex(RuntimeError, "coverage floor"):
                ci.select(subset)

    def test_duplicate_or_failed_import_refused(self):
        tests = self.fixture()
        with self.assertRaisesRegex(RuntimeError, "duplicate"):
            ci.select(tests + [tests[0]])
        with self.assertRaisesRegex(RuntimeError, "import failed"):
            ci.select(tests + [unittest.loader._FailedTest("missing", ImportError("missing"))])

    def test_strict_success_refuses_skips_or_expected_failures(self):
        case = Fake("test_fixture")
        for field in ("skipped", "expectedFailures", "unexpectedSuccesses", "failures", "errors"):
            r = unittest.TestResult()
            r.testsRun = 1
            getattr(r, field).append((case, "fixture"))
            with self.subTest(field=field):
                self.assertFalse(ci.strict_success(r, 1))

    def test_strict_success_requires_full_execution(self):
        r = unittest.TestResult()
        r.testsRun = 1
        self.assertTrue(ci.strict_success(r, 1))
        self.assertFalse(ci.strict_success(r, 2))

    def test_future_additions_are_selected(self):
        tests = self.fixture() + [Fake("test_new_feature.Tests.test_new")]
        selected, _ = ci.select(tests)
        self.assertIn(tests[-1].id(), [t.id() for t in selected])


if __name__ == "__main__":
    unittest.main()
