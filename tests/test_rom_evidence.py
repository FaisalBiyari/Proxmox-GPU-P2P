# SPDX-License-Identifier: MIT
"""Offline adversarial tests for the CI evidence verifier."""
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("evidence", ROOT / "scripts/verify-rom-evidence.py")
v = importlib.util.module_from_spec(spec)
spec.loader.exec_module(v)
PROJECT = "1" * 40


def archive(path, files):
    with tarfile.open(path, "w:gz") as tf:
        for name, data in files.items():
            item = tarfile.TarInfo(name)
            item.size = len(data)
            tf.addfile(item, io.BytesIO(data))


def sources(variant, binary):
    upstream = {
        "COPYING": (ROOT / "LICENSES/GPL-3.0-only.txt").read_bytes(),
        "COPYING.LESSER": (ROOT / "LICENSES/LGPL-3.0-only.txt").read_bytes(),
        "Makefile": b"fixture",
        "src/fw/pciinit.c": b"fixture modified source",
        "scripts/buildversion.py": b"fixture",
    }
    tracked = [{"path": k, "sha256": hashlib.sha256(val).hexdigest()}
               for k, val in upstream.items()]
    result = {"seabios/" + k: val for k, val in upstream.items()}
    result.update({
        "seabios/src/fw/p2p-profile.h": b"#define P2P_PROFILE_ENABLED " +
            (b"1\n" if variant == "synthetic" else b"0\n"),
        "seabios/src/fw/p2p-identity.h": b"fixture",
        "seabios/.version": (v.BASE + "\n").encode(),
        "seabios/.config": b"CONFIG_QEMU=y\n",
        "README.txt": b"CI only",
        "build-evidence/autoconf.h": b"fixture",
        "build-evidence/autoversion.h": (
            f'#define BUILD_VERSION "{v.BASE}-p2p-{PROJECT}-{variant}"\n').encode(),
        "build-evidence/notice-review.txt": b"review required",
        "build-evidence/upstream-notices.json": json.dumps({
            "upstream_commit": v.BASE, "review_required": True,
            "tracked_files": len(tracked), "files": tracked}).encode(),
        "build-evidence/build.txt": ("\n".join([
            f"variant={variant}", f"upstream_commit={v.BASE}", f"project_commit={PROJECT}",
            f"binary={v.NAMES[variant]}", f"{binary['sha256']}  {v.NAMES[variant]}",
            f"EXTRAVERSION=-p2p-{PROJECT}-{variant}"])+"\n").encode(),
    })
    project_files = v.PROJECT_FILES | ({"tests/fixtures/synthetic-rom-profile.json"}
                                      if variant == "synthetic" else set())
    for name in project_files:
        result["project/" + name] = (ROOT / name).read_bytes()
    return result


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.pkg = self.root / "package"
        self.pkg.mkdir()
        (self.pkg / "README.txt").write_text("CI only")
        (self.pkg / "toolchain.txt").write_text("fixture compiler")
        (self.pkg / "disabled.log").write_text("PCI: P2P DISABLED: fixture\n")
        (self.pkg / "refused.log").write_text("PCI: P2P REFUSE: fixture\n")
        self.archives = {}
        for variant in v.VARIANTS:
            first = self.pkg / v.NAMES[variant]
            first.write_bytes(variant.encode())
            second = self.root / variant
            second.write_bytes(first.read_bytes())
            v.rebuild_receipt(variant, first, second, self.pkg / f"rebuild-{variant}.json")
            self.archives[variant] = sources(variant, v.record(first))
            self.make_archive(variant)

    def make_archive(self, variant):
        archive(self.pkg / f"seabios-p2p-{variant}-source.tar.gz", self.archives[variant])

    def create(self):
        v.provenance(self.pkg, PROJECT, "123", "1")

    def test_complete_evidence(self):
        self.create()
        v.verify(self.pkg, PROJECT, "123", "1")

    def test_wrong_identity_or_attempt(self):
        self.create()
        for project, run, attempt in (("2"*40,"123","1"), (PROJECT,"124","1"), (PROJECT,"123","2")):
            with self.subTest(run=run, attempt=attempt), self.assertRaises(ValueError):
                v.verify(self.pkg, project, run, attempt)

    def test_modified_binary_or_extra_file(self):
        self.create()
        p = self.pkg / v.NAMES["disabled"]
        p.write_bytes(b"tampered")
        with self.assertRaisesRegex(ValueError, "digest"):
            v.verify(self.pkg, PROJECT, "123", "1")
        p.write_bytes(b"disabled")
        (self.pkg / "extra").touch()
        with self.assertRaisesRegex(ValueError, "entries"):
            v.verify(self.pkg, PROJECT, "123", "1")

    def test_changed_checksum(self):
        self.create()
        p = self.pkg / "SHA256SUMS"
        p.write_text(p.read_text() + p.read_text().splitlines()[0] + "\n")
        with self.assertRaisesRegex(ValueError, "checksum"):
            v.verify(self.pkg, PROJECT, "123", "1")

    def test_rebuild_mismatch_and_same_file(self):
        first = self.pkg / v.NAMES["disabled"]
        other = self.root / "bad"
        other.write_bytes(b"different")
        for path in (other, first):
            with self.assertRaises(ValueError):
                v.rebuild_receipt("disabled", first, path, self.root / "bad.json")

    def test_wrong_smoke_result(self):
        (self.pkg / "refused.log").write_text("PCI: P2P PASS: unexpected\n")
        with self.assertRaisesRegex(ValueError, "smoke"):
            self.create()

    def test_source_hash_and_project_copy_mismatch(self):
        data = self.archives["disabled"]
        for path in ("seabios/src/fw/pciinit.c", "project/LICENSE"):
            orig = data[path]
            data[path] = b"tampered"
            self.make_archive("disabled")
            with self.subTest(path=path), self.assertRaises(ValueError):
                v.source_archive(self.pkg / "seabios-p2p-disabled-source.tar.gz",
                                 "disabled", PROJECT, v.record(self.pkg / v.NAMES["disabled"]), ROOT)
            data[path] = orig

    def test_different_normalized_config(self):
        self.archives["synthetic"]["seabios/.config"] = b"different\n"
        self.make_archive("synthetic")
        with self.assertRaisesRegex(ValueError, "different normalized"):
            self.create()

    def test_variant_and_version_mismatch(self):
        data = self.archives["disabled"]
        for key, replacement in (("seabios/src/fw/p2p-profile.h", b"#define P2P_PROFILE_ENABLED 1"),
                                 ("build-evidence/autoversion.h", b"dirty timestamp")):
            orig = data[key]
            data[key] = replacement
            self.make_archive("disabled")
            with self.subTest(key=key), self.assertRaises(ValueError):
                v.source_archive(self.pkg / "seabios-p2p-disabled-source.tar.gz",
                                 "disabled", PROJECT, v.record(self.pkg / v.NAMES["disabled"]), ROOT)
            data[key] = orig

    def test_reject_archive_path_traversal_links_duplicates(self):
        p = self.root / "malicious.tar.gz"
        for name in ("../outside", "/absolute", "a/../../outside", "a\\b"):
            archive(p, {name: b"data"})
            with self.subTest(name=name), self.assertRaises(ValueError):
                v.archive_files(p)
        with tarfile.open(p, "w:gz") as tf:
            info = tarfile.TarInfo("link")
            info.type = tarfile.SYMTYPE
            info.linkname = "/etc/passwd"
            tf.addfile(info)
        with self.assertRaisesRegex(ValueError, "unsupported"):
            v.archive_files(p)
        archive(p, {"file": b"a", "./file": b"b"})
        with self.assertRaisesRegex(ValueError, "duplicate"):
            v.archive_files(p)

    def test_source_inventory_requires_every_file(self):
        del self.archives["disabled"]["seabios/Makefile"]
        self.make_archive("disabled")
        with self.assertRaisesRegex(ValueError, "missing upstream"):
            self.create()


if __name__ == "__main__":
    unittest.main()
