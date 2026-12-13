#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Reversible ACS control policy for dedicated, trusted GPU switch chains."""
import argparse
import contextlib
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import types

PCI = Path("/sys/bus/pci/devices")
STATE = Path("/run/proxmox-gpu-p2p")
CONF = Path("/etc/gpu-p2p.conf")
GUARD = Path("/usr/local/sbin/gpu-p2p-vm-guard.py")
PID_DIR = Path("/run/qemu-server")
BDF = re.compile(r"[0-9a-f]{4}:[0-9a-f]{2}:[01][0-9a-f]\.[0-7]")
ACS_ID = 0x000d
SV = 0x0001
REDIRECT = 0x001e
MASK = SV | REDIRECT


class Refuse(RuntimeError):
    pass


def require(ok, msg):
    if not ok:
        raise Refuse(msg)


def addresses(value):
    result = value.split()
    require(all(BDF.fullmatch(x) for x in result), "use full lowercase PCI BDFs")
    require(len(set(result)) == len(result), "duplicate PCI address")
    return set(result)


def slot(bdf):
    return bdf.split(".")[0]


def target(cap, ctrl):
    require(0 <= cap < 0xffff and 0 <= ctrl < 0xffff, "invalid ACS register")
    # Preserve the tested lab policy (001d -> 0001), but change only
    # advertised SV/TB/RR/CR/UF bits. Preserve EC, DT and all other bits.
    return (ctrl & ~(cap & REDIRECT)) | (cap & SV)


def read_at(fd, size, offset):
    data = os.pread(fd, size, offset)
    require(len(data) == size, f"short PCI config read at {offset:#x}")
    return int.from_bytes(data, "little")


def find_acs(fd):
    """Distinguish missing ACS from inaccessible or malformed config space."""
    offset, seen, acs = 0x100, set(), None
    while offset:
        require(0x100 <= offset <= 0xffc and offset % 4 == 0 and offset not in seen,
                f"invalid/cyclic extended capability pointer {offset:#x}")
        seen.add(offset)
        header = read_at(fd, 4, offset)
        if header == 0:
            require(offset == 0x100, "empty linked capability")
            break
        require(header != 0xffffffff and (header & 0xffff) not in (0, 0xffff)
                and (header >> 16) & 0xf, "invalid extended capability header")
        nxt = (header >> 20) & 0xfff
        if (header & 0xffff) == ACS_ID:
            require(acs is None and offset <= 0xff8 and
                    (not nxt or nxt >= offset + 8), "invalid/duplicate ACS capability")
            cap, ctrl = read_at(fd, 2, offset + 4), read_at(fd, 2, offset + 6)
            target(cap, ctrl)
            acs = (offset + 6, cap, ctrl)
        offset = nxt
    return acs


def safe_fd(path, flags, private=False):
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, 0o600)
    try:
        s = os.fstat(fd)
        require(stat.S_ISREG(s.st_mode) and s.st_uid == 0 and s.st_nlink == 1
                and not s.st_mode & 0o7022,
                f"{path}: expected root-owned regular file, not group/world writable")
        require(not private or not s.st_mode & 0o077, f"{path}: expected private file")
        return fd
    except BaseException:
        os.close(fd)
        raise


class Topology:
    def __init__(self, pci=PCI):
        self.pci, self.paths, self.classes = pci, {}, {}
        for p in pci.iterdir():
            require(BDF.fullmatch(p.name), f"unexpected PCI entry {p.name}")
            physical = p.resolve(strict=True)
            require(physical.name == p.name and physical.is_dir(), f"invalid PCI path {p}")
            cls = (p / "class").read_text().strip()
            require(re.fullmatch(r"0x[0-9a-fA-F]{6}", cls), f"invalid PCI class {p.name}")
            self.paths[p.name], self.classes[p.name] = physical, int(cls, 16)

    def bridge(self, bdf):
        return bdf in self.classes and self.classes[bdf] >> 8 == 0x0604

    def chain(self, bdf):
        require(bdf in self.paths and not self.bridge(bdf), f"missing/non-endpoint GPU {bdf}")
        chain = {p.name for p in self.paths[bdf].parents if BDF.fullmatch(p.name)}
        require(chain and all(self.bridge(x) and self.paths[x] in self.paths[bdf].parents
                              for x in chain), f"invalid upstream chain for {bdf}")
        return chain

    def endpoints(self, bdf):
        require(self.bridge(bdf), f"{bdf} is not a PCI-to-PCI bridge")
        return {k for k, p in self.paths.items()
                if self.paths[bdf] in p.parents and not self.bridge(k)}

    def dedicated(self, bdf, slots):
        endpoints = self.endpoints(bdf)
        require(endpoints, f"{bdf}: no downstream endpoints")
        foreign = {x for x in endpoints if slot(x) not in slots}
        require(not foreign, f"{bdf}: unrelated descendants: {', '.join(sorted(foreign))}")
        return endpoints

    def endpoint_kind(self, bdf, gpus):
        """Reject unrelated multifunction endpoints and unsupported partitions."""
        p = self.paths[bdf]
        vendor = (p / "vendor").read_text().strip().lower()
        require(vendor == "0x1002", f"{bdf}: only AMD GPU functions are supported")
        if bdf in gpus:
            require(self.classes[bdf] >> 16 in (0x03, 0x12),
                    f"{bdf}: registered function is not a GPU/accelerator")
        else:
            require(any(slot(bdf) == slot(g) for g in gpus)
                    and self.classes[bdf] >> 8 == 0x0403,
                    f"{bdf}: unexpected non-GPU function in affected slot/group")
        require(not (p / "boot_vga").exists() or (p / "boot_vga").read_text().strip() == "0",
                f"{bdf}: boot VGA device")
        require(not (p / "physfn").exists() and not (p / "physfn").is_symlink()
                and not list(p.glob("virtfn*")), f"{bdf}: SR-IOV function or active VFs")
        if (p / "sriov_numvfs").exists():
            require((p / "sriov_numvfs").read_text().strip() == "0", f"{bdf}: active VFs")

    def endpoint(self, bdf, gpus, chains):
        slots = {slot(g) for g in gpus}
        self.endpoint_kind(bdf, gpus)
        p = self.paths[bdf]
        try:
            driver = Path(os.readlink(p / "driver")).name
        except FileNotFoundError:
            driver = "unbound"
        require(driver == "vfio-pci", f"{bdf}: expected vfio-pci, found {driver}")
        group = (p / "iommu_group").resolve(strict=True)
        members = {x.name for x in (group / "devices").iterdir()}
        require(bdf in members, f"{bdf}: invalid IOMMU group")
        for m in members:
            require(m in self.paths, f"{bdf}: unknown group member {m}")
            if self.bridge(m):
                require(m in chains, f"{bdf}: unrelated bridge in IOMMU group: {m}")
                self.dedicated(m, slots)
            else:
                require(slot(m) in slots, f"{bdf}: unrelated group member {m}")
                self.endpoint_kind(m, gpus)

    def identity(self, bdf):
        p = self.paths[bdf]
        require(p == (self.pci / bdf).resolve(strict=True), f"{bdf}: PCI path changed")
        values = [(p / k).read_text().strip() for k in ("vendor", "device", "class")]
        require(all(re.fullmatch(r"0x[0-9a-fA-F]{4}", v) and v.lower() != "0xffff"
                    for v in values[:2]), f"{bdf}: invalid PCI ID")
        require(int(values[2], 16) == self.classes[bdf], f"{bdf}: class changed")
        s = (p / "config").stat()
        return [str(p), *values, s.st_dev, s.st_ino]


class BridgeIO:
    def __init__(self, topo, bdf, writable=False):
        self.topo, self.bdf = topo, bdf
        require(topo.bridge(bdf), f"{bdf}: refusing endpoint config access")
        self.identity = topo.identity(bdf)
        self.fd = safe_fd(topo.paths[bdf] / "config", os.O_RDWR if writable else os.O_RDONLY)
        try:
            s = os.fstat(self.fd)
            require([s.st_dev, s.st_ino] == self.identity[-2:], f"{bdf}: config file changed")
            require(read_at(self.fd, 1, 0x0e) & 0x7f == 1, f"{bdf}: not Type 1 bridge")
            self.acs = find_acs(self.fd)
        except BaseException:
            os.close(self.fd)
            raise

    def close(self):
        os.close(self.fd)

    def read(self):
        require(self.acs is not None, f"{self.bdf}: ACS capability absent")
        require(self.topo.identity(self.bdf) == self.identity, f"{self.bdf}: bridge changed")
        live = find_acs(self.fd)
        require(live is not None and live[:2] == self.acs[:2],
                f"{self.bdf}: ACS capability changed")
        return live[2]

    def write(self, before, after):
        require(self.read() == before, f"{self.bdf}: concurrent control change")
        require(not ((before ^ after) & ~(self.acs[1] & MASK)),
                f"{self.bdf}: unrelated ACS bits would change")
        if before != after:
            require(os.pwrite(self.fd, after.to_bytes(2, "little"), self.acs[0]) == 2,
                    f"{self.bdf}: short ACS write")
        require(self.read() == after, f"{self.bdf}: ACS readback mismatch")


def select_sets(owners, requested):
    require(requested <= set(owners), "requested GPU not in ownership registry")
    return {vm: {g for g, v in owners.items() if v == vm}
            for vm in sorted({owners[g] for g in requested})}


def plan(topo, data, sets, owners, discover=False):
    approved, result = {}, {}
    for vm in sorted(set(owners.values())):
        for b in addresses(data.get("ACS_BRIDGES_" + data["OWNER_" + vm], "")):
            require(b not in approved, f"{b}: bridge approved for multiple owners")
            approved[b] = vm
    for vm, gpus in sets.items():
        name = data["OWNER_" + vm]
        slots = {slot(g) for g in gpus}
        chains = set().union(*(topo.chain(g) for g in gpus))
        allow = {b for b, owner in approved.items() if owner == vm}
        if discover:
            print(f"{name} (VM {vm}): candidates, NOT authorization")
            for b in sorted(chains):
                ends = topo.endpoints(b)
                foreign = {x for x in ends if slot(x) not in slots}
                io = BridgeIO(topo, b)
                try:
                    info = "no ACS" if io.acs is None else f"cap={io.acs[1]:04x} ctrl={io.acs[2]:04x}"
                    print(f"  {b} {info} " +
                          ("FOREIGN " + ",".join(sorted(foreign)) if foreign else "dedicated") +
                          " endpoints=" + ",".join(sorted(ends)))
                finally:
                    io.close()
            continue
        require(allow, f"{name}: explicit ACS bridge allowlist required; use --discover")
        require(allow <= chains, f"{name}: approved bridge outside GPU chains")
        for b in sorted(allow):
            for x in sorted(topo.dedicated(b, slots)):
                topo.endpoint(x, gpus, chains)
            result[b] = vm
        for g in sorted(gpus):
            require(topo.chain(g) & allow, f"{g}: no approved upstream bridge")
            topo.endpoint(g, gpus, chains)
    return result


def verify_vm_claims(guard, slots, selected, config_dir=None, runner=None):
    """Refuse stale ownership and live claims from any other local PVE VM."""
    config_dir = guard.VM_CONFIGS if config_dir is None else config_dir
    runner = guard.run if runner is None else runner
    ids = {p.stem for p in config_dir.iterdir()
           if p.suffix == ".conf" and guard.VMID.fullmatch(p.stem)}
    require(set(selected) <= ids, "selected owner absent from local VM inventory")
    for vm in sorted(ids):
        current, pending = guard.vm_refs(vm, runner)
        guard.validate_claims(vm, current | pending, slots)
        guard.validate_claims(vm, guard.live_refs(vm, runner, guard.PID_DIR, guard.PROC), slots)


def stopped(vm):
    require(isinstance(vm, str) and re.fullmatch(r"[1-9][0-9]{2,8}", vm), "invalid VMID")
    r = subprocess.run(["/usr/sbin/qm", "status", vm], check=True, capture_output=True,
                       text=True, stdin=subprocess.DEVNULL, timeout=15,
                       env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"})
    require(not r.stderr and r.stdout.strip() == "status: stopped", f"VM {vm}: not confirmed stopped")
    pidfile = PID_DIR / (vm + ".pid")
    require(not pidfile.exists() and not pidfile.is_symlink(), f"VM {vm}: QEMU PID file exists")


def unique_json(items):
    result = {}
    for key, value in items:
        require(key not in result, "duplicate ACS journal JSON key")
        result[key] = value
    return result


class Journal:
    def __init__(self, directory, boot_id):
        self.directory, self.boot_id = directory, boot_id
        self.path = directory / "acs-state.json"
        try:
            fd = safe_fd(self.path, os.O_RDONLY, private=True)
        except FileNotFoundError:
            self.records = {}
        else:
            with os.fdopen(fd, "rb") as f:
                info = os.fstat(f.fileno())
                require(stat.S_IMODE(info.st_mode) == 0o600 and 0 < info.st_size <= 4 * 1024 * 1024,
                        "ACS journal must be a bounded private record")
                raw = f.read(4 * 1024 * 1024 + 1)
                final = os.fstat(f.fileno())
                require(len(raw) == info.st_size and
                        (info.st_size, info.st_mtime_ns, info.st_ctime_ns) ==
                        (final.st_size, final.st_mtime_ns, final.st_ctime_ns),
                        "ACS journal changed while reading")
                payload = json.loads(raw, object_pairs_hook=unique_json)
            require(isinstance(payload, dict) and set(payload) == {"version", "boot_id", "bridges"}
                    and type(payload["version"]) is int and payload["version"] == 1
                    and payload["boot_id"] == boot_id and isinstance(payload["bridges"], dict),
                    "invalid recovery journal or boot ID; stop for offline recovery")
            self.records = payload["bridges"]

    def save(self):
        fd, name = tempfile.mkstemp(prefix=".acs-", dir=self.directory)
        try:
            with os.fdopen(fd, "w") as f:
                json.dump({"version": 1, "boot_id": self.boot_id, "bridges": self.records},
                          f, indent=2, sort_keys=True)
                f.write("\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(name, self.path)
            dfd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        finally:
            if os.path.exists(name):
                os.unlink(name)


@contextlib.contextmanager
def locked_state(directory=STATE):
    directory.mkdir(mode=0o700, exist_ok=True)
    s = directory.lstat()
    require(stat.S_ISDIR(s.st_mode) and s.st_uid == 0 and not s.st_mode & 0o077,
            f"{directory}: expected root-owned private directory")
    fd = safe_fd(directory / "acs.lock", os.O_RDWR | os.O_CREAT, private=True)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def execute(ios, owners, journal, mode, check_stopped=stopped, recheck=None):
    recheck = (lambda: None) if recheck is None else recheck
    recheck()
    require(mode in ("apply", "restore", "check", "dry-run"), "invalid ACS operation")
    changes, baseline = [], dict(journal.records)
    for bdf, io in sorted(ios.items()):
        require(io.acs is not None, f"{bdf}: approved bridge has no ACS capability")
        offset, cap, _ = io.acs
        current = io.read()
        record = baseline.get(bdf)
        if bdf in baseline:
            require(isinstance(record, dict) and set(record) == {"identity", "offset", "cap", "owner", "original"}
                    and record.get("identity") == io.identity and
                    type(record.get("offset")) is int and type(record.get("cap")) is int and
                    record.get("offset") == offset and record.get("cap") == cap and
                    record.get("owner") == owners[bdf] and type(record.get("original")) is int
                    and 0 <= record["original"] < 0xffff,
                    f"{bdf}: baseline does not match current bridge/owner")
        mask = cap & MASK
        if record is not None:
            require((current & mask) in (record["original"] & mask,
                    target(cap, record["original"]) & mask),
                    f"{bdf}: unexpected managed-bit drift; manual review required")
        if mode == "restore":
            require(record is not None, f"{bdf}: no recorded original ACS state")
            desired = (current & ~mask) | (record["original"] & mask)
        else:
            desired = target(cap, current)
            if mode == "apply" and record is None:
                baseline[bdf] = {"identity": io.identity, "offset": offset, "cap": cap,
                                 "owner": owners[bdf], "original": current}
        print(f"{bdf}: {current:04x} -> {desired:04x} ({mode})")
        changes.append((io, current, desired))
    if mode == "check":
        recheck()
        require(all(before == after for _, before, after in changes), "ACS policy mismatch")
        return
    if mode == "dry-run":
        recheck()
        return
    def check_owners():
        recheck()
        for vm in sorted(set(owners.values())):
            check_stopped(vm)
    check_owners()
    if mode == "apply":
        journal.records = baseline
        journal.save()
    attempted = []
    try:
        for io, before, after in changes:
            check_owners()
            if before != after:
                attempted.append((io, before, after))
                io.write(before, after)
            else:
                require(io.read() == before, f"{io.bdf}: unexpected control change")
        for io, _, after in changes:
            require(io.read() == after, f"{io.bdf}: final readback mismatch")
        check_owners()
    except (Exception, KeyboardInterrupt) as exc:
        failures = []
        for io, before, after in reversed(attempted):
            try:
                # A late active owner is not permission to write more ACS
                # bits. Retain the baseline for offline review instead.
                check_owners()
                current = io.read()
                mask = io.acs[1] & MASK
                # Preserve unrelated bits; a third-party change to the managed
                # bits is not silently overwritten. Partial writes are covered.
                require(not ((current ^ before) & mask & ~(before ^ after)),
                        f"{io.bdf}: unexpected drift during rollback")
                io.write(current, (current & ~mask) | (before & mask))
            except (Exception, KeyboardInterrupt) as error:
                failures.append(f"{io.bdf}: {error}")
                # Stop subsequent rollback writes on uncertain ownership or
                # a failed register operation; retain the complete journal.
                break
        if failures:
            raise Refuse(f"ACS failed: {exc}; rollback incomplete: {'; '.join(failures)}; "
                         "keep VMs stopped, retain journal") from exc
        raise Refuse(f"ACS failed: {exc}; attempted changes rolled back") from exc
    if mode == "restore":
        recheck()
        for bdf in ios:
            del journal.records[bdf]
        journal.save()
    print(f"ACS {mode}: verified {len(changes)} bridge(s)")


def load_guard():
    fd = safe_fd(GUARD, os.O_RDONLY)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        require(0 < info.st_size <= 4 * 1024 * 1024, "invalid installed VM guard size")
        raw = stream.read(4 * 1024 * 1024 + 1)
        final = os.fstat(stream.fileno())
        require(len(raw) == info.st_size and
                (info.st_size, info.st_mtime_ns, info.st_ctime_ns) ==
                (final.st_size, final.st_mtime_ns, final.st_ctime_ns),
                "installed VM guard changed while reading")
    module = types.ModuleType("gpu_p2p_guard")
    module.__file__ = str(GUARD)
    exec(compile(raw, str(GUARD), "exec"), module.__dict__)
    return module


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    scope = p.add_mutually_exclusive_group(required=True)
    scope.add_argument("--from-conf", action="store_true")
    scope.add_argument("--gpus", help="comma-separated BDFs select their entire owner sets")
    op = p.add_mutually_exclusive_group()
    for name in ("discover", "dry-run", "check", "restore"):
        op.add_argument("--" + name, action="store_true")
    p.add_argument("--verbose", action="store_true", help="compatibility; plans always printed")
    p.add_argument("--expected-config-sha256", help="require the canonical configuration snapshot observed by the caller")
    args = p.parse_args(argv)
    require(os.geteuid() == 0, "ACS manager requires root")
    require(args.expected_config_sha256 is None or re.fullmatch(r"[0-9a-f]{64}", args.expected_config_sha256),
            "invalid expected configuration SHA-256")
    # Serialize the configuration snapshot with installer and recovery.
    # The caller must still exclude external VM starts and configuration edits.
    with locked_state():
        return scoped_request(args)


def scoped_request(args):
    guard = load_guard()
    def read_config():
        return guard.read_config_fd(safe_fd(CONF, os.O_RDONLY))
    data = read_config()
    require(args.expected_config_sha256 is None or guard.config_digest(data) == args.expected_config_sha256,
            "configuration differs from caller snapshot")
    boot = guard.boot_id()
    owners, slots, pattern = guard.validate_config(data)
    requested = set(owners) if args.from_conf else addresses(args.gpus.replace(",", " "))
    sets = select_sets(owners, requested)
    mode = "restore" if args.restore else "check" if args.check else "dry-run" if args.dry_run else "apply"
    def recheck():
        require(read_config() == data and guard.boot_id() == boot,
                "configuration or boot changed during ACS operation; retain journal")
        if not args.discover and mode in ("apply", "check", "restore"):
            guard.require_no_rescan_failure(STATE)
        if sets and not args.discover and mode in ("apply", "check"):
            guard.require_rescan_ready(data, PCI, STATE)

    if not sets:
        require(args.from_conf and not owners and mode == "apply" and not args.discover,
                "no configured GPU set selected; nothing to qualify or restore")
        # An empty config is inert, not permission to forget a prior mutation.
        guard.require_no_rescan_failure(STATE)
        require(not Journal(STATE, boot).records,
                "empty registry with outstanding ACS journal; restore using the original config")
        recheck()
        print("ACS: unconfigured; no PCI changes")
        return
    if not args.discover and mode in ("apply", "check"):
        require(guard.enabled(data), "P2P_ENABLED=YES required for ACS application/check")
        require(data.get("ACS_TRUSTED_SINGLE_OWNER") == "YES",
                "explicit acceptance of ACS isolation risk required")
    if not args.discover and mode in ("apply", "check", "restore"):
        guard.require_no_rescan_failure(STATE)
    if not args.discover and mode in ("apply", "check"):
        guard.require_rescan_ready(data, PCI, STATE)
    recheck()
    topo = Topology()
    for gpu in set().union(*sets.values()):
        require(gpu in topo.paths, f"configured GPU {gpu} absent")
        path = topo.paths[gpu]
        ids = ":".join((path / x).read_text().strip()[2:] for x in ("vendor", "device"))
        require(pattern.fullmatch(ids), f"{gpu}: GPU ID mismatch")
    approved = plan(topo, data, sets, owners, discover=args.discover)
    if args.discover:
        recheck()
        return
    journal = Journal(STATE, boot)
    require(all(isinstance(rec, dict) and rec.get("owner") in set(owners.values())
                for rec in journal.records.values()),
            "ACS journal contains an owner absent from the registry; restore original config")
    require({b for b, rec in journal.records.items() if rec.get("owner") in sets}
            <= set(approved), "recorded bridge no longer approved; stop for recovery")
    if mode in ("apply", "restore"):
        verify_vm_claims(guard, slots, sets)
    with contextlib.ExitStack() as stack:
        ios = {}
        for b in sorted(approved):
            io = BridgeIO(topo, b, writable=mode in ("apply", "restore"))
            stack.callback(io.close)
            ios[b] = io
        execute(ios, approved, journal, mode, recheck=recheck)


if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt) as exc:
        print(f"gpu-p2p-acs: REFUSE: {exc}", file=sys.stderr)
        sys.exit(1)
