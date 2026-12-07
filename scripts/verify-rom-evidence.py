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
import tarfile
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


PROJECT_FILES = {
    "LICENSE", "LICENSING.md", "THIRD_PARTY_NOTICES.md",
    "LICENSES/MIT.txt", "LICENSES/GPL-2.0-only.txt",
    "LICENSES/GPL-3.0-only.txt", "LICENSES/LGPL-3.0-only.txt",
    "patches/seabios/0001-pciinit-P2P-identity-BAR-placement.patch",
    "patches/seabios/seabios-p2p.config", "scripts/compile-rom-profile.py",
    "scripts/package-rom-source.sh", "scripts/audit-firmware-notices.py",
    "scripts/build-ci-rom.sh", "scripts/verify-rom-evidence.py",
    "docs/20-build-rom.md", ".github/workflows/build-rom.yml",
}
EVIDENCE_FILES = {"build-evidence/autoversion.h", "build-evidence/autoconf.h",
                  "build-evidence/upstream-notices.json",
                  "build-evidence/notice-review.txt", "build-evidence/build.txt"}
MAX_MEMBERS = 1024
MAX_UNPACKED = 32 * 1024 * 1024


def archive_files(path):
    """Bounded inspection of plain regular files; never extract archive members."""
    result, seen = {}, set()
    total = count = 0
    with tarfile.open(path, "r|gz") as archive:
        for item in archive:
            count += 1
            require(count <= MAX_MEMBERS, "too many archive members")
            name = item.name
            require(not name.startswith("/") and "\\" not in name
                    and ".." not in name.split("/"), "unsafe archive path")
            name = "/".join(p for p in name.split("/") if p not in ("", "."))
            require(name not in seen, f"duplicate archive path {name}")
            seen.add(name)
            if item.isdir():
                require(item.size == 0, "nonempty archive directory")
                continue
            require(item.isfile() and name and 0 <= item.size <= MAX_UNPACKED,
                    f"unsupported archive member {name}")
            total += item.size
            require(total <= MAX_UNPACKED, "archive exceeds uncompressed limit")
            with archive.extractfile(item) as stream:
                raw = stream.read()
            require(len(raw) == item.size, f"truncated archive member {name}")
            result[name] = raw
    return result


def source_archive(path, variant, project, binary, root):
    files = archive_files(path)
    inventory = json.loads(files["build-evidence/upstream-notices.json"],
                           object_pairs_hook=unique)
    require(inventory["upstream_commit"] == BASE and inventory["review_required"] is True,
            "notice inventory revision or status mismatch")
    tracked = inventory["files"]
    require(isinstance(tracked, list) and 0 < len(tracked) == inventory["tracked_files"] <= MAX_MEMBERS,
            "invalid tracked source count")
    sources = set()
    for entry in tracked:
        name = "seabios/" + entry["path"]
        require(name not in sources and name in files, "duplicate/missing upstream source")
        require(hashlib.sha256(files[name]).hexdigest() == entry["sha256"],
                f"upstream source hash mismatch: {name}")
        sources.add(name)
    require({"seabios/COPYING", "seabios/COPYING.LESSER", "seabios/Makefile",
             "seabios/src/fw/pciinit.c", "seabios/scripts/buildversion.py"} <= sources,
            "missing mandatory upstream source")
    sources |= {"seabios/src/fw/p2p-profile.h", "seabios/src/fw/p2p-identity.h",
                "seabios/.version", "seabios/.config"}
    project_files = PROJECT_FILES | ({"tests/fixtures/synthetic-rom-profile.json"}
                                     if variant == "synthetic" else set())
    require(set(files) == sources | EVIDENCE_FILES | {"README.txt"} |
            {"project/" + n for n in project_files}, "unexpected/missing source package contents")
    for name in project_files:
        require(files["project/" + name] == (root / name).read_bytes(),
                f"archived project file differs from trusted checkout: {name}")
    require(files["seabios/COPYING"] == files["project/LICENSES/GPL-3.0-only.txt"]
            and files["seabios/COPYING.LESSER"] == files["project/LICENSES/LGPL-3.0-only.txt"],
            "upstream license copies differ")
    require(files["seabios/.version"] == (BASE + "\n").encode(), "wrong source version")
    version = f"{BASE}-p2p-{project}-{variant}"
    require(f'#define BUILD_VERSION "{version}"'.encode() in
            files["build-evidence/autoversion.h"].splitlines(), "embedded build version mismatch")
    lines = files["build-evidence/build.txt"].decode().splitlines()
    for line in (f"variant={variant}", f"upstream_commit={BASE}", f"project_commit={project}",
                 f"binary={NAMES[variant]}", f"{binary['sha256']}  {NAMES[variant]}",
                 f"EXTRAVERSION=-p2p-{project}-{variant}"):
        require(lines.count(line) == 1, f"missing/ambiguous build metadata: {line}")
    enabled = b"#define P2P_PROFILE_ENABLED " + (b"1" if variant == "synthetic" else b"0")
    require(enabled in files["seabios/src/fw/p2p-profile.h"].splitlines(),
            "wrong firmware profile classification")
    return files["seabios/.config"]


def verify_sources(directory, project, files):
    root = Path(__file__).resolve().parents[1]
    configs = [source_archive(directory / f"seabios-p2p-{v}-source.tar.gz",
                              v, project, files[NAMES[v]], root) for v in VARIANTS]
    require(configs[0] == configs[1], "variants used different normalized configs")
    print("SOURCE EVIDENCE PASS: both archive inventories, source hashes and reviewed project files")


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
    verify_sources(directory, project, files)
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
    except (ValueError, OSError, KeyError, TypeError, tarfile.TarError) as exc:
        print(f"CI EVIDENCE REFUSE: {exc}", file=sys.stderr)
        sys.exit(1)
