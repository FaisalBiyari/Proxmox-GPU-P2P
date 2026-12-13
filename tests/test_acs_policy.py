# SPDX-License-Identifier: MIT
"""Host-independent ACS tests. Never access physical PCI config space."""
import importlib.util
import json
import os
from unittest.mock import patch
from pathlib import Path
import tempfile
import subprocess
import unittest

SPEC = importlib.util.spec_from_file_location(
    "acs", Path(__file__).resolve().parents[1] / "scripts/gpu-p2p-acs.py")
a = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(a)

GPU = "0000:26:00.0"
OTHER = "0000:76:00.0"
BRIDGE = "0000:01:00.0"
BRIDGE2 = "0000:02:00.0"


def config_bytes(cap=0x7f, ctrl=0x1d):
    data = bytearray(4096)
    data[0x0e] = 1
    data[0x100:0x104] = (0x10000 | a.ACS_ID).to_bytes(4, "little")
    data[0x104:0x106] = cap.to_bytes(2, "little")
    data[0x106:0x108] = ctrl.to_bytes(2, "little")
    return data


class RegisterTests(unittest.TestCase):
    def test_stopped_uses_clean_fixed_command_and_refuses_diagnostics(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(a,"PID_DIR",Path(tmp)):
            good=subprocess.CompletedProcess([],0,"status: stopped\n","")
            with patch.object(a.subprocess,"run",return_value=good) as run:
                a.stopped("1003")
                self.assertEqual(run.call_args.args[0],["/usr/sbin/qm","status","1003"])
                self.assertEqual(run.call_args.kwargs["env"],{"PATH":"/usr/sbin:/usr/bin:/sbin:/bin","LC_ALL":"C"})
                self.assertEqual(run.call_args.kwargs["stdin"],subprocess.DEVNULL)
                with self.assertRaises(a.Refuse):
                    a.stopped("1003;command")
                self.assertEqual(run.call_count,1)
            with patch.object(a.subprocess,"run",return_value=subprocess.CompletedProcess([],0,"status: stopped\n","warning")):
                with self.assertRaises(a.Refuse):
                    a.stopped("1003")

    def parse(self, data):
        with tempfile.TemporaryFile() as f:
            f.write(data)
            f.flush()
            return a.find_acs(f.fileno())

    def test_reference_policy(self):
        self.assertEqual(a.target(0x7f, 0x1d), 1)
        self.assertEqual(a.target(0x7f, 0x7d), 0x61)

    def test_capability_mask(self):
        self.assertEqual(a.target(0x0c, 0x0c), 0)
        self.assertEqual(a.target(0x10, 0x10), 0)
        self.assertEqual(a.target(0, 0), 0)

    def test_find(self):
        self.assertEqual(self.parse(config_bytes()), (0x106, 0x7f, 0x1d))

    def test_absent(self):
        self.assertIsNone(self.parse(bytearray(4096)))

    def test_inaccessible(self):
        data = bytearray(4096)
        data[0x100:0x104] = b"\xff" * 4
        with self.assertRaises(a.Refuse):
            self.parse(data)
        with self.assertRaises(a.Refuse):
            self.parse(bytearray(256))

    def test_malformed_pointer(self):
        for nxt in (0x101, 0x080, 0x100):
            data = config_bytes()
            data[0x100:0x104] = ((nxt << 20) | 0x10000 | 1).to_bytes(4, "little")
            with self.subTest(nxt=nxt), self.assertRaises(a.Refuse):
                self.parse(data)

    def test_follow_capability(self):
        data = config_bytes()
        data[0x140:0x148] = data[0x100:0x108]
        data[0x100:0x104] = ((0x140 << 20) | 0x10000 | 1).to_bytes(4, "little")
        self.assertEqual(self.parse(data), (0x146, 0x7f, 0x1d))

    def test_duplicate_capability(self):
        data = config_bytes()
        data[0x140:0x148] = data[0x100:0x108]
        data[0x100:0x104] = ((0x140 << 20) | 0x10000 | a.ACS_ID).to_bytes(4, "little")
        with self.assertRaises(a.Refuse):
            self.parse(data)


class TopologyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.pci = self.root / "pci"
        self.pci.mkdir()
        self.phys = self.root / "physical"
        self.phys.mkdir()
        self.add(BRIDGE, self.phys, "0x060400")
        self.add(BRIDGE2, self.phys, "0x060400")
        self.add(GPU, self.phys / BRIDGE, "0x030000", vfio=True)
        self.add(OTHER, self.phys / BRIDGE2, "0x030000", vfio=True)
        self.data = {"OWNER_1003": "SET_A", "OWNER_1002": "SET_B",
                     "ACS_BRIDGES_SET_A": BRIDGE, "ACS_BRIDGES_SET_B": BRIDGE2}
        self.owners = {GPU: "1003", OTHER: "1002"}

    def add(self, name, parent, cls, vfio=False):
        d = parent / name
        d.mkdir()
        (self.pci / name).symlink_to(d)
        (d / "class").write_text(cls)
        (d / "vendor").write_text("0x1002")
        (d / "device").write_text("0x73a1")
        (d / "config").write_bytes(config_bytes())
        if vfio:
            (d / "driver").symlink_to("/sys/bus/pci/drivers/vfio-pci")
            group = self.root / ("group-" + name)
            (group / "devices").mkdir(parents=True)
            (group / "devices" / name).symlink_to(d)
            (d / "iommu_group").symlink_to(group)
        return d

    def plan(self, requested=None):
        topo = a.Topology(self.pci)
        return a.plan(topo, self.data,
                      a.select_sets(self.owners, {GPU} if requested is None else requested),
                      self.owners)

    def test_disjoint_selection(self):
        self.assertEqual(self.plan(), {BRIDGE: "1003"})
        self.assertEqual(self.plan({GPU, OTHER}), {BRIDGE: "1003", BRIDGE2: "1002"})

    def test_empty_allowlist(self):
        self.data["ACS_BRIDGES_SET_A"] = ""
        with self.assertRaises(a.Refuse):
            self.plan()

    def test_shared_allowlist(self):
        self.data["ACS_BRIDGES_SET_B"] = BRIDGE
        with self.assertRaises(a.Refuse):
            self.plan()

    def test_wrong_bridge(self):
        self.data["ACS_BRIDGES_SET_A"] = BRIDGE2
        self.data["ACS_BRIDGES_SET_B"] = ""
        with self.assertRaises(a.Refuse):
            self.plan()

    def test_endpoint_not_bridge(self):
        self.data["ACS_BRIDGES_SET_A"] = GPU
        with self.assertRaises(a.Refuse):
            self.plan()

    def test_foreign_storage(self):
        self.add("0000:27:00.0", self.phys / BRIDGE, "0x010802")
        with self.assertRaises(a.Refuse):
            self.plan()

    def test_same_slot_audio_allowed_but_foreign_function_refused(self):
        sibling = self.add("0000:26:00.1", self.phys / BRIDGE, "0x040300", vfio=True)
        self.assertEqual(self.plan(), {BRIDGE: "1003"})
        (sibling / "class").write_text("0x020000")
        with self.assertRaisesRegex(a.Refuse, "unexpected non-GPU"):
            self.plan()
        (sibling / "class").write_text("0x040300")
        (sibling / "vendor").write_text("0x8086")
        with self.assertRaisesRegex(a.Refuse, "only AMD"):
            self.plan()

    def test_unsupported_partition_and_boot_vga_refused(self):
        for name, value in (("boot_vga","1"), ("sriov_numvfs","1"), ("physfn", "")):
            with self.subTest(name=name):
                path = self.pci / GPU / name
                path.write_text(value)
                with self.assertRaises(a.Refuse):
                    self.plan()
                path.unlink()

    def test_foreign_group_member(self):
        group = (self.pci / GPU / "iommu_group").resolve()
        (group / "devices" / OTHER).symlink_to(self.pci / OTHER)
        with self.assertRaises(a.Refuse):
            self.plan()

    def test_missing_group(self):
        (self.pci / GPU / "iommu_group").unlink()
        with self.assertRaises(OSError):
            self.plan()

    def test_host_driver(self):
        (self.pci / GPU / "driver").unlink()
        (self.pci / GPU / "driver").symlink_to("/sys/bus/pci/drivers/amdgpu")
        with self.assertRaises(a.Refuse):
            self.plan()

    def test_bridge_io_writes_only_control_word(self):
        topo = a.Topology(self.pci)
        config = topo.paths[BRIDGE] / "config"
        before = config.read_bytes()
        # CI is unprivileged. Only bypass root ownership for the synthetic file.
        with patch.object(a, "safe_fd", side_effect=lambda p, flags, **kw: os.open(p, flags)):
            io = a.BridgeIO(topo, BRIDGE, writable=True)
            try:
                io.write(0x1d, 1)
                self.assertEqual(io.read(), 1)
                with self.assertRaises(a.Refuse):
                    io.write(1, 0x21)
            finally:
                io.close()
        after = config.read_bytes()
        self.assertEqual(after[:0x106], before[:0x106])
        self.assertEqual(after[0x108:], before[0x108:])
        self.assertEqual(after[0x106:0x108], b"\x01\x00")

    def test_bridge_io_refuses_endpoint(self):
        with self.assertRaises(a.Refuse):
            a.BridgeIO(a.Topology(self.pci), GPU, writable=True)

    def test_unknown_gpu(self):
        with self.assertRaises(a.Refuse):
            self.plan({"0000:99:00.0"})

    def test_entire_owner_set_selected(self):
        another = "0000:28:00.0"
        self.owners[another] = "1003"
        self.assertEqual(a.select_sets(self.owners, {GPU}), {"1003": {GPU, another}})


class FakeIO:
    def __init__(self, bdf, current=0x1d, fail=False, rollback_fail=False):
        self.bdf, self.current, self.fail = bdf, current, fail
        self.rollback_fail = rollback_fail
        self.identity = [bdf, "0x1002", "0x73a1", "0x060400", 1, 2]
        self.acs = (0x106, 0x7f, current)
        self.writes = []

    def read(self):
        return self.current

    def write(self, before, after):
        if before != self.current:
            raise a.Refuse("concurrent change")
        self.writes.append((before, after))
        self.current = after
        if self.fail:
            self.fail = False
            raise a.Refuse("simulated partial write")
        if self.rollback_fail and after == 0x1d:
            raise a.Refuse("simulated rollback failure")


class MemoryJournal:
    def __init__(self):
        self.records = {}
        self.saves = 0

    def save(self):
        self.saves += 1


class TransactionTests(unittest.TestCase):
    def setUp(self):
        self.io = FakeIO(BRIDGE)
        self.ios = {BRIDGE: self.io}
        self.owners = {BRIDGE: "1003"}
        self.journal = MemoryJournal()
        self.stops = []

    def execute(self, mode, check=None):
        return a.execute(self.ios, self.owners, self.journal, mode,
                         check_stopped=check or self.stops.append)

    def test_apply_reapply_restore(self):
        self.execute("apply")
        self.assertEqual(self.io.current, 1)
        self.assertEqual(self.journal.records[BRIDGE]["original"], 0x1d)
        self.execute("apply")
        self.assertEqual(self.journal.records[BRIDGE]["original"], 0x1d)
        self.io.current |= 0x20
        self.execute("restore")
        self.assertEqual(self.io.current, 0x3d)
        self.assertEqual(self.journal.records, {})

    def test_dry_run_no_writes(self):
        self.execute("dry-run")
        self.assertEqual(self.io.writes, [])
        self.assertEqual(self.journal.saves, 0)
        self.assertEqual(self.stops, [])

    def test_check_no_writes(self):
        with self.assertRaises(a.Refuse):
            self.execute("check")
        self.io.current = 1
        self.execute("check")
        self.assertEqual(self.io.writes, [])

    def test_busy_vm(self):
        def busy(_):
            raise a.Refuse("VM running")
        with self.assertRaises(a.Refuse):
            self.execute("apply", busy)
        self.assertEqual(self.io.writes, [])
        self.assertEqual(self.journal.saves, 0)

    def test_restore_no_baseline(self):
        with self.assertRaises(a.Refuse):
            self.execute("restore")
        self.assertEqual(self.io.writes, [])

    def test_changed_bridge(self):
        self.execute("apply")
        self.io.identity = ["replacement"]
        with self.assertRaises(a.Refuse):
            self.execute("restore")

    def test_drift(self):
        self.execute("apply")
        self.io.current = 5
        with self.assertRaises(a.Refuse):
            self.execute("restore")

    def test_reapply_with_unexpected_drift_refused(self):
        self.execute("apply")
        self.io.current = 5
        with self.assertRaises(a.Refuse):
            self.execute("apply")

    def test_partial_failure_rollback(self):
        other = FakeIO(BRIDGE2, fail=True)
        self.ios[BRIDGE2] = other
        self.owners[BRIDGE2] = "1002"
        with self.assertRaisesRegex(a.Refuse, "rolled back"):
            self.execute("apply")
        self.assertEqual(self.io.current, 0x1d)
        self.assertEqual(other.current, 0x1d)
        self.assertEqual(self.journal.saves, 1)
        self.assertEqual(len(self.journal.records), 2)

    def test_rollback_failure_reported(self):
        other = FakeIO(BRIDGE2, fail=True, rollback_fail=True)
        self.ios[BRIDGE2] = other
        self.owners[BRIDGE2] = "1002"
        with self.assertRaisesRegex(a.Refuse, "rollback incomplete"):
            self.execute("apply")

    def test_config_drift_after_journal_blocks_write(self):
        def recheck():
            if self.journal.saves:
                raise a.Refuse("configuration changed")
        with self.assertRaisesRegex(a.Refuse,"configuration changed"):
            a.execute(self.ios,self.owners,self.journal,"apply",
                      check_stopped=self.stops.append,recheck=recheck)
        self.assertEqual(self.io.writes,[])
        self.assertIn(BRIDGE,self.journal.records)

    def test_late_config_drift_refuses_more_writes_and_retains_journal(self):
        other = FakeIO(BRIDGE2)
        self.ios[BRIDGE2] = other
        self.owners[BRIDGE2] = "1002"
        def recheck():
            if self.io.writes:
                raise a.Refuse("configuration changed")
        with self.assertRaisesRegex(a.Refuse,"rollback incomplete"):
            a.execute(self.ios,self.owners,self.journal,"apply",
                      check_stopped=self.stops.append,recheck=recheck)
        self.assertEqual(len(self.io.writes),1)
        self.assertEqual(other.writes,[])
        self.assertEqual(len(self.journal.records),2)

    def test_owner_activity_after_journal_blocks_write(self):
        def check(_):
            if self.journal.saves:
                raise a.Refuse("VM started after journal")
        with self.assertRaisesRegex(a.Refuse, "VM started"):
            self.execute("apply", check)
        self.assertEqual(self.io.writes, [])
        self.assertIn(BRIDGE, self.journal.records)

    def test_late_owner_activity_prevents_further_writes_and_rollback(self):
        other = FakeIO(BRIDGE2)
        self.ios[BRIDGE2] = other
        self.owners[BRIDGE2] = "1002"
        def check(_):
            if self.io.writes:
                raise a.Refuse("VM became active")
        with self.assertRaisesRegex(a.Refuse, "rollback incomplete"):
            self.execute("apply", check)
        self.assertEqual(len(self.io.writes), 1)
        self.assertEqual(other.writes, [])
        self.assertEqual(len(self.journal.records), 2)

    def test_malformed_baseline_record_refused(self):
        self.execute("apply")
        original = dict(self.journal.records[BRIDGE])
        for record in (None, dict(original, cap=float(original["cap"])),
                       dict(original, extra=True), dict(original, offset=float(original["offset"]))):
            self.journal.records[BRIDGE] = record
            before = self.io.writes.copy()
            with self.subTest(record=record), self.assertRaises(a.Refuse):
                self.execute("apply")
            self.assertEqual(self.io.writes, before)

    def test_no_acs_aborts_before_writes(self):
        other = FakeIO(BRIDGE2)
        other.acs = None
        self.ios[BRIDGE2] = other
        self.owners[BRIDGE2] = "1002"
        with self.assertRaises(a.Refuse):
            self.execute("apply")
        self.assertEqual(self.io.writes, [])
        self.assertEqual(self.journal.records, {})


class JournalTests(unittest.TestCase):
    def test_journal_rejects_ambiguous_and_nonprivate_records(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            path = directory / "acs-state.json"
            valid = {"version": 1, "boot_id": "fixture", "bridges": {}}
            with patch.object(a, "safe_fd", side_effect=lambda p, flags, **kw: os.open(p, flags)):
                for raw in ('{"version":1,"version":1,"boot_id":"fixture","bridges":{}}',
                            json.dumps(dict(valid, version=True)),
                            json.dumps(dict(valid, extra=True))):
                    path.write_text(raw)
                    path.chmod(0o600)
                    with self.subTest(raw=raw), self.assertRaises(a.Refuse):
                        a.Journal(directory, "fixture")
                path.write_text(json.dumps(valid))
                path.chmod(0o644)
                with self.assertRaises(a.Refuse):
                    a.Journal(directory, "fixture")
                path.chmod(0o600)
                self.assertEqual(a.Journal(directory, "fixture").records, {})

    def test_journal_roundtrip_keeps_private_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            with patch.object(a, "safe_fd", side_effect=lambda p, flags, **kw: os.open(p, flags)):
                journal = a.Journal(directory, "fixture")
                journal.records = {BRIDGE: {"original": 29}}
                journal.save()
                self.assertEqual(a.Journal(directory, "fixture").records, journal.records)
                self.assertEqual((directory / "acs-state.json").stat().st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
