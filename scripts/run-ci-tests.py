#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Strict offline CI test discovery and privilege partitioning.

Run only on isolated test runners. The root suite contains only synthetic
installer filesystem fixtures; no production installer or hardware commands.
"""
import argparse
from collections import Counter
import os
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
MINIMUM = {
    "test_ci_gate": 6,
    "test_acs_policy": 39,
    "test_bar_recovery": 57,
    "test_gen_vm_args": 51,
    "test_guest_identity": 35,
    "test_install_host": 34,
    "test_licensing": 6,
    "test_public_evidence": 9,
    "test_peer3_evidence": 16,
    "test_rccl_validation": 26,
    "test_rom_evidence": 11,
    "test_rom_arithmetic": 5,
    "test_rom_regions": 8,
    "test_rom_profile": 7,
    "test_safe_config": 30,
    "test_vllm_serve": 27,
    "test_vm_guard": 37,
}
ROOT_PREFIX = "test_install_host.Transactions."
ROOT_MINIMUM = 27


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def flatten(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from flatten(item)
        else:
            yield item


def select(tests, root_fixtures=False):
    tests = list(tests)
    ids = [test.id() for test in tests]
    require(len(ids) == len(set(ids)), "duplicate test IDs")
    require(not any(isinstance(test, unittest.loader._FailedTest) for test in tests),
            "test discovery/import failed")
    counts = Counter(test_id.split(".", 1)[0] for test_id in ids)
    required = {"test_install_host": MINIMUM["test_install_host"]} if root_fixtures else MINIMUM
    for module, count in required.items():
        require(counts[module] >= count,
                f"test coverage floor not met: {module}: {counts[module]} < {count}")
    privileged = [t for t in tests if t.id().startswith(ROOT_PREFIX)]
    require(len(privileged) >= ROOT_MINIMUM, "root fixture coverage floor not met")
    selected = privileged if root_fixtures else [t for t in tests if not t.id().startswith(ROOT_PREFIX)]
    require(selected, "empty test selection")
    return selected, len(privileged)


def strict_success(result, expected):
    return (result.wasSuccessful() and result.testsRun == expected
            and not result.skipped and not result.expectedFailures
            and not result.unexpectedSuccesses)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root-fixtures", action="store_true")
    args = p.parse_args()
    require((os.geteuid() == 0) == args.root_fixtures,
            "run ordinary tests unprivileged; use root only with --root-fixtures")
    loader = unittest.TestLoader()
    pattern = "test_install_host.py" if args.root_fixtures else "test_*.py"
    discovered = loader.discover(str(ROOT / "tests"), pattern=pattern)
    require(not loader.errors, "test discovery errors: " + "; ".join(loader.errors))
    selected, privileged = select(flatten(discovered), args.root_fixtures)
    print(f"CI TEST SELECTION: selected={len(selected)} root_fixtures={privileged} "
          f"mode={'root' if args.root_fixtures else 'unprivileged'}", flush=True)
    result = unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite(selected))
    require(strict_success(result, len(selected)),
            "test failure, unexpected skip, expected failure or incomplete execution")
    print(f"CI TEST PASS: {result.testsRun}/{len(selected)} passed; zero skips")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError) as exc:
        print(f"CI TEST REFUSE: {exc}", file=sys.stderr)
        sys.exit(1)
