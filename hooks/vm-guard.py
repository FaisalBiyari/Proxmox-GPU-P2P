#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Fail-closed, host-local pre-start guard for explicitly assigned GPU sets.

No GPU configuration-space writes, resets or host driver unbinds are performed.
The only mutation is the separately installed ACS helper, scoped to this VM.
This is an administrative safety check, not an isolation/security boundary.
"""
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys
import time

CONF = Path("/etc/gpu-p2p.conf")
PCI = Path("/sys/bus/pci/devices")
VM_CONFIGS = Path("/etc/pve/qemu-server")
PID_DIR = Path("/run/qemu-server")
PROC = Path("/proc")
LOCK = Path("/run/lock/proxmox-gpu-p2p.guard.lock")
RESCAN_STATE = Path("/run/proxmox-gpu-p2p")
RESCAN_PENDING = "rescan-recovery.json"
RESCAN_READY = "rescan-ready.json"
INSTALL_PENDING = Path("/var/lib/proxmox-gpu-p2p/installer/pending.json")
QM = "/usr/sbin/qm"
ACS = "/usr/local/sbin/acs-clear.sh"
GENERATOR = "/usr/local/sbin/gen-vm-args.py"
BUNDLES = Path("/etc/proxmox-gpu-p2p")
CONFIG_MAX = 256 * 1024
COMMAND_MAX = 4 * 1024 * 1024
COMMAND_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}
BDF = re.compile(r"(?:(?P<domain>[0-9a-f]{4}):)?(?P<bus>[0-9a-f]{2}):(?P<slot>[0-9a-f]{2})(?:\.(?P<func>[0-7]))?", re.I)
VMID = re.compile(r"[1-9][0-9]{2,8}")


class Refuse(RuntimeError):
    """A safety requirement could not be established."""


def require(condition, message):
    if not condition:
        raise Refuse(message)


def normalize_bdf(value, require_function=False):
    m = BDF.fullmatch(value)
    require(m is not None, f"unsupported PCI address: {value!r}")
    require(int(m["slot"], 16) < 32, f"invalid PCI slot: {value!r}")
    require(not require_function or m["func"] is not None,
            f"configured GPU must include function: {value!r}")
    base = f'{m["domain"] or "0000"}:{m["bus"]}:{m["slot"]}'.lower()
    return base + (f'.{m["func"]}' if m["func"] is not None else "")


def slot_of(address):
    return address.split(".", 1)[0]


def read_config(text):
    """Read only literal NAME=value assignments; never execute shell code."""
    data = {}
    for number, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = re.fullmatch(r"([A-Z][A-Z0-9_]*)\s*=(.*)", line)
        require(m is not None, f"invalid configuration at line {number}")
        name, raw = m.groups()
        require(name not in data, f"duplicate configuration key {name}")
        # Require a literal shell-compatible subset; no expansions or
        # shell operators. No repository host helper sources this file.
        require(not any(c in raw for c in ("$", "\x60", "\\", ";", "<", ">", "&")),
                f"non-literal configuration value for {name}")
        tokens = shlex.split(raw, comments=True, posix=True)
        require(len(tokens) <= 1, f"quote the value of {name}")
        data[name] = tokens[0] if tokens else ""
    return data


def config_digest(data):
    # Canonical parsed configuration, not a hash of whitespace/comments.
    return hashlib.sha256(json.dumps(data, sort_keys=True,
                                    separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def read_config_fd(fd):
    """Consume a descriptor already approved by secure_open/safe_fd."""
    def identity(st):
        return (st.st_dev, st.st_ino, st.st_mode, st.st_uid, st.st_gid,
                st.st_nlink, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    with os.fdopen(fd, "rb") as f:
        before = os.fstat(f.fileno())
        require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1
                and not before.st_mode & 0o7022 and 0 < before.st_size <= CONFIG_MAX,
                "configuration must be a bounded regular file")
        raw = f.read(CONFIG_MAX + 1)
        require(len(raw) == before.st_size and identity(before) == identity(os.fstat(f.fileno())),
                "configuration changed while reading")
    return read_config(raw.decode("utf-8"))


def config_snapshot(path=None):
    return read_config_fd(secure_open(CONF if path is None else path, os.O_RDONLY))


def gpu_list(value):
    addresses = [normalize_bdf(x, True) for x in value.split()]
    require(len(addresses) == len(set(addresses)), "duplicate GPU in configuration")
    return set(addresses)


def ownership(data):
    require("GPUS" in data and "P2P_VMIDS" in data and "GPU_REGEX" in data,
            "GPUS, P2P_VMIDS and GPU_REGEX are required")
    gpus = gpu_list(data["GPUS"])
    vmids = data["P2P_VMIDS"].split()
    require(all(VMID.fullmatch(v) for v in vmids) and len(vmids) == len(set(vmids)),
            "invalid or duplicate P2P_VMIDS")
    require(bool(gpus) == bool(vmids), "GPUS and P2P_VMIDS must both be configured")
    sets = {k: gpu_list(v) for k, v in data.items()
            if re.fullmatch(r"SET_[A-Z0-9_]+", k)}
    declared = {k[6:]: v for k, v in data.items() if k.startswith("OWNER_")}
    require(set(declared) == set(vmids), "OWNER declarations must match P2P_VMIDS exactly")
    require(set(declared.values()) == set(sets), "every GPU set must have exactly one owner")
    require(len(set(declared.values())) == len(vmids), "GPU set has multiple owners")
    owners = {}
    slots = {}
    for vmid, name in declared.items():
        require(name in sets and bool(sets[name]), f"empty or undefined set for VM {vmid}")
        for gpu in sets[name]:
            require(gpu not in owners, f"GPU {gpu} appears in multiple sets")
            slot = slot_of(gpu)
            require(slot not in slots or slots[slot] == vmid,
                    f"PCI slot {slot} is split between owners")
            owners[gpu] = vmid
            slots[slot] = vmid
    require(set(owners) == gpus, "GPU sets must partition GPUS exactly")
    require(not gpus or bool(data["GPU_REGEX"]), "GPU_REGEX must not be empty")
    return owners, slots, re.compile(data["GPU_REGEX"], re.I)


def enabled(data):
    return data.get("P2P_ENABLED", "NO") == "YES"


def validate_config(data):
    """Common offline schema and ownership validation for all host entrypoints."""
    scalar = {"P2P_ENABLED", "GPUS", "GPU_REGEX", "P2P_VMIDS", "BAR0_SIZE_STR",
              "ACS_TRUSTED_SINGLE_OWNER", "BAR_RESCAN_ENABLED", "BAR0_ROOTPORT"}
    prefixes = ("ACS_BRIDGES_", "BAR_RESCAN_PORT_", "BAR_RESCAN_DEVICES_",
                "BAR_RESCAN_EXPECTED_")
    for key in data:
        require(key in scalar or re.fullmatch(r"SET_[A-Z0-9_]+", key)
                or re.fullmatch(r"OWNER_[1-9][0-9]{2,8}", key)
                or any(key.startswith(p) and re.fullmatch(r"SET_[A-Z0-9_]+", key[len(p):])
                       for p in prefixes), f"unknown configuration key {key}")
    for key in ("P2P_ENABLED", "ACS_TRUSTED_SINGLE_OWNER", "BAR_RESCAN_ENABLED"):
        require(data.get(key, "NO") in ("YES", "NO"), f"{key}: expected YES or NO")
    require(not data.get("BAR0_ROOTPORT"),
            "legacy BAR0_ROOTPORT no longer authorizes recovery; migrate to per-set manifests")
    owners, slots, pattern = ownership(data)
    for key in ("GPUS", *(k for k in data if k.startswith("SET_"))):
        for bdf in data[key].split():
            require(bdf == normalize_bdf(bdf, True), f"{key}: use full lowercase PCI BDFs")
    names = {data["OWNER_" + vm] for vm in owners.values()}
    for key, value in data.items():
        for prefix in prefixes:
            if not key.startswith(prefix):
                continue
            require(key[len(prefix):] in names, f"{key}: no corresponding owned GPU set")
            if prefix == "BAR_RESCAN_EXPECTED_":
                for item in value.split():
                    bdf, sep, base = item.partition("=")
                    require(sep and bdf == normalize_bdf(bdf, True)
                            and re.fullmatch(r"0x[0-9a-fA-F]{1,16}", base),
                            f"{key}: use full BDF=0xBAR0 entries")
                continue
            for bdf in value.split():
                require(bdf == normalize_bdf(bdf, True), f"{key}: use full lowercase PCI BDFs")
            require(len(value.split()) == len(set(value.split())), f"{key}: duplicate BDF")
            if prefix == "BAR_RESCAN_PORT_":
                require(len(value.split()) <= 1, f"{key}: expected one bridge BDF")
    size = data.get("BAR0_SIZE_STR", "")
    if size:
        m = re.fullmatch(r"([1-9][0-9]*)([KMGTP])", size)
        require(m is not None, "BAR0_SIZE_STR: expected a binary size, e.g. 32G")
        length = int(m[1]) << (10 * ("KMGTP".index(m[2]) + 1))
        require(length < 2**64 and length & (length - 1) == 0,
                "BAR0_SIZE_STR: must be a power of two")
    approved, manifests, ranges = set(), set(), []
    configured_recovery = 0
    for name in sorted(names):
        gpus = gpu_list(data[name])
        owner = owners[next(iter(gpus))]
        allow = set(data.get("ACS_BRIDGES_" + name, "").split())
        require(not (approved & allow), f"{name}: overlapping ACS bridge allowlists")
        require(not any(slot_of(b) in slots for b in allow),
                f"{name}: GPU slots cannot be approved as ACS bridges")
        approved.update(allow)
        port = data.get("BAR_RESCAN_PORT_" + name, "")
        manifest = set(data.get("BAR_RESCAN_DEVICES_" + name, "").split())
        expected = data.get("BAR_RESCAN_EXPECTED_" + name, "").split()
        if not (port or manifest or expected):
            continue
        # Partial draft values are allowed only while recovery is disabled.
        if data.get("BAR_RESCAN_ENABLED", "NO") == "YES":
            require(port and manifest and expected and size,
                    f"{name}: incomplete enabled BAR recovery settings")
        if port:
            require(slot_of(port) not in slots, f"{name}: recovery target cannot be a GPU slot")
        if manifest:
            require(not manifests & manifest, f"{name}: overlapping recovery manifests")
            manifests.update(manifest)
            require(not any(slot_of(b) in slots and slots[slot_of(b)] != owner
                            for b in manifest), f"{name}: manifest contains another owner's GPU slot")
            if port:
                require(port in manifest, f"{name}: manifest omits recovery bridge")
            require(gpus <= manifest, f"{name}: manifest omits owner GPUs")
        if expected:
            require(bool(size), f"{name}: expected BAR map requires BAR0_SIZE_STR")
            seen = set()
            for entry in expected:
                bdf, base = entry.split("=", 1)
                start = int(base, 16)
                require(bdf in gpus and bdf not in seen, f"{name}: foreign/duplicate BAR entry")
                require(start > 0 and start % length == 0 and start + length <= 2**64,
                        f"{name}: unaligned/invalid expected BAR address")
                seen.add(bdf)
                ranges.append((start, start + length))
            require(seen == gpus, f"{name}: BAR map must cover all owner GPUs")
        if port and manifest and expected:
            configured_recovery += 1
    ordered = sorted(ranges)
    require(all(end <= next_start for (_, end), (next_start, _) in zip(ordered, ordered[1:])),
            "expected BAR maps overlap")
    if data.get("BAR_RESCAN_ENABLED", "NO") == "YES":
        require(configured_recovery > 0, "BAR recovery enabled without a complete target")
    if not owners:
        require(not enabled(data) and data.get("ACS_TRUSTED_SINGLE_OWNER", "NO") == "NO"
                and data.get("BAR_RESCAN_ENABLED", "NO") == "NO",
                "empty GPU registry cannot authorize P2P, ACS or PCI recovery")
        require(not data["GPU_REGEX"] and not size,
                "empty GPU registry must not specify hardware IDs or BAR sizes")
    return owners, slots, pattern


def hostpci_refs(value):
    fields = value.split(",")
    props = {}
    for i, field in enumerate(fields):
        if "=" in field:
            key, val = field.split("=", 1)
        elif i == 0:
            key, val = "host", field
        else:
            raise Refuse("unrecognized hostpci field")
        require(key not in props, f"duplicate hostpci property {key}")
        props[key] = val
    require("mapping" not in props and "mdev" not in props,
            "PCI resource mappings and mediated devices are not supported by this guard")
    require(bool(props.get("host")), "hostpci has no explicit PCI address")
    return {normalize_bdf(x) for x in props["host"].split(";")}


def unique_json(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f"duplicate JSON key {key}")
        result[key] = value
    return result


def device_refs(value):
    if value.startswith("{"):
        props = json.loads(value, object_pairs_hook=unique_json)
        require(isinstance(props, dict), "invalid QEMU device object")
        driver = props.get("driver", "")
    else:
        fields = value.split(",")
        driver = fields[0].removeprefix("driver=")
        props = {}
        # Ignore non-VFIO device properties, which may contain escaped commas.
        if not (driver.startswith("vfio") or driver == "pci-assign"):
            return set()
        for field in fields[1:]:
            key, sep, val = field.partition("=")
            require(bool(sep) and key not in props, "invalid or duplicate VFIO property")
            props[key] = val
    require(isinstance(driver, str), "invalid QEMU device driver")
    if not (driver.startswith("vfio") or driver == "pci-assign"):
        return set()
    require(driver == "vfio-pci", f"unsupported passthrough driver {driver}")
    require(isinstance(props.get("host"), str) and not
            any(k in props for k in ("sysfsdev", "fd", "iommufdfd")),
            "VFIO device must specify an explicit host PCI address")
    return {normalize_bdf(props["host"])}


def arg_refs(argv, live=False):
    refs = set()
    i = 0
    while i < len(argv):
        arg = argv[i]
        i += 1
        opt, sep, value = arg.partition("=")
        # QEMU system/vl.c lookup_opt accepts --foo as well as -foo.
        # Normalize before recognizing every device/configuration option.
        if opt.startswith("--"):
            opt = opt[1:]
        if opt not in ("-device", "-readconfig", "-set", "-pcidevice"):
            continue
        if not sep:
            require(i < len(argv), f"missing argument for {opt}")
            value = argv[i]
            i += 1
        if opt == "-device":
            refs.update(device_refs(value))
        elif opt == "-readconfig":
            # PVE itself may load its packaged q35 configuration in the
            # live command. User-supplied QEMU configuration is not parsed.
            require(live and Path(value).parent == Path("/usr/share/qemu-server")
                    and value.endswith(".cfg"), "custom QEMU -readconfig is unsupported")
        elif opt == "-set":
            require(live and not value.startswith("device."),
                    "custom QEMU -set may hide or alter device assignments")
        else:
            raise Refuse("legacy QEMU -pcidevice is unsupported")
    return refs


def config_refs(text):
    refs = set()
    seen = set()
    for line in text.splitlines():
        m = re.match(r"^\s*(hostpci[0-9]+|args)\s*:\s*(.*)$", line)
        if not m:
            continue
        key, value = m.groups()
        require(key not in seen, f"duplicate VM configuration field {key}")
        seen.add(key)
        if key == "args":
            refs.update(arg_refs(shlex.split(value)))
        else:
            refs.update(hostpci_refs(value))
    return refs


def validate_claims(vmid, refs, slots):
    managed = {slot_of(x) for x in refs if slot_of(x) in slots}
    for slot in sorted(managed):
        require(slots[slot] == vmid,
                f"VM {vmid} claims reserved PCI slot {slot}, owned by VM {slots[slot]}")
    return managed


def run(argv):
    # Check exit codes and use bounded commands. In particular, a failed
    # qm status/config or ACS helper must never turn into a successful start.
    require(argv and (argv[0] in (QM, ACS, "/usr/bin/systemctl", "/usr/bin/findmnt")
                     or argv[:3] == ["/usr/bin/python3", "-I", GENERATOR]),
            "unexpected privileged guard command")
    result = subprocess.run(argv, check=True, capture_output=True, text=True,
                            stdin=subprocess.DEVNULL,
                            timeout=180 if argv[0] == ACS else 90 if GENERATOR in argv[:3] else 30,
                            env=COMMAND_ENV)
    require(not result.stderr and len(result.stdout) <= COMMAND_MAX,
            "unexpected or oversized privileged command output; review offline")
    return result.stdout


def vm_refs(vmid, runner):
    current = config_refs(runner([QM, "config", vmid, "--current", "1"]))
    pending = config_refs(runner([QM, "config", vmid]))
    return current, pending


def live_refs(vmid, runner, pid_dir, proc):
    output = runner([QM, "status", vmid])
    states = re.findall(r"^status:\s*(\S+)\s*$", output, re.M)
    require(len(states) == 1 and states[0] in ("running", "stopped"),
            f"cannot establish VM {vmid} status")
    pidfile = pid_dir / f"{vmid}.pid"
    try:
        pid = pidfile.read_text().strip()
    except FileNotFoundError:
        require(states[0] == "stopped", f"running VM {vmid} has no PID file")
        return set()
    require(re.fullmatch(r"[1-9][0-9]*", pid), f"invalid PID for VM {vmid}")
    argv = (proc / pid / "cmdline").read_bytes().decode().rstrip("\0").split("\0")
    require(any(argv[i:i+2] == ["-id", vmid] for i in range(len(argv))),
            f"cannot identify live QEMU process for VM {vmid}")
    return arg_refs(argv, live=True)


def optional_text(path):
    try:
        return path.read_text().strip()
    except FileNotFoundError:
        return None


def check_device(pci, address, gpu_pattern=None):
    d = pci / address
    require(d.is_dir(), f"PCI device {address} is absent")
    vendor, device = (d / "vendor").read_text().strip(), (d / "device").read_text().strip()
    require(re.fullmatch(r"0x[0-9a-fA-F]{4}", vendor) and
            re.fullmatch(r"0x[0-9a-fA-F]{4}", device) and
            vendor.lower() != "0xffff" and device.lower() != "0xffff",
            f"{address}: invalid PCI identity")
    if gpu_pattern is not None:
        require(gpu_pattern.fullmatch(vendor[2:] + ":" + device[2:]),
                f"{address}: PCI identity does not match GPU_REGEX")
        lo, hi, flags = map(lambda s: int(s, 16), (d / "resource").read_text().splitlines()[0].split())
        require(lo > 0 and lo <= hi < 2**64 and 0 <= flags < 2**64
                and flags & 0x1f00 == 0x200 and flags & 0x102000 == 0x102000
                and not flags & 0x30000000,
                f"{address}: BAR0 is not assigned as enabled memory")
    require(optional_text(d / "boot_vga") in (None, "0"), f"{address}: boot VGA device")
    require(not (d / "physfn").exists() and not (d / "physfn").is_symlink()
            and not list(d.glob("virtfn*")), f"{address}: SR-IOV function or active VFs")
    require(optional_text(d / "sriov_numvfs") in (None, "0"), f"{address}: active VFs")
    methods = optional_text(d / "reset_method")
    legacy = optional_text(d / "reset_available")
    require(not methods and not legacy,
            f"{address}: reset methods enabled ({methods or legacy}); refusing to start")
    if methods is None:
        try:
            (d / "reset").stat()
        except FileNotFoundError:
            pass
        else:
            raise Refuse(f"{address}: reset exposed without readable reset_method")
    # Do not detach an in-use amdgpu/other host device or probe a new driver.
    # Provisioning is an explicit administrator operation, while VMs are off.
    try:
        driver = Path(os.readlink(d / "driver")).name
    except FileNotFoundError:
        driver = "unbound"
    require(driver == "vfio-pci",
            f"{address}: driver is {driver}; pre-bind to vfio-pci with workloads stopped")


def expand_managed(pci, refs, slots):
    functions = set()
    for ref in refs:
        if slot_of(ref) not in slots:
            continue
        if "." in ref:
            functions.add(ref)
        else:
            found = {p.name for p in pci.glob(ref + ".*") if p.is_dir()}
            require(bool(found), f"PCI slot {ref} is absent")
            functions.update(normalize_bdf(x, True) for x in found)
    return functions


def check_separate_chains(pci, owners):
    # Retain conservative physical separation even with the explicit ACS
    # bridge allowlists.
    if len(set(owners.values())) < 2:
        return
    bridges = {}
    for gpu, owner in sorted(owners.items()):
        physical = (pci / gpu).resolve(strict=True)
        chain = [p.name for p in physical.parents if BDF.fullmatch(p.name)]
        require(bool(chain), f"cannot establish upstream PCI chain for {gpu}")
        for b in chain:
            require(b not in bridges or bridges[b] == owner,
                    f"GPU sets share upstream bridge {b}; ACS changes cannot be isolated")
            bridges[b] = owner


def boot_id():
    value = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    require(re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", value)
            and value != "00000000-0000-0000-0000-000000000000",
            "cannot establish boot ID")
    return value


def rescan_fingerprint(data):
    relevant = {k: v for k, v in data.items()
                if k in ("GPUS", "GPU_REGEX", "P2P_VMIDS", "BAR0_SIZE_STR", "P2P_ENABLED")
                or k.startswith(("BAR_RESCAN_", "OWNER_", "SET_"))}
    return hashlib.sha256(json.dumps(relevant, sort_keys=True,
                                    separators=(",", ":")).encode()).hexdigest()


def rescan_directory(state):
    try:
        s = state.lstat()
    except FileNotFoundError:
        return False
    require(stat.S_ISDIR(s.st_mode) and s.st_uid == 0 and not s.st_mode & 0o077,
            f"{state}: expected root-owned private directory")
    return True


def require_no_install_transaction(path=None):
    path = INSTALL_PENDING if path is None else path
    try:
        path.lstat()
    except FileNotFoundError:
        return
    raise Refuse("incomplete installation transaction; keep VMs stopped and recover offline")


def require_no_rescan_failure(state=RESCAN_STATE):
    require_no_install_transaction()
    if rescan_directory(state):
        try:
            (state / RESCAN_PENDING).lstat()
        except FileNotFoundError:
            return
        raise Refuse(f"incomplete PCI recovery; retain {state / RESCAN_PENDING} and recover offline")


def require_rescan_ready(data, pci=PCI, state=RESCAN_STATE):
    require_no_rescan_failure(state)
    enabled = data.get("BAR_RESCAN_ENABLED", "NO")
    require(enabled in ("YES", "NO"), "invalid BAR_RESCAN_ENABLED")
    if enabled == "NO":
        return
    try:
        with os.fdopen(secure_open(state / RESCAN_READY, os.O_RDONLY), "rb") as f:
            info = os.fstat(f.fileno())
            require(stat.S_IMODE(info.st_mode) == 0o600 and 0 < info.st_size <= 4096,
                    "BAR recovery readiness must be a bounded private record")
            raw = f.read(4097)
            final = os.fstat(f.fileno())
            require(len(raw) == info.st_size and
                    (info.st_size, info.st_mtime_ns, info.st_ctime_ns) ==
                    (final.st_size, final.st_mtime_ns, final.st_ctime_ns),
                    "BAR recovery readiness changed while reading")
            ready = json.loads(raw, object_pairs_hook=unique_json)
    except FileNotFoundError as exc:
        raise Refuse("enabled BAR recovery has not passed this boot; run the recovery service") from exc
    require(ready == {"boot_id": boot_id(), "config": rescan_fingerprint(data)},
            "BAR recovery readiness is stale or configuration changed")
    size = re.fullmatch(r"([1-9][0-9]*)([KMGTP])", data.get("BAR0_SIZE_STR", ""))
    require(size is not None, "invalid BAR0_SIZE_STR")
    length = int(size[1]) << (10 * ("KMGTP".index(size[2]) + 1))
    require(length < 2**64 and length & (length - 1) == 0, "invalid BAR0 size")
    found = False
    for key, value in data.items():
        if not key.startswith("BAR_RESCAN_EXPECTED_") or not value:
            continue
        found = True
        expected = set()
        for entry in value.split():
            address, sep, base = entry.partition("=")
            require(sep and re.fullmatch(r"0x[0-9a-fA-F]{1,16}", base),
                    "invalid expected BAR map")
            address = normalize_bdf(address, True)
            require(address not in expected, "duplicate expected BAR map entry")
            expected.add(address)
            start = int(base, 16)
            lo, hi, flags = (int(x, 16) for x in (pci / address / "resource").read_text().splitlines()[0].split())
            require(start > 0 and start % length == 0 and lo == start and
                    hi == lo + length - 1 and hi < 2**64 and 0 <= flags < 2**64 and
                    flags & 0x1f00 == 0x200 and flags & 0x102000 == 0x102000 and
                    not flags & 0x30000000,
                    f"{address}: current BAR0 no longer matches approved identity map")
        require(expected == gpu_list(data.get(key.removeprefix("BAR_RESCAN_EXPECTED_"), "")),
                "expected BAR map must cover exactly the owner GPUs")
    require(found, "enabled BAR recovery has no expected maps")


def guard(vmid, data, pci=PCI, config_dir=VM_CONFIGS, pid_dir=PID_DIR, proc=PROC, runner=run,
          recheck=None):
    recheck = (lambda: None) if recheck is None else recheck
    recheck()
    expected_digest = config_digest(data)
    owners, slots, pattern = validate_config(data)
    current, pending = vm_refs(vmid, runner)
    if not owners:
        # An accidentally attached hook on a PCI-passthrough VM must not
        # interpret a missing ownership registry as a successful P2P check.
        require(not (current | pending), "empty GPU registry; refusing guarded PCI passthrough")
        recheck()
        print(f"gpu-p2p-guard: VM {vmid}: no configured P2P or PCI claims; no changes")
        return
    validate_claims(vmid, current | pending, slots)
    # Pending changes may be applied by Proxmox after pre-start. Do not
    # proceed if the protected device assignment differs between views.
    relevant = lambda refs: {x for x in refs if slot_of(x) in slots}
    current_functions = expand_managed(pci, relevant(current), slots)
    pending_functions = expand_managed(pci, relevant(pending), slots)
    require(current_functions == pending_functions,
            "current and pending managed PCI assignments differ; resolve them offline")
    if not current_functions:
        require(vmid not in owners.values(), f"registered VM {vmid} claims no managed GPU")
        recheck()
        print(f"gpu-p2p-guard: VM {vmid} has no managed GPUs; no changes")
        return
    require(enabled(data), "P2P_ENABLED=YES required for managed GPU startup")
    require(data.get("ACS_TRUSTED_SINGLE_OWNER") == "YES",
            "explicit ACS isolation risk acceptance required for managed GPU startup")
    require_rescan_ready(data, pci)
    claimed = current_functions & set(owners)
    require(claimed == {g for g, v in owners.items() if v == vmid},
            "managed VM must claim its complete registered GPU set")
    # Reserve each configured slot to a single owner even when that owner
    # is stopped. This removes the check-running/start race between
    # cooperating VMs without holding a lock for their whole lifetime.
    ids = sorted(p.stem for p in config_dir.iterdir()
                 if p.suffix == ".conf" and VMID.fullmatch(p.stem))
    require(vmid in ids, f"VM {vmid} is not in the local PVE inventory")
    for other in ids:
        if other == vmid:
            continue
        before, after = vm_refs(other, runner)
        validate_claims(other, before | after, slots)
        # A running QEMU may retain devices removed from its current config.
        validate_claims(other, live_refs(other, runner, pid_dir, proc), slots)
    check_separate_chains(pci, owners)
    for function in sorted(current_functions):
        check_device(pci, function, pattern if function in owners else None)
    # Verify the sealed per-VM deployment bundle against the live host map
    # and both PVE config views before touching ACS. Do not invoke showcmd
    # from a hook (PVE may activate storage and acquire other resources).
    def verify_deployment():
        recheck()
        verified = runner(["/usr/bin/python3", "-I", GENERATOR, "--vmid", vmid,
                           "--verify-bundle", str(BUNDLES / vmid), "--check-vm",
                           "--expected-config-sha256", expected_digest])
        if verified:
            print(verified.rstrip())
    verify_deployment()
    # Do not call the fleet-wide --from-conf helper on each VM start.
    recheck()
    require_rescan_ready(data, pci)
    output = runner([ACS, "--gpus", ",".join(sorted(claimed)),
                     "--expected-config-sha256", expected_digest])
    if output:
        print(output.rstrip())
    recheck()
    require_rescan_ready(data, pci)
    # ACS must not leave a changed deployment eligible for startup.
    # This is another snapshot, not a lifetime lock or automatic restore.
    verify_deployment()
    recheck()
    require_rescan_ready(data, pci)
    print(f"gpu-p2p-guard: VM {vmid} PASSED: {', '.join(sorted(claimed))}")


def secure_open(path, flags, mode=0o600):
    # Open without blocking before fstat: a FIFO in place of a config,
    # lock or evidence file must not hang a root hook indefinitely.
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, mode)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1
                and not info.st_mode & 0o7022,
                f"{path}: must be a root-owned regular file, not group/world writable")
        return fd
    except BaseException:
        os.close(fd)
        raise


@contextlib.contextmanager
def host_lock(path=LOCK, timeout=60):
    fd = secure_open(path, os.O_RDWR | os.O_CREAT)
    try:
        require(not os.fstat(fd).st_mode & 0o077, "host GPU guard lock must be private")
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                require(time.monotonic() < deadline, "timed out acquiring host GPU guard lock")
                time.sleep(0.1)
        yield
    finally:
        os.close(fd)


def main(argv):
    if len(argv) == 2 and argv[0] == "--validate-config":
        data = config_snapshot(Path(argv[1]))
        owners, _, _ = validate_config(data)
        print(f"Configuration schema/ownership valid: {len(owners)} GPU(s), "
              f"{len(set(owners.values()))} owner(s), P2P_ENABLED={data.get('P2P_ENABLED', 'NO')}")
        print("This is an offline schema check, not a hardware or activation qualification.")
        return 0
    require(len(argv) == 2 and VMID.fullmatch(argv[0]), "expected valid VMID and hook phase")
    if argv[1] != "pre-start":
        return 0
    require(os.geteuid() == 0, "pre-start guard requires root")
    with host_lock():
        require_no_install_transaction()
        data = config_snapshot()
        boot = boot_id()
        def recheck():
            require_no_install_transaction()
            require(config_snapshot() == data and boot_id() == boot,
                    "configuration or boot changed during pre-start; retain any ACS journal")
        guard(argv[0], data, recheck=recheck)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (Refuse, OSError, ValueError, IndexError, subprocess.SubprocessError, re.error) as exc:
        print(f"gpu-p2p-guard: REFUSE: {exc}", file=sys.stderr)
        if isinstance(exc, subprocess.CalledProcessError) and exc.stderr:
            print(exc.stderr.rstrip(), file=sys.stderr)
        sys.exit(1)
