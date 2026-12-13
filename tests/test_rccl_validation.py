# SPDX-License-Identifier: MIT
"""Offline checks for the shared collective contract and strict log evidence."""
import argparse
import copy
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import rccl_validation as v

spec = importlib.util.spec_from_file_location("rccl_transport", SCRIPTS / "rccl-transport.py")
t = importlib.util.module_from_spec(spec)
spec.loader.exec_module(t)

C = {"ranks": 4, "size_mib": 1, "iters": 2, "warmup": 1, "timeout_seconds": 30}
BOOT = "00000000-0000-0000-0000-000000000001"
BDFS = [f"0000:{i+2:02x}:00.0" for i in range(C["ranks"])]


def metadata(c=C):
    return [{"rank": i, "local_rank": i, "visible_count": c["ranks"],
             "config": c, "host": "guest", "run_id": "fresh", "pid": 100+i,
             "log_dir": "/tmp/test", "boot_id": BOOT, "uuid": str(i), "device": "AMD GPU",
             "runtime": {"torch": "fixture", "hip": "fixture", "rccl": "fixture"},
             "environment": {k: None for k in v.VISIBILITY + v.TUNING}} for i in range(c["ranks"])]


def trial(i, c=C):
    return [{"rank": r, "trial": i, "seconds": (r+1)/100,
             "wrong": 0, "nonfinite": 0, "first": None} for r in range(c["ranks"])]


def fixture(c=C, modern=False):
    trials = [v.trial_result(trial(i,c),i,c) for i in range(c["iters"]+c["warmup"])]
    report = {"version": 2, "kind": "rocm-rccl-fp32-sum", "config": c,
              "ranks": metadata(c), "trials": trials, "summary": v.summary(trials,c),
              "transport": "NOT_VERIFIED"}
    logs = []
    n = c["ranks"]
    for r in range(n):
        ptr = f"0x{r+1000:x}"
        prefix = f"guest:{100+r}:321 [{r}] NCCL INFO "
        init = f"ncclCommInitRank comm {ptr} rank {r} nranks {n} cudaDev {r} nvmlDev {r} busId {r+2:x}000 commId 0xabc localSize 12 used 32 bytes on core 1 - Init COMPLETE"
        count = (f"comm:{ptr}, nRanks:{n}, nNodes:1, coll channels:2 collnet channels:2, nvls channels:0, p2p channels:2, p2p channels per peer:2"
                 if modern else "2 coll channels, 2 collnet channels, 0 nvls channels, 2 p2p channels, 2 p2p channels per peer")
        dst = (r+1)%n
        edges = [f"Channel {ch:02d}/0 : {r}[{r+2:x}000] -> {dst}[{dst+2:x}000] via P2P/IPC comm {ptr} nRanks {n:02d}" for ch in range(2)]
        logs.append("\n".join(prefix+x for x in [count,init,*edges])+"\n")
    return report, logs


def audit(report, logs):
    return t.audit(report, logs, BDFS)


class ContractTests(unittest.TestCase):
    def test_cli_requires_explicit_rank_and_logs(self):
        with self.assertRaises(SystemExit):
            v.parser().parse_args([])
        with self.assertRaises(SystemExit):
            v.parser().parse_args(["--ranks","1","--log-dir","/tmp/test"])
        self.assertEqual(v.parser().parse_args(["--ranks","4","--log-dir","/tmp/test"]).iters,30)

    def test_exact_integer_bound(self):
        for c in (C, dict(C,ranks=8,iters=100,warmup=10,size_mib=1024)):
            v.valid_config(c)
            self.assertLess(c["ranks"]*v.STEP*(c["iters"]+c["warmup"]),2**24)
        for key,val in (("ranks",True),("iters",0),("size_mib",1025),("warmup",-1)):
            with self.subTest(key=key), self.assertRaises(v.Refuse):
                v.valid_config(dict(C,**{key:val}))

    def test_launch_contract(self):
        e = {"RANK":"2","LOCAL_RANK":"2","WORLD_SIZE":"4","LOCAL_WORLD_SIZE":"4","GROUP_RANK":"0"}
        self.assertEqual(v.launch_identity(e,4),2)
        for key,value in (("WORLD_SIZE","8"),("LOCAL_RANK","1"),("GROUP_RANK","1"),
                          ("TORCHELASTIC_RESTART_COUNT","1"),("RANK","-1")):
            with self.subTest(key=key), self.assertRaises(v.Refuse):
                v.launch_identity(dict(e,**{key:value}),4)

    def test_rank_metadata(self):
        v.check_metadata(metadata(),C)
        for key,value in (("uuid","0"),("pid",100),("host","other"),("log_dir","/other"),
                          ("local_rank",0),("visible_count",3),("config",dict(C,iters=3))):
            data=metadata()
            data[1][key]=value
            with self.subTest(key=key), self.assertRaises(v.Refuse):
                v.check_metadata(data,C)

    def test_rank_metadata_strict_schema_and_types(self):
        for key, value in (("rank", True), ("local_rank", 1.0), ("visible_count", 4.0),
                           ("uuid", []), ("device", None), ("runtime", {}),
                           ("environment", {}), ("boot_id", "invalid"),
                           ("config", dict(C, ranks=4.0))):
            data = metadata()
            data[1][key] = value
            with self.subTest(key=key), self.assertRaises(v.Refuse):
                v.check_metadata(data, C)
        for key in ("host", "run_id", "boot_id", "runtime", "environment"):
            data = metadata()
            for r in data:
                del r[key]
            with self.subTest(key=key), self.assertRaises(v.Refuse):
                v.check_metadata(data, C)

    def test_gpu_uuid_partial_or_case_duplicate_refused(self):
        data = metadata()
        data[0]["uuid"] = ""
        with self.assertRaisesRegex(v.Refuse, "partial"):
            v.check_metadata(data, C)
        data = metadata()
        data[0]["uuid"], data[1]["uuid"] = "GPU-ABCD", "gpu-abcd"
        with self.assertRaisesRegex(v.Refuse, "duplicate"):
            v.check_metadata(data, C)
        for r in data:
            r["uuid"] = ""
        v.check_metadata(data, C)  # PCI manifest gate is still mandatory

    def test_invalid_shared_identity_even_if_all_ranks_agree(self):
        for key, value in (("host", "guest:other"), ("run_id", "none"),
                           ("log_dir", "relative"), ("boot_id", "0"*36),
                           ("runtime", {"torch": "fixture", "hip": "None", "rccl": "fixture"})):
            data = metadata()
            for r in data:
                r[key] = value
            with self.subTest(key=key), self.assertRaises(v.Refuse):
                v.check_metadata(data, C)

    def test_control_json_rejects_duplicates_and_nonfinite(self):
        for payload in ('{"rank":0,"rank":1}', '{"value":NaN}', '{"value":Infinity}'):
            with self.subTest(payload=payload), self.assertRaises(v.Refuse):
                v.decode_json(payload)
        self.assertEqual(v.decode_json('{"value":1}'), {"value": 1})

    def test_trial_result_rejects_ambiguous_types_and_missing_fields(self):
        for key, val in (("rank", True), ("trial", False), ("seconds", True)):
            data = trial(0)
            data[1][key] = val
            with self.subTest(key=key), self.assertRaises(v.Refuse):
                v.trial_result(data, 0, C)
        data = trial(0)
        del data[0]["first"]
        with self.assertRaises(v.Refuse):
            v.trial_result(data, 0, C)

    def test_slowest_rank_and_ring_factor(self):
        r=v.trial_result(trial(0),0,C)
        self.assertEqual(r["slowest_seconds"],.04)
        self.assertAlmostEqual(r["algobw_gib_s"],1/1024/.04)
        self.assertAlmostEqual(r["busbw_gib_s"],1.5*r["algobw_gib_s"])
        self.assertTrue(r["warmup"])

    def test_nonzero_rank_corruption_and_incomplete_results(self):
        for key,val in (("wrong",1),("trial",5),("rank",0),("seconds",float("nan")),
                        ("seconds",0),("nonfinite",1),("first",{"index":17})):
            data=trial(0)
            data[3][key]=val
            with self.subTest(key=key), self.assertRaises(v.Refuse):
                v.trial_result(data,0,C)
        with self.assertRaises(v.Refuse):
            v.trial_result(trial(0)[:-1],0,C)

    def test_missing_or_duplicate_trial(self):
        rs=[v.trial_result(trial(i),i,C) for i in range(3)]
        v.summary(rs,C)
        for bad in (rs[:-1],[rs[0],rs[1],rs[1]]):
            with self.assertRaises(v.Refuse):
                v.summary(bad,C)

    def test_exclusive_private_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory=Path(tmp)
            v.private_dir(directory)
            f=directory/"receipt"
            v.exclusive_text(f,"fresh")
            with self.assertRaises(FileExistsError):
                v.exclusive_text(f,"stale")
            self.assertEqual(f.read_text(),"fresh")
            directory.chmod(0o755)
            with self.assertRaises(v.Refuse):
                v.private_dir(directory)


class TransportTests(unittest.TestCase):
    def test_old_and_modern_logs(self):
        for modern in (False,True):
            r,l=fixture(modern=modern)
            a=audit(r,l)
            self.assertEqual(a["collective_channels"],2)
            self.assertEqual(a["observed_edges"],8)
            self.assertEqual(a["transports"],["P2P/IPC"])

    def test_direct_read_variants(self):
        r,l=fixture()
        l[2]=l[2].replace("P2P/IPC","P2P/IPC/read/CE")
        l[3]=l[3].replace("P2P/IPC","P2P/direct pointer/read")
        audit(r,l)

    def test_fallback_and_unrecognized_path(self):
        r,l=fixture()
        for path in ("SHM/direct/direct","NET/Socket/0","P2P/indirect/2[4000]",
                     "P2P/CUMEM","P2P/future"):
            bad=l.copy()
            bad[1]=bad[1].replace("P2P/IPC",path,1)
            with self.subTest(path=path), self.assertRaises(v.Refuse):
                audit(r,bad)

    def test_missing_channel_or_rank(self):
        r,l=fixture()
        with self.assertRaises(v.Refuse):
            audit(r,l[:-1])
        l[0]="\n".join(x for x in l[0].splitlines() if "Channel 01" not in x)
        with self.assertRaises(v.Refuse):
            audit(r,l)

    def test_foreign_process_communicator_bus_and_warning(self):
        r,l=fixture()
        for old,new in (("guest:101:","guest:999:"),("commId 0xabc","commId 0xdef"),
                        ("[4000]","[a000]"),("comm 0x3e9 nRanks","comm 0xbbb nRanks")):
            bad=l.copy()
            bad[1]=bad[1].replace(old,new)
            self.assertNotEqual(bad,l)
            with self.subTest(old=old), self.assertRaises(v.Refuse):
                audit(r,bad)
        bad=l.copy()
        bad[0]+="guest:100:1 [0] NCCL WARN runtime error\n"
        with self.assertRaises(RuntimeError):
            audit(r,bad)

    def test_disconnected_channels(self):
        r,l=fixture()
        # Split the ring into two disjoint pairs, still one outgoing edge/rank.
        l[1]=l[1].replace("2[4000]","0[2000]")
        l[3]=l[3].replace("0[2000]","2[4000]")
        with self.assertRaisesRegex(v.Refuse,"connectivity"):
            audit(r,l)

    def test_receipt_tamper(self):
        r,l=fixture()
        for key,val in (("wrong",1),("busbw_gib_s",999.0),("verified_ranks",3),
                        ("warmup",False),("rank_seconds",[.01])):
            bad=copy.deepcopy(r)
            bad["trials"][0][key]=val
            with self.subTest(key=key), self.assertRaises(v.Refuse):
                audit(bad,l)
        with self.assertRaises(v.Refuse):
            t.no_duplicates([("x",1),("x",2)])

    def test_manifest_inventory_mismatch_and_missing_identity(self):
        report, logs = fixture()
        self.assertEqual(t.audit(report, logs, list(reversed(BDFS)))["ranks"], 4)
        for bdfs in (BDFS[:-1], BDFS[:-1] + [BDFS[0]], BDFS[:-1] + ["0000:06:00.0"],
                     BDFS[:-1] + ["0000:05:20.0"]):
            with self.subTest(bdfs=bdfs), self.assertRaises(v.Refuse):
                t.audit(report, logs, bdfs)

    def test_reviewed_manifest_digest_and_parser(self):
        spec = importlib.util.spec_from_file_location("fixture_guest", SCRIPTS / "verify-identity.py")
        guest = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guest)
        profile = json.loads((SCRIPTS.parent / "tests/fixtures/synthetic-rom-profile.json").read_text())
        lo, size, gpus = guest.compiler().parse(profile)
        data = {"version": 2, "vmid": "1003", "hole_start": lo, "hole_size": size,
                "upstream_slot": 5, "gpus": [
                    {**g, "bdf": f"0000:{g['bus']:02x}:00.0",
                     "host_bdf": f"0000:{0x26+i*3:02x}:00.0",
                     "subsystem_vendor": 0x1002, "subsystem_device": 0x1234}
                    for i, g in enumerate(gpus)]}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "guest-expected.json"
            raw = json.dumps(data).encode()
            path.write_bytes(raw)
            digest = hashlib.sha256(raw).hexdigest()
            self.assertEqual(t.reviewed_bdfs(path, digest), [g["bdf"] for g in data["gpus"]])
            with self.assertRaises(RuntimeError):
                t.reviewed_bdfs(path, "0"*64)

    def test_foreign_log_device_refused(self):
        report, logs = fixture()
        logs[0] = logs[0].replace(" [0] NCCL INFO ", " [1] NCCL INFO ")
        with self.assertRaisesRegex(v.Refuse, "foreign evidence device"):
            audit(report, logs)

    def test_stale_boot_and_copied_directory_refused(self):
        report, _ = fixture()
        t.check_run_context(report, Path("/tmp/test"), BOOT)
        for directory, boot in ((Path("/tmp/other"), BOOT),
                                (Path("/tmp/test"), "00000000-0000-0000-0000-000000000002")):
            with self.subTest(directory=directory, boot=boot), self.assertRaises(v.Refuse):
                t.check_run_context(report, directory, boot)

    def test_strict_receipt_version_and_trial_fields(self):
        report, logs = fixture()
        for key, value in (("trial", False), ("warmup", 1), ("wrong", False),
                           ("verified_ranks", 4.0), ("rank_seconds", "1234")):
            bad = copy.deepcopy(report)
            bad["trials"][0][key] = value
            with self.subTest(key=key), self.assertRaises(v.Refuse):
                audit(bad, logs)
        for version in (1, 2.0, True):
            bad = dict(report, version=version)
            with self.subTest(version=version), self.assertRaises(v.Refuse):
                audit(bad, logs)

    def test_symlink_log_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            d=Path(tmp)
            (d/"real").write_text("log")
            (d/"link").symlink_to(d/"real")
            with self.assertRaises(OSError):
                t.read_file(d/"link")


if __name__ == "__main__":
    unittest.main()
