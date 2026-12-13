# SPDX-License-Identifier: MIT
"""Synthetic tests only: never access real PCI configuration or write sysfs."""
import importlib.util
import json
import os
from pathlib import Path
import re
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


r = load("bar_recovery", "scripts/gpu-p2p-bars-rescan.py")
a = load("acs", "scripts/gpu-p2p-acs.py")
g = load("vm_guard", "hooks/vm-guard.py")
PORT = "0000:1d:00.0"
GPU = "0000:26:00.0"
AUX = "0000:26:00.1"
OTHER = "0000:27:00.0"
SIZE = 32 << 30
BASE = 0xc0000000000
BOOT = "00000000-0000-0000-0000-000000000001"
DATA = {"BAR_RESCAN_ENABLED": "YES", "BAR0_SIZE_STR": "32G",
        "GPUS": GPU, "GPU_REGEX": "1002:73a1", "P2P_VMIDS": "1003",
        "OWNER_1003": "SET_A", "SET_A": GPU,
        "BAR_RESCAN_PORT_SET_A": PORT,
        "BAR_RESCAN_DEVICES_SET_A": f"{PORT} {GPU} {AUX}",
        "BAR_RESCAN_EXPECTED_SET_A": f"{GPU}={BASE:#x}"}


class ConfigTests(unittest.TestCase):
    def test_disabled_legacy_port(self):
        self.assertEqual(r.targets({"BAR0_ROOTPORT": PORT}, {GPU: "1003"}), [])

    def test_valid_map(self):
        self.assertEqual(r.targets(DATA, {GPU: "1003"}),
                         [("1003", PORT, {PORT, GPU, AUX}, {GPU: BASE}, SIZE)])

    def test_invalid_configurations(self):
        for changes in (
            {"BAR_RESCAN_ENABLED": "yes"},
            {"BAR_RESCAN_PORT_SET_A": ""},
            {"BAR_RESCAN_DEVICES_SET_A": PORT},
            {"BAR_RESCAN_EXPECTED_SET_A": ""},
            {"BAR_RESCAN_EXPECTED_SET_A": f"{GPU}=0x1"},
            {"BAR0_SIZE_STR": "31G"},
            {"BAR_RESCAN_PORT_SET_X": PORT},
            {"BAR_RESCAN_DEVICES_SET_A": f"{PORT} {GPU} {GPU}"},
        ):
            with self.subTest(changes=changes), self.assertRaises(r.Refuse):
                r.targets({**DATA, **changes}, {GPU: "1003"})

    def test_overlapping_bar_map(self):
        with self.assertRaises(r.Refuse):
            r.expected_map(f"{GPU}={BASE:#x} {OTHER}={BASE:#x}", {GPU, OTHER}, SIZE)


class FixtureTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.pci = self.root / "pci"
        self.bus = self.root / "buses"
        self.state = self.root / "state"
        self.phys = self.root / "physical"
        for p in (self.pci, self.bus, self.state, self.phys):
            p.mkdir(mode=0o700)
        self.parent = self.phys / "pci0000:1d"
        self.parent.mkdir()
        bus = self.parent / "pci_bus" / "0000:1d"
        bus.mkdir(parents=True)
        (bus / "rescan").touch()
        (self.bus / "0000:1d").symlink_to(bus)
        self.port = self.add(PORT, self.parent, "0x060400", "pcieport", "0x10b5", "0x8780")
        self.gpu = self.add(GPU, self.port, "0x030000", "vfio-pci")
        self.aux = self.add(AUX, self.port, "0x040300", "vfio-pci", device="0xab28")
        self.job = r.targets(DATA, {GPU: "1003"})[0]
        self.pattern = re.compile(DATA["GPU_REGEX"])
        self.set_bar(BASE)
        self.operations = []
        self.idles = 0

    def add(self, name, parent, cls, drv, vendor="0x1002", device="0x73a1"):
        d = parent / name
        d.mkdir()
        (self.pci / name).symlink_to(d)
        for k, v in (("class", cls), ("vendor", vendor), ("device", device)):
            (d / k).write_text(v)
        if drv != "unbound":
            (d / "driver").symlink_to("/sys/bus/pci/drivers/" + drv)
        (d / "resource").write_text("0x0 0x0 0x0\n")
        if cls != "0x060400":
            grp = self.root / ("group-" + name)
            (grp / "devices").mkdir(parents=True)
            (grp / "devices" / name).symlink_to(d)
            (d / "iommu_group").symlink_to(grp)
        return d

    def set_bar(self, base):
        end = base + SIZE - 1 if base else SIZE - 1
        (self.gpu / "resource").write_text(f"{base:#018x} {end:#018x} 0x102200\n")

    def topology(self):
        return a.Topology(self.pci)

    def inspect(self, after=False):
        return r.inspect(self.topology(), self.job, self.pattern, self.bus, after)

    def idle(self):
        self.idles += 1

    def operation(self, acs, topo, port, bus):
        self.operations.append((port, bus))
        self.set_bar(BASE)

    def fake_ready_check(self, data=DATA):
        # CI uses unprivileged files. Patch only the root-only filesystem checks
        # and the boot ID, not the readiness or BAR verification algorithm.
        with patch.object(g, "rescan_directory", side_effect=lambda path: path.is_dir()), \
             patch.object(g, "secure_open", side_effect=lambda path, flags: os.open(path, flags)), \
             patch.object(g, "boot_id", return_value=BOOT):
            g.require_rescan_ready(data, self.pci, self.state)

    def recover(self, mode="apply", operation=None, idle=None, recheck_config=None):
        with patch.object(g, "boot_id", return_value=BOOT), \
             patch.object(g, "rescan_directory", side_effect=lambda path: path.is_dir()), \
             patch.object(a, "safe_fd", side_effect=lambda path, flags, **kw: os.open(path, flags)):
            return r.recover(self.topology, [self.job], self.pattern, a, DATA, g,
                             state=self.state, mode=mode, bus_root=self.bus,
                             idle=idle or self.idle, operation=operation or self.operation,
                             recheck_config=recheck_config,
                             verify=lambda f, j, p, b, root: r.verify_after(f, j, p, b, root, timeout=0))

    def test_assigned(self):
        missing, rescan = self.inspect()
        self.assertEqual(missing, set())
        self.assertEqual(rescan, (self.bus / "0000:1d").resolve() / "rescan")

    def test_zero_padded_unassigned(self):
        self.set_bar(0)
        self.assertEqual(self.inspect()[0], {GPU})
        with self.assertRaises(r.Refuse):
            self.inspect(after=True)

    def test_invalid_bar_type_never_authorizes_recovery(self):
        for base in (0, BASE):
            for flags in (0x2200, 0x102300, 0x200):
                with self.subTest(base=base, flags=flags):
                    (self.gpu / "resource").write_text(
                        f"{base:#x} {base+SIZE-1:#x} {flags:#x}\n")
                    with self.assertRaises(r.Refuse):
                        self.inspect()
                    self.assertEqual(self.operations, [])

    def test_readiness_refuses_changed_bar_type(self):
        self.recover()
        (self.gpu / "resource").write_text(f"{BASE:#x} {BASE+SIZE-1:#x} 0x2200\n")
        with self.assertRaises(g.Refuse):
            self.fake_ready_check()

    def test_changed_bar_address(self):
        self.set_bar(BASE + SIZE)
        with self.assertRaises(r.Refuse):
            self.inspect()

    def test_wrong_bar_size(self):
        (self.gpu / "resource").write_text(f"{BASE:#x} {BASE+4095:#x} 0x102200\n")
        with self.assertRaises(r.Refuse):
            self.inspect()

    def test_foreign_endpoint(self):
        self.add(OTHER, self.port, "0x010802", "nvme")
        with self.assertRaises(r.Refuse):
            self.inspect()

    def test_same_slot_foreign_class(self):
        (self.aux / "class").write_text("0x020000")
        with self.assertRaises(r.Refuse):
            self.inspect()

    def test_missing_endpoint(self):
        (self.pci / AUX).unlink()
        with self.assertRaises(r.Refuse):
            self.inspect()

    def test_wrong_gpu_identity(self):
        (self.gpu / "device").write_text("0x1234")
        with self.assertRaises(r.Refuse):
            self.inspect()

    def test_host_driver(self):
        (self.gpu / "driver").unlink()
        (self.gpu / "driver").symlink_to("/sys/bus/pci/drivers/amdgpu")
        with self.assertRaises(r.Refuse):
            self.inspect()

    def test_unbound_allowed_only_preflight(self):
        (self.gpu / "driver").unlink()
        self.inspect()
        with self.assertRaises(r.Refuse):
            self.inspect(after=True)

    def test_boot_vga(self):
        (self.gpu / "boot_vga").write_text("1")
        with self.assertRaises(r.Refuse):
            self.inspect()

    def test_active_vfs(self):
        (self.gpu / "sriov_numvfs").write_text("1")
        with self.assertRaises(r.Refuse):
            self.inspect()

    def test_foreign_group(self):
        group = (self.gpu / "iommu_group").resolve()
        (group / "devices" / OTHER).symlink_to(self.pci / OTHER)
        with self.assertRaises(r.Refuse):
            self.inspect()

    def test_wrong_parent_bus(self):
        (self.bus / "0000:1d").unlink()
        (self.bus / "0000:1d").symlink_to(self.port)
        with self.assertRaises(r.Refuse):
            self.inspect()

    def test_noop_records_ready_without_remove(self):
        self.recover()
        self.assertEqual(self.operations, [])
        self.fake_ready_check()

    def test_dry_run_no_mutation_or_readiness(self):
        self.set_bar(0)
        self.recover(mode="dry-run")
        self.assertEqual(self.operations, [])
        self.assertFalse((self.state / r.READY).exists())
        self.assertFalse((self.state / r.PENDING).exists())

    def test_check_refuses_unassigned(self):
        self.set_bar(0)
        with self.assertRaises(r.Refuse):
            self.recover(mode="check")
        self.assertEqual(self.operations, [])

    def test_busy_refuses_before_removal(self):
        self.set_bar(0)
        def busy():
            raise r.Refuse("running VM")
        with self.assertRaises(r.Refuse):
            self.recover(idle=busy)
        self.assertEqual(self.operations, [])
        self.assertFalse((self.state / r.PENDING).exists())

    def test_existing_acs_journal_blocks_removal(self):
        self.set_bar(0)
        (self.state / "acs-state.json").write_text(
            json.dumps({"version": 1, "boot_id": BOOT, "bridges": {PORT: {}}}))
        (self.state / "acs-state.json").chmod(0o600)
        with self.assertRaises(r.Refuse):
            self.recover()
        self.assertEqual(self.operations, [])

    def test_single_attempt_and_readiness(self):
        self.set_bar(0)
        self.recover()
        self.assertEqual(len(self.operations), 1)
        self.assertGreaterEqual(self.idles, 1)
        self.assertFalse((self.state / r.PENDING).exists())
        self.fake_ready_check()

    def test_failed_recovery_retains_marker_and_blocks_retry(self):
        self.set_bar(0)
        with self.assertRaisesRegex(r.Refuse, "recovery incomplete"):
            self.recover(operation=lambda *args: None)
        self.assertTrue((self.state / r.PENDING).exists())
        self.assertFalse((self.state / r.READY).exists())
        with self.assertRaises(g.Refuse):
            self.recover()
        with self.assertRaises(g.Refuse):
            self.fake_ready_check({**DATA, "BAR_RESCAN_ENABLED": "NO"})

    def test_inventory_changed_after_recovery(self):
        self.set_bar(0)
        def change(*args):
            self.set_bar(BASE)
            self.add(OTHER, self.parent, "0x020000", "unbound")
        with self.assertRaisesRegex(r.Refuse, "recovery incomplete"):
            self.recover(operation=change)
        self.assertTrue((self.state / r.PENDING).exists())

    def test_unrelated_resource_drift_blocks_readiness(self):
        other = self.add(OTHER, self.parent, "0x020000", "unbound")
        self.set_bar(0)

        def change(*args):
            self.operation(*args)
            (other / "resource").write_text("0x1000 0x1fff 0x200\n")

        with self.assertRaisesRegex(r.Refuse, "outside recovery subtree"):
            self.recover(operation=change)
        self.assertEqual(len(self.operations), 1)
        self.assertTrue((self.state / r.PENDING).exists())
        self.assertFalse((self.state / r.READY).exists())
        evidence = json.loads((self.state / r.PENDING).read_text())
        self.assertEqual(evidence["active_target"], PORT)
        self.assertEqual(evidence["resources_before"][OTHER]["resources"], [[0, 0, 0]])

    def test_unrelated_binding_drift_blocks_readiness(self):
        other = self.add(OTHER, self.parent, "0x020000", "unbound")
        self.set_bar(0)

        def change(*args):
            self.operation(*args)
            (other / "driver").symlink_to("/sys/bus/pci/drivers/fixture")

        with self.assertRaisesRegex(r.Refuse, "outside recovery subtree"):
            self.recover(operation=change)
        self.assertTrue((self.state / r.PENDING).exists())
        self.assertFalse((self.state / r.READY).exists())

    def test_unrelated_group_drift_blocks_readiness(self):
        other = self.add(OTHER, self.parent, "0x020000", "unbound")
        third = "0000:28:00.0"
        self.add(third, self.parent, "0x020000", "unbound")
        self.set_bar(0)

        def change(*args):
            self.operation(*args)
            group = (other / "iommu_group").resolve()
            (group / "devices" / third).symlink_to(self.pci / third)

        with self.assertRaisesRegex(r.Refuse, "outside recovery subtree"):
            self.recover(operation=change)
        self.assertTrue((self.state / r.PENDING).exists())
        self.assertFalse((self.state / r.READY).exists())

    def test_subsystem_identity_drift_blocks_readiness(self):
        (self.gpu / "subsystem_device").write_text("0x1234")
        self.set_bar(0)

        def change(*args):
            self.operation(*args)
            (self.gpu / "subsystem_device").write_text("0x5678")

        with self.assertRaisesRegex(r.Refuse, "inventory, identity or topology changed"):
            self.recover(operation=change)
        self.assertTrue((self.state / r.PENDING).exists())

    def test_missing_unrelated_resource_refuses_before_remove(self):
        other = self.add(OTHER, self.parent, "0x020000", "unbound")
        (other / "resource").unlink()
        self.set_bar(0)
        with self.assertRaises(FileNotFoundError):
            self.recover()
        self.assertEqual(self.operations, [])
        self.assertFalse((self.state / r.PENDING).exists())
        self.assertFalse((self.state / r.READY).exists())

    def second_target(self):
        port = "0000:1d:01.0"
        gpu = "0000:28:00.0"
        bridge = self.add(port, self.parent, "0x060400", "pcieport", "0x10b5", "0x8780")
        device = self.add(gpu, bridge, "0x030000", "vfio-pci")
        (device / "resource").write_text(f"0x0 {SIZE-1:#x} 0x102200\n")
        data = {**DATA, "GPUS": f"{GPU} {gpu}", "P2P_VMIDS": "1003 1004",
                "OWNER_1004": "SET_B", "SET_B": gpu,
                "BAR_RESCAN_PORT_SET_B": port, "BAR_RESCAN_DEVICES_SET_B": f"{port} {gpu}",
                "BAR_RESCAN_EXPECTED_SET_B": f"{gpu}={BASE+SIZE:#x}"}
        jobs = r.targets(data, {GPU: "1003", gpu: "1004"})
        self.set_bar(0)
        return port, device, data, jobs

    def recover_two(self, jobs, data, operation):
        with patch.object(g, "boot_id", return_value=BOOT), \
             patch.object(g, "rescan_directory", side_effect=lambda path: path.is_dir()), \
             patch.object(a, "safe_fd", side_effect=lambda path, flags, **kw: os.open(path, flags)):
            r.recover(self.topology, jobs, self.pattern, a, data, g,
                      state=self.state, bus_root=self.bus, idle=self.idle,
                      operation=operation,
                      verify=lambda f, j, p, b, root: r.verify_after(f, j, p, b, root, timeout=0))

    def test_two_recoveries_advance_expected_state_only_after_verification(self):
        port, device, data, jobs = self.second_target()

        def operation(acs, topo, target, bus):
            self.operations.append((target, bus))
            if target == PORT:
                self.set_bar(BASE)
            else:
                self.assertEqual(target, port)
                (device / "resource").write_text(
                    f"{BASE+SIZE:#x} {BASE+2*SIZE-1:#x} 0x102200\n")

        self.recover_two(jobs, data, operation)
        self.assertEqual([target for target, _ in self.operations], [PORT, port])
        self.assertFalse((self.state / r.PENDING).exists())
        self.fake_ready_check(data)

    def test_second_recovery_cannot_change_already_verified_first_target(self):
        port, device, data, jobs = self.second_target()

        def operation(acs, topo, target, bus):
            self.operations.append((target, bus))
            if target == PORT:
                self.set_bar(BASE)
            else:
                (device / "resource").write_text(
                    f"{BASE+SIZE:#x} {BASE+2*SIZE-1:#x} 0x102200\n")
                # The first GPU's BAR0 is still correct, but an unrelated
                # binding override has changed during the second recovery.
                (self.gpu / "driver_override").write_text("changed")

        with self.assertRaisesRegex(r.Refuse, "outside recovery subtree"):
            self.recover_two(jobs, data, operation)
        self.assertEqual([target for target, _ in self.operations], [PORT, port])
        self.assertFalse((self.state / r.READY).exists())
        evidence = json.loads((self.state / r.PENDING).read_text())
        self.assertEqual(evidence["active_target"], port)
        self.assertEqual(evidence["expected_before_attempt"][GPU]["resources"][0][0], BASE)

    def test_drift_between_snapshot_and_write_refuses_before_remove(self):
        other = self.add(OTHER, self.parent, "0x020000", "unbound")
        self.set_bar(0)

        def idle():
            self.idle()
            if self.idles == 2:
                (other / "resource").write_text("0x1000 0x1fff 0x200\n")

        with self.assertRaisesRegex(r.Refuse, "outside recovery subtree"):
            self.recover(idle=idle)
        self.assertEqual(self.operations, [])
        self.assertTrue((self.state / r.PENDING).exists())
        self.assertFalse((self.state / r.READY).exists())

    def test_drift_after_attempt_marker_refused_before_remove(self):
        self.set_bar(0)
        other = self.add(OTHER, self.parent, "0x020000", "unbound")
        save = r.atomic_json

        def after_marker(path, payload):
            save(path, payload)
            if path.name == r.PENDING and "active_target" in payload:
                (other / "resource").write_text("0x1000 0x1fff 0x200\n")

        with patch.object(r, "atomic_json", side_effect=after_marker):
            with self.assertRaisesRegex(r.Refuse, "outside recovery subtree"):
                self.recover()
        self.assertEqual(self.operations, [])
        self.assertTrue((self.state / r.PENDING).exists())
        self.assertFalse((self.state / r.READY).exists())

    def test_configuration_drift_after_marker_refused(self):
        self.set_bar(0)
        def check():
            if (self.state / r.PENDING).exists():
                raise r.Refuse("configuration changed")
        with self.assertRaisesRegex(r.Refuse, "configuration changed"):
            self.recover(recheck_config=check)
        self.assertEqual(self.operations, [])
        self.assertTrue((self.state / r.PENDING).exists())

    def test_late_busy_host_refuses_readiness(self):
        self.set_bar(0)
        def idle():
            if self.operations:
                raise r.Refuse("new QEMU process")
        with self.assertRaisesRegex(r.Refuse, "new QEMU"):
            self.recover(idle=idle)
        self.assertEqual(len(self.operations), 1)
        self.assertTrue((self.state / r.PENDING).exists())
        self.assertFalse((self.state / r.READY).exists())

    def test_noop_apply_also_requires_idle(self):
        self.recover()
        def busy():
            raise r.Refuse("not idle")
        with self.assertRaisesRegex(r.Refuse, "not idle"):
            self.recover(idle=busy)
        self.assertEqual(self.operations, [])
        self.assertFalse((self.state / r.READY).exists())

    def test_readiness_commit_sync_failure_restores_pending(self):
        self.set_bar(0)
        real_sync = r.sync_dir
        failed = False
        def fail_once(path):
            nonlocal failed
            if (self.state / r.READY).exists() and not (self.state / r.PENDING).exists() and not failed:
                failed = True
                raise OSError("final directory sync failed")
            real_sync(path)
        with patch.object(r, "sync_dir", side_effect=fail_once):
            with self.assertRaisesRegex(r.Refuse, "final directory sync failed"):
                self.recover()
        self.assertTrue(failed)
        self.assertTrue((self.state / r.PENDING).exists())
        self.assertFalse((self.state / r.READY).exists())
        with self.assertRaises(g.Refuse):
            self.fake_ready_check()

    def test_noop_publication_context_failure_removes_ready(self):
        def changed():
            if (self.state / r.READY).exists():
                raise r.Refuse("configuration changed during publication")
        with self.assertRaisesRegex(r.Refuse, "configuration changed"):
            self.recover(recheck_config=changed)
        self.assertFalse((self.state / r.READY).exists())

    def test_changed_attempt_marker_blocks_pci_write(self):
        self.set_bar(0)
        save=r.atomic_json
        def corrupt(path,payload):
            save(path,payload)
            if path.name==r.PENDING and "active_target" in payload:
                path.write_text("{}\n")
        with patch.object(r,"atomic_json",side_effect=corrupt):
            with self.assertRaisesRegex(r.Refuse,"recovery evidence changed"):
                self.recover()
        self.assertEqual(self.operations,[])
        self.assertEqual((self.state/r.PENDING).read_text(),"{}\n")
        self.assertFalse((self.state/r.READY).exists())

    def test_deleted_attempt_marker_restored_without_pci_write(self):
        self.set_bar(0)
        save=r.atomic_json
        removed=False
        def delete_once(path,payload):
            nonlocal removed
            save(path,payload)
            if path.name==r.PENDING and "active_target" in payload and not removed:
                removed=True
                path.unlink()
        with patch.object(r,"atomic_json",side_effect=delete_once):
            with self.assertRaisesRegex(r.Refuse,"recovery incomplete"):
                self.recover()
        self.assertEqual(self.operations,[])
        self.assertTrue((self.state/r.PENDING).exists())
        self.assertFalse((self.state/r.READY).exists())

    def test_late_pci_drift_after_ready_write_retains_pending(self):
        self.set_bar(0)
        other=self.add(OTHER,self.parent,"0x020000","unbound")
        save=r.atomic_json
        def drift(path,payload):
            save(path,payload)
            if path.name==r.READY:
                (other/"resource").write_text("0x1000 0x1fff 0x200\n")
        with patch.object(r,"atomic_json",side_effect=drift):
            with self.assertRaisesRegex(r.Refuse,"outside recovery subtree"):
                self.recover()
        self.assertEqual(len(self.operations),1)
        self.assertTrue((self.state/r.PENDING).exists())
        self.assertFalse((self.state/r.READY).exists())

    def test_noop_late_pci_drift_invalidates_readiness(self):
        other=self.add(OTHER,self.parent,"0x020000","unbound")
        save=r.atomic_json
        def drift(path,payload):
            save(path,payload)
            if path.name==r.READY:
                (other/"resource").write_text("0x1000 0x1fff 0x200\n")
        with patch.object(r,"atomic_json",side_effect=drift):
            with self.assertRaisesRegex(r.Refuse,"outside recovery subtree"):
                self.recover()
        self.assertEqual(self.operations,[])
        self.assertFalse((self.state/r.READY).exists())

    def test_pending_record_unsafe_mode_and_size_refused(self):
        path=self.state/r.PENDING
        data={"fixture":1}
        r.atomic_json(path,data)
        r.require_evidence(path,data)
        path.chmod(0o644)
        with self.assertRaisesRegex(r.Refuse,"unsafe recovery evidence"):
            r.require_evidence(path,data)
        path.chmod(0o600)
        with patch.object(r,"MAX_PENDING",2):
            with self.assertRaisesRegex(r.Refuse,"exceeds bound"):
                r.atomic_json(path,data)
        with self.assertRaisesRegex(r.Refuse,"unsafe recovery evidence"):
            r.require_evidence(path,data,limit=2)

    def test_readiness_duplicate_keys_mode_and_size_refused(self):
        ready = self.state / r.READY
        self.recover()
        valid = ready.read_text()
        ready.write_text('{"boot_id":"' + BOOT + '",' + valid.lstrip()[1:])
        with self.assertRaises(g.Refuse):
            self.fake_ready_check()
        ready.write_text(valid)
        ready.chmod(0o644)
        with self.assertRaises(g.Refuse):
            self.fake_ready_check()
        ready.chmod(0o600)
        ready.write_text(valid + " " * 4096)
        with self.assertRaises(g.Refuse):
            self.fake_ready_check()

    def test_readiness_rejects_config_drift(self):
        self.recover()
        with self.assertRaises(g.Refuse):
            self.fake_ready_check({**DATA, "BAR0_SIZE_STR": "16G"})

    def test_readiness_rejects_bar_drift(self):
        self.recover()
        self.set_bar(BASE + SIZE)
        with self.assertRaises(g.Refuse):
            self.fake_ready_check()

    def test_failed_preflight_invalidates_prior_readiness(self):
        self.recover()
        self.set_bar(BASE + SIZE)
        with self.assertRaises(r.Refuse):
            self.recover()
        self.assertFalse((self.state / r.READY).exists())


class IdleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.proc = root / "proc"
        self.config = root / "config"
        self.pid = root / "pid"
        for path in (self.proc, self.config, self.pid):
            path.mkdir()
        (self.config / "100.conf").touch()
        self.guard = SimpleNamespace(VM_CONFIGS=self.config, PID_DIR=self.pid,
                                     VMID=g.VMID, QM="/usr/sbin/qm",
                                     run=lambda argv: "status: stopped\n")

    def process(self, argv=b"worker\0", executable="/usr/bin/worker"):
        path = self.proc / "123"
        path.mkdir()
        (path / "cmdline").write_bytes(argv)
        if executable is not None:
            (path / "exe").symlink_to(executable)
        (path / "fd").mkdir()
        return path

    def test_idle_accepts_ordinary_process_and_kernel_thread(self):
        self.process()
        kernel = self.proc / "456"
        kernel.mkdir()
        (kernel / "cmdline").write_bytes(b"")
        (kernel / "fd").mkdir()
        r.all_vms_stopped(self.guard, self.proc)

    def test_qemu_executable_hidden_by_argv0_refused(self):
        self.process(executable="/usr/bin/qemu-system-x86_64 (deleted)")
        with self.assertRaisesRegex(r.Refuse, "QEMU process"):
            r.all_vms_stopped(self.guard, self.proc)

    def test_vfio_and_iommufd_descriptors_refused(self):
        fd = self.process() / "fd/5"
        for dest in ("/dev/vfio", "/dev/vfio/devices/vfio3", "/dev/iommu (deleted)",
                     "anon_inode:[vfio-device]", "anon_inode:iommufd"):
            fd.symlink_to(dest)
            with self.subTest(dest=dest), self.assertRaisesRegex(r.Refuse, "VFIO/IOMMU"):
                r.all_vms_stopped(self.guard, self.proc)
            fd.unlink()

    def test_incomplete_live_process_evidence_refused(self):
        p = self.process(executable=None)
        with self.assertRaisesRegex(r.Refuse, "cannot establish executable"):
            r.all_vms_stopped(self.guard, self.proc)
        (p / "exe").symlink_to("/usr/bin/worker")
        (p / "fd").rmdir()
        with self.assertRaisesRegex(r.Refuse, "incomplete process inspection"):
            r.all_vms_stopped(self.guard, self.proc)

    def test_local_inventory_drift_refused(self):
        def change(argv):
            (self.config / "101.conf").touch()
            return "status: stopped\n"
        self.guard.run = change
        with self.assertRaisesRegex(r.Refuse, "inventory changed"):
            r.all_vms_stopped(self.guard, self.proc)

    def test_pid_directory_symlink_and_pid_files_refused(self):
        (self.pid / "100.pid").touch()
        with self.assertRaisesRegex(r.Refuse, "PID file"):
            r.all_vms_stopped(self.guard, self.proc)
        (self.pid / "100.pid").unlink()
        self.pid.rmdir()
        self.pid.symlink_to(self.config, target_is_directory=True)
        with self.assertRaisesRegex(r.Refuse, "invalid QEMU PID directory"):
            r.all_vms_stopped(self.guard, self.proc)

    def test_recovery_requires_active_pmxcfs(self):
        self.guard.run = lambda argv: "inactive\n"
        with self.assertRaisesRegex(r.Refuse, "pve-cluster"):
            r.recovery_idle(self.guard)
        self.guard.run = lambda argv: "active\n" if argv[0].endswith("systemctl") else "ext4\n"
        with self.assertRaisesRegex(r.Refuse, "pmxcfs"):
            r.recovery_idle(self.guard)

    def test_remove_open_failure_does_not_trigger_any_write(self):
        topo = SimpleNamespace(paths={PORT: self.config}, pci=self.config)
        fake_acs = SimpleNamespace(safe_fd=lambda *args: (_ for _ in ()).throw(OSError("open failed")))
        with patch.object(r, "trigger") as trigger:
            with self.assertRaisesRegex(OSError, "open failed"):
                r.remove_rescan(fake_acs, topo, PORT, self.config / "rescan")
            trigger.assert_not_called()

    def test_interrupted_remove_tries_scoped_rescan_once(self):
        topo = SimpleNamespace(paths={PORT: self.config}, pci=self.config)
        fake_acs = SimpleNamespace(safe_fd=lambda *args: os.open("/dev/null", os.O_WRONLY))
        for failure in (OSError("short removal write"), KeyboardInterrupt()):
            with self.subTest(failure=type(failure)), patch.object(r, "trigger", side_effect=[failure, None]) as trigger:
                with self.assertRaises(type(failure)):
                    r.remove_rescan(fake_acs, topo, PORT, self.config / "rescan")
                self.assertEqual(trigger.call_count, 2)
                self.assertNotEqual(trigger.call_args_list[0], trigger.call_args_list[1])

    def test_double_failure_preserves_both_diagnostics_and_does_not_retry(self):
        topo = SimpleNamespace(paths={PORT: self.config}, pci=self.config)
        fake_acs = SimpleNamespace(safe_fd=lambda *args: os.open("/dev/null", os.O_WRONLY))
        with patch.object(r, "trigger", side_effect=[OSError("remove failed"), OSError("rescan failed")]) as trigger:
            with self.assertRaisesRegex(r.Refuse, "remove failed.*rescan failed"):
                r.remove_rescan(fake_acs, topo, PORT, self.config / "rescan")
            self.assertEqual(trigger.call_count, 2)

    def test_companion_fifo_refused_without_blocking(self):
        path = self.config / "module.py"
        os.mkfifo(path)
        with self.assertRaises(r.Refuse):
            r.load(path, "synthetic")


if __name__ == "__main__":
    unittest.main()
