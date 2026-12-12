# SPDX-License-Identifier: MIT
"""Synthetic tests only: never access real PCI configuration or write sysfs."""
import importlib.util
import json
import os
from pathlib import Path
import re
import tempfile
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

    def recover(self, mode="apply", operation=None, idle=None):
        with patch.object(g, "boot_id", return_value=BOOT), \
             patch.object(g, "rescan_directory", side_effect=lambda path: path.is_dir()), \
             patch.object(a, "safe_fd", side_effect=lambda path, flags, **kw: os.open(path, flags)):
            return r.recover(self.topology, [self.job], self.pattern, a, DATA, g,
                             state=self.state, mode=mode, bus_root=self.bus,
                             idle=idle or self.idle, operation=operation or self.operation,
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


if __name__ == "__main__":
    unittest.main()
