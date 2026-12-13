#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Create and verify a strict CI-only firmware evidence manifest.

No signature or public-release authorization is implied by a valid manifest.
Verify a trusted checkout and workflow identity independently.
"""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import tarfile
import subprocess
import tempfile
import types
import zlib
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
MAX_PACKAGE = 128 * 1024 * 1024
MAX_JSON = 4 * 1024 * 1024
ROM_SIZE = 256 * 1024
ENV = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_NO_REPLACE_OBJECTS": "1"}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def identity(s):
    return (s.st_dev, s.st_ino, s.st_mode, s.st_uid, s.st_gid, s.st_nlink,
            s.st_size, s.st_mtime_ns, s.st_ctime_ns)


def capture(path, limit=MAX):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as stream:
        s = os.fstat(stream.fileno())
        require(stat.S_ISREG(s.st_mode) and s.st_nlink == 1
                and not s.st_mode & 0o7022 and 0 < s.st_size <= limit,
                f"invalid file {path.name}")
        raw = stream.read(limit + 1)
        require(len(raw) == s.st_size and identity(s) == identity(os.fstat(stream.fileno())),
                f"file changed: {path.name}")
    require(identity(s) == identity(path.lstat()), f"file path changed: {path.name}")
    return raw


def digest(raw):
    return {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)}


def record(path):
    return digest(capture(path))


def package_snapshot(directory, names):
    require(directory.is_dir() and not directory.is_symlink(),
            "invalid package directory")
    require({p.name for p in directory.iterdir()} == names,
            "unexpected/missing package entries")
    result, total = {}, 0
    for name in sorted(names):
        raw = capture(directory / name, min(MAX, MAX_PACKAGE - total))
        total += len(raw)
        result[name] = raw
    require({p.name for p in directory.iterdir()} == names,
            "package inventory changed during capture")
    return result


def unchanged(directory, captured):
    require(package_snapshot(directory, set(captured)) == captured,
            "package changed during verification")


def unique(pairs):
    d = {}
    for k, v in pairs:
        require(k not in d, f"duplicate JSON key {k}")
        d[k] = v
    return d


def reject_constant(value):
    raise ValueError(f"nonfinite JSON constant: {value}")


def decode_json(raw):
    require(0 < len(raw) <= MAX_JSON, "invalid JSON size")
    return json.loads(raw.decode("utf-8"), object_pairs_hook=unique,
                      parse_constant=reject_constant)


def read_json(path):
    return decode_json(capture(path, MAX_JSON))


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_bytes(path, raw):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            os.fchmod(f.fileno(), 0o600)
            require(f.write(raw) == len(raw), "short evidence write")
            f.flush()
            os.fsync(f.fileno())
        sync_dir(path.parent)
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def json_bytes(data):
    return (json.dumps(data, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")


def write_new(path, data):
    write_bytes(path, json_bytes(data))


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


MAX_TAR = MAX_UNPACKED + 4 * 1024 * 1024


def canonical_member(name, directory=False):
    require(isinstance(name, str) and len(name) <= 4096 and name.isprintable()
            and not name.startswith("/") and "\\" not in name,
            "unsafe archive path")
    if name.startswith("./"):
        name = name[2:]
    if directory:
        name = name.rstrip("/")
    if directory and name in ("", "."):
        return ""
    require(name and all(p not in ("", ".", "..") for p in name.split("/")),
            "unsafe archive path")
    return name


def tar_files(raw):
    """Bound ALL expanded bytes including headers/padding; never extract."""
    require(0 < len(raw) <= MAX_TAR and len(raw) % 512 == 0, "invalid expanded tar size")
    result, seen = {}, {}
    total = count = 0
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
        for item in archive:
            count += 1
            require(count <= MAX_MEMBERS, "too many archive members")
            name = canonical_member(item.name, item.isdir())
            require(name not in seen, f"duplicate archive path {name}")
            require(item.sparse is None and not any(k.startswith("GNU.sparse") for k in item.pax_headers),
                    "unsupported sparse archive member")
            seen[name] = item.isdir()
            if item.isdir():
                require(item.size == 0, "nonempty archive directory")
                continue
            require(item.type in (tarfile.REGTYPE, tarfile.AREGTYPE) and name
                    and 0 <= item.size <= MAX_UNPACKED, f"unsupported archive member {name}")
            total += item.size
            require(total <= MAX_UNPACKED, "archive exceeds uncompressed limit")
            with archive.extractfile(item) as stream:
                content = stream.read(item.size + 1)
            require(len(content) == item.size, f"truncated archive member {name}")
            result[name] = content
        # tarfile may silently stop at an end marker. Reject hidden extra
        # members, malformed trailing records and a missing complete terminator.
        tail = raw[archive.offset:]
        require(len(tail) >= 1024 and not any(tail), "invalid tar end marker or trailing data")
    for name in seen:
        require(all(seen.get(str(p), True) for p in Path(name).parents if str(p) != "."),
                "archive path crosses a regular file")
    return result


def archive_bytes(raw):
    require(0 < len(raw) <= MAX, "invalid compressed archive size")
    decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
    expanded = decoder.decompress(raw, MAX_TAR + 1)
    require(len(expanded) <= MAX_TAR and decoder.eof and not decoder.unconsumed_tail
            and not decoder.unused_data, "invalid, oversized or trailing gzip data")
    return tar_files(expanded)


def archive_files(path):
    return archive_bytes(capture(path))


def git(tree, *args, raw=None):
    result = subprocess.run(["/usr/bin/git", "-C", str(tree), *args],
                            input=raw, capture_output=True, check=True,
                            timeout=60, env=ENV)
    require(not result.stderr and len(result.stdout) <= MAX_TAR,
            "unexpected git output during independent source verification")
    return result.stdout


def project_snapshot(root, project):
    require(git(root, "rev-parse", "HEAD").decode("ascii").strip() == project,
            "trusted project checkout does not match reviewed commit")
    names = PROJECT_FILES | {"tests/fixtures/synthetic-rom-profile.json"}
    files = {}
    for name in sorted(names):
        raw = capture(root / name)
        require(raw == git(root, "show", f"{project}:{name}"),
                f"trusted project file differs from reviewed commit: {name}")
        files[name] = raw
    return files


def verify_export_objects(tree_listing, original):
    """git archive must cover every committed ordinary file and exact blob."""
    require(tree_listing.endswith(b"\0"), "incomplete pinned tree listing")
    expected = {}
    for row in tree_listing[:-1].split(b"\0"):
        metadata, sep, name = row.partition(b"\t")
        fields = metadata.decode("ascii").split(" ")
        require(sep and len(fields) == 3 and fields[0] in ("100644", "100755")
                and fields[1] == "blob" and COMMIT.fullmatch(fields[2]),
                "unsupported pinned source tree object")
        rel = name.decode("utf-8")
        require(canonical_member(rel) == rel and rel not in expected,
                "invalid or duplicate pinned source path")
        expected[rel] = fields[2]
    require(0 < len(expected) <= MAX_MEMBERS and set(original) == set(expected),
            "pinned archive does not include every committed source file")
    for name, raw in original.items():
        blob = hashlib.sha1(b"blob " + str(len(raw)).encode("ascii") + b"\0" + raw).hexdigest()
        require(blob == expected[name], f"pinned export blob mismatch: {name}")


def notice_lines(project_files, raw):
    # Execute only the exact trusted project module, never archive code.
    audit = types.ModuleType("reviewed_notice_inventory")
    exec(compile(project_files["scripts/audit-firmware-notices.py"],
                 "reviewed notice inventory", "exec"), audit.__dict__)
    try:
        lines = raw.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        return False, []
    return True, [{"line": i, "text": line.strip()} for i, line in enumerate(lines, 1)
                  if audit.NOTICE.search(line)]


def reconstruct_sources(upstream, project_files):
    require(git(upstream, "rev-parse", "HEAD").decode("ascii").strip() == BASE,
            "independent SeaBIOS checkout must be at the pinned commit")
    # Use committed objects, not the checkout's mutable source bytes.
    original = tar_files(git(upstream, "archive", "--format=tar", BASE))
    verify_export_objects(git(upstream, "ls-tree", "-r", "-z", BASE), original)
    patch = project_files["patches/seabios/0001-pciinit-P2P-identity-BAR-placement.patch"]
    with tempfile.TemporaryDirectory(prefix="p2p-source-audit-") as tmp:
        root = Path(tmp)
        for name, raw in original.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
        git(root, "apply", "--check", "-", raw=patch)
        git(root, "apply", "-", raw=patch)
        expected_names = set(original) | {"src/fw/p2p-profile.h", "src/fw/p2p-identity.h"}
        observed = {str(p.relative_to(root)) for p in root.rglob("*") if not p.is_dir()}
        require(observed == expected_names, "unexpected patched source inventory")
        disabled = {name: capture(root / name) for name in expected_names}
    compiler = types.ModuleType("reviewed_rom_profile")
    exec(compile(project_files["scripts/compile-rom-profile.py"], "reviewed compiler", "exec"),
         compiler.__dict__)
    synthetic = dict(disabled)
    synthetic["src/fw/p2p-profile.h"] = compiler.render(
        decode_json(project_files["tests/fixtures/synthetic-rom-profile.json"])).encode("utf-8")
    return {"tracked": set(original), "variants": {"disabled": disabled, "synthetic": synthetic}}


def source_archive(raw, variant, project, binary, project_files, expected_sources):
    files = archive_bytes(raw)
    inventory = decode_json(files["build-evidence/upstream-notices.json"])
    require(isinstance(inventory, dict) and set(inventory) ==
            {"upstream_commit", "review_required", "tracked_files", "files"}
            and inventory["upstream_commit"] == BASE and inventory["review_required"] is True,
            "notice inventory revision, schema or status mismatch")
    tracked = inventory["files"]
    require(isinstance(tracked, list) and type(inventory["tracked_files"]) is int
            and 0 < len(tracked) == inventory["tracked_files"] <= MAX_MEMBERS,
            "invalid tracked source count")
    expected = expected_sources["variants"][variant]
    sources = set()
    for entry in tracked:
        require(isinstance(entry, dict) and set(entry) ==
                {"path", "sha256", "text", "notice_matches"}
                and isinstance(entry["path"], str) and isinstance(entry["sha256"], str)
                and HEX.fullmatch(entry["sha256"]) and type(entry["text"]) is bool
                and isinstance(entry["notice_matches"], list), "invalid notice inventory record")
        rel = canonical_member(entry["path"])
        require(rel == entry["path"] and rel in expected_sources["tracked"],
                "unexpected tracked source")
        name = "seabios/" + rel
        require(name not in sources and name in files, "duplicate/missing upstream source")
        require(digest(files[name])["sha256"] == entry["sha256"],
                f"upstream source hash mismatch: {name}")
        text, matches = notice_lines(project_files, files[name])
        require(entry["text"] is text and all(isinstance(match, dict)
                    and set(match) == {"line", "text"} and type(match["line"]) is int
                    and isinstance(match["text"], str) for match in entry["notice_matches"])
                and entry["notice_matches"] == matches, "incorrect or incomplete notice line evidence")
        sources.add(name)
    require(sources == {"seabios/" + name for name in expected_sources["tracked"]},
            "missing upstream tracked source")
    sources = {"seabios/" + name for name in expected} | {"seabios/.version", "seabios/.config"}
    names = PROJECT_FILES | ({"tests/fixtures/synthetic-rom-profile.json"}
                             if variant == "synthetic" else set())
    require(set(files) == sources | EVIDENCE_FILES | {"README.txt"} |
            {"project/" + name for name in names}, "unexpected/missing source package contents")
    for name in names:
        require(files["project/" + name] == project_files[name],
                f"archived project file differs from trusted checkout: {name}")
    for name, content in expected.items():
        require(files["seabios/" + name] == content,
                f"archived source differs from independent pinned reconstruction: {name}")
    require(files["seabios/COPYING"] == files["project/LICENSES/GPL-3.0-only.txt"]
            and files["seabios/COPYING.LESSER"] == files["project/LICENSES/LGPL-3.0-only.txt"],
            "upstream license copies differ")
    require(files["seabios/.version"] == (BASE + "\n").encode(), "wrong source version")
    version = f"{BASE}-p2p-{project}-{variant}"
    versions = [line for line in files["build-evidence/autoversion.h"].splitlines()
                if line.startswith(b"#define BUILD_VERSION ")]
    require(versions == [f'#define BUILD_VERSION "{version}"'.encode()],
            "embedded build version mismatch")
    lines = files["build-evidence/build.txt"].decode("utf-8").splitlines()
    for line in (f"variant={variant}", f"upstream_commit={BASE}", f"project_commit={project}",
                 f"binary={NAMES[variant]}", f"{binary['sha256']}  {NAMES[variant]}",
                 f"EXTRAVERSION=-p2p-{project}-{variant}"):
        require(lines.count(line) == 1, f"missing/ambiguous build metadata: {line}")
    enabled = b"#define P2P_PROFILE_ENABLED " + (b"1" if variant == "synthetic" else b"0")
    require([line for line in files["seabios/src/fw/p2p-profile.h"].splitlines()
             if line.startswith(b"#define P2P_PROFILE_ENABLED ")] == [enabled],
            "wrong firmware profile classification")
    return files["seabios/.config"]


def verify_sources(captured, project, files, project_files, expected_sources):
    configs = [source_archive(captured[f"seabios-p2p-{v}-source.tar.gz"],
                              v, project, files[NAMES[v]], project_files, expected_sources)
               for v in VARIANTS]
    require(configs[0] == configs[1] and configs[0], "variants used different normalized configs")


def rebuild_receipt(variant, first, second, output):
    require(variant in VARIANTS, "invalid variant")
    raw_a, raw_b = capture(first, ROM_SIZE), capture(second, ROM_SIZE)
    require(first.resolve() != second.resolve() and not first.samefile(second),
            "rebuild must be a separate file")
    require(len(raw_a) == len(raw_b) == ROM_SIZE, "expected exact 256 KiB firmware images")
    require(raw_a == raw_b, f"{variant}: independently built ROM digests differ")
    require(capture(first, ROM_SIZE) == raw_a and capture(second, ROM_SIZE) == raw_b,
            "rebuild input changed during comparison")
    a, b = digest(raw_a), digest(raw_b)
    write_new(output, {"variant": variant, "method": "two-clean-exports-same-toolchain",
                       "first": a, "second": b})
    print(f"REBUILD MATCH {variant} {a['sha256']}")


def exact_digest(value, expected):
    return (isinstance(value, dict) and set(value) == {"sha256", "bytes"}
            and isinstance(value["sha256"], str) and type(value["bytes"]) is int
            and value == expected)


def verify_receipts(captured, files):
    for v in VARIANTS:
        require(files[NAMES[v]]["bytes"] == ROM_SIZE, "expected exact 256 KiB firmware image")
        r = decode_json(captured[f"rebuild-{v}.json"])
        require(isinstance(r, dict) and set(r) == {"variant", "method", "first", "second"}
                and r["variant"] == v and r["method"] == "two-clean-exports-same-toolchain"
                and all(exact_digest(r[k], files[NAMES[v]]) for k in ("first", "second")),
                f"invalid or mismatched rebuild receipt: {v}")
    disabled = captured["disabled.log"].decode("utf-8")
    refused = captured["refused.log"].decode("utf-8")
    require("PCI: P2P DISABLED:" in disabled and "PCI: P2P REFUSE:" not in disabled
            and "PCI: P2P PASS:" not in disabled, "invalid disabled smoke evidence")
    require("PCI: P2P REFUSE:" in refused and "PCI: P2P PASS:" not in refused
            and "PCI: P2P DISABLED:" not in refused, "invalid synthetic refusal smoke evidence")


def expected_identity(project, run_id, attempt):
    require(COMMIT.fullmatch(project) and re.fullmatch(r"[1-9][0-9]{0,19}", run_id)
            and re.fullmatch(r"[1-9][0-9]{0,9}", attempt), "invalid build identity")
    return {"schema": 1, "classification": "CI_TEST_ONLY_NOT_FOR_DEPLOYMENT",
            "project_commit": project, "upstream_commit": BASE,
            "run_id": run_id, "run_attempt": attempt,
            "reproducibility": "same-run-same-toolchain-two-clean-exports",
            "hardware_qualified": False, "public_distribution_authorized": False}


def verify_captured(captured, project, run_id, attempt, project_files, expected_sources):
    expected = expected_identity(project, run_id, attempt)
    m = decode_json(captured["PROVENANCE.json"])
    require(isinstance(m, dict) and set(m) == set(expected) | {"files"} and
            all(type(m[k]) is type(v) and m[k] == v for k,v in expected.items()),
            "provenance identity or qualification mismatch")
    files = {n: digest(captured[n]) for n in sorted(FILES)}
    require(isinstance(m["files"], dict) and set(m["files"]) == FILES
            and all(exact_digest(m["files"][n], files[n]) for n in FILES),
            "provenance file digest/size mismatch")
    verify_receipts(captured, files)
    verify_sources(captured, project, files, project_files, expected_sources)
    names = sorted(FILES | {"PROVENANCE.json"})
    want = "".join(f"{digest(captured[n])['sha256']}  {n}\n" for n in names).encode()
    require(captured["SHA256SUMS"] == want,
            "checksum list missing, changed, duplicated or unordered")


def provenance(directory, project, run_id, attempt, project_files, expected_sources):
    expected = expected_identity(project, run_id, attempt)
    captured = package_snapshot(directory, FILES)
    files = {n: digest(captured[n]) for n in sorted(FILES)}
    result = {**expected, "files": files}
    # Validate the complete candidate in memory BEFORE publishing either
    # receipt. Parse the same bytes that are represented by the digests.
    captured["PROVENANCE.json"] = json_bytes(result)
    captured["SHA256SUMS"] = "".join(
        f"{digest(captured[n])['sha256']}  {n}\n"
        for n in sorted(FILES | {"PROVENANCE.json"})).encode()
    verify_captured(captured, project, run_id, attempt, project_files, expected_sources)
    unchanged(directory, {n: captured[n] for n in FILES})
    created = []
    try:
        for name in ("PROVENANCE.json", "SHA256SUMS"):
            write_bytes(directory / name, captured[name])
            created.append(directory / name)
        unchanged(directory, captured)
    except BaseException:
        for path in reversed(created):
            path.unlink()
        sync_dir(directory)
        raise
    print_pass()


def print_pass():
    print("SOURCE EVIDENCE PASS: exact inventory and independent pinned upstream/patch reconstruction")
    print("CI EVIDENCE PASS: exact inventory, build identity, digests and rebuild receipts")
    print("NOT a signature, independent build attestation, hardware test or public-release approval")


def verify(directory, project, run_id, attempt, project_files, expected_sources):
    captured = package_snapshot(directory, FILES | {"PROVENANCE.json", "SHA256SUMS"})
    verify_captured(captured, project, run_id, attempt, project_files, expected_sources)
    unchanged(directory, captured)
    print_pass()


def main():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    sub = p.add_subparsers(dest="action", required=True)
    r = sub.add_parser("rebuild-receipt")
    r.add_argument("variant", choices=VARIANTS)
    r.add_argument("first", type=Path)
    r.add_argument("second", type=Path)
    r.add_argument("output", type=Path)
    for action in ("create", "verify"):
        q = sub.add_parser(action, allow_abbrev=False)
        q.add_argument("directory", type=Path)
        q.add_argument("--project-commit", required=True)
        q.add_argument("--run-id", required=True)
        q.add_argument("--run-attempt", required=True)
        q.add_argument("--upstream-tree", required=True, type=Path,
                       help="independently reviewed checkout at pinned SeaBIOS commit")
    a = p.parse_args()
    if a.action == "rebuild-receipt":
        rebuild_receipt(a.variant, a.first, a.second, a.output)
    else:
        fn = provenance if a.action == "create" else verify
        expected_identity(a.project_commit, a.run_id, a.run_attempt)
        project = project_snapshot(Path(__file__).resolve().parents[1], a.project_commit)
        expected = reconstruct_sources(a.upstream_tree.resolve(strict=True), project)
        fn(a.directory, a.project_commit, a.run_id, a.run_attempt, project, expected)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, TypeError, tarfile.TarError, zlib.error,
            subprocess.SubprocessError) as exc:
        print(f"CI EVIDENCE REFUSE: {exc}", file=sys.stderr)
        sys.exit(1)
