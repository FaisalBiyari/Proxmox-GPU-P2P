# SPDX-License-Identifier: MIT
"""Offline raw HIP evidence tests; no real GPU or PVE access."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("raw_peer", ROOT / "scripts/peer3-run.py")
p = importlib.util.module_from_spec(spec)
spec.loader.exec_module(p)
BOOT = "00000000-0000-0000-0000-000000000001"
BDFS = ["0000:02:00.0", "0000:03:00.0"]
C = {"bdfs": BDFS, "size_mib": 1, "iters": 2, "warmup": 1, "seed": p.DEFAULT_SEED}


def fixture(c=C):
    n = len(c["bdfs"])
    lines = ["PEER3 EVIDENCE v2", "HIP runtime=60400000 driver=60400000"]
    for i, bdf in enumerate(reversed(c["bdfs"])):
        lines.append(f"GPU {i} pci={bdf} name=Fixture GPU arch=gfx1030 VRAM_bytes=34359738368")
    lines.append(f"CONFIG devices={n} size_MiB={c['size_mib']} warmup={c['warmup']} "
                 f"iters={c['iters']} seed={c['seed']} timing=host_enqueue_to_stream_completion "
                 "verification=full_owner_local_CPU_readback")
    size = c["size_mib"] * p.MIB
    for a in range(n):
        for b in range(n):
            if a == b:
                continue
            for m, mode in enumerate(p.MODES):
                for i in range(c["warmup"]+c["iters"]):
                    label = f"pair={a}->{b} mode={mode} trial={i} phase={'warmup' if i<c['warmup'] else 'timed'}"
                    seed = (c["seed"] + (((a*8+b)*3+m)*16+i)*0x9e3779b1) & 0xffffffff
                    lines.extend((f"START {label} seed={seed}",
                                  f"VERIFIED {label} bytes={size} payload_words={size//4} "
                                  "guard_words_per_buffer=2048 wrong=0 seconds=0.0009765625 "
                                  f"GiB/s={c['size_mib']}"))
                lines.append(f"SUMMARY pair={a}->{b} mode={mode} timed={c['iters']} "
                             f"min_GiB/s={c['size_mib']} median_GiB/s={c['size_mib']} max_GiB/s={c['size_mib']}")
    pairs = n*(n-1)
    lines.append(f"PEER3: PASS pairs={pairs} verified_transfers={pairs*3*(c['warmup']+c['iters'])} "
                 f"timed_transfers={pairs*3*c['iters']} wrong=0")
    return ("\n".join(lines)+"\n").encode()


class LogContract(unittest.TestCase):
    def test_complete_reordered_pci_set(self):
        result = p.audit_log(fixture(), C)
        self.assertEqual((result["pairs"],result["verified_transfers"],result["timed_transfers"]), (2,18,12))
        self.assertEqual([x["bdf"] for x in result["devices"]], list(reversed(BDFS)))

    def test_maximum_matrix(self):
        c = dict(C, bdfs=[f"0000:{i+2:02x}:00.0" for i in range(8)],
                 iters=10, warmup=5, seed=0xffffffff, size_mib=1024)
        result = p.audit_log(fixture(c), c)
        self.assertEqual((result["pairs"],result["verified_transfers"],result["timed_transfers"]), (56,2520,1680))

    def test_same_count_wrong_or_duplicate_pci_refused(self):
        for replacement in (b"0000:04:00.0", b"0000:03:00.0", b"0000:02:20.0"):
            with self.subTest(replacement=replacement), self.assertRaises(p.Refuse):
                p.audit_log(fixture().replace(b"0000:02:00.0", replacement), C)

    def test_stale_or_ambiguous_parameters_refused(self):
        for changes in ({"seed":0}, {"size_mib":2}, {"warmup":0}, {"iters":1},
                        {"iters":True}, {"size_mib":1.0}):
            with self.subTest(changes=changes), self.assertRaises(p.Refuse):
                p.audit_log(fixture(), dict(C, **changes))

    def test_missing_reordered_and_duplicate_trials_refused(self):
        lines = fixture().splitlines(keepends=True)
        for corrupted in (lines[:6]+lines[7:], lines[:5]+[lines[6],lines[5]]+lines[7:],
                          lines[:7]+[lines[6]]+lines[7:]):
            with self.assertRaises(p.Refuse):
                p.audit_log(b"".join(corrupted), C)

    def test_failed_or_inconsistent_numerical_result_refused(self):
        for old,new in ((b"wrong=0",b"wrong=1"), (b"bytes=1048576",b"bytes=1048575"),
                        (b"guard_words_per_buffer=2048",b"guard_words_per_buffer=0"),
                        (b"seconds=0.0009765625",b"seconds=0"),
                        (b"GiB/s=1",b"GiB/s=2"), (b"median_GiB/s=1",b"median_GiB/s=3"),
                        (b"seconds=0.0009765625",b"seconds=1e999"),
                        (b"GiB/s=1",b"GiB/s=NaN")):
            with self.subTest(old=old,new=new), self.assertRaises(p.Refuse):
                p.audit_log(fixture().replace(old,new,1), C)

    def test_truncation_trailing_output_and_old_log_refused(self):
        for raw in (fixture()[:-1], fixture()+b"PEER3: FAIL\n", fixture().split(b"\n",1)[1],
                    fixture().replace(b"name=Fixture",b"name=\x1bFixture")):
            with self.assertRaises(p.Refuse):
                p.audit_log(raw,C)


class RunnerContract(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.directory = self.root / "evidence"
        self.directory.mkdir(mode=0o700)
        # Use a real ELF copied into a private test directory, never GPU code.
        self.binary = self.root / "peer3"
        self.binary.write_bytes(Path("/usr/bin/true").read_bytes())
        self.binary.chmod(0o700)
        profile = json.loads((ROOT / "tests/fixtures/synthetic-rom-profile.json").read_text())
        self.guest = p.verifier()
        lo, size, gpus = self.guest.compiler().parse(profile)
        self.manifest = {"version":2,"vmid":"1003","hole_start":lo,"hole_size":size,"upstream_slot":5,
                         "gpus":[{**g,"bdf":f"0000:{g['bus']:02x}:00.0",
                                  "host_bdf":f"0000:{i+16:02x}:00.0",
                                  "subsystem_vendor":0x1002,"subsystem_device":0x1234}
                                 for i,g in enumerate(gpus)]}
        self.path = self.root / "guest-expected.json"
        self.path.write_text(json.dumps(self.manifest))
        self.args = argparse.Namespace(manifest=self.path, sha256=hashlib.sha256(self.path.read_bytes()).hexdigest(),
                                       binary=self.binary,binary_sha256=hashlib.sha256(self.binary.read_bytes()).hexdigest(),
                                       log_dir=self.directory,size_mib=1,iters=1,warmup=0,seed=0)
        self.uid = os.getuid()
        self.c = p.config(self.args,self.manifest)
        self.receipt = self.directory / "peer3-evidence.json"

    def runner(self, argv, **kwargs):
        self.assertEqual(kwargs["pass_fds"], (int(kwargs["executable"].rsplit("/",1)[1]),))
        self.assertEqual(argv[argv.index("--expected-bdfs")+1],",".join(self.c["bdfs"]))
        os.write(kwargs["stdout"],fixture(self.c))
        return subprocess.CompletedProcess(argv,0)

    def run_fixture(self, runner=None, boot=BOOT):
        with patch.object(self.guest,"boot_id",return_value=boot):
            return p.invoke(self.args,self.guest,uid=self.uid,runner=runner or self.runner,env={})

    def test_manifest_binary_and_log_bound_receipt(self):
        report = self.run_fixture()
        self.assertEqual(report,json.loads(self.receipt.read_text()))
        self.assertEqual(report["manifest_sha256"],self.args.sha256)
        self.assertEqual(report["binary_sha256"],self.args.binary_sha256)
        self.assertEqual(report["log_sha256"],hashlib.sha256((self.directory/"peer3.log").read_bytes()).hexdigest())
        self.assertEqual(report["boot_id"],BOOT)
        self.assertEqual(report["physical_route"],"NOT_VERIFIED")
        self.assertEqual(self.receipt.stat().st_mode & 0o777,0o600)
        with self.assertRaises(p.Refuse):
            self.run_fixture()

    def test_bad_reviewed_binary_digest_refused_before_execution(self):
        self.args.binary_sha256 = "0"*64
        with self.assertRaisesRegex(p.Refuse,"binary SHA-256"):
            self.run_fixture()
        self.assertEqual(list(self.directory.iterdir()),[])

    def test_manifest_digest_mismatch_refused_before_execution(self):
        self.args.sha256="0"*64
        with self.assertRaises(self.guest.Refuse):
            self.run_fixture()
        self.assertEqual(list(self.directory.iterdir()),[])

    def test_symlink_binary_and_writable_binary_refused(self):
        alias = self.root / "alias"
        alias.symlink_to(self.binary)
        with self.assertRaises(p.Refuse):
            p.open_binary(alias,self.uid,self.args.binary_sha256)
        self.binary.chmod(0o777)
        with self.assertRaises(p.Refuse):
            p.open_binary(self.binary,self.uid,self.args.binary_sha256)

    def test_nonzero_child_never_publishes_success(self):
        def fail(argv, **kwargs):
            self.runner(argv,**kwargs)
            return subprocess.CompletedProcess(argv,1)
        with self.assertRaisesRegex(p.Refuse,"exited nonzero"):
            self.run_fixture(fail)
        self.assertTrue((self.directory/"peer3.log").exists())
        self.assertFalse(self.receipt.exists())

    def test_boot_change_never_publishes_success(self):
        with patch.object(self.guest,"boot_id",side_effect=[BOOT,"00000000-0000-0000-0000-000000000002"]):
            with self.assertRaisesRegex(p.Refuse,"boot or reviewed manifest changed"):
                p.invoke(self.args,self.guest,uid=self.uid,runner=self.runner,env={})
        self.assertFalse(self.receipt.exists())

    def test_binary_mutation_never_publishes_success(self):
        def mutate(argv, **kwargs):
            result = self.runner(argv,**kwargs)
            with self.binary.open("ab") as f:
                f.write(b"changed")
            return result
        with self.assertRaisesRegex(p.Refuse,"executable changed"):
            self.run_fixture(mutate)
        self.assertFalse(self.receipt.exists())

    def test_real_descriptor_exec_does_not_accept_empty_success(self):
        # Actually execute the hashed /usr/bin/true copy via the production
        # descriptor path. Its exit 0 without the HIP log is not accepted.
        with self.assertRaisesRegex(p.Refuse,"raw log size"):
            self.run_fixture(p.run_benchmark)
        self.assertFalse(self.receipt.exists())

    def test_unsafe_or_nonempty_evidence_directory_refused(self):
        self.directory.chmod(0o755)
        with self.assertRaises(p.Refuse):
            self.run_fixture()
        self.directory.chmod(0o700)
        (self.directory/"old.log").touch()
        with self.assertRaises(p.Refuse):
            self.run_fixture()


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--cpp-fixture":
        result = p.audit_log(Path(sys.argv[2]).read_bytes(), C)
        if result["pairs"] != 2 or result["verified_transfers"] != 18 or result["timed_transfers"] != 12:
            raise RuntimeError("wrong CPU fixture coverage")
        print("PEER3 C++/PYTHON EVIDENCE CONTRACT PASS (synthetic CPU only)")
    else:
        unittest.main()
