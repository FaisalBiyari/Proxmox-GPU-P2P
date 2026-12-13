# SPDX-License-Identifier: MIT
"""Verify inert defaults and shared configuration gates without PCI hardware."""
import contextlib
import importlib.util
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch, Mock

ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


g = load("vm_guard", "hooks/vm-guard.py")
a = load("acs", "scripts/gpu-p2p-acs.py")
r = load("bar_recovery", "scripts/gpu-p2p-bars-rescan.py")
DEFAULT = g.read_config((ROOT / "etc/gpu-p2p.conf").read_text())
REFERENCE = g.read_config((ROOT / "examples/reference-lab.conf").read_text())
GPU = "0000:26:00.0"


class ConfigTests(unittest.TestCase):
    def test_shipped_default_inert(self):
        owners, slots, _ = g.validate_config(DEFAULT)
        self.assertEqual(owners, {})
        self.assertEqual(slots, {})
        self.assertFalse(g.enabled(DEFAULT))
        for key in ("GPUS", "GPU_REGEX", "P2P_VMIDS", "BAR0_SIZE_STR"):
            self.assertEqual(DEFAULT[key], "")
        for key in ("P2P_ENABLED", "ACS_TRUSTED_SINGLE_OWNER", "BAR_RESCAN_ENABLED"):
            self.assertEqual(DEFAULT[key], "NO")

    def test_reference_inventory_preserved_but_inactive(self):
        owners, _, pattern = g.validate_config(REFERENCE)
        self.assertEqual(len(owners), 8)
        self.assertEqual(set(owners.values()), {"1002", "1003"})
        self.assertEqual(owners[GPU], "1003")
        self.assertTrue(pattern.fullmatch("1002:73a1"))
        self.assertFalse(g.enabled(REFERENCE))
        self.assertEqual(REFERENCE["BAR0_SIZE_STR"], "32G")

    def test_empty_registry_cannot_enable(self):
        for key in ("P2P_ENABLED", "ACS_TRUSTED_SINGLE_OWNER", "BAR_RESCAN_ENABLED"):
            with self.subTest(key=key), self.assertRaises(g.Refuse):
                g.validate_config({**DEFAULT, key: "YES"})

    def test_invalid_flags_and_unknown_keys(self):
        for changes in ({"P2P_ENABLED": "yes"}, {"ACS_TRUSTED_SINGLE_OWNER": "1"},
                        {"BAR_RESCAN_ENABLED": ""}, {"P2P_ENABELD": "YES"},
                        {"ACS_BRIDGES_SET_C": ""}, {"BAR0_ROOTPORT": "0000:1d:00.0"}):
            with self.subTest(changes=changes), self.assertRaises(g.Refuse):
                g.validate_config({**REFERENCE, **changes})

    def test_empty_registry_rejects_hardware_defaults(self):
        for changes in ({"GPU_REGEX": "1002:73a1"}, {"BAR0_SIZE_STR": "32G"},
                        {"ACS_BRIDGES_SET_A": "0000:01:00.0"}):
            with self.subTest(changes=changes), self.assertRaises(g.Refuse):
                g.validate_config({**DEFAULT, **changes})

    def test_canonical_config_bdf_required(self):
        data = {k: v.replace(GPU, "26:00.0") for k, v in REFERENCE.items()}
        with self.assertRaises(g.Refuse):
            g.validate_config(data)

    def test_static_acs_conflicts(self):
        for changes in ({"ACS_BRIDGES_SET_A": GPU},
                        {"ACS_BRIDGES_SET_A": "0000:01:00.0",
                         "ACS_BRIDGES_SET_B": "0000:01:00.0"}):
            with self.subTest(changes=changes), self.assertRaises(g.Refuse):
                g.validate_config({**REFERENCE, **changes})

    def test_incomplete_enabled_recovery(self):
        with self.assertRaises(g.Refuse):
            g.validate_config({**REFERENCE, "BAR_RESCAN_ENABLED": "YES"})

    def test_invalid_bar_size(self):
        for size in ("0G", "31G", "32GB", "999999999999999999999T"):
            with self.subTest(size=size), self.assertRaises(g.Refuse):
                g.validate_config({**REFERENCE, "BAR0_SIZE_STR": size})

    def test_invalid_gpu_regex(self):
        with self.assertRaises(re.error):
            g.validate_config({**REFERENCE, "GPU_REGEX": "["})

    def test_legacy_without_master_is_inactive(self):
        data = {k: v for k, v in REFERENCE.items() if k != "P2P_ENABLED"}
        g.validate_config(data)
        self.assertFalse(g.enabled(data))

    def test_offline_validator_no_hardware(self):
        with patch.object(g, "secure_open", side_effect=lambda path, flags: os.open(path, flags)), \
             patch.object(g, "run", side_effect=AssertionError("must not query PVE")), \
             patch.object(g, "check_device", side_effect=AssertionError("must not read PCI")):
            self.assertEqual(g.main(["--validate-config", str(ROOT / "etc/gpu-p2p.conf")]), 0)


class HookTests(unittest.TestCase):
    def test_empty_guard_refuses_claims(self):
        with patch.object(g, "vm_refs", return_value=({GPU}, {GPU})), \
             patch.object(g, "check_device", side_effect=AssertionError("must not access PCI")):
            runner = Mock(side_effect=AssertionError("must not apply ACS"))
            with self.assertRaises(g.Refuse):
                g.guard("1003", DEFAULT, runner=runner)
            runner.assert_not_called()

    def test_empty_guard_no_pci_claims(self):
        with patch.object(g, "vm_refs", return_value=(set(), set())):
            runner = Mock(side_effect=AssertionError("must not apply ACS"))
            g.guard("1003", DEFAULT, runner=runner)
            runner.assert_not_called()

    def test_populated_disabled_guard_refuses_managed_start(self):
        with patch.object(g, "vm_refs", return_value=({GPU}, {GPU})):
            runner = Mock(side_effect=AssertionError("must not apply ACS"))
            with self.assertRaisesRegex(g.Refuse, "P2P_ENABLED"):
                g.guard("1003", REFERENCE, runner=runner)
            runner.assert_not_called()

    def test_guard_requires_separate_acs_acceptance(self):
        with patch.object(g, "vm_refs", return_value=({GPU}, {GPU})):
            runner = Mock(side_effect=AssertionError("must not apply ACS"))
            with self.assertRaisesRegex(g.Refuse, "ACS isolation"):
                g.guard("1003", {**REFERENCE, "P2P_ENABLED": "YES"}, runner=runner)
            runner.assert_not_called()


class FileOpenTests(unittest.TestCase):
    def test_fifo_refusal_does_not_block(self):
        # Use a bounded subprocess: if O_NONBLOCK regresses, CI fails quickly
        # instead of hanging in a root-only open. No host files are accessed.
        with tempfile.TemporaryDirectory() as tmp:
            fifo = Path(tmp) / "fifo"
            os.mkfifo(fifo)
            for file, function in (("hooks/vm-guard.py", "secure_open"),
                                   ("scripts/gpu-p2p-acs.py", "safe_fd")):
                code = (
                    "import importlib.util,os,sys\n"
                    "spec=importlib.util.spec_from_file_location('fixture',sys.argv[1])\n"
                    "m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)\n"
                    "try:\n"
                    "    fd=getattr(m,sys.argv[2])(sys.argv[3],os.O_RDONLY)\n"
                    "except m.Refuse:\n"
                    "    sys.exit(0)\n"
                    "else:\n"
                    "    os.close(fd);sys.exit(1)\n")
                with self.subTest(file=file):
                    result = subprocess.run([sys.executable, "-I", "-c", code,
                                             str(ROOT / file), function, str(fifo)], timeout=5,
                                            capture_output=True, text=True)
                    self.assertEqual(result.returncode, 0, result.stderr)

    def test_reject_linked_or_unsafe_owned_files(self):
        for module, opener in ((g, g.secure_open), (a, a.safe_fd)):
            for mode, links in ((0o600, 2), (0o666, 1), (0o4600, 1)):
                info = SimpleNamespace(st_mode=stat.S_IFREG | mode, st_uid=0, st_nlink=links)
                with self.subTest(module=module.__name__, mode=mode, links=links), \
                     patch.object(module.os, "open", return_value=123) as opened, \
                     patch.object(module.os, "fstat", return_value=info), \
                     patch.object(module.os, "close") as closed:
                    with self.assertRaises(module.Refuse):
                        opener(Path("/unused-fixture"), os.O_RDONLY)
                    self.assertTrue(opened.call_args.args[1] & os.O_NONBLOCK)
                    closed.assert_called_once_with(123)


class EntryPointTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "config"
        self.state = Path(temp.name) / "state"
        self.state.mkdir()
        self.write(DEFAULT)

    def write(self, data):
        self.path.write_text("".join(f'{k}="{v}"\n' for k, v in data.items()))

    def run_acs(self, args, journal=None):
        journal = Mock(records={}) if journal is None else journal
        with patch.object(a, "CONF", self.path), patch.object(a, "STATE", self.state), \
             patch.object(a.os, "geteuid", return_value=0), \
             patch.object(a, "load_guard", return_value=g), \
             patch.object(a, "safe_fd", side_effect=lambda path, flags, **kw: os.open(path, flags)), \
             patch.object(a, "locked_state", side_effect=contextlib.nullcontext), \
             patch.object(a, "Journal", return_value=journal), \
             patch.object(g, "require_no_rescan_failure"), \
             patch.object(a, "Topology", side_effect=AssertionError("must not access PCI")):
            return a.main(args)

    def run_recovery(self, args):
        with patch.object(r, "CONF", self.path), patch.object(r, "STATE", self.state), \
             patch.object(r.os, "geteuid", return_value=0), \
             patch.object(r, "load", side_effect=[g, g, a]), \
             patch.object(g, "host_lock", side_effect=contextlib.nullcontext), \
             patch.object(a, "locked_state", side_effect=contextlib.nullcontext), \
             patch.object(g, "secure_open", side_effect=lambda path, flags: os.open(path, flags)), \
             patch.object(g, "require_no_rescan_failure"), \
             patch.object(a, "Topology", side_effect=AssertionError("must not access PCI")), \
             patch.object(r, "recover", side_effect=AssertionError("must not apply recovery")):
            return r.main(args)

    def test_acs_reads_config_after_lock_acquisition(self):
        held = False

        @contextlib.contextmanager
        def lock():
            nonlocal held
            held = True
            try:
                yield
            finally:
                held = False

        def open_config(path, flags, **kwargs):
            self.assertTrue(held, "ACS config opened before shared lock")
            return os.open(path, flags)

        with patch.object(a, "CONF", self.path), patch.object(a, "STATE", self.state), \
             patch.object(a.os, "geteuid", return_value=0), \
             patch.object(a, "load_guard", return_value=g), \
             patch.object(a, "safe_fd", side_effect=open_config), \
             patch.object(a, "locked_state", side_effect=lock), \
             patch.object(a, "Journal", return_value=Mock(records={})), \
             patch.object(g, "require_no_rescan_failure"):
            a.main(["--from-conf"])
        self.assertFalse(held)

    def test_acs_check_refuses_outstanding_recovery_before_pci(self):
        self.write({**REFERENCE, "P2P_ENABLED": "YES", "ACS_TRUSTED_SINGLE_OWNER": "YES"})
        with patch.object(a, "CONF", self.path), patch.object(a, "STATE", self.state), \
             patch.object(a.os, "geteuid", return_value=0), \
             patch.object(a, "load_guard", return_value=g), \
             patch.object(a, "safe_fd", side_effect=lambda path, flags, **kw: os.open(path, flags)), \
             patch.object(a, "locked_state", side_effect=contextlib.nullcontext), \
             patch.object(g, "require_no_rescan_failure", side_effect=g.Refuse("pending recovery")), \
             patch.object(a, "Topology", side_effect=AssertionError("must not access PCI")):
            with self.assertRaisesRegex(g.Refuse, "pending recovery"):
                a.main(["--from-conf", "--check"])
        with patch.object(a, "CONF", self.path), patch.object(a, "STATE", self.state), \
             patch.object(a.os, "geteuid", return_value=0), \
             patch.object(a, "load_guard", return_value=g), \
             patch.object(a, "safe_fd", side_effect=lambda path, flags, **kw: os.open(path, flags)), \
             patch.object(a, "locked_state", side_effect=contextlib.nullcontext), \
             patch.object(g, "require_no_rescan_failure"), \
             patch.object(g, "require_rescan_ready", side_effect=g.Refuse("stale readiness")), \
             patch.object(a, "Topology", side_effect=AssertionError("must not access PCI")):
            with self.assertRaisesRegex(g.Refuse, "stale readiness"):
                a.main(["--from-conf", "--check"])

    def test_acs_caller_config_digest_mismatch_refused_before_pci(self):
        with self.assertRaisesRegex(a.Refuse,"configuration differs from caller"):
            self.run_acs(["--from-conf","--expected-config-sha256","0"*64])
        self.run_acs(["--from-conf","--expected-config-sha256",g.config_digest(DEFAULT)])

    def test_acs_config_digest_malformed_refused(self):
        with self.assertRaisesRegex(a.Refuse,"invalid expected configuration"):
            self.run_acs(["--from-conf","--expected-config-sha256","bad"])

    def test_default_acs_no_hardware(self):
        self.run_acs(["--from-conf"])

    def test_empty_acs_check_restore_refused(self):
        for op in ("--check", "--restore", "--dry-run", "--discover"):
            with self.subTest(op=op), self.assertRaises(a.Refuse):
                self.run_acs(["--from-conf", op])

    def test_empty_registry_retains_acs_journal(self):
        with self.assertRaisesRegex(a.Refuse, "outstanding ACS journal"):
            self.run_acs(["--from-conf"], Mock(records={"bridge": {"owner": "1003"}}))

    def test_populated_acs_requires_master(self):
        self.write(REFERENCE)
        with self.assertRaisesRegex(a.Refuse, "P2P_ENABLED"):
            self.run_acs(["--from-conf"])

    def test_populated_acs_requires_risk_acceptance(self):
        self.write({**REFERENCE, "P2P_ENABLED": "YES"})
        with self.assertRaisesRegex(a.Refuse, "ACS isolation risk"):
            self.run_acs(["--from-conf"])

    def test_default_recovery_no_hardware(self):
        self.run_recovery([])

    def test_disabled_apply_invalidates_ready_but_dry_run_preserves_it(self):
        ready = self.state / r.READY
        ready.write_text("previous receipt")
        self.run_recovery(["--dry-run"])
        self.assertTrue(ready.exists())
        self.run_recovery([])
        self.assertFalse(ready.exists())

    def test_recovery_loads_current_companions_under_host_lock(self):
        held = False
        calls = []

        @contextlib.contextmanager
        def lock():
            nonlocal held
            held = True
            try:
                yield
            finally:
                held = False

        def load_current(path, name):
            calls.append((path, held))
            return a if path == r.ACS else g

        with patch.object(r, "CONF", self.path), patch.object(r, "STATE", self.state), \
             patch.object(r.os, "geteuid", return_value=0), \
             patch.object(r, "load", side_effect=load_current), \
             patch.object(g, "host_lock", side_effect=lock), \
             patch.object(a, "locked_state", side_effect=contextlib.nullcontext), \
             patch.object(g, "secure_open", side_effect=lambda path, flags: os.open(path, flags)), \
             patch.object(g, "require_no_rescan_failure"), \
             patch.object(a, "Topology", side_effect=AssertionError("must not access PCI")):
            r.main([])
        self.assertEqual(calls, [(r.GUARD, False), (r.GUARD, True), (r.ACS, True)])

    def test_empty_recovery_check_refused(self):
        with self.assertRaises(r.Refuse):
            self.run_recovery(["--check"])

    def test_recovery_requires_master(self):
        data = {**REFERENCE, "BAR_RESCAN_ENABLED": "YES",
                "BAR_RESCAN_PORT_SET_A": "0000:01:00.0",
                "BAR_RESCAN_DEVICES_SET_A": "0000:01:00.0 " + REFERENCE["SET_A"],
                "BAR_RESCAN_EXPECTED_SET_A": " ".join(
                    f"{bdf}={0xc0000000000+i*(32<<30):#x}"
                    for i, bdf in enumerate(REFERENCE["SET_A"].split()))}
        self.write(data)
        with self.assertRaisesRegex(r.Refuse, "P2P_ENABLED"):
            self.run_recovery([])


if __name__ == "__main__":
    unittest.main()
