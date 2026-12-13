# SPDX-License-Identifier: MIT
"""Offline adversarial tests for the CI evidence verifier."""
import hashlib
import importlib.util
import io
import json
import os
import subprocess
import zlib
from unittest.mock import patch
from types import SimpleNamespace
from pathlib import Path
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("evidence", ROOT / "scripts/verify-rom-evidence.py")
v = importlib.util.module_from_spec(spec)
spec.loader.exec_module(v)
PROJECT = "1" * 40
PROJECT_BYTES = {name: (ROOT / name).read_bytes() for name in
                 v.PROJECT_FILES | {"tests/fixtures/synthetic-rom-profile.json"}}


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
    tracked = []
    for k, val in upstream.items():
        is_text, matches = v.notice_lines(PROJECT_BYTES, val)
        tracked.append({"path": k, "sha256": hashlib.sha256(val).hexdigest(),
                        "text": is_text, "notice_matches": matches})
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
            first.write_bytes(variant.encode().ljust(v.ROM_SIZE, b"\0"))
            second = self.root / variant
            second.write_bytes(first.read_bytes())
            v.rebuild_receipt(variant, first, second, self.pkg / f"rebuild-{variant}.json")
            self.archives[variant] = sources(variant, v.record(first))
            self.make_archive(variant)
        self.expected = {"tracked": {e["path"] for e in json.loads(
            self.archives["disabled"]["build-evidence/upstream-notices.json"])["files"]},
            "variants": {variant: {name.removeprefix("seabios/"): raw
                                   for name, raw in self.archives[variant].items()
                                   if name.startswith("seabios/") and name not in
                                   ("seabios/.version","seabios/.config")} for variant in v.VARIANTS}}

    def make_archive(self, variant):
        archive(self.pkg / f"seabios-p2p-{variant}-source.tar.gz", self.archives[variant])

    def create(self):
        v.provenance(self.pkg, PROJECT, "123", "1", PROJECT_BYTES, self.expected)

    def test_complete_evidence(self):
        self.create()
        v.verify(self.pkg, PROJECT, "123", "1", PROJECT_BYTES, self.expected)

    def test_wrong_identity_or_attempt(self):
        self.create()
        for project, run, attempt in (("2"*40,"123","1"), (PROJECT,"124","1"), (PROJECT,"123","2")):
            with self.subTest(run=run, attempt=attempt), self.assertRaises(ValueError):
                v.verify(self.pkg, project, run, attempt, PROJECT_BYTES, self.expected)

    def test_modified_binary_or_extra_file(self):
        self.create()
        p = self.pkg / v.NAMES["disabled"]
        p.write_bytes(b"tampered")
        with self.assertRaisesRegex(ValueError, "digest"):
            v.verify(self.pkg, PROJECT, "123", "1", PROJECT_BYTES, self.expected)
        p.write_bytes(b"disabled".ljust(v.ROM_SIZE,b"\0"))
        (self.pkg / "extra").touch()
        with self.assertRaisesRegex(ValueError, "entries"):
            v.verify(self.pkg, PROJECT, "123", "1", PROJECT_BYTES, self.expected)

    def test_changed_checksum(self):
        self.create()
        p = self.pkg / "SHA256SUMS"
        p.write_text(p.read_text() + p.read_text().splitlines()[0] + "\n")
        with self.assertRaisesRegex(ValueError, "checksum"):
            v.verify(self.pkg, PROJECT, "123", "1", PROJECT_BYTES, self.expected)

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
                v.source_archive(v.capture(self.pkg / "seabios-p2p-disabled-source.tar.gz"),
                                 "disabled", PROJECT, v.record(self.pkg / v.NAMES["disabled"]), PROJECT_BYTES, self.expected)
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
                v.source_archive(v.capture(self.pkg / "seabios-p2p-disabled-source.tar.gz"),
                                 "disabled", PROJECT, v.record(self.pkg / v.NAMES["disabled"]), PROJECT_BYTES, self.expected)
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

    def test_self_consistent_forged_source_refused(self):
        data=self.archives["disabled"]
        name="seabios/src/fw/pciinit.c"
        data[name]=b"forged source"
        inventory=json.loads(data["build-evidence/upstream-notices.json"])
        for entry in inventory["files"]:
            if entry["path"]=="src/fw/pciinit.c":
                entry["sha256"]=hashlib.sha256(data[name]).hexdigest()
        data["build-evidence/upstream-notices.json"]=json.dumps(inventory).encode()
        self.make_archive("disabled")
        with self.assertRaisesRegex(ValueError,"independent pinned reconstruction"):
            self.create()
        self.assertFalse((self.pkg/"PROVENANCE.json").exists())

    def test_notice_inventory_cannot_omit_track(self):
        data=self.archives["disabled"]
        inventory=json.loads(data["build-evidence/upstream-notices.json"])
        inventory["files"]=[e for e in inventory["files"] if e["path"]!="Makefile"]
        inventory["tracked_files"]-=1
        del data["seabios/Makefile"]
        data["build-evidence/upstream-notices.json"]=json.dumps(inventory).encode()
        self.make_archive("disabled")
        with self.assertRaisesRegex(ValueError,"missing upstream tracked source"):
            self.create()

    def test_forged_profile_even_with_enabled_marker_refused(self):
        self.archives["synthetic"]["seabios/src/fw/p2p-profile.h"] += b"// unreviewed\n"
        self.make_archive("synthetic")
        with self.assertRaisesRegex(ValueError,"independent pinned reconstruction"):
            self.create()

    def test_capture_refuses_symlink_hardlink_fifo_writable_and_drift(self):
        p=self.root/"file"
        target=self.root/"target"
        target.write_bytes(b"abc")
        for make in (lambda:p.symlink_to(target),lambda:os.link(target,p),lambda:os.mkfifo(p)):
            make()
            with self.subTest(make=make), self.assertRaises((ValueError,OSError)):
                v.capture(p)
            p.unlink()
        p.write_bytes(b"abc")
        p.chmod(0o666)
        with self.assertRaises(ValueError):
            v.capture(p)
        p.chmod(0o600)
        st=p.stat()
        fields=("st_dev","st_ino","st_mode","st_uid","st_gid","st_nlink",
                "st_size","st_mtime_ns","st_ctime_ns")
        changed=SimpleNamespace(**{k:getattr(st,k) for k in fields})
        changed.st_ctime_ns+=1
        with patch.object(v.os,"fstat",side_effect=[st,changed]):
            with self.assertRaisesRegex(ValueError,"file changed"):
                v.capture(p)

    def test_gzip_and_tar_trailing_data_and_expansion_bound(self):
        p=self.root/"archive.tar.gz"
        archive(p,{"file":b"data"})
        raw=p.read_bytes()
        for bad in (raw+b"garbage",raw+raw,raw[:-4]):
            with self.subTest(bad=len(bad)), self.assertRaises((ValueError,zlib.error)):
                v.archive_bytes(bad)
        expanded=zlib.decompress(raw,16+zlib.MAX_WBITS)
        with patch.object(v,"MAX_TAR",len(expanded)-1):
            with self.assertRaises(ValueError):
                v.archive_bytes(raw)
        for bad in (expanded+b"x"*512, expanded[:1024]):
            with self.assertRaises((ValueError,tarfile.TarError)):
                v.tar_files(bad)

    def test_archive_file_directory_collision_refused(self):
        p=self.root/"conflict.tar.gz"
        archive(p,{"file":b"x","file/child":b"y"})
        with self.assertRaisesRegex(ValueError,"crosses a regular file"):
            v.archive_files(p)

    def test_exact_rom_size_required(self):
        p=self.root/"short1"
        q=self.root/"short2"
        p.write_bytes(b"same")
        q.write_bytes(b"same")
        with self.assertRaisesRegex(ValueError,"256 KiB"):
            v.rebuild_receipt("disabled",p,q,self.root/"receipt.json")

    def test_no_publication_on_late_snapshot_change(self):
        real=v.unchanged
        def drift(directory,captured):
            if "PROVENANCE.json" in captured:
                (directory/"toolchain.txt").write_text("changed after publication")
            real(directory,captured)
        with patch.object(v,"unchanged",side_effect=drift):
            with self.assertRaisesRegex(ValueError,"package changed"):
                self.create()
        self.assertFalse((self.pkg/"PROVENANCE.json").exists())
        self.assertFalse((self.pkg/"SHA256SUMS").exists())

    def test_strict_digest_types_and_nonfinite_json(self):
        self.create()
        p=self.pkg/"PROVENANCE.json"
        m=json.loads(p.read_text())
        m["files"]["README.txt"]["bytes"]=float(m["files"]["README.txt"]["bytes"])
        p.write_text(json.dumps(m))
        with self.assertRaisesRegex(ValueError,"file digest"):
            v.verify(self.pkg,PROJECT,"123","1",PROJECT_BYTES,self.expected)
        with self.assertRaisesRegex(ValueError,"nonfinite"):
            v.decode_json(b'{"x":NaN}')

    def test_pinned_tree_listing_binds_every_blob(self):
        raw=b"source\n"
        sha=hashlib.sha1(b"blob "+str(len(raw)).encode()+b"\0"+raw).hexdigest()
        record=f"100644 blob {sha}\tfile.c".encode()+b"\0"
        v.verify_export_objects(record,{"file.c":raw})
        for listing,files in ((record,{"file.c":b"changed"}),(record,{}),
                              (record+record,{"file.c":raw}),
                              (record.replace(b"100644",b"120000"),{"file.c":raw}),
                              (record[:-1],{"file.c":raw})):
            with self.subTest(listing=listing), self.assertRaises(ValueError):
                v.verify_export_objects(listing,files)

    def test_omitted_or_fabricated_notice_line_refused(self):
        data=self.archives["disabled"]
        inventory=json.loads(data["build-evidence/upstream-notices.json"])
        entry=next(e for e in inventory["files"] if e["path"]=="COPYING")
        self.assertTrue(entry["notice_matches"])
        original=entry["notice_matches"]
        for matches in ([],original+[{"line":99999,"text":"invented"}]):
            entry["notice_matches"]=matches
            data["build-evidence/upstream-notices.json"]=json.dumps(inventory).encode()
            self.make_archive("disabled")
            with self.assertRaisesRegex(ValueError,"notice line evidence"):
                self.create()

    def test_source_inventory_requires_every_file(self):
        del self.archives["disabled"]["seabios/Makefile"]
        self.make_archive("disabled")
        with self.assertRaisesRegex(ValueError, "missing upstream"):
            self.create()


if __name__ == "__main__":
    unittest.main()
