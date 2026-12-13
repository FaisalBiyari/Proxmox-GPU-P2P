# SPDX-License-Identifier: MIT
"""Offline installer transaction tests. No actual host or systemd changes."""
import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("installer", ROOT / "scripts/install-host.py")
i = importlib.util.module_from_spec(spec)
spec.loader.exec_module(i)
# This fixture import is not the production privileged loader.
guard_spec = importlib.util.spec_from_file_location("guard", ROOT / "hooks/vm-guard.py")
guard = importlib.util.module_from_spec(guard_spec)
guard_spec.loader.exec_module(guard)

# Use a synthetic destination prefix. Exercise the actual file operations as
# root in an isolated fixture; never use production absolute destinations.
FILES = {"/usr/local/sbin/tool": ("tool", 0o755),
         "/etc/systemd/system/unit.service": ("unit", 0o644),
         i.CONF: ("config", 0o600)}
A = {"/usr/local/sbin/tool": b"first tool\n",
     "/etc/systemd/system/unit.service": b"first unit\n", i.CONF: b'inert\n'}
B = {**A, "/usr/local/sbin/tool": b"second tool\n",
     "/etc/systemd/system/unit.service": b"second unit\n"}


@unittest.skipUnless(os.geteuid() == 0, "root-owned isolated file fixtures require root; dedicated CI runs them")
class Transactions(unittest.TestCase):
    def setUp(self):
        # /tmp is intentionally forbidden by the production safe_dir rules.
        # Stub only the ancestor checks for fixture paths, retain all real
        # regular-file, ownership, mode, hash, atomic-write and lock checks.
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / "root"
        self.state = self.base / "state"
        self.root.mkdir()
        self.state.mkdir(mode=0o700)
        self.store = i.Store(self.root, self.state, FILES)
        self.reloads = 0

        def fixture_dir(path, create=False, private=False, sticky_lock=False):
            self.assertTrue(path == self.base or self.base in path.parents)
            if create:
                path.mkdir(parents=True, exist_ok=True, mode=0o700 if private else 0o755)
            s = path.lstat()
            i.require(stat.S_ISDIR(s.st_mode) and s.st_uid == 0
                      and not s.st_mode & 0o022, "unsafe fixture directory")
            if private:
                i.require(not s.st_mode & 0o077, "unsafe private fixture directory")

        p = patch.object(i, "safe_dir", side_effect=fixture_dir)
        p.start()
        self.addCleanup(p.stop)

    def reload(self):
        self.reloads += 1

    def install(self, sources=A, adopt=False):
        token = self.store.stage(sources, adopt=adopt)
        self.store.begin(token, "install")
        self.store.finish(token, "after", self.reload)
        return token

    def path(self, name):
        return self.store.dest(name)

    def read(self, name):
        return self.path(name).read_bytes()

    def put(self, name, raw, mode=0o600):
        p = self.path(name)
        p.parent.mkdir(parents=True, exist_ok=True)
        i.write(p, raw, mode)

    def source_fixture(self):
        source = self.base / "source"
        source.mkdir()
        files = {"/tool": ("tool.py", 0o755), "/script": ("script.sh", 0o755)}
        (source/"tool.py").write_bytes(b"VALUE = 23\n")
        (source/"script.sh").write_bytes(b"printf '%s\\n' ok\n")
        return source, files

    def test_source_snapshot_rejects_symlink_hardlink_fifo_and_writable(self):
        source, files = self.source_fixture()
        path = source/"tool.py"
        other = source/"other"
        path.rename(other)
        with patch.object(i,"SOURCE",source), patch.object(i,"FILES",files):
            for make in (lambda:path.symlink_to(other), lambda:os.link(other,path),
                         lambda:os.mkfifo(path)):
                make()
                with self.subTest(make=make), self.assertRaises((OSError,i.Refuse)):
                    i.snapshot_sources()
                path.unlink()
            path.write_bytes(b"VALUE=23\n")
            path.chmod(0o666)
            with self.assertRaises(i.Refuse):
                i.snapshot_sources()
            path.chmod(0o600)
            path.write_bytes(b"x"*(i.LIMIT+1))
            with self.assertRaises(i.Refuse):
                i.snapshot_sources()

    def test_source_snapshot_compiles_exact_bytes_and_refuses_late_drift(self):
        source, files = self.source_fixture()
        with patch.object(i,"SOURCE",source), patch.object(i,"FILES",files):
            snapshot = i.snapshot_sources()
            i.source_syntax(snapshot)
            (source/"tool.py").write_bytes(b"raise RuntimeError('reopened source')\n")
            self.assertEqual(i.load_module("captured","/tool",snapshot).VALUE,23)
            with self.assertRaisesRegex(i.Refuse,"source changed"):
                i.check_source_snapshot(snapshot)

    def test_staged_configuration_validated_not_second_live_read(self):
        # Stage a valid inert config from the reviewed template.
        valid = (ROOT/"etc/gpu-p2p.conf").read_bytes()
        token = self.store.stage(dict(A, **{i.CONF: valid}))
        i.validate_staged_config(self.store,token,guard)
        # An invalid but digest-consistent stage is still not a valid config.
        other = self.store.stage(A)
        with self.assertRaises(guard.Refuse):
            i.validate_staged_config(self.store,other,guard)
        self.assertFalse(self.store.pending.exists())

    def test_invalid_source_inventory_refused_before_stage(self):
        for sources in ({},dict(A,extra=b"unknown"),dict(A,**{i.CONF:b""}),
                        dict(A,**{i.CONF:"not bytes"})):
            with self.subTest(sources=sources), self.assertRaises(i.Refuse):
                self.store.stage(sources)
            self.assertFalse(self.store.pending.exists())
            self.assertEqual(list(self.state.iterdir()),[])

    def test_source_drift_during_finish_retains_pending(self):
        token=self.store.stage(A)
        self.store.begin(token,"install")
        def recheck():
            if self.path("/usr/local/sbin/tool").exists():
                raise i.Refuse("reviewed installer source changed")
        with self.assertRaisesRegex(i.Refuse,"source changed"):
            self.store.finish(token,"after",self.reload,recheck=recheck)
        self.assertTrue(self.store.pending.exists())
        self.assertFalse(self.path("/etc/systemd/system/unit.service").exists())
        self.assertIsNone(self.store.token())

    def test_new_install_and_modes(self):
        token = self.install()
        self.assertEqual(self.store.token(), token)
        self.assertFalse(self.store.pending.exists())
        for path, (_, mode) in FILES.items():
            self.assertEqual(self.read(path), A[path])
            self.assertEqual(stat.S_IMODE(self.path(path).stat().st_mode), mode)
        self.assertEqual(self.reloads, 1)

    def test_preserve_config_on_install_upgrade_and_rollback(self):
        self.put(i.CONF, b"reviewed live config", 0o644)
        one = self.install()
        self.put(i.CONF, b"edited by administrator", 0o600)
        two = self.install(B)
        self.store.begin(two, "rollback")
        self.store.finish(two, "before", self.reload)
        self.assertEqual(self.store.token(), one)
        self.assertEqual(self.read(i.CONF), b"edited by administrator")
        self.assertEqual(self.read("/usr/local/sbin/tool"), A["/usr/local/sbin/tool"])
        self.store.begin(one, "rollback")
        self.store.finish(one, "before", self.reload)
        self.assertIsNone(self.store.token())
        self.assertEqual(self.read(i.CONF), b"edited by administrator")
        self.assertFalse(self.path("/usr/local/sbin/tool").exists())

    def test_adopt_legacy_and_restore_exact_mode(self):
        self.put("/usr/local/sbin/tool", b"old legacy", 0o700)
        with self.assertRaisesRegex(i.Refuse, "adopt-existing"):
            self.install()
        token = self.install(adopt=True)
        self.store.begin(token, "rollback")
        self.store.finish(token, "before", self.reload)
        self.assertEqual(self.read("/usr/local/sbin/tool"), b"old legacy")
        self.assertEqual(stat.S_IMODE(self.path("/usr/local/sbin/tool").stat().st_mode), 0o700)

    def test_interrupted_install_can_recover(self):
        one = self.install()
        two = self.store.stage(B)
        self.store.begin(two, "install")
        # Simulate a process killed after replacing only one file.
        self.put("/usr/local/sbin/tool", B["/usr/local/sbin/tool"], 0o755)
        with self.assertRaisesRegex(i.Refuse, "pending"):
            self.store.stage(A)
        self.store.finish(two, "before", self.reload)
        self.assertEqual(self.store.token(), one)
        self.assertFalse(self.store.pending.exists())
        self.assertEqual(self.read("/usr/local/sbin/tool"), A["/usr/local/sbin/tool"])

    def test_interrupted_first_install_keeps_new_config(self):
        token = self.store.stage(A)
        self.store.begin(token, "install")
        self.put(i.CONF, b"administrator retained config")
        self.put("/usr/local/sbin/tool", A["/usr/local/sbin/tool"], 0o755)
        self.store.finish(token, "before", self.reload)
        self.assertFalse(self.path("/usr/local/sbin/tool").exists())
        self.assertEqual(self.read(i.CONF), b"administrator retained config")
        self.assertIsNone(self.store.token())

    def test_reload_failure_keeps_pending(self):
        token = self.store.stage(A)
        self.store.begin(token, "install")

        def fail():
            raise RuntimeError("daemon-reload failed")

        with self.assertRaisesRegex(RuntimeError, "daemon-reload"):
            self.store.finish(token, "after", fail)
        self.assertTrue(self.store.pending.exists())
        self.assertIsNone(self.store.token())
        self.store.finish(token, "before", self.reload)
        self.assertFalse(self.store.pending.exists())

    def test_interrupted_rollback_can_resume(self):
        one = self.install()
        two = self.install(B)
        self.store.begin(two, "rollback")
        self.put("/usr/local/sbin/tool", A["/usr/local/sbin/tool"], 0o755)
        self.store.finish(two, "before", self.reload)
        self.assertEqual(self.store.token(), one)
        self.assertFalse(self.store.pending.exists())

    def test_drift_refused_before_upgrade_or_rollback(self):
        token = self.install()
        self.put("/usr/local/sbin/tool", b"unreviewed", 0o755)
        with self.assertRaisesRegex(i.Refuse, "drift"):
            self.store.stage(B)
        with self.assertRaisesRegex(i.Refuse, "drift"):
            self.store.begin(token, "rollback")
        self.assertEqual(self.read("/usr/local/sbin/tool"), b"unreviewed")
        self.assertFalse(self.store.pending.exists())

    def test_drift_during_pending_refused_without_more_writes(self):
        token = self.install()
        two = self.store.stage(B)
        self.store.begin(two, "install")
        self.put("/etc/systemd/system/unit.service", b"unreviewed", 0o644)
        with self.assertRaisesRegex(i.Refuse, "drift"):
            self.store.finish(two, "after", self.reload)
        self.assertEqual(self.read("/usr/local/sbin/tool"), A["/usr/local/sbin/tool"])
        self.assertTrue(self.store.pending.exists())
        self.assertEqual(self.store.token(), token)

    def test_corrupted_snapshot_refused(self):
        token = self.install()
        directory = self.state / token
        (directory / "0.after").write_bytes(b"changed")
        with self.assertRaisesRegex(i.Refuse, "integrity"):
            self.store.begin(token, "rollback")

    def test_interrupted_commit_after_head_update_recovers_previous(self):
        one = self.install()
        two = self.store.stage(B)
        self.store.begin(two, "install")
        real_remove = i.remove

        def interrupted_remove(path):
            if path == self.store.pending:
                raise OSError("interrupted before marker removal")
            real_remove(path)

        with patch.object(i, "remove", side_effect=interrupted_remove):
            with self.assertRaisesRegex(OSError, "interrupted"):
                self.store.finish(two, "after", self.reload)
        self.assertEqual(self.store.token(), two)
        self.assertTrue(self.store.pending.exists())
        self.store.finish(two, "before", self.reload)
        self.assertEqual(self.store.token(), one)
        self.assertEqual(self.read("/usr/local/sbin/tool"), A["/usr/local/sbin/tool"])
        self.assertFalse(self.store.pending.exists())

    def test_interrupted_rollback_after_head_update_is_idempotent(self):
        one = self.install()
        two = self.install(B)
        self.store.begin(two, "rollback")
        real_remove = i.remove

        def interrupted_remove(path):
            if path == self.store.pending:
                raise OSError("interrupted before marker removal")
            real_remove(path)

        with patch.object(i, "remove", side_effect=interrupted_remove):
            with self.assertRaisesRegex(OSError, "interrupted"):
                self.store.finish(two, "before", self.reload)
        self.assertEqual(self.store.token(), one)
        self.assertTrue(self.store.pending.exists())
        self.store.finish(two, "before", self.reload)
        self.assertEqual(self.store.token(), one)
        self.assertFalse(self.store.pending.exists())

    def test_final_inventory_drift_during_reload_retains_pending(self):
        one = self.install()
        two = self.store.stage(B)
        self.store.begin(two, "install")

        def reload_with_drift():
            self.put("/usr/local/sbin/tool", b"unreviewed reload change", 0o755)

        with self.assertRaisesRegex(i.Refuse, "final transaction verification"):
            self.store.finish(two, "after", reload_with_drift)
        self.assertEqual(self.store.token(), one)
        self.assertTrue(self.store.pending.exists())

    def test_snapshot_changed_after_initial_preflight_refused(self):
        one = self.install()
        two = self.store.stage(B)
        self.store.begin(two, "install")
        real_read = i.read
        snapshot = self.state / two / "1.after"
        reads = 0

        def changed_read(path):
            nonlocal reads
            raw, mode = real_read(path)
            if path == snapshot:
                reads += 1
                if reads >= 2:
                    return b"unreviewed snapshot", mode
            return raw, mode

        with patch.object(i, "read", side_effect=changed_read):
            with self.assertRaisesRegex(i.Refuse, "snapshot changed before write"):
                self.store.finish(two, "after", self.reload)
        self.assertEqual(self.store.token(), one)
        self.assertEqual(self.read("/etc/systemd/system/unit.service"), A["/etc/systemd/system/unit.service"])
        self.assertTrue(self.store.pending.exists())

    def test_drift_after_preflight_before_later_write_refused(self):
        one = self.install()
        two = self.store.stage(B)
        self.store.begin(two, "install")
        real_write = i.write
        tool = self.path("/usr/local/sbin/tool")
        unit = self.path("/etc/systemd/system/unit.service")

        def changed_write(path, raw, mode):
            real_write(path, raw, mode)
            if path == tool:
                real_write(unit, b"unreviewed later destination", 0o644)

        with patch.object(i, "write", side_effect=changed_write):
            with self.assertRaisesRegex(i.Refuse, "drift before write"):
                self.store.finish(two, "after", self.reload)
        self.assertEqual(unit.read_bytes(), b"unreviewed later destination")
        self.assertEqual(self.store.token(), one)
        self.assertTrue(self.store.pending.exists())

    def test_head_change_during_reload_not_overwritten(self):
        one = self.install()
        two = self.store.stage(B)
        self.store.begin(two, "install")

        def reload_with_head_change():
            i.write(self.store.current, i.encode({"id": "a"*32}), 0o600)

        with self.assertRaisesRegex(i.Refuse, "head changed during operation"):
            self.store.finish(two, "after", reload_with_head_change)
        self.assertEqual(self.store.token(), "a"*32)
        self.assertTrue(self.store.pending.exists())

    def test_maintenance_drift_before_later_destination_refused(self):
        one = self.install()
        two = self.store.stage(B)
        self.store.begin(two, "install")
        def check():
            if self.read("/usr/local/sbin/tool") == B["/usr/local/sbin/tool"]:
                raise i.Refuse("service activated during transaction")
        with self.assertRaisesRegex(i.Refuse, "service activated"):
            self.store.finish(two, "after", self.reload, recheck=check)
        self.assertEqual(self.store.token(), one)
        self.assertTrue(self.store.pending.exists())
        self.assertEqual(self.read("/etc/systemd/system/unit.service"),
                         A["/etc/systemd/system/unit.service"])

    def test_pending_marker_drift_stops_later_writes(self):
        one = self.install()
        two = self.store.stage(B)
        self.store.begin(two, "install")
        def check():
            if self.read("/usr/local/sbin/tool") == B["/usr/local/sbin/tool"]:
                i.write(self.store.pending, i.encode({"id": two, "action": "rollback"}), 0o600)
        with self.assertRaisesRegex(i.Refuse, "transaction marker changed"):
            self.store.finish(two, "after", self.reload, recheck=check)
        self.assertEqual(self.store.token(), one)
        self.assertEqual(self.read("/etc/systemd/system/unit.service"),
                         A["/etc/systemd/system/unit.service"])

    def test_late_maintenance_refusal_preserves_committed_head_and_marker(self):
        one = self.install()
        two = self.store.stage(B)
        self.store.begin(two, "install")
        def check():
            if self.store.token() == two:
                raise i.Refuse("new VM appeared before commit completion")
        with self.assertRaisesRegex(i.Refuse, "new VM appeared"):
            self.store.finish(two, "after", self.reload, recheck=check)
        self.assertEqual(self.store.token(), two)
        self.assertTrue(self.store.pending.exists())
        self.store.finish(two, "before", self.reload)
        self.assertEqual(self.store.token(), one)

    def test_marker_unlink_sync_failure_restores_interlock(self):
        one = self.install()
        two = self.store.stage(B)
        self.store.begin(two, "install")
        real_sync = i.syncdir
        failed = False
        def fail_once(path):
            nonlocal failed
            if path == self.state and not self.store.pending.exists() and not failed:
                failed = True
                raise OSError("pending unlink fsync failure")
            real_sync(path)
        with patch.object(i, "syncdir", side_effect=fail_once):
            with self.assertRaisesRegex(OSError, "pending unlink fsync failure"):
                self.store.finish(two, "after", self.reload)
        self.assertTrue(failed)
        self.assertEqual(self.store.token(), two)
        self.assertEqual(i.load_json(self.store.pending), {"id": two, "action": "install"})
        self.store.finish(two, "before", self.reload)
        self.assertEqual(self.store.token(), one)

    def test_duplicate_metadata_keys_refused(self):
        token = self.install()
        i.write(self.store.current, ('{"id":"'+token+'","id":"'+token+'"}').encode(), 0o600)
        with self.assertRaisesRegex(i.Refuse, "duplicate installer metadata key"):
            self.store.token()

    def test_corrupt_predecessor_refused_before_rollback(self):
        one = self.install()
        two = self.install(B)
        (self.state / one / "0.after").write_bytes(b"corrupt previous transaction")
        with self.assertRaisesRegex(i.Refuse, "snapshot integrity"):
            self.store.begin(two, "rollback")
        self.assertEqual(self.store.token(), two)
        self.assertFalse(self.store.pending.exists())

    def test_wrong_predecessor_snapshot_refused(self):
        one = self.install()
        two = self.install(B)
        manifest = self.state / two / "manifest.json"
        data = i.load_json(manifest)
        wrong = b"not the previous installed bytes"
        i.write(self.state / two / "0.before", wrong, 0o600)
        data["entries"][0]["before"]["sha256"] = i.sha(wrong)
        i.write(manifest, i.encode(data), 0o600)
        with self.assertRaisesRegex(i.Refuse, "predecessor does not match"):
            self.store.begin(two, "rollback")
        self.assertFalse(self.store.pending.exists())
        self.assertEqual(self.store.token(), two)

    def test_wrong_installed_mode_or_config_snapshot_refused(self):
        self.put(i.CONF, b"reviewed config", 0o644)
        token = self.store.stage(A)
        manifest = self.state / token / "manifest.json"
        original = i.load_json(manifest)
        for index, mode in ((0, 0o700), (2, 0o600)):
            data = json.loads(json.dumps(original))
            data["entries"][index]["after"]["mode"] = mode
            i.write(manifest, i.encode(data), 0o600)
            with self.subTest(index=index), self.assertRaises(i.Refuse):
                self.store.begin(token, "install")
            self.assertFalse(self.store.pending.exists())

    def test_symlink_hardlink_fifo_and_writable_files_refused(self):
        p = self.path("/usr/local/sbin/tool")
        p.parent.mkdir(parents=True)
        other = self.root / "other"
        other.write_bytes(b"existing")
        p.symlink_to(other)
        with self.assertRaises(OSError):
            self.store.stage(A, adopt=True)
        p.unlink()
        os.link(other, p)
        with self.assertRaises(i.Refuse):
            self.store.stage(A, adopt=True)
        p.unlink()
        os.mkfifo(p)
        with self.assertRaises(i.Refuse):
            self.store.stage(A, adopt=True)
        p.unlink()
        p.write_bytes(b"existing")
        p.chmod(0o666)
        with self.assertRaises(i.Refuse):
            self.store.stage(A, adopt=True)

    def test_interlock_survives_marker_contents(self):
        guard.require_no_install_transaction(self.store.pending)
        self.store.pending.write_text("incomplete")
        with self.assertRaisesRegex(guard.Refuse, "installation transaction"):
            guard.require_no_install_transaction(self.store.pending)

    def test_lock_excludes_competing_transaction(self):
        path = self.state / "lock"
        with i.locked(path):
            with self.assertRaises(BlockingIOError):
                with i.locked(path):
                    self.fail("acquired competing lock")


class Maintenance(unittest.TestCase):
    def test_shell_syntax_checks_captured_bytes_and_clean_environment(self):
        with patch.object(i,"FILES",{"/tool":("tool.sh",0o755)}):
            snapshot={"/tool":b"if true; then :; fi\n"}
            with patch.object(i.subprocess,"run",return_value=subprocess.CompletedProcess([],0,b"",b"")) as run:
                i.source_syntax(snapshot)
                self.assertEqual(run.call_args.args[0],["/bin/bash","--noprofile","--norc","-n","-s"])
                self.assertEqual(run.call_args.kwargs["input"],snapshot["/tool"])
                self.assertEqual(run.call_args.kwargs["env"],i.COMMAND_ENV)
            i.source_syntax(snapshot)
            with self.assertRaises(subprocess.CalledProcessError):
                i.source_syntax({"/tool":b"if true; then\n"})

    def test_privileged_commands_fixed_executables_and_no_inherited_environment(self):
        with patch.object(i.subprocess,"run",return_value=subprocess.CompletedProcess([],0,"active\n","")) as run:
            self.assertEqual(i.command(["systemctl","is-active","pve-cluster.service"]),"active\n")
            self.assertEqual(run.call_args.args[0][0],"/usr/bin/systemctl")
            self.assertEqual(run.call_args.kwargs["env"],i.COMMAND_ENV)
            self.assertEqual(run.call_args.kwargs["stdin"],subprocess.DEVNULL)
            with self.assertRaises(i.Refuse):
                i.command(["/tmp/systemctl","is-active"])
            self.assertEqual(run.call_count,1)
        with patch.object(i.subprocess,"run",return_value=subprocess.CompletedProcess([],0,"active\n","warning")):
            with self.assertRaises(i.Refuse):
                i.command(["systemctl","is-active","pve-cluster.service"])

    def runner(self, **overrides):
        fields = {"LoadState": "loaded", "ActiveState": "inactive",
                  "UnitFileState": "disabled", "Job": "0", "DropInPaths": "", "FragmentPath": ""}
        fields.update(overrides)

        def run(argv):
            if argv[:2] == ["systemctl", "show"]:
                return "\n".join(f"{k}={v}" for k, v in fields.items())
            if argv[:2] == ["systemctl", "is-active"]:
                return "active\n"
            if argv[0] == "findmnt":
                return "fuse\n"
            self.fail(argv)
        return run

    def test_disabled_inactive_services(self):
        i.check_services(self.runner())

    def test_active_enabled_queued_or_overridden_units_refused(self):
        for overrides in ({"ActiveState": "active"}, {"UnitFileState": "enabled"},
                          {"Job": "123"}, {"DropInPaths": "/etc/custom.conf"},
                          {"FragmentPath": "/run/systemd/system/custom.service"},
                          {"LoadState": "masked"}):
            with self.subTest(overrides=overrides), self.assertRaises(i.Refuse):
                i.check_services(self.runner(**overrides))

    def test_incomplete_duplicate_and_malformed_unit_properties_refused(self):
        run = self.runner()
        for change in (lambda text: text + "\nJob=0",
                       lambda text: "\n".join(x for x in text.splitlines() if not x.startswith("Job=")),
                       lambda text: text + "\nmalformed"):
            with self.subTest(change=change), self.assertRaises(i.Refuse):
                i.check_services(lambda argv: change(run(argv)) if argv[:2] == ["systemctl", "show"]
                                 else run(argv))

    def test_runtime_readiness_invalidation_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p / "rescan-ready.json").write_text("old receipt")
            i.invalidate_runtime_ready(p)
            self.assertFalse((p / "rescan-ready.json").exists())
            i.invalidate_runtime_ready(p)

    def test_no_pmxcfs_refused(self):
        run = self.runner()
        with self.assertRaisesRegex(i.Refuse, "pmxcfs"):
            i.check_services(lambda argv: "ext4\n" if argv[0] == "findmnt" else run(argv))

    def test_runtime_markers_refused(self):
        class Guard:
            def boot_id(self):
                return "test-boot"

        class ACS:
            class Journal:
                def __init__(self, runtime, boot):
                    self.records = {"bridge": {}}

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            i.check_runtime(Guard(), ACS, p)
            (p / "rescan-recovery.json").touch()
            with self.assertRaisesRegex(i.Refuse, "PCI recovery"):
                i.check_runtime(Guard(), ACS, p)
            (p / "rescan-recovery.json").unlink()
            (p / "acs-state.json").touch()
            with self.assertRaisesRegex(i.Refuse, "restore ACS"):
                i.check_runtime(Guard(), ACS, p)

    def test_hook_and_identity_args_refused_for_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p / "1003.conf").touch()
            with patch.object(guard, "VM_CONFIGS", p):
                i.no_attached_hooks(guard, lambda argv: "memory: 4096\n")
                for text in ("hookscript: local:snippets/vm-guard.sh\n",
                             "args: -device x3130-upstream,id=usw0\n"):
                    with self.assertRaises(i.Refuse):
                        i.no_attached_hooks(guard, lambda argv: text)


if __name__ == "__main__":
    unittest.main()
