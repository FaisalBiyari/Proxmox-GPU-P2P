#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Create and verify a strict CI-only firmware evidence manifest.

No signature or public-release authorization is implied by a valid manifest.
Verify a trusted checkout and workflow identity independently.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import stat
import sys

BASE = "b52ca86e094d19b58e2304417787e96b940e39c6"
VARIANTS = ("disabled", "synthetic")
NAMES = {"disabled": "seabios-p2p-disabled.bin",
         "synthetic": "seabios-p2p-synthetic-test-only.bin"}
FILES = {"README.txt", "disabled.log", "refused.log", "toolchain.txt",
         "rebuild-disabled.json", "rebuild-synthetic.json"} | set(NAMES.values()) | {
             f"seabios-p2p-{v}-source.tar.gz" for v in VARIANTS}
HEX = re.compile(r"[0-9a-f]{64}")
COMMIT = re.compile(r"[0-9a-f]{40}")
MAX = 64 * 1024 * 1024


def require(ok, message):
    if not ok:
        raise ValueError(message)


def record(path):
    s = path.lstat()
    require(stat.S_ISREG(s.st_mode) and 0 < s.st_size <= MAX, f"invalid file {path.name}")
    raw = path.read_bytes()
    require(len(raw) == s.st_size, f"file changed: {path.name}")
    return {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)}


def unique(pairs):
    d = {}
    for k, v in pairs:
        require(k not in d, f"duplicate JSON key {k}")
        d[k] = v
    return d


def read_json(path):
    record(path)
    return json.loads(path.read_text(), object_pairs_hook=unique)


def write_new(path, data):
    with path.open("x", encoding="utf-8") as f:
        json.dump(data, f, indent=2, sort_keys=True, allow_nan=False)
        f.write("\n")


def rebuild_receipt(variant, first, second, output):
    require(variant in VARIANTS, "invalid variant")
    a, b = record(first), record(second)
    require(first.resolve() != second.resolve() and not first.samefile(second),
            "rebuild must be a separate file")
    require(a == b, f"{variant}: independently built ROM digests differ")
    write_new(output, {"variant": variant, "method": "two-clean-exports-same-toolchain",
                       "first": a, "second": b})
    print(f"REBUILD MATCH {variant} {a['sha256']}")


def verify_receipts(directory, files):
    for v in VARIANTS:
        r = read_json(directory / f"rebuild-{v}.json")
        require(r == {"variant": v, "method": "two-clean-exports-same-toolchain",
                      "first": files[NAMES[v]], "second": files[NAMES[v]]},
                f"invalid or mismatched rebuild receipt: {v}")
    disabled = (directory / "disabled.log").read_text(errors="strict")
    refused = (directory / "refused.log").read_text(errors="strict")
    require("PCI: P2P DISABLED:" in disabled and "PCI: P2P REFUSE:" not in disabled
            and "PCI: P2P PASS:" not in disabled, "invalid disabled smoke evidence")
    require("PCI: P2P REFUSE:" in refused and "PCI: P2P PASS:" not in refused,
            "invalid synthetic refusal smoke evidence")


def provenance(directory, project, run_id, attempt):
    require(COMMIT.fullmatch(project) and run_id.isdecimal() and attempt.isdecimal()
            and int(run_id) > 0 and int(attempt) > 0, "invalid build identity")
    require({p.name for p in directory.iterdir()} == FILES, "unexpected/missing package files")
    files = {n: record(directory / n) for n in sorted(FILES)}
    verify_receipts(directory, files)
    result = {"schema": 1, "classification": "CI_TEST_ONLY_NOT_FOR_DEPLOYMENT",
              "project_commit": project, "upstream_commit": BASE,
              "run_id": run_id, "run_attempt": attempt,
              "reproducibility": "same-run-same-toolchain-two-clean-exports",
              "hardware_qualified": False, "public_distribution_authorized": False,
              "files": files}
    write_new(directory / "PROVENANCE.json", result)
    names = sorted(FILES | {"PROVENANCE.json"})
    with (directory / "SHA256SUMS").open("x") as f:
        for name in names:
            f.write(f"{record(directory / name)['sha256']}  {name}\n")
    verify(directory, project, run_id, attempt)


def verify(directory, project, run_id, attempt):
    require({p.name for p in directory.iterdir()} == FILES | {"PROVENANCE.json", "SHA256SUMS"},
            "unexpected/missing package entries")
    m = read_json(directory / "PROVENANCE.json")
    require(COMMIT.fullmatch(project) and run_id.isdecimal() and attempt.isdecimal()
            and int(run_id) > 0 and int(attempt) > 0, "invalid expected build identity")
    expected = {"schema": 1, "classification": "CI_TEST_ONLY_NOT_FOR_DEPLOYMENT",
                "project_commit": project, "upstream_commit": BASE,
                "run_id": run_id, "run_attempt": attempt,
                "reproducibility": "same-run-same-toolchain-two-clean-exports",
                "hardware_qualified": False, "public_distribution_authorized": False}
    require(set(m) == set(expected) | {"files"} and
            all(type(m[k]) is type(v) and m[k] == v for k,v in expected.items()),
            "provenance identity or qualification mismatch")
    files = {n: record(directory / n) for n in sorted(FILES)}
    require(m["files"] == files, "provenance file digest/size mismatch")
    verify_receipts(directory, files)
    names = sorted(FILES | {"PROVENANCE.json"})
    want = "".join(f"{record(directory / n)['sha256']}  {n}\n" for n in names)
    record(directory / "SHA256SUMS")
    require((directory / "SHA256SUMS").read_text() == want,
            "checksum list missing, changed, duplicated or unordered")
    print("CI EVIDENCE PASS: exact inventory, build identity, digests and rebuild receipts")
    print("NOT a signature, independent attestation, hardware test or public-release approval")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="action", required=True)
    r = sub.add_parser("rebuild-receipt")
    r.add_argument("variant", choices=VARIANTS)
    r.add_argument("first", type=Path)
    r.add_argument("second", type=Path)
    r.add_argument("output", type=Path)
    for action in ("create", "verify"):
        q = sub.add_parser(action)
        q.add_argument("directory", type=Path)
        q.add_argument("--project-commit", required=True)
        q.add_argument("--run-id", required=True)
        q.add_argument("--run-attempt", required=True)
    a = p.parse_args()
    if a.action == "rebuild-receipt":
        rebuild_receipt(a.variant, a.first, a.second, a.output)
    else:
        fn = provenance if a.action == "create" else verify
        fn(a.directory, a.project_commit, a.run_id, a.run_attempt)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print(f"CI EVIDENCE REFUSE: {exc}", file=sys.stderr)
        sys.exit(1)
