# SPDX-License-Identifier: MIT
"""Compile the actual firmware arithmetic helpers on the CPU.

The C snippet is extracted from the applied patch additions, not a separate
Python implementation of the arithmetic. This tests integer boundaries,
not PCI register programming or physical GPU behavior.
"""
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PATCH = ROOT / "patches/seabios/0001-pciinit-P2P-identity-BAR-placement.patch"


class FirmwareArithmeticTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        work = tempfile.TemporaryDirectory()
        cls.addClassCleanup(work.cleanup)
        root = Path(work.name)
        lines = PATCH.read_text().splitlines()
        begin = lines.index("+/* P2P_CHECKED_ARITHMETIC_BEGIN */")
        end = lines.index("+/* P2P_CHECKED_ARITHMETIC_END */")
        if begin >= end or not all(line.startswith("+") for line in lines[begin+1:end]):
            raise RuntimeError("arithmetic source extraction failed")
        helpers = "\n".join(line[1:] for line in lines[begin+1:end])
        source = r"""
#include <stdint.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
typedef uint64_t u64;
static void p2p_require(int ok, const char *reason) {
    if (!ok) {
        fprintf(stderr, "%s\n", reason);
        exit(42);
    }
}
static int p2p_pow2(u64 n) { return n && !(n & (n - 1)); }
""" + helpers + r"""
int main(int argc, char **argv) {
    if (argc != 4) return 2;
    u64 a = strtoull(argv[2], 0, 0);
    u64 b = strtoull(argv[3], 0, 0);
    u64 result;
    if (!strcmp(argv[1], "add")) result = p2p_checked_add(a,b);
    else if (!strcmp(argv[1], "sub")) result = p2p_checked_sub(a,b);
    else if (!strcmp(argv[1], "align")) result = p2p_checked_align(a,b);
    else return 2;
    printf("%llu\n", (unsigned long long)result);
    return 0;
}
"""
        (root / "arithmetic.c").write_text(source)
        cls.binary = root / "arithmetic"
        subprocess.run(["gcc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
                        "-fsanitize=undefined", "-fno-sanitize-recover=all",
                        str(root / "arithmetic.c"), "-o", str(cls.binary)],
                       check=True, capture_output=True, text=True, timeout=30)

    def run_case(self, op, a, b, result=None, error=None):
        r = subprocess.run([str(self.binary), op, str(a), str(b)], timeout=5,
                           capture_output=True, text=True)
        if error is not None:
            self.assertEqual(r.returncode, 42, r.stderr)
            self.assertIn(error, r.stderr)
            self.assertEqual(r.stdout, "")
        else:
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stdout.strip(), str(result))

    def test_sum_exact_boundary(self):
        self.run_case("add", 2**64 - 2, 1, 2**64 - 1)
        self.run_case("add", 0, 0, 0)

    def test_sum_overflow(self):
        self.run_case("add", 2**64 - 1, 1, error="sum overflow")
        self.run_case("add", 2**63, 2**63, error="sum overflow")

    def test_subtraction_boundary(self):
        self.run_case("sub", 1, 1, 0)
        self.run_case("sub", 0, 1, error="underflow")
        self.run_case("sub", 0x100000000, 0x100000001, error="underflow")

    def test_alignment_examples(self):
        for value, align, want in ((0x1000, 0x2000, 0x2000),
                                   (0xc000, 0x4000, 0xc000),
                                   (0x100000001, 0x100000, 0x100100000),
                                   (0, 1, 0), (2**63, 2**63, 2**63)):
            with self.subTest(value=value, align=align):
                self.run_case("align", value, align, want)

    def test_alignment_overflow_and_invalid_alignment(self):
        self.run_case("align", 2**64-1, 2, error="sum overflow")
        for align in (0, 3, 4095):
            with self.subTest(align=align):
                self.run_case("align", 4096, align, error="invalid PCI resource alignment")


if __name__ == "__main__":
    unittest.main()
