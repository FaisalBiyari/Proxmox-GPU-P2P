#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Install/rollback host files only, in an explicitly quiesced PVE maintenance window.

No VM edits, PCI writes, service activation, driver changes or ROM installation.
Persistent snapshots and a fail-closed pending marker survive interruption/reboot.
"""
import argparse
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import types
import uuid

SOURCE = Path(__file__).resolve().parents[1]
STATE = Path("/var/lib/proxmox-gpu-p2p/installer")
RUNTIME = Path("/run/proxmox-gpu-p2p")
HOST_LOCK = Path("/run/lock/proxmox-gpu-p2p.guard.lock")
COMMAND_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}
CONF = "/etc/gpu-p2p.conf"
LIMIT = 4 * 1024 * 1024
FILES = {
    "/usr/local/sbin/gpu-p2p-vm-guard.py": ("hooks/vm-guard.py", 0o755),
    "/usr/local/sbin/acs-clear.sh": ("scripts/acs-clear.sh", 0o755),
    "/usr/local/sbin/gpu-p2p-acs.py": ("scripts/gpu-p2p-acs.py", 0o755),
    "/usr/local/sbin/gpu-p2p-acs-clear.sh": ("scripts/gpu-p2p-acs-clear.sh", 0o755),
    "/usr/local/sbin/gpu-p2p-bars-rescan.py": ("scripts/gpu-p2p-bars-rescan.py", 0o755),
    "/usr/local/sbin/gpu-p2p-bars-rescan.sh": ("scripts/gpu-p2p-bars-rescan.sh", 0o755),
    "/usr/local/sbin/gen-vm-args.py": ("scripts/gen-vm-args.py", 0o755),
    "/usr/local/sbin/compile-rom-profile.py": ("scripts/compile-rom-profile.py", 0o755),
    "/var/lib/vz/snippets/vm-guard.sh": ("hooks/vm-guard.sh", 0o755),
    "/etc/systemd/system/gpu-p2p-acs-clear.service": ("systemd/gpu-p2p-acs-clear.service", 0o644),
    "/etc/systemd/system/gpu-p2p-bars-rescan.service": ("systemd/gpu-p2p-bars-rescan.service", 0o644),
    CONF: ("etc/gpu-p2p.conf", 0o600),
}
UNITS = ("gpu-p2p-acs-clear.service", "gpu-p2p-bars-rescan.service")
TXID = re.compile(r"[0-9a-f]{32}")


class Refuse(RuntimeError):
    pass


def require(ok, reason):
    if not ok:
        raise Refuse(reason)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def exists(path):
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False


def safe_dir(path, create=False, private=False, sticky_lock=False):
    # Do not resolve away symlinks: every component must be a real,
    # root-owned directory with no group/other write permissions.
    require(path.is_absolute() and ".." not in path.parts, "canonical absolute directory required")
    for p in reversed([path, *path.parents]):
        if create and not exists(p):
            p.mkdir(mode=0o700 if p == path and private else 0o755)
            syncdir(p.parent)
        s = p.lstat()
        require(stat.S_ISDIR(s.st_mode) and s.st_uid == 0 and
                (not s.st_mode & 0o022 or (sticky_lock and p == Path("/run/lock")
                                          and s.st_mode & stat.S_ISVTX)),
                f"unsafe directory: {p}")
    if private:
        require(not path.stat().st_mode & 0o077, f"private directory required: {path}")


def read(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as f:
        s = os.fstat(f.fileno())
        require(stat.S_ISREG(s.st_mode) and s.st_uid == s.st_gid == 0
                and s.st_nlink == 1 and not s.st_mode & 0o7022
                and 0 <= s.st_size <= LIMIT, f"unsafe regular file: {path}")
        raw = f.read(LIMIT + 1)
        end = os.fstat(f.fileno())
        def snapshot(info):
            return (info.st_dev, info.st_ino, info.st_uid, info.st_gid, info.st_mode,
                    info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        require(len(raw) == s.st_size and snapshot(s) == snapshot(end),
                f"file changed while reading: {path}")
        return raw, stat.S_IMODE(s.st_mode)


def syncdir(path):
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write(path, raw, mode):
    safe_dir(path.parent)
    fd, temp = tempfile.mkstemp(prefix=".p2p-install-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            os.fchown(f.fileno(), 0, 0)
            os.fchmod(f.fileno(), mode)
            require(f.write(raw) == len(raw), f"short write: {path}")
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
        syncdir(path.parent)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def encode(value):
    return (json.dumps(value, sort_keys=True, indent=2) + "\n").encode()


def unique_json(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f"duplicate installer metadata key: {key}")
        result[key] = value
    return result


def load_json(path):
    raw, mode = read(path)
    require(mode == 0o600, f"private metadata required: {path}")
    return json.loads(raw, object_pairs_hook=unique_json)


def identity(path):
    if not exists(path):
        return None
    raw, mode = read(path)
    return {"sha256": sha(raw), "mode": mode}


def remove(path):
    path.unlink()
    syncdir(path.parent)


def command(argv):
    allowed = {"systemctl": "/usr/bin/systemctl", "findmnt": "/usr/bin/findmnt",
               "/usr/sbin/qm": "/usr/sbin/qm"}
    require(argv and argv[0] in allowed, "unexpected privileged installer command")
    result = subprocess.run([allowed[argv[0]], *argv[1:]], check=True,
                            capture_output=True, text=True, stdin=subprocess.DEVNULL,
                            timeout=60, env=COMMAND_ENV)
    require(not result.stderr and len(result.stdout) <= LIMIT,
            "unexpected or oversized installer command output; review offline")
    return result.stdout


def snapshot_sources():
    """One validated source snapshot for both execution and installation."""
    safe_dir(SOURCE)
    data = {}
    for name, (relative, _) in FILES.items():
        path = SOURCE / relative
        safe_dir(path.parent)
        raw, _ = read(path)
        require(0 < len(raw) <= LIMIT, f"missing/oversized source: {relative}")
        data[name] = raw
    return data


def load_module(name, destination, sources):
    relative, _ = FILES[destination]
    path = SOURCE / relative
    raw = sources[destination]
    require(isinstance(raw, bytes) and 0 < len(raw) <= LIMIT and relative.endswith(".py"),
            "invalid captured companion")
    mod = types.ModuleType(name)
    mod.__file__ = str(path)
    exec(compile(raw, str(path), "exec"), mod.__dict__)
    return mod


def check_source_snapshot(sources):
    require(snapshot_sources() == sources,
            "reviewed installer source changed; stop and retain any pending transaction")


def source_syntax(sources):
    require(set(sources) == set(FILES), "incomplete source inventory")
    for name, (relative, _) in FILES.items():
        raw = sources[name]
        require(isinstance(raw, bytes) and 0 < len(raw) <= LIMIT, f"invalid source: {relative}")
        if relative.endswith(".py"):
            compile(raw, relative, "exec")
        elif relative.endswith(".sh"):
            # Check exactly the bytes staged for install. Do not reopen the
            # pathname or inherit BASH_ENV, ENV, loader or Python overrides.
            result = subprocess.run(["/bin/bash", "--noprofile", "--norc", "-n", "-s"],
                                    input=raw, capture_output=True, check=True,
                                    timeout=30, env=COMMAND_ENV)
            require(not result.stderr and not result.stdout, f"shell syntax diagnostics: {relative}")


@contextlib.contextmanager
def locked(path):
    # Debian/PVE commonly uses a root-owned sticky /run/lock (1777).
    # Only that exact directory is exempted; the file still must be private.
    safe_dir(path.parent, sticky_lock=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, 0o600)
    try:
        s = os.fstat(fd)
        require(stat.S_ISREG(s.st_mode) and s.st_uid == 0 and s.st_nlink == 1
                and not s.st_mode & 0o7077, f"unsafe lock {path}")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def check_services(runner=command):
    for unit in UNITS:
        output = runner(["systemctl", "show", unit, "--all", "--property=LoadState,ActiveState,UnitFileState,Job,FragmentPath,DropInPaths"])
        fields = {}
        for line in output.splitlines():
            key, sep, value = line.partition("=")
            require(sep and key not in fields, f"{unit}: ambiguous systemd property output")
            fields[key] = value
        require(set(fields) == {"LoadState", "ActiveState", "UnitFileState", "Job",
                                "FragmentPath", "DropInPaths"},
                f"{unit}: incomplete or unexpected systemd property output")
        require(fields.get("LoadState") in ("loaded", "not-found")
                and fields.get("ActiveState") in ("inactive", "failed")
                and fields.get("UnitFileState") in ("", "disabled", "static")
                and fields.get("Job", "") in ("", "0")
                and not fields.get("DropInPaths", "")
                and fields.get("FragmentPath", "") in ("", f"/etc/systemd/system/{unit}"),
                f"{unit}: disable and stop service, clear queued jobs and review unit overrides before maintenance")
    # Explicitly require a functioning PVE config filesystem, not an empty
    # directory left behind by a failed cluster service.
    require(runner(["systemctl", "is-active", "pve-cluster.service"]).strip() == "active",
            "pve-cluster must be active")
    require(runner(["findmnt", "-n", "-o", "FSTYPE", "-T", "/etc/pve"]).strip() == "fuse",
            "/etc/pve is not the expected pmxcfs FUSE mount")


def check_runtime(guard, acs, runtime=RUNTIME):
    require(not exists(runtime / "rescan-recovery.json"),
            "unresolved PCI recovery marker; recover offline before installation")
    if exists(runtime / "acs-state.json"):
        require(not acs.Journal(runtime, guard.boot_id()).records,
                "restore ACS with the original installed tools/config before installation or rollback")


def invalidate_runtime_ready(runtime=RUNTIME):
    """Do not carry a pre-upgrade qualification receipt into new tooling."""
    if exists(runtime / "rescan-ready.json"):
        remove(runtime / "rescan-ready.json")


class Store:
    """Pure file transaction engine; root prefix injectable only in offline tests."""
    def __init__(self, root, state, files=FILES):
        self.root, self.state, self.files = root, state, files
        self.pending = state / "pending.json"
        self.current = state / "current.json"

    def dest(self, name):
        require(name in self.files, "unknown transaction destination")
        return self.root / name.lstrip("/")

    def token(self):
        if not exists(self.current):
            return None
        value = load_json(self.current)
        require(isinstance(value, dict) and set(value) == {"id"} and isinstance(value["id"], str)
                and TXID.fullmatch(value["id"]), "invalid current transaction")
        return value["id"]

    def tx(self, token):
        require(isinstance(token, str) and TXID.fullmatch(token), "invalid transaction ID")
        directory = self.state / token
        safe_dir(directory, private=True)
        m = load_json(directory / "manifest.json")
        require(isinstance(m, dict) and set(m) == {"id", "previous", "entries"} and m["id"] == token
                and (m["previous"] is None or isinstance(m["previous"], str)
                     and TXID.fullmatch(m["previous"]) and m["previous"] != token)
                and isinstance(m["entries"], list), "invalid transaction manifest")
        names = set()
        for i, entry in enumerate(m["entries"]):
            require(isinstance(entry, dict) and set(entry) == {"path", "before", "after", "index"}
                    and entry["path"] in self.files and entry["path"] not in names
                    and type(entry["index"]) is int and entry["index"] == i,
                    "invalid transaction entry")
            names.add(entry["path"])
            for phase in ("before", "after"):
                expected = entry[phase]
                if expected is None:
                    continue
                require(isinstance(expected, dict) and set(expected) == {"sha256", "mode"}
                        and re.fullmatch(r"[0-9a-f]{64}", expected["sha256"])
                        and type(expected["mode"]) is int and 0 <= expected["mode"] <= 0o777
                        and not expected["mode"] & 0o022, "invalid snapshot metadata")
                raw, mode = read(directory / f"{i}.{phase}")
                require(mode == 0o600 and sha(raw) == expected["sha256"],
                        "snapshot integrity mismatch")
        require(names == set(self.files), "incomplete file inventory")
        require(all(e["after"] is not None for e in m["entries"]), "missing install snapshot")
        for e in m["entries"]:
            if e["path"] == CONF and e["before"] is not None:
                require(e["after"] == e["before"], "configuration snapshot must be preserved")
            else:
                require(e["after"]["mode"] == self.files[e["path"]][1],
                        f"unexpected installed mode: {e['path']}")
        return directory, m

    def check_predecessor(self, m):
        previous = m["previous"]
        if previous is None:
            return
        _, prior = self.tx(previous)
        require(prior["previous"] != m["id"], "cyclic transaction lineage")
        expected = {e["path"]: e["after"] for e in prior["entries"] if e["path"] != CONF}
        observed = {e["path"]: e["before"] for e in m["entries"] if e["path"] != CONF}
        require(observed == expected, "transaction predecessor does not match before snapshots")

    def stage(self, sources, adopt=False):
        require(set(sources) == set(self.files) and
                all(isinstance(v, bytes) and 0 < len(v) <= LIMIT for v in sources.values()),
                "invalid or incomplete install source snapshot")
        require(not exists(self.pending), "pending transaction; use recover")
        previous = self.token()
        if previous:
            _, prior = self.tx(previous)
            # Config is administrator-managed, not covered by upgrade drift.
            for e in prior["entries"]:
                if e["path"] != CONF:
                    safe_dir(self.dest(e["path"]).parent)
                    require(identity(self.dest(e["path"])) == e["after"],
                            f"installed file drift: {e['path']}")
        token = uuid.uuid4().hex
        directory = self.state / token
        directory.mkdir(mode=0o700)
        entries = []
        for i, (name, (_, mode)) in enumerate(self.files.items()):
            dest = self.dest(name)
            safe_dir(dest.parent, create=True)
            before = identity(dest)
            if previous is None and name != CONF and before is not None:
                require(adopt or before == {"sha256": sha(sources[name]), "mode": mode},
                        f"existing untracked file {name}; review and use --adopt-existing to back it up")
            raw = None
            if before is not None:
                raw, actual_mode = read(dest)
                require({"sha256": sha(raw), "mode": actual_mode} == before,
                        "file changed during snapshot")
                write(directory / f"{i}.before", raw, 0o600)
            # Preserve existing configuration byte-for-byte and mode-for-mode.
            if name == CONF and before is not None:
                after = before
            else:
                raw = sources[name]
                after = {"sha256": sha(raw), "mode": mode}
            write(directory / f"{i}.after", raw, 0o600)
            entries.append({"path": name, "before": before, "after": after, "index": i})
        write(directory / "manifest.json", encode({"id": token, "previous": previous,
                                                    "entries": entries}), 0o600)
        syncdir(directory)
        syncdir(self.state)
        return token

    def begin(self, token, action):
        require(action in ("install", "rollback"), "unknown transaction action")
        require(not exists(self.pending), "pending transaction; use recover")
        directory, m = self.tx(token)
        self.check_predecessor(m)
        phase = "before" if action == "install" else "after"
        require(self.token() == (m["previous"] if action == "install" else token),
                "transaction head changed")
        for e in m["entries"]:
            # Rollback never deletes or overwrites administrator configuration.
            if action == "rollback" and e["path"] == CONF:
                continue
            safe_dir(self.dest(e["path"]).parent)
            require(identity(self.dest(e["path"])) == e[phase], f"file drift: {e['path']}")
        write(self.pending, encode({"id": token, "action": action}), 0o600)

    def finish(self, token, phase, reload_units, recheck=None):
        recheck = (lambda: None) if recheck is None else recheck
        directory, m = self.tx(token)
        self.check_predecessor(m)
        marker = load_json(self.pending)
        require(isinstance(marker, dict) and set(marker) == {"id", "action"} and marker.get("id") == token and marker.get("action") in ("install", "rollback"),
                "invalid pending transaction")
        require(phase in ("before", "after") and (phase == "before" or marker["action"] == "install"),
                "invalid recovery direction")
        initial_head = self.token()
        require(initial_head in (token, m["previous"]), "transaction head changed")
        def check_boundary(expected_head):
            recheck()
            require(load_json(self.pending) == marker,
                    "transaction marker changed; preserve pending evidence")
            require(self.token() == expected_head,
                    "transaction head changed during operation; preserve pending marker")

        # Preflight all files before changing any of them.
        check_boundary(initial_head)
        for e in m["entries"]:
            safe_dir(self.dest(e["path"]).parent)
            if e["path"] == CONF and phase == "before":
                continue
            require(identity(self.dest(e["path"])) in (e["before"], e["after"]),
                    f"unexpected file drift: {e['path']}; preserve pending marker")
        for e in m["entries"]:
            name, expected = e["path"], e[phase]
            if name == CONF and phase == "before":
                continue
            check_boundary(initial_head)
            dest = self.dest(name)
            safe_dir(dest.parent)
            observed = identity(dest)
            require(observed in (e["before"], e["after"]),
                    f"unexpected file drift before write: {name}; preserve pending marker")
            if observed == expected:
                continue
            if expected is None:
                remove(dest)
            else:
                raw, snapshot_mode = read(directory / f"{e['index']}.{phase}")
                require(snapshot_mode == 0o600 and sha(raw) == expected["sha256"],
                        f"snapshot changed before write: {name}")
                write(dest, raw, expected["mode"])
            require(identity(dest) == expected, f"post-write verification failed: {name}")
        check_boundary(initial_head)
        reload_units()
        check_boundary(initial_head)
        # A successful reload or individual write is not a transaction
        # receipt. Recheck every intended destination, including files
        # written earlier, and the snapshot/marker before committing head.
        def verify_final():
            for e in m["entries"]:
                if e["path"] == CONF and phase == "before":
                    continue
                dest = self.dest(e["path"])
                safe_dir(dest.parent)
                require(identity(dest) == e[phase],
                        f"final transaction verification failed: {e['path']}")
            _, actual = self.tx(token)
            self.check_predecessor(actual)
            require(actual == m and load_json(self.pending) == marker,
                    "transaction metadata changed; preserve pending marker")

        verify_final()
        require(self.token() == initial_head, "transaction head changed during operation")
        new = token if phase == "after" else m["previous"]
        if new is None:
            if exists(self.current):
                remove(self.current)
        else:
            write(self.current, encode({"id": new}), 0o600)
        require(self.token() == new, "transaction head verification failed")
        check_boundary(new)
        verify_final()
        # An unlink can succeed and the subsequent directory fsync fail.
        # Restore the interlock on such a failure rather than reporting a
        # clean transaction. A permanently failing filesystem still needs
        # offline administrator intervention.
        try:
            remove(self.pending)
        except (Exception, KeyboardInterrupt):
            if not exists(self.pending):
                try:
                    write(self.pending, encode(marker), 0o600)
                except (Exception, KeyboardInterrupt) as exc:
                    raise Refuse("could not restore pending transaction marker; keep host offline") from exc
            raise
        return new


def no_attached_hooks(guard, runner=command):
    # Do not leave a raw identity-ROM VM configuration behind when its
    # guard/tools are removed. The administrator restores VM config first.
    for path in guard.VM_CONFIGS.glob("*.conf"):
        vmid = path.stem
        if guard.VMID.fullmatch(vmid):
            for tail in ([], ["--current", "1"]):
                text = runner([guard.QM, "config", vmid, *tail])
                require(not any("vm-guard.sh" in line for line in text.splitlines()
                                if line.startswith("hookscript:")),
                        f"VM {vmid}: detach project hook explicitly before rollback/recovery")
                require(not any(any(tag in line for tag in ("seabios-p2p", "x3130-upstream",
                                "xio3130-downstream", "proxmox-gpu-p2p"))
                                for line in text.splitlines() if line.startswith("args:")),
                        f"VM {vmid}: restore ordinary VM arguments before rollback/recovery")


def maintenance(guard, recovery, acs):
    check_services()
    recovery.all_vms_stopped(guard)
    check_runtime(guard, acs)
    # Explicit maintenance only. No implicit changes to automatic starts,
    # HA, scheduled jobs or external QEMU; operator must exclude them.


def validate_template(guard, sources):
    template = guard.read_config(sources[CONF].decode("utf-8"))
    owners, _, _ = guard.validate_config(template)
    require(not owners and all(template.get(k) == "NO" for k in
            ("P2P_ENABLED", "ACS_TRUSTED_SINGLE_OWNER", "BAR_RESCAN_ENABLED")),
            "installer template must be inert")


def validate_staged_config(store, token, guard):
    # Validate the actual preserved/new config captured by the transaction,
    # rather than a separate live read which may differ before staging.
    directory, manifest = store.tx(token)
    entry = next(e for e in manifest["entries"] if e["path"] == CONF)
    raw, mode = read(directory / f"{entry['index']}.after")
    require(mode == 0o600 and sha(raw) == entry["after"]["sha256"],
            "staged configuration changed before validation")
    guard.validate_config(guard.read_config(raw.decode("utf-8")))


def main():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("action", choices=("status", "install", "rollback", "recover"))
    p.add_argument("--adopt-existing", action="store_true",
                   help="first install only: explicitly adopt and snapshot existing host files")
    p.add_argument("--maintenance", action="store_true",
                   help="confirm all VMs/workloads stopped, autostart/HA and competing operations excluded")
    args = p.parse_args()
    require(os.geteuid() == 0, "root required")
    require(not args.adopt_existing or args.action == "install", "--adopt-existing requires install")
    if args.action == "status" and not exists(STATE):
        print("No installer history")
        return
    safe_dir(STATE, create=args.action != "status", private=True)
    store = Store(Path("/"), STATE)
    if args.action == "status":
        print(json.dumps({"current": store.token(),
                          "pending": load_json(store.pending) if exists(store.pending) else None}))
        return
    require(args.maintenance, "explicit --maintenance confirmation required")
    safe_dir(RUNTIME, create=True, private=True)
    # No privileged companion execution before both maintenance locks.
    # The fixed paths must agree with the captured companions.
    with locked(HOST_LOCK), locked(RUNTIME / "acs.lock"):
        sources = snapshot_sources()
        source_syntax(sources)
        guard = load_module("installer_guard", "/usr/local/sbin/gpu-p2p-vm-guard.py", sources)
        acs = load_module("installer_acs", "/usr/local/sbin/gpu-p2p-acs.py", sources)
        recovery = load_module("installer_recovery", "/usr/local/sbin/gpu-p2p-bars-rescan.py", sources)
        require(guard.LOCK == HOST_LOCK and acs.STATE == recovery.STATE == RUNTIME,
                "companion lock/runtime paths differ from installer")
        check_source_snapshot(sources)
        maintenance(guard, recovery, acs)
        if args.action == "recover":
            marker = load_json(store.pending)
            require(set(marker) == {"id", "action"} and marker["action"] in ("install", "rollback"),
                    "invalid pending transaction")
            token, phase = marker["id"], "before"
        elif args.action == "install":
            require(not exists(store.pending), "pending transaction; recover first")
            require(not args.adopt_existing or store.token() is None,
                    "--adopt-existing is only valid before the first tracked installation")
            validate_template(guard, sources)
            token = store.stage(sources, adopt=args.adopt_existing)
            validate_staged_config(store, token, guard)
            check_source_snapshot(sources)
            maintenance(guard, recovery, acs)
            store.begin(token, "install")
            phase = "after"
        else:
            token = store.token()
            require(token is not None, "no installed transaction to roll back")
            no_attached_hooks(guard)
            store.begin(token, "rollback")
            phase = "before"
        # Recovering an interrupted install may also remove or restore hooks;
        # refuse while they remain attached. Do not change VM config here.
        if args.action == "recover":
            no_attached_hooks(guard)
        # New or restored tooling must not inherit an earlier recovery
        # receipt. Pending already exists, so a failed invalidation blocks
        # cooperating VM starts and recovery.
        invalidate_runtime_ready()
        def recheck_maintenance():
            check_source_snapshot(sources)
            maintenance(guard, recovery, acs)
            if phase == "before":
                no_attached_hooks(guard)
        def reload_units():
            command(["systemctl", "daemon-reload"])
        new = store.finish(token, phase, reload_units, recheck=recheck_maintenance)
        print(f"Host file transaction complete: {token}; installed head={new}")
        print("Configuration retained; no hooks attached, services enabled or PCI changes performed.")


if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt) as exc:
        print(f"gpu-p2p-install: REFUSE: {exc}", file=sys.stderr)
        sys.exit(1)
