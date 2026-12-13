# SPDX-License-Identifier: MIT
"""Host-independent guard regression tests. Never access real PCI devices."""
import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location(
    "vm_guard", Path(__file__).resolve().parents[1] / "hooks/vm-guard.py")
g = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(g)

A = "0000:26:00.0"
B = "0000:76:00.0"
CONFIG = """
P2P_ENABLED="YES"
ACS_TRUSTED_SINGLE_OWNER="YES"
GPUS="0000:26:00.0 0000:76:00.0"
GPU_REGEX="1002:73a1"
SET_A="0000:26:00.0"
SET_B="0000:76:00.0"
OWNER_1003="SET_A"
OWNER_1002="SET_B"
P2P_VMIDS="1002 1003"
"""


class ParsingTests(unittest.TestCase):
    def test_address_formats(self):
        self.assertEqual(g.normalize_bdf("26:00.0"), A)
        self.assertEqual(g.normalize_bdf("0000:AB:1F.7"), "0000:ab:1f.7")
        self.assertEqual(g.normalize_bdf("26:00"), "0000:26:00")
        self.assertEqual(g.normalize_bdf("0001:26:00.0"), "0001:26:00.0")
        for value in ("26:20.0", "26:00.8", "bad", "../26:00.0"):
            with self.subTest(value=value), self.assertRaises(g.Refuse):
                g.normalize_bdf(value)

    def test_native_and_raw_claims(self):
        text = ('hostpci0: host=26:00.0;76:00.0,pcie=1\n'
                'hostpci1: 26:00,pcie=1\n'
                'args: -device x3130-upstream,id=usw0 -device "vfio-pci,host=26:00.0,bus=dsp0"\n')
        self.assertEqual(g.config_refs(text), {A, B, "0000:26:00"})

    def test_raw_json(self):
        self.assertEqual(g.arg_refs(["-device", '{"driver":"vfio-pci","host":"26:00.0"}']), {A})

    def test_qemu_double_dash_aliases(self):
        self.assertEqual(g.arg_refs(["--device", "vfio-pci,host=26:00.0"]), {A})
        self.assertEqual(g.arg_refs(["--device", '{"driver":"vfio-pci","host":"26:00.0"}']), {A})
        for opt in ("--readconfig", "--set", "--pcidevice"):
            with self.subTest(opt=opt), self.assertRaises(g.Refuse):
                g.arg_refs([opt, "/tmp/unknown"])

    def test_duplicate_json_properties_refused(self):
        for text in ('{"driver":"vfio-pci","driver":"virtio-blk","host":"26:00.0"}',
                     '{"driver":"vfio-pci","host":"26:00.0","host":"76:00.0"}'):
            with self.subTest(text=text), self.assertRaisesRegex(g.Refuse, "duplicate JSON"):
                g.arg_refs(["-device", text])

    def test_unsupported_assignments_refuse(self):
        for value in ("hostpci0: mapping=foo,pcie=1",
                      "hostpci0: 26:00.0,mdev=foo",
                      "args: -device vfio-pci,sysfsdev=/sys/devices/foo",
                      "args: -device vfio-pci,host=26:00.0,host=76:00.0",
                      "args: -readconfig /tmp/other.cfg",
                      "args: -set device.gpu.host=26:00.0",
                      "args: -device"):
            with self.subTest(value=value), self.assertRaises(g.Refuse):
                g.config_refs(value)

    def test_literal_config_only(self):
        for text in ('GPUS="$(id)"', 'GPUS="a"; id', 'GPUS=a\nGPUS=b', 'source /tmp/a'):
            with self.subTest(text=text), self.assertRaises(g.Refuse):
                g.read_config(text)

    def test_ownership(self):
        owners, slots, _ = g.ownership(g.read_config(CONFIG))
        self.assertEqual(owners, {A: "1003", B: "1002"})
        self.assertEqual(g.validate_claims("1003", {"0000:26:00", A}, slots), {"0000:26:00"})
        for bad in ({B}, {"0000:76:00"}, {"0000:76:00.1"}):
            with self.assertRaises(g.Refuse):
                g.validate_claims("1003", bad, slots)
        with self.assertRaises(g.Refuse):
            g.validate_claims("999", {A}, slots)

    def test_invalid_ownership(self):
        changes = [
            {"P2P_VMIDS": "1003"},
            {"OWNER_1002": "SET_A"},
            {"SET_B": A},
            {"SET_B": B + " " + B},
            {"GPUS": A},
            {"SET_B": "0000:26:00.1", "GPUS": A + " 0000:26:00.1"},
        ]
        for change in changes:
            with self.subTest(change=change), self.assertRaises(g.Refuse):
                g.ownership({**g.read_config(CONFIG), **change})


class HostTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.pci = root / "pci"
        self.conf = root / "qemu-server"
        self.pid = root / "pids"
        self.proc = root / "proc"
        self.physical = root / "devices"
        for p in (self.pci, self.conf, self.pid, self.proc, self.physical):
            p.mkdir()
        self.data = g.read_config(CONFIG)
        self.paths = {}
        for addr, bridge in ((A, "0000:01:00.0"), (B, "0000:02:00.0")):
            d = self.physical / bridge / addr
            d.mkdir(parents=True)
            (self.pci / addr).symlink_to(d)
            (d / "vendor").write_text("0x1002\n")
            (d / "device").write_text("0x73a1\n")
            (d / "resource").write_text("0xc0000000000 0xc07ffffffff 0x102200\n")
            (d / "reset_method").write_text("\n")
            (d / "driver").symlink_to("/sys/bus/pci/drivers/vfio-pci")
            self.paths[addr] = d
        self.views = {}
        self.states = {}
        self.calls = []
        self.fail_acs = False
        self.fail_bundle = False
        self.set_vm("1003", A)
        self.set_vm("1002", B)

    def set_vm(self, vmid, address, state="stopped"):
        (self.conf / (vmid + ".conf")).touch()
        value = f"args: -device vfio-pci,host={address},bus=dsp0\n" if address else "name: vm\n"
        self.views[vmid] = [value, value]
        self.states[vmid] = state

    def running(self, vmid, address):
        self.states[vmid] = "running"
        (self.pid / (vmid + ".pid")).write_text("42")
        (self.proc / "42").mkdir(exist_ok=True)
        (self.proc / "42" / "cmdline").write_bytes(
            ("\0".join(["/usr/bin/kvm", "-id", vmid,
                        "-device", f"vfio-pci,host={address}"]) + "\0").encode())

    def runner(self, argv):
        self.calls.append(argv)
        if g.GENERATOR in argv[:3]:
            if self.fail_bundle:
                raise subprocess.CalledProcessError(1, argv)
            return "Bundle verification PASS\n"
        if argv[0] == g.ACS:
            if self.fail_acs:
                raise subprocess.CalledProcessError(1, argv)
            return "ACS OK\n"
        if argv[1] == "config":
            return self.views[argv[2]][0 if "--current" in argv else 1]
        if argv[1] == "status":
            state = self.states[argv[2]]
            if state == "error":
                raise subprocess.CalledProcessError(1, argv)
            return f"status: {state}\n"
        raise AssertionError(argv)

    def guard(self, vmid="1003", recheck=None):
        return g.guard(vmid, self.data, self.pci, self.conf, self.pid, self.proc, self.runner, recheck=recheck)

    def assert_no_acs(self):
        self.assertFalse(any(x[0] == g.ACS for x in self.calls))

    def test_disjoint_running_sets(self):
        self.running("1002", B)
        self.guard()
        self.assertIn([g.ACS, "--gpus", A, "--expected-config-sha256", g.config_digest(self.data)], self.calls)

    def test_other_set_can_start(self):
        self.running("1003", A)
        self.guard("1002")
        self.assertIn([g.ACS, "--gpus", B, "--expected-config-sha256", g.config_digest(self.data)], self.calls)

    def test_conflict_hidden_by_double_dash_option(self):
        self.views["1002"] = ["args: --device vfio-pci,host=26:00.0\n"] * 2
        with self.assertRaises(g.Refuse):
            self.guard()
        self.assert_no_acs()

    def test_stopped_conflict_refused_before_start_race(self):
        self.set_vm("1002", A)
        with self.assertRaises(g.Refuse):
            self.guard()
        self.assert_no_acs()

    def test_unregistered_claim_refused_even_when_stopped(self):
        self.set_vm("999", A)
        with self.assertRaises(g.Refuse):
            self.guard()
        self.assert_no_acs()

    def test_unregistered_vm_cannot_start(self):
        self.set_vm("999", A)
        with self.assertRaises(g.Refuse):
            self.guard("999")
        self.assert_no_acs()

    def test_live_conflict_hidden_by_changed_config(self):
        self.running("1002", A)
        with self.assertRaises(g.Refuse):
            self.guard()
        self.assert_no_acs()

    def test_status_error_propagates(self):
        self.states["1002"] = "error"
        with self.assertRaises(subprocess.CalledProcessError):
            self.guard()
        self.assert_no_acs()

    def test_missing_live_pid_refused(self):
        self.states["1002"] = "running"
        with self.assertRaises(g.Refuse):
            self.guard()
        self.assert_no_acs()

    def test_pending_conflict_refused(self):
        self.views["1002"][1] = f"hostpci0: {A}\n"
        with self.assertRaises(g.Refuse):
            self.guard()
        self.assert_no_acs()

    def test_own_current_pending_disagree(self):
        self.views["1003"][1] = "name: vm\n"
        with self.assertRaises(g.Refuse):
            self.guard()
        self.assert_no_acs()

    def test_registered_empty_claim_refused(self):
        self.set_vm("1003", None)
        with self.assertRaises(g.Refuse):
            self.guard()
        self.assert_no_acs()

    def test_non_p2p_vm_noop(self):
        self.set_vm("999", None)
        self.guard("999")
        self.assert_no_acs()

    def test_unassigned_zero_padded_bar_refused(self):
        (self.paths[A] / "resource").write_text("0x0000000000000000 0x0000000000000000 0x102200\n")
        with self.assertRaises(g.Refuse):
            self.guard()
        self.assert_no_acs()

    def test_wrong_bar_type_refused(self):
        for flags in (0x2200, 0x102300, 0x102200 | 0x20000000):
            with self.subTest(flags=flags):
                (self.paths[A] / "resource").write_text(f"0xc0000000000 0xc07ffffffff {flags:#x}\n")
                with self.assertRaises(g.Refuse):
                    self.guard()
                self.assert_no_acs()

    def test_unsupported_gpu_partitions_or_boot_vga_refused(self):
        for name, value in (("boot_vga","1"), ("sriov_numvfs","1"), ("physfn", "")):
            with self.subTest(name=name):
                path = self.paths[A] / name
                path.write_text(value)
                with self.assertRaises(g.Refuse):
                    self.guard()
                self.assert_no_acs()
                path.unlink()

    def test_identity_mismatch(self):
        (self.paths[A] / "device").write_text("0x1234")
        with self.assertRaises(g.Refuse):
            self.guard()
        self.assert_no_acs()

    def test_reset_method_refused(self):
        (self.paths[A] / "reset_method").write_text("flr bus\n")
        with self.assertRaises(g.Refuse):
            self.guard()
        self.assert_no_acs()

    def test_legacy_reset_indicator_refused(self):
        (self.paths[A] / "reset_available").write_text("bus\n")
        with self.assertRaises(g.Refuse):
            self.guard()
        self.assert_no_acs()

    def test_reset_without_method_refused(self):
        (self.paths[A] / "reset_method").unlink()
        (self.paths[A] / "reset").touch()
        with self.assertRaises(g.Refuse):
            self.guard()
        self.assert_no_acs()

    def test_no_reset_interface(self):
        (self.paths[A] / "reset_method").unlink()
        self.guard()
        self.assertIn([g.ACS, "--gpus", A, "--expected-config-sha256", g.config_digest(self.data)], self.calls)

    def test_host_driver_refused_without_unbinding(self):
        link = self.paths[A] / "driver"
        link.unlink()
        link.symlink_to("/sys/bus/pci/drivers/amdgpu")
        with self.assertRaises(g.Refuse):
            self.guard()
        self.assertEqual(link.readlink().name, "amdgpu")
        self.assert_no_acs()

    def test_missing_gpu_refused(self):
        (self.pci / A).unlink()
        with self.assertRaises((g.Refuse, OSError)):
            self.guard()
        self.assert_no_acs()

    def test_shared_bridge_refused(self):
        (self.pci / B).unlink()
        sibling = self.paths[A].parent / B
        sibling.mkdir()
        (self.pci / B).symlink_to(sibling)
        with self.assertRaises(g.Refuse):
            self.guard()
        self.assert_no_acs()

    def test_all_functions_requires_safe_sibling(self):
        aux = self.paths[A].parent / "0000:26:00.1"
        aux.mkdir()
        (self.pci / aux.name).symlink_to(aux)
        (aux / "vendor").write_text("0x1002\n")
        (aux / "device").write_text("0xab28\n")
        (aux / "driver").symlink_to("/sys/bus/pci/drivers/amdgpu")
        self.set_vm("1003", None)
        self.views["1003"] = ["hostpci0: 26:00,pcie=1\n"] * 2
        with self.assertRaises(g.Refuse):
            self.guard()
        self.assert_no_acs()

    def test_same_configuration_digest_passed_to_both_helpers(self):
        self.guard()
        digest = g.config_digest(self.data)
        bundle = next(x for x in self.calls if g.GENERATOR in x[:3])
        acs = next(x for x in self.calls if x[0] == g.ACS)
        self.assertEqual(bundle[-2:],["--expected-config-sha256",digest])
        self.assertEqual(acs[-2:],["--expected-config-sha256",digest])

    def test_config_drift_after_bundle_blocks_acs(self):
        def recheck():
            if any(g.GENERATOR in x[:3] for x in self.calls):
                raise g.Refuse("configuration changed after bundle verification")
        with self.assertRaisesRegex(g.Refuse,"configuration changed"):
            self.guard(recheck=recheck)
        self.assert_no_acs()

    def test_config_drift_after_acs_blocks_success(self):
        def recheck():
            if any(x[0] == g.ACS for x in self.calls):
                raise g.Refuse("configuration changed after ACS")
        with self.assertRaisesRegex(g.Refuse,"configuration changed after ACS"):
            self.guard(recheck=recheck)
        self.assertTrue(any(x[0] == g.ACS for x in self.calls))

    def test_post_acs_bundle_drift_blocks_startup(self):
        original=self.runner
        def drift(argv):
            if g.GENERATOR in argv[:3] and any(x[0]==g.ACS for x in self.calls):
                self.calls.append(argv)
                raise subprocess.CalledProcessError(1,argv)
            return original(argv)
        self.runner=drift
        with self.assertRaises(subprocess.CalledProcessError):
            self.guard()
        calls=[x for x in self.calls if g.GENERATOR in x[:3] or x[0]==g.ACS]
        self.assertEqual(len(calls),3)
        self.assertIn(g.GENERATOR,calls[0])
        self.assertEqual(calls[1][0],g.ACS)
        self.assertEqual(calls[0],calls[2])

    def test_bundle_failure_blocks_acs(self):
        self.fail_bundle = True
        with self.assertRaises(subprocess.CalledProcessError):
            self.guard()
        self.assert_no_acs()

    def test_complete_owner_set_required(self):
        aux = "0000:28:00.0"
        self.data["GPUS"] += " " + aux
        self.data["SET_A"] += " " + aux
        with self.assertRaisesRegex(g.Refuse, "complete registered GPU set"):
            self.guard()
        self.assert_no_acs()

    def test_acs_failure_propagates(self):
        self.fail_acs = True
        with self.assertRaises(subprocess.CalledProcessError):
            self.guard()


class ConfigSnapshotTests(unittest.TestCase):
    def test_privileged_guard_subprocess_allowlist_and_clean_environment(self):
        with patch.object(g.subprocess,"run",return_value=subprocess.CompletedProcess([],0,"status: stopped\n","")) as run:
            self.assertEqual(g.run([g.QM,"status","1003"]),"status: stopped\n")
            self.assertEqual(run.call_args.kwargs["env"],g.COMMAND_ENV)
            self.assertEqual(run.call_args.kwargs["stdin"],subprocess.DEVNULL)
            with self.assertRaises(g.Refuse):
                g.run(["/tmp/qm","status","1003"])
            with self.assertRaises(g.Refuse):
                g.run(["/usr/bin/python3","/tmp/foreign.py"])
            self.assertEqual(run.call_count,1)
        for output in (subprocess.CompletedProcess([],0,"ok","warning"),
                       subprocess.CompletedProcess([],0,"x"*(g.COMMAND_MAX+1),"")):
            with patch.object(g.subprocess,"run",return_value=output):
                with self.assertRaises(g.Refuse):
                    g.run([g.QM,"status","1003"])

    def test_canonical_config_digest(self):
        data = g.read_config(CONFIG)
        reversed_data = dict(reversed(list(data.items())))
        self.assertEqual(g.config_digest(data),g.config_digest(reversed_data))
        self.assertNotEqual(g.config_digest(data),g.config_digest(dict(data,P2P_ENABLED="NO")))

    def test_config_descriptor_bounds_and_stability(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"config"
            path.write_text(CONFIG)
            self.assertEqual(g.read_config_fd(os.open(path,os.O_RDONLY)),g.read_config(CONFIG))
            fd=os.open(path,os.O_RDONLY)
            st=os.fstat(fd)
            fields=("st_dev","st_ino","st_uid","st_gid","st_mode","st_nlink","st_size","st_mtime_ns","st_ctime_ns")
            altered=SimpleNamespace(**{k:getattr(st,k) for k in fields})
            altered.st_ctime_ns+=1
            with patch.object(g.os,"fstat",side_effect=[st,altered]):
                with self.assertRaisesRegex(g.Refuse,"configuration changed"):
                    g.read_config_fd(fd)
            path.write_bytes(b"x"*(g.CONFIG_MAX+1))
            with self.assertRaisesRegex(g.Refuse,"bounded regular file"):
                g.read_config_fd(os.open(path,os.O_RDONLY))
            path.unlink()
            os.mkfifo(path)
            with self.assertRaises(g.Refuse):
                g.read_config_fd(os.open(path,os.O_RDONLY|os.O_NONBLOCK))


if __name__ == "__main__":
    unittest.main()
