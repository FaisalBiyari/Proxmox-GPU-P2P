#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Opt-in recovery of unassigned GPU BARs by one scoped PCI remove/rescan."""
import argparse
import contextlib
import json
import os
from pathlib import Path
import re
import sys
import stat
import types
import tempfile
import time

PCI = Path("/sys/bus/pci/devices")
BUS = Path("/sys/class/pci_bus")
STATE = Path("/run/proxmox-gpu-p2p")
CONF = Path("/etc/gpu-p2p.conf")
GUARD = Path("/usr/local/sbin/gpu-p2p-vm-guard.py")
ACS = Path("/usr/local/sbin/gpu-p2p-acs.py")
PENDING = "rescan-recovery.json"
READY = "rescan-ready.json"
MAX_PENDING = 16 * 1024 * 1024
BDF = re.compile(r"[0-9a-f]{4}:[0-9a-f]{2}:[01][0-9a-f]\.[0-7]")


class Refuse(RuntimeError):
    pass


def require(ok, msg):
    if not ok:
        raise Refuse(msg)


def addresses(value):
    items = value.split()
    require(all(BDF.fullmatch(x) for x in items) and len(set(items)) == len(items),
            "expected unique full lowercase PCI BDFs")
    return set(items)


def slot(bdf):
    return bdf.split(".")[0]


def size_bytes(value):
    m = re.fullmatch(r"([1-9][0-9]*)([KMGTP])", value)
    require(m is not None, "BAR0_SIZE_STR must be a positive binary size, e.g. 32G")
    size = int(m[1]) << (10 * ("KMGTP".index(m[2]) + 1))
    require(size < 2**64 and size & (size - 1) == 0, "BAR0 size must be a power of two")
    return size


def expected_map(value, gpus, size):
    result = {}
    for entry in value.split():
        bdf, sep, addr = entry.partition("=")
        require(sep and BDF.fullmatch(bdf) and re.fullmatch(r"0x[0-9a-fA-F]{1,16}", addr),
                "expected BDF=0xBAR0 entries")
        require(bdf not in result, f"duplicate expected BAR0 for {bdf}")
        base = int(addr, 16)
        require(base > 0 and base % size == 0 and base + size <= 2**64,
                f"{bdf}: invalid or unaligned expected BAR0")
        result[bdf] = base
    require(set(result) == gpus, "expected BAR0 map must cover exactly the owner GPUs")
    ordered = sorted(result.values())
    require(all(a + size <= b for a, b in zip(ordered, ordered[1:])), "overlapping expected BARs")
    return result


def targets(data, owners):
    require(data.get("BAR_RESCAN_ENABLED", "NO") in ("YES", "NO"), "invalid BAR_RESCAN_ENABLED")
    if data.get("BAR_RESCAN_ENABLED") != "YES":
        return []
    size = size_bytes(data.get("BAR0_SIZE_STR", ""))
    result, all_members, all_ranges = [], set(), []
    for vm in sorted(set(owners.values())):
        name = data["OWNER_" + vm]
        port = data.get("BAR_RESCAN_PORT_" + name, "")
        devices = data.get("BAR_RESCAN_DEVICES_" + name, "")
        expected = data.get("BAR_RESCAN_EXPECTED_" + name, "")
        if not (port or devices or expected):
            continue
        require(BDF.fullmatch(port) is not None, f"{name}: explicit bridge BDF required")
        gpus = {g for g, owner in owners.items() if owner == vm}
        members = addresses(devices)
        require(port in members and gpus <= members, f"{name}: manifest must include bridge and all GPUs")
        require(not members & all_members, "rescan manifests overlap")
        all_members |= members
        mapping = expected_map(expected, gpus, size)
        all_ranges.extend(mapping.values())
        result.append((vm, port, members, mapping, size))
    require(result, "rescan enabled but no complete per-owner target configured")
    ordered = sorted(all_ranges)
    require(all(a + size <= b for a, b in zip(ordered, ordered[1:])), "BAR maps overlap across targets")
    for key, value in data.items():
        for prefix in ("BAR_RESCAN_PORT_", "BAR_RESCAN_DEVICES_", "BAR_RESCAN_EXPECTED_"):
            if key.startswith(prefix) and value:
                require(key[len(prefix):] in {data["OWNER_" + v] for v in owners.values()},
                        f"{key}: unknown owner set")
    return result


def bar_state(path, expected, size):
    fields = (path / "resource").read_text().splitlines()[0].split()
    require(len(fields) == 3, f"{path.name}: malformed BAR0 resource")
    lo, hi, flags = (int(x, 16) for x in fields)
    require(0 <= lo <= hi < 2**64 and 0 <= flags < 2**64, f"{path.name}: invalid BAR0")
    pref64 = flags & 0x1f00 == 0x200 and flags & 0x102000 == 0x102000
    if lo == 0:
        require((hi == 0 and flags == 0) or
                (pref64 and hi in (0, size - 1)),
                f"{path.name}: unexpected unassigned BAR0 size/type")
        return False
    require(pref64 and not flags & 0x30000000,
            f"{path.name}: BAR0 not enabled memory")
    require(lo == expected and hi - lo + 1 == size,
            f"{path.name}: BAR0 differs from expected ROM map/size; regenerate or review offline")
    return True


def driver(path):
    try:
        return Path(os.readlink(path / "driver")).name
    except FileNotFoundError:
        return "unbound"


def identity(topo, bdf):
    p = topo.paths[bdf]
    values = tuple((p / k).read_text().strip() for k in ("vendor", "device", "class"))
    require(all(re.fullmatch(r"0x[0-9a-fA-F]{4}", v) and v.lower() != "0xffff"
                for v in values[:2]), f"{bdf}: invalid PCI identity")
    require(int(values[2], 16) == topo.classes[bdf], f"{bdf}: PCI class changed")
    require(p == (topo.pci / bdf).resolve(strict=True), f"{bdf}: PCI path changed")
    # Also compare subsystem identity and revision, where provided by sysfs.
    extra = tuple(optional_text(p / k) for k in ("subsystem_vendor", "subsystem_device", "revision"))
    return (str(p), *values, *extra)


def optional_text(path):
    try:
        return path.read_text().strip()
    except FileNotFoundError:
        return None


def resource_rows(path):
    rows = []
    for line in (path / "resource").read_text().splitlines():
        fields = line.split()
        require(len(fields) == 3, f"{path.name}: malformed PCI resource")
        row = tuple(int(x, 16) for x in fields)
        require(all(0 <= x < 2**64 for x in row), f"{path.name}: invalid PCI resource value")
        rows.append(row)
    require(bool(rows), f"{path.name}: empty PCI resource inventory")
    return rows


def resource_snapshot(topo):
    """Read every device's resources and binding, including upstream bridges."""
    records = {}
    for bdf, p in sorted(topo.paths.items()):
        link = p / "iommu_group"
        group = None
        if link.exists() or link.is_symlink():
            actual = link.resolve(strict=True)
            members = sorted(x.name for x in (actual / "devices").iterdir())
            require(bdf in members and all(BDF.fullmatch(x) and x in topo.paths for x in members),
                    f"{bdf}: invalid IOMMU membership")
            group = [str(actual), members]
        records[bdf] = {"resources": resource_rows(p), "driver": driver(p),
                        "driver_override": optional_text(p / "driver_override"),
                        "group": group}
    return records


def require_snapshot_unchanged(after, before, excluded=()):
    changed = sorted(k for k in (set(before) | set(after)) - set(excluded)
                     if before.get(k) != after.get(k))
    require(not changed, f"PCI resource/binding/group changed outside recovery subtree: {changed}")


def inventory(topo):
    return {b: identity(topo, b) for b in sorted(topo.paths)}


def parent_rescan(topo, port, bus_root=BUS):
    bus = port[:7]
    link = bus_root / bus
    actual = link.resolve(strict=True)
    expected = topo.paths[port].parent / "pci_bus" / bus
    require(actual == expected and (actual / "rescan").is_file(),
            f"{port}: cannot establish exact parent-bus rescan attribute")
    return actual / "rescan"


def inspect(topo, target, pattern, bus_root=BUS, after=False):
    vm, port, manifest, mapping, size = target
    require(topo.bridge(port), f"{port}: not a PCI-to-PCI bridge")
    subtree = {port} | {b for b, p in topo.paths.items() if topo.paths[port] in p.parents}
    require(subtree == manifest,
            f"{port}: subtree differs from manifest; unexpected={sorted(subtree-manifest)}, "
            f"missing={sorted(manifest-subtree)}")
    slots = {slot(g) for g in mapping}
    endpoints = {b for b in subtree if not topo.bridge(b)}
    require(set(mapping) <= endpoints and all(slot(b) in slots for b in endpoints),
            f"{port}: unrelated or missing endpoints")
    for b in sorted(subtree):
        path = topo.paths[b]
        ident = identity(topo, b)
        drv = driver(path)
        if topo.bridge(b):
            require(drv in ("pcieport", "unbound"), f"{b}: unexpected bridge driver {drv}")
            if (path / "iommu_group").exists():
                group = (path / "iommu_group").resolve(strict=True)
                members = {p.name for p in (group / "devices").iterdir()}
                require(b in members and members <= subtree,
                        f"{b}: bridge IOMMU group extends outside manifest")
            continue
        if b in mapping:
            require(ident[1].lower() == "0x1002" and pattern.fullmatch(ident[1][2:] + ":" + ident[2][2:]),
                    f"{b}: AMD GPU ID mismatch")
            require(topo.classes[b] >> 16 in (0x03, 0x12), f"{b}: not a GPU/display/accelerator class")
        else:
            gpu = next(g for g in mapping if slot(g) == slot(b))
            require(topo.classes[b] >> 8 == 0x0403 and
                    ident[1] == identity(topo, gpu)[1],
                    f"{b}: only same-vendor GPU audio auxiliary functions are supported")
        require(drv == "vfio-pci" or (not after and drv == "unbound"),
                f"{b}: host driver {drv}; refusing removal or rebinding")
        require(not (path / "boot_vga").exists() or (path / "boot_vga").read_text().strip() == "0",
                f"{b}: boot VGA device")
        require(not (path / "physfn").exists() and not (path / "physfn").is_symlink()
                and not list(path.glob("virtfn*")),
                f"{b}: SR-IOV function or active VFs")
        if (path / "sriov_numvfs").exists():
            require((path / "sriov_numvfs").read_text().strip() == "0", f"{b}: active VFs")
        group = (path / "iommu_group").resolve(strict=True)
        members = {p.name for p in (group / "devices").iterdir()}
        require(b in members and members <= subtree, f"{b}: IOMMU group extends outside manifest")
    missing = {b for b, base in mapping.items() if not bar_state(topo.paths[b], base, size)}
    if after:
        require(not missing, f"{port}: BAR0 still unassigned: {sorted(missing)}")
    return missing, parent_rescan(topo, port, bus_root)


def discover(topo, port, bus_root=BUS):
    require(topo.bridge(port), f"{port}: not a PCI-to-PCI bridge")
    print(f"Candidate {port}; parent rescan={parent_rescan(topo, port, bus_root)}")
    print("Review all descendants; discovery does NOT authorize removal.")
    for b in sorted(topo.paths):
        if b == port or topo.paths[port] in topo.paths[b].parents:
            p = topo.paths[b]
            ident = identity(topo, b)
            print(f"  {b} {'bridge' if topo.bridge(b) else 'endpoint'} "
                  f"{ident[1]}:{ident[2]} class={ident[3]} driver={driver(p)}")
            if not topo.bridge(b):
                print(f"    BAR0: {(p / 'resource').read_text().splitlines()[0]}")


def stopped_vm_inventory(guard):
    # Refuse a changing local inventory and every existing PID file, even
    # when qm status claims the corresponding guest is stopped.
    ids = sorted(p.stem for p in guard.VM_CONFIGS.iterdir()
                 if p.suffix == ".conf" and guard.VMID.fullmatch(p.stem))
    for vm in ids:
        require(guard.run([guard.QM, "status", vm]).strip() == "status: stopped",
                f"VM {vm}: not confirmed stopped")
    if guard.PID_DIR.exists() or guard.PID_DIR.is_symlink():
        require(guard.PID_DIR.is_dir() and not guard.PID_DIR.is_symlink(),
                "invalid QEMU PID directory")
        require(not list(guard.PID_DIR.glob("*.pid")), "QEMU PID file exists")
    return ids


def qemu_executable(value):
    name = os.path.basename(value.removesuffix(b" (deleted)"))
    return name.startswith(b"qemu-system-") or name in (b"kvm", b"qemu-kvm", b"qemu")


def vfio_descriptor(dest):
    return (dest in ("/dev/vfio", "/dev/iommu") or
            dest.startswith(("/dev/vfio/", "/dev/vfio ", "/dev/iommu ",
                             "anon_inode:[vfio", "anon_inode:[iommufd",
                             "anon_inode:vfio", "anon_inode:iommufd")))


def scan_processes(proc):
    for process in proc.iterdir():
        if not re.fullmatch(r"[1-9][0-9]*", process.name):
            continue
        try:
            args = (process / "cmdline").read_bytes().split(b"\0")
            require(not qemu_executable(args[0]), f"QEMU process {process.name} exists")
            # argv[0] is not a trustworthy executable identity. Also check
            # the kernel's executable symlink, including deleted binaries.
            try:
                exe = os.fsencode(os.readlink(process / "exe"))
            except FileNotFoundError:
                # Kernel threads and exited/zombie processes may lack exe;
                # a nonempty cmdline with no executable is uncertain.
                require(not args[0] or not process.exists(),
                        f"cannot establish executable of PID {process.name}")
            else:
                require(not qemu_executable(exe), f"QEMU process {process.name} exists")
            for fd in (process / "fd").iterdir():
                try:
                    dest = os.readlink(fd)
                except FileNotFoundError:
                    continue
                require(not vfio_descriptor(dest),
                        f"VFIO/IOMMU device open by PID {process.name}")
        except (FileNotFoundError, ProcessLookupError):
            # A process may legitimately exit during enumeration. Missing
            # evidence for a still-present process is not proof it is idle.
            require(not process.exists(), f"incomplete process inspection for PID {process.name}")


def all_vms_stopped(guard, proc=Path("/proc")):
    initial = stopped_vm_inventory(guard)
    scan_processes(proc)
    require(stopped_vm_inventory(guard) == initial,
            "local VM inventory changed during idle verification")


def recovery_idle(guard):
    # An empty local VM directory is not evidence when pmxcfs is down.
    require(guard.run(["/usr/bin/systemctl", "is-active", "pve-cluster.service"]).strip() == "active",
            "pve-cluster must be active for recovery")
    require(guard.run(["/usr/bin/findmnt", "-n", "-o", "FSTYPE", "-T", "/etc/pve"]).strip() == "fuse",
            "expected pmxcfs FUSE mount for recovery")
    all_vms_stopped(guard)


def evidence_bytes(payload):
    raw = (json.dumps(payload, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
    require(0 < len(raw) <= MAX_PENDING, "recovery evidence exceeds bound")
    return raw


def exists(path):
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False


def evidence_snapshot(st):
    return (st.st_dev, st.st_ino, st.st_uid, st.st_gid, st.st_mode,
            st.st_nlink, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def require_evidence(path, expected, limit=MAX_PENDING):
    if expected is None:
        require(not exists(path), f"unexpected recovery evidence: {path.name}")
        return
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        require(stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid()
                and st.st_nlink == 1 and stat.S_IMODE(st.st_mode) == 0o600
                and 0 < st.st_size <= limit, f"unsafe recovery evidence: {path.name}")
        raw = f.read(limit + 1)
        require(len(raw) == st.st_size and evidence_snapshot(st) == evidence_snapshot(os.fstat(f.fileno())),
                f"recovery evidence changed while reading: {path.name}")
    require(evidence_snapshot(st) == evidence_snapshot(path.lstat()) and raw == evidence_bytes(expected),
            f"recovery evidence changed: {path.name}")


def atomic_json(path, payload):
    raw = evidence_bytes(payload)
    fd, temp = tempfile.mkstemp(prefix=".rescan-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            os.fchmod(f.fileno(), 0o600)
            require(f.write(raw) == len(raw), "short recovery evidence write")
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
        sync_dir(path.parent)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def trigger(fd):
    require(os.write(fd, b"1\n") == 2, "short sysfs write")


def remove_rescan(acs, topo, port, bus_rescan):
    """One attempt. If removal may have partially succeeded, try re-enumeration once."""
    with contextlib.ExitStack() as stack:
        remove = acs.safe_fd(topo.paths[port] / "remove", os.O_WRONLY)
        stack.callback(os.close, remove)
        rescan = acs.safe_fd(bus_rescan, os.O_WRONLY)
        stack.callback(os.close, rescan)
        try:
            trigger(remove)
            require(not (topo.pci / port).exists(), f"{port}: device still present after removal")
        except (Exception, KeyboardInterrupt) as removal_error:
            # Removal may have succeeded despite an error/short write.
            # Try exactly one parent-bus rescan; preserve both errors if
            # re-enumeration also fails. Never repeat the removal or rescan.
            try:
                trigger(rescan)
            except (Exception, KeyboardInterrupt) as rescan_error:
                raise Refuse(f"removal uncertain ({removal_error}); "
                             f"one scoped rescan also failed ({rescan_error})") from rescan_error
            raise
        trigger(rescan)


def verify_after(factory, target, pattern, before, bus_root=BUS, timeout=20, pause=time.sleep):
    deadline = time.monotonic() + timeout
    while True:
        try:
            topo = factory()
            require(inventory(topo) == before, "PCI inventory, identity or topology changed")
            inspect(topo, target, pattern, bus_root, after=True)
            return topo
        except (Refuse, OSError, ValueError, IndexError) as exc:
            if time.monotonic() >= deadline:
                raise Refuse(f"post-rescan qualification failed: {exc}") from exc
            pause(0.25)


def recover(factory, jobs, pattern, acs, data, guard, state=STATE, mode="apply",
            bus_root=BUS, idle=None, operation=remove_rescan, verify=verify_after,
            recheck_config=None):
    require(mode in ("apply", "check", "dry-run"), "invalid recovery mode")
    idle = (lambda: recovery_idle(guard)) if idle is None else idle
    guard.require_no_rescan_failure(state)
    boot = guard.boot_id()
    def recheck_context():
        require(guard.boot_id() == boot, "boot identity changed during recovery")
        if recheck_config is not None:
            recheck_config()
        guard.require_no_install_transaction()

    if mode == "apply":
        # Invalidate previous success before requalifying. A failed preflight
        # must not leave an older ready record usable by subsequent VM starts.
        try:
            (state / READY).unlink()
        except FileNotFoundError:
            pass
        else:
            sync_dir(state)
    topo = factory()
    before = inventory(topo)
    plans = []
    for job in jobs:
        missing, rescan = inspect(topo, job, pattern, bus_root)
        print(f"{job[1]}: missing BAR0={sorted(missing)}, parent-bus rescan={rescan}")
        plans.append((job, missing, rescan))
    if mode == "check":
        require(not any(missing for _, missing, _ in plans), "unassigned BAR0 remains")
        baseline = resource_snapshot(topo)
        topo = factory()
        require(inventory(topo) == before, "PCI inventory changed during recovery check")
        for job, _, _ in plans:
            inspect(topo, job, pattern, bus_root, after=True)
        require_snapshot_unchanged(resource_snapshot(topo), baseline)
        recheck_context()
        require_evidence(state / PENDING, None)
        return
    if mode == "dry-run":
        recheck_context()
        require_evidence(state / PENDING, None)
        return
    mutate = any(missing for _, missing, _ in plans)
    idle()
    recheck_context()
    def recheck_final(expected_state):
        idle()
        recheck_context()
        current = factory()
        require(inventory(current) == before, "PCI inventory changed during readiness publication")
        for job, _, _ in plans:
            inspect(current, job, pattern, bus_root, after=True)
        require_snapshot_unchanged(resource_snapshot(current), expected_state)

    if mutate:
        journal = acs.Journal(state, boot)
        require(not journal.records, "restore existing ACS journal before PCI removal")
        # Snapshot all resources before the first PCI write. The expected
        # state advances only for a successfully verified removal subtree;
        # earlier targets remain protected during later attempts.
        topo = factory()
        require(inventory(topo) == before, "PCI inventory changed before recovery")
        expected_state = resource_snapshot(topo)
        evidence = {"boot_id": boot, "targets": [p[0][1] for p in plans],
                    "before": before, "resources_before": expected_state}
        pending = evidence
        require_evidence(state / PENDING, None)
        atomic_json(state / PENDING, pending)
        # A stale ready record cannot override a pending marker.
        try:
            require_evidence(state / PENDING, pending)
            for job, missing, rescan in plans:
                if not missing:
                    continue
                idle()
                topo = factory()
                require(inventory(topo) == before, "PCI inventory changed before removal")
                now, current_rescan = inspect(topo, job, pattern, bus_root)
                require(now == missing and current_rescan == rescan, "rescan plan changed")
                require_snapshot_unchanged(resource_snapshot(topo), expected_state)
                # Retain the per-attempt baseline even if the operation is
                # interrupted. Never discard the initial evidence.
                require_evidence(state / PENDING, pending)
                pending = {**evidence, "active_target": job[1],
                           "expected_before_attempt": expected_state}
                atomic_json(state / PENDING, pending)
                # The durable marker write can take time. Recheck the
                # complete pre-write plan after it, not just before it.
                idle()
                recheck_context()
                topo = factory()
                require(inventory(topo) == before, "PCI inventory changed after marking attempt")
                require(inspect(topo, job, pattern, bus_root) == (missing, rescan),
                        "rescan plan changed after marking attempt")
                require_snapshot_unchanged(resource_snapshot(topo), expected_state)
                require_evidence(state / PENDING, pending)
                operation(acs, topo, job[1], rescan)
                verified = verify(factory, job, pattern, before, bus_root)
                observed = resource_snapshot(verified)
                require_snapshot_unchanged(observed, expected_state, job[2])
                expected_state = observed
                require_evidence(state / PENDING, pending)
            publish_ready(state, {"boot_id": boot, "config": guard.rescan_fingerprint(data)},
                          pending=pending, recheck=lambda: recheck_final(expected_state))
        except (Exception, KeyboardInterrupt) as exc:
            # Preserve altered evidence rather than overwrite it; recreate
            # a missing interlock from our captured record where possible.
            if not exists(state / PENDING):
                try:
                    atomic_json(state / PENDING, pending)
                except (Exception, KeyboardInterrupt) as restore:
                    raise Refuse("recovery incomplete and missing marker could not be restored; keep host offline") from restore
            raise Refuse(f"recovery incomplete: {exc}; retain recovery evidence; "
                         "managed VM starts blocked if interlock remains; recover offline") from exc
    else:
        topo = factory()
        require(inventory(topo) == before, "PCI inventory changed during no-op qualification")
        for job, _, _ in plans:
            inspect(topo, job, pattern, bus_root, after=True)
        expected_state = resource_snapshot(topo)
        publish_ready(state, {"boot_id": boot, "config": guard.rescan_fingerprint(data)},
                      pending=None, recheck=lambda: recheck_final(expected_state))
    print("BAR rescan: verified expected assignments, PCI inventory and VFIO binding")


def publish_ready(state, payload, *, pending, recheck):
    # Keep the recovery interlock until the ready record is durable. If
    # the final unlink/fsync or context recheck fails, restore the original
    # marker where possible and invalidate ready. Never report success.
    marker = state / PENDING
    ready = state / READY
    try:
        recheck()
        require_evidence(marker, pending)
        require_evidence(ready, None)
        atomic_json(ready, payload)
        recheck()
        require_evidence(ready, payload, 4096)
        require_evidence(marker, pending)
        if pending is not None:
            marker.unlink()
            sync_dir(state)
        recheck()
        require_evidence(marker, None)
        require_evidence(ready, payload, 4096)
    except (Exception, KeyboardInterrupt):
        failures = []
        if pending is not None and not exists(marker):
            try:
                atomic_json(marker, pending)
            except (Exception, KeyboardInterrupt):
                failures.append("pending marker could not be restored")
        try:
            ready.unlink(missing_ok=True)
            sync_dir(state)
        except (Exception, KeyboardInterrupt):
            failures.append("readiness invalidation could not be confirmed")
        require(not failures, "; ".join(failures) + "; keep host offline")
        raise


def load(path, name):
    # Compile the exact bytes from the validated descriptor. Do not reopen
    # a path after validation or execute a stale timestamp-based pyc.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        s = os.fstat(stream.fileno())
        require(stat.S_ISREG(s.st_mode) and s.st_uid == 0 and s.st_nlink == 1
                and not s.st_mode & 0o7022 and 0 < s.st_size <= 4 * 1024 * 1024,
                f"{path}: unsafe installed module")
        raw = stream.read(4 * 1024 * 1024 + 1)
        final = os.fstat(stream.fileno())
        require(len(raw) == s.st_size and
                (s.st_size, s.st_mtime_ns, s.st_ctime_ns) ==
                (final.st_size, final.st_mtime_ns, final.st_ctime_ns),
                f"{path}: installed module changed while reading")
    mod = types.ModuleType(name)
    mod.__file__ = str(path)
    exec(compile(raw, str(path), "exec"), mod.__dict__)
    return mod


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    op = p.add_mutually_exclusive_group()
    op.add_argument("--discover", action="store_true")
    op.add_argument("--dry-run", action="store_true")
    op.add_argument("--check", action="store_true")
    p.add_argument("--port", help="full bridge BDF; discovery only")
    args = p.parse_args(argv)
    require(os.geteuid() == 0, "root required")
    require(bool(args.port) == args.discover, "--discover requires --port; other modes use config")
    bootstrap = load(GUARD, "gpu_p2p_guard_lock")
    with bootstrap.host_lock():
        # Installer may have completed while waiting for the host lock.
        # Load the current companions only after acquiring it.
        guard, acs = load(GUARD, "gpu_p2p_guard"), load(ACS, "gpu_p2p_acs")
        with acs.locked_state():
            return locked_request(args, guard, acs)


def locked_request(args, guard, acs):
    data = guard.config_snapshot(CONF)
    owners, _, pattern = guard.validate_config(data)
    if args.discover:
        require(BDF.fullmatch(args.port), "invalid bridge BDF")
        discover(acs.Topology(), args.port)
        return
    guard.require_no_rescan_failure(STATE)
    jobs = targets(data, owners)
    if not jobs:
        require(not args.check, "BAR recovery disabled; nothing to qualify")
        if not args.dry_run:
            try:
                (STATE / READY).unlink()
            except FileNotFoundError:
                pass
            else:
                sync_dir(STATE)
        print("BAR rescan disabled; no PCI changes")
        return
    if not args.dry_run:
        require(guard.enabled(data), "P2P_ENABLED=YES required for BAR recovery application/check")
    def recheck_config():
        require(guard.config_snapshot(CONF) == data, "configuration changed during recovery")
    recover(acs.Topology, jobs, pattern, acs, data, guard,
            mode="check" if args.check else "dry-run" if args.dry_run else "apply",
            recheck_config=recheck_config)


if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt) as exc:
        print(f"gpu-p2p-bars-rescan: REFUSE: {exc}", file=sys.stderr)
        sys.exit(1)
