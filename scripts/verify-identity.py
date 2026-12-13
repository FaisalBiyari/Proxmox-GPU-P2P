#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Read-only verification of one reviewed AMD GPU P2P guest deployment."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import stat
import subprocess
import sys
import types
import uuid

PCI = Path("/sys/bus/pci/devices")
KFD = Path("/sys/class/kfd/kfd/topology/nodes")
DRM = Path("/sys/class/drm")
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")
EFI = Path("/sys/firmware/efi")
BDF = re.compile(r"[0-9a-f]{4}:[0-9a-f]{2}:[01][0-9a-f]\.[0-7]")
VMID = re.compile(r"[1-9][0-9]{2,8}")
MEM = 0x200
TYPE = 0x1f00
PREF64 = 0x102000
BAD = 0x30000000
FIELDS = {"bus", "vendor", "device", "class", "db_bar", "bar0", "size0",
          "doorbell", "db_size", "lo", "hi"}
MANIFEST_MAX = 128 * 1024
SOURCE_MAX = 4 * 1024 * 1024
LOG_MAX = 64 * (1 << 20)
ERRORS = re.compile(
    r"beyond doorbell aperture|(?:psp|amdgpu|kfd).*(?:\bkdb\b.*(?:fail|error|timed out)|"
    r"\b(?:fail(?:ed|ure)?|error|timed out|timeout|fault|reset)\b)|"
    r"\bring\b.*\btest\b.*\b(?:fail(?:ed|ure)?|timed out|error)\b|"
    r"gpu.*(?:page fault|reset|hang)|"
    r"(?:DMAR|AMD-Vi|IOMMU).*?(?:fault|error)|"
    r"(?:PCIe Bus Error|AER:.*(?:error|fatal))", re.I)
LOSS = re.compile(r"(?:printk|dmesg|kernel).*?(?:messages? (?:dropped|lost|suppressed)|"
                  r"(?:dropped|lost|suppressed) \d+ messages)|"
                  r"callbacks suppressed", re.I)


class Refuse(RuntimeError):
    pass


def require(ok, reason):
    if not ok:
        raise Refuse(reason)


def trusted_directory(path, private=False):
    uid = os.geteuid()
    require(path.is_absolute() and ".." not in path.parts, "canonical absolute directory required")
    for parent in [path, *path.parents]:
        st = parent.lstat()
        require(stat.S_ISDIR(st.st_mode) and st.st_uid in (0, uid)
                and (not st.st_mode & 0o022 or uid != 0 and parent != path
                     and st.st_uid == 0 and st.st_mode & stat.S_ISVTX),
                f"unsafe verifier directory: {parent}")
    if private:
        st = path.lstat()
        require(st.st_uid == uid and stat.S_IMODE(st.st_mode) == 0o700,
                "report directory must be private and owned by the verifier user (0700)")


def file_snapshot(st):
    return (st.st_dev, st.st_ino, st.st_uid, st.st_gid, st.st_mode,
            st.st_nlink, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def load_compiler(path):
    trusted_directory(path.parent)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        require(stat.S_ISREG(st.st_mode) and st.st_uid in (0, os.geteuid()) and
                st.st_nlink == 1 and not st.st_mode & 0o7022 and 0 < st.st_size <= SOURCE_MAX,
                "unsafe profile compiler companion")
        raw = f.read(SOURCE_MAX + 1)
        require(len(raw) == st.st_size and file_snapshot(st) == file_snapshot(os.fstat(f.fileno())),
                "profile compiler changed while reading")
    module = types.ModuleType("rom_profile")
    module.__file__ = str(path)
    exec(compile(raw, str(path), "exec"), module.__dict__)
    return module


def compiler():
    return load_compiler(Path(__file__).absolute().with_name("compile-rom-profile.py"))


def read_manifest(path, expected_digest, comp):
    require(re.fullmatch(r"[0-9a-f]{64}", expected_digest), "expected lowercase SHA-256")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        require(stat.S_ISREG(st.st_mode) and 0 < st.st_size <= MANIFEST_MAX,
                "manifest must be a bounded regular file")
        data = f.read(MANIFEST_MAX + 1)
        require(len(data) == st.st_size and file_snapshot(st) == file_snapshot(os.fstat(f.fileno())),
                "manifest changed while reading")
    require(0 < len(data) <= MANIFEST_MAX, "empty/oversized manifest")
    require(hashlib.sha256(data).hexdigest() == expected_digest,
            "manifest SHA-256 differs from reviewed host digest")
    return parse_manifest(json.loads(data, object_pairs_hook=comp.no_duplicates), comp)


def parse_manifest(data, comp):
    require(isinstance(data, dict) and set(data) ==
            {"version", "vmid", "hole_start", "hole_size", "upstream_slot", "gpus"},
            "require version-2 guest manifest; regenerate deployment bundle")
    require(type(data["version"]) is int and data["version"] == 2
            and isinstance(data["vmid"], str) and VMID.fullmatch(data["vmid"]),
            "invalid guest manifest version/VMID")
    slot = data["upstream_slot"]
    require(slot is None or type(slot) is int and 1 <= slot <= 30, "invalid upstream slot")
    require(isinstance(data["gpus"], list) and 2 <= len(data["gpus"]) <= 8,
            "expected 2..8 GPU entries")
    profile = {"version": 1, "hole_start": data["hole_start"], "hole_size": data["hole_size"],
               "gpus": []}
    hosts = set()
    extras = {"bdf", "host_bdf", "subsystem_vendor", "subsystem_device"}
    for g in data["gpus"]:
        require(isinstance(g, dict) and set(g) == FIELDS | extras, "invalid GPU manifest fields")
        require(all(type(g[k]) is int for k in FIELDS | {"subsystem_vendor", "subsystem_device"}),
                "generated manifest must use integer PCI metadata")
        require(g["vendor"] == 0x1002 and 0 < g["subsystem_vendor"] < 0xffff
                and 0 <= g["subsystem_device"] < 0xffff, "unsupported AMD PCI/subsystem identity")
        require(isinstance(g["host_bdf"], str) and BDF.fullmatch(g["host_bdf"])
                and g["host_bdf"] not in hosts, "invalid/duplicate host BDF")
        hosts.add(g["host_bdf"])
        require(g["bdf"] == f"0000:{g['bus']:02x}:00.0", "guest BDF differs from profile bus")
        profile["gpus"].append({k: g[k] for k in FIELDS})
    require(type(data["hole_start"]) is int and type(data["hole_size"]) is int,
            "generated aperture must use integers")
    comp.parse(profile)
    require(data["hole_start"] + data["hole_size"] <= 1 << 44,
            "aperture outside supported firmware limit")
    return data


def hexfile(path, digits):
    value = path.read_text().strip()
    require(re.fullmatch(r"0x[0-9a-fA-F]{" + str(digits) + "}", value),
            f"{path}: malformed PCI identity")
    return int(value, 16)


def config(path):
    # No BAR sizing probes, config writes or MMIO. Only the first 256 bytes
    # of standard PCI configuration space are read, once per snapshot.
    with (path / "config").open("rb", buffering=0) as f:
        raw = f.read(256)
    require(len(raw) == 256 and raw[:2] != b"\xff\xff", f"{path.name}: incomplete/inaccessible config space")
    return raw


def u16(raw, offset):
    require(offset + 2 <= len(raw), "truncated PCI config")
    return struct.unpack_from("<H", raw, offset)[0]


def u32(raw, offset):
    require(offset + 4 <= len(raw), "truncated PCI config")
    return struct.unpack_from("<I", raw, offset)[0]


def pcie_type(raw):
    require(u16(raw, 6) & 0x10, "PCI capability list absent")
    pointer = raw[0x34]
    seen = set()
    found = []
    while pointer:
        require(0x40 <= pointer <= 0xfc and pointer % 4 == 0
                and pointer not in seen and pointer + 4 <= len(raw),
                "invalid/truncated PCI capability list")
        seen.add(pointer)
        if raw[pointer] == 0x10:
            found.append((u16(raw, pointer + 2) >> 4) & 0xf)
        pointer = raw[pointer + 1]
    require(len(found) == 1, "missing/ambiguous PCIe capability")
    return found[0]


def resources(path):
    result = []
    for line in (path / "resource").read_text().splitlines():
        parts = line.split()
        require(len(parts) == 3 and all(re.fullmatch(r"0x[0-9a-fA-F]{1,16}", x) for x in parts),
                f"{path.name}: malformed sysfs resource")
        result.append(tuple(int(x, 16) for x in parts))
    require(6 <= len(result) <= 32, f"{path.name}: incomplete/invalid PCI resources")
    return result


def check_range(row, lo, end, label):
    start, last, flags = row
    require(start == lo and last == end - 1 and start > 0
            and flags & TYPE == MEM and flags & PREF64 == PREF64 and not flags & BAD,
            f"{label}: sysfs range/type mismatch: got {start:#x}-{last:#x} flags={flags:#x}, "
            f"expected {lo:#x}-{end-1:#x} enabled 64-bit prefetch")


def identify(path):
    return (hexfile(path / "vendor", 4), hexfile(path / "device", 4),
            hexfile(path / "class", 6) >> 8)


def driver(path):
    try:
        return Path(os.readlink(path / "driver")).name
    except FileNotFoundError:
        return "unbound"


def verify_header(raw, identity, header, label):
    require((u16(raw, 0), u16(raw, 2), u32(raw, 8) >> 16) == identity
            and raw[0x0e] & 0x7f == header, f"{label}: config identity/header mismatch")
    require(u16(raw, 4) & 2, f"{label}: memory decoding disabled")


def verify_gpu(path, g, ident):
    bdf = g["bdf"]
    require(ident == (g["vendor"], g["device"], g["class"]),
            f"{bdf}: vendor/device/class mismatch")
    sub = (hexfile(path / "subsystem_vendor", 4), hexfile(path / "subsystem_device", 4))
    require(sub == (g["subsystem_vendor"], g["subsystem_device"]),
            f"{bdf}: subsystem identity mismatch")
    require(driver(path) == "amdgpu", f"{bdf}: amdgpu not bound")
    raw = config(path)
    verify_header(raw, ident, 0, bdf)
    require((u16(raw, 0x2c), u16(raw, 0x2e)) == sub, f"{bdf}: config subsystem mismatch")
    require(u16(raw, 4) & 4, f"{bdf}: bus mastering disabled")
    bars = resources(path)
    occupied = set()
    for bar, lo, size in ((0, g["bar0"], g["size0"]),
                          (g["db_bar"], g["doorbell"], g["db_size"])):
        check_range(bars[bar], lo, lo + size, f"{bdf} BAR{bar}")
        require(bars[bar+1] == (0, 0, 0), f"{bdf}: unexpected upper-half resource BAR{bar+1}")
        low = u32(raw, 0x10 + 4*bar)
        high = u32(raw, 0x14 + 4*bar)
        require(low & 0xf == 0xc and ((high << 32) | (low & 0xfffffff0)) == lo,
                f"{bdf}: BAR{bar} config type/address mismatch")
        occupied.update((bar, bar+1))
    for i, row in enumerate(bars):
        if i not in occupied:
            require(not row[2] & 0x2000, f"{bdf}: unexpected prefetch resource {i}")
    return {"bdf": bdf, "host_bdf": g["host_bdf"], "driver": "amdgpu",
            "vendor": ident[0], "device": ident[1], "class": ident[2],
            "subsystem_vendor": sub[0], "subsystem_device": sub[1],
            "bar0": g["bar0"], "size0": g["size0"], "db_bar": g["db_bar"],
            "doorbell": g["doorbell"], "db_size": g["db_size"]}


def verify_bridge(path, ident, upstream, primary, secondary, subordinate, lo, end):
    bdf = path.name
    require(ident == (0x104c, 0x8232 if upstream else 0x8233, 0x0604),
            f"{bdf}: virtual switch identity mismatch")
    raw = config(path)
    verify_header(raw, ident, 1, bdf)
    require(pcie_type(raw) == (5 if upstream else 6), f"{bdf}: wrong PCIe port type")
    require(tuple(raw[0x18:0x1b]) == (primary, secondary, subordinate),
            f"{bdf}: primary/secondary/subordinate bus mismatch")
    base, limit = u16(raw, 0x24), u16(raw, 0x26)
    require(base & 0xf == limit & 0xf == 1, f"{bdf}: not a 64-bit prefetch window")
    actual_lo = (u32(raw, 0x28) << 32) | ((base & 0xfff0) << 16)
    actual_hi = (u32(raw, 0x2c) << 32) | ((limit & 0xfff0) << 16) | 0xfffff
    require((actual_lo, actual_hi) == (lo, end-1), f"{bdf}: bridge config window mismatch")
    # Linux bridge resource indices depend on CONFIG_PCI_IOV. Find the
    # unique prefetch window after standard BARs and the expansion ROM.
    windows = [r for r in resources(path)[7:] if r[2] & 0x2000]
    require(len(windows) == 1, f"{bdf}: missing/ambiguous kernel prefetch window")
    check_range(windows[0], lo, end, f"{bdf} prefetch window")
    return {"bdf": bdf, "primary": primary, "secondary": secondary, "subordinate": subordinate,
            "lo": lo, "hi": end, "pcie_type": 5 if upstream else 6}


def pci_snapshot(manifest, pci=PCI):
    paths = {}
    ids = {}
    drivers = {}
    for p in sorted(pci.iterdir()):
        require(BDF.fullmatch(p.name), f"unexpected PCI device entry {p.name}")
        target = p.resolve(strict=True)
        require(target.is_dir() and target.name == p.name, f"{p}: invalid sysfs path")
        paths[p.name] = target
        ids[p.name] = identify(p)
        drivers[p.name] = driver(p)
    gpus = manifest["gpus"]
    expected = {g["bdf"] for g in gpus}
    actual = {b for b, (v, d, c) in ids.items()
              if drivers[b] == "amdgpu" or (v == 0x1002 and c >> 8 in (3, 0x12))
              or c >> 8 == 0x12 or (v in (0x10de, 0x8086) and c >> 8 == 3)}
    require(actual == expected, f"guest GPU inventory mismatch: missing={sorted(expected-actual)} "
            f"unexpected={sorted(actual-expected)}")
    q35 = [b for b, ident in ids.items() if ident == (0x8086, 0x29c0, 0x0600)]
    require(q35 == ["0000:00:00.0"], "expected Q35 host bridge")
    ups = [b for b, ident in ids.items() if ident[:2] == (0x104c, 0x8232)]
    require(len(ups) == 1 and ups[0].startswith("0000:00:") and ups[0].endswith(".0"),
            "expected one upstream switch on root bus")
    up = ups[0]
    if manifest["upstream_slot"] is not None:
        require(up == f"0000:00:{manifest['upstream_slot']:02x}.0", "upstream slot mismatch")
    require(not any(BDF.fullmatch(p.name) for p in paths[up].parents),
            "upstream switch has an unexpected PCI parent")
    down = {f"0000:01:{i:02x}.0" for i in range(len(gpus))}
    require({b for b, ident in ids.items() if ident[:2] == (0x104c, 0x8233)} == down,
            "downstream switch port inventory mismatch")
    require({b for b, p in paths.items() if paths[up] in p.parents} == down | expected,
            "unexpected or missing devices in switch subtree")
    bridges = [verify_bridge(paths[up], ids[up], True, 0, 1, len(gpus)+1,
                             manifest["hole_start"], gpus[-1]["hi"])]
    result = []
    for i, g in enumerate(gpus):
        port = f"0000:01:{i:02x}.0"
        bdf = g["bdf"]
        require(paths[port].parent == paths[up] and paths[bdf].parent == paths[port],
                f"{bdf}: unexpected parent chain")
        bridges.append(verify_bridge(paths[port], ids[port], False, 1, g["bus"], g["bus"],
                                     g["lo"], g["hi"]))
        result.append(verify_gpu(paths[bdf], g, ids[bdf]))
    return {"gpus": result, "bridges": bridges}


def decimal(text, label, max_value=0xffffffff):
    require(re.fullmatch(r"[0-9]{1,10}", text) and int(text) <= max_value,
            f"{label}: invalid unsigned integer")
    return int(text)


def kfd_snapshot(manifest, pci=PCI, kfd=KFD, drm=DRM):
    expected = {g["bdf"]: g for g in manifest["gpus"]}
    result = {}
    gpu_ids, minors = set(), set()
    for node in sorted(kfd.iterdir()):
        require(re.fullmatch(r"0|[1-9][0-9]{0,9}", node.name)
                and int(node.name) <= 0xffffffff and node.is_dir(),
                f"unexpected/noncanonical KFD node {node.name}")
        gpu_id = decimal((node / "gpu_id").read_text().strip(), "gpu_id")
        if gpu_id == 0:  # CPU-only topology node
            continue
        require(gpu_id not in gpu_ids, "duplicate KFD gpu_id")
        gpu_ids.add(gpu_id)
        props = {}
        for line in (node / "properties").read_text().splitlines():
            fields = line.split()
            require(len(fields) == 2 and fields[0] not in props, f"KFD {node.name}: malformed property")
            props[fields[0]] = fields[1]
        domain = decimal(props["domain"], "KFD domain", 0xffff)
        location = decimal(props["location_id"], "KFD location", 0xffff)
        bdf = f"{domain:04x}:{location >> 8:02x}:{(location >> 3) & 31:02x}.{location & 7}"
        require(bdf in expected and bdf not in result, f"unexpected/duplicate KFD GPU {bdf}")
        g = expected[bdf]
        require(decimal(props["vendor_id"], "KFD vendor", 0xffff) == g["vendor"]
                and decimal(props["device_id"], "KFD device", 0xffff) == g["device"],
                f"{bdf}: KFD PCI identity mismatch")
        minor = decimal(props["drm_render_minor"], "KFD render minor", 0xffff)
        require(minor >= 128 and minor not in minors, f"{bdf}: invalid/duplicate render minor")
        minors.add(minor)
        require((drm / f"renderD{minor}" / "device").resolve(strict=True) ==
                (pci / bdf).resolve(strict=True), f"{bdf}: KFD/DRM PCI mapping mismatch")
        result[bdf] = {"node": int(node.name), "gpu_id": gpu_id, "render_minor": minor}
    require(set(result) == set(expected), f"missing KFD GPU nodes: {sorted(set(expected)-set(result))}")
    return result


def kernel_log(runner=subprocess.run):
    result = runner(["/usr/bin/dmesg", "--color=never"], capture_output=True, timeout=30,
                    check=True, stdin=subprocess.DEVNULL,
                    env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"})
    raw = result.stdout
    require(isinstance(raw, bytes) and 0 < len(raw) <= LOG_MAX and not result.stderr,
            "missing/oversized kernel log or dmesg diagnostics")
    text = raw.decode("utf-8", errors="strict")
    require(re.search(r"(?m)^(?:\[[^\]\n]+\]\s*)?Linux version ", text),
            "boot-start marker missing: kernel log may be truncated; not qualified")
    require(not LOSS.search(text), "kernel log contains a possible message-loss marker")
    for line in text.splitlines():
        require(not ERRORS.search(line), f"kernel diagnostic requires review: {line[:400]}")
    return {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw),
            "assessment": "no matching diagnostic in readable boot-start-containing snapshot"}


def boot_id(path=BOOT_ID):
    value = path.read_text().strip()
    parsed = uuid.UUID(value)
    require(str(parsed) == value and parsed.int != 0, "invalid guest boot ID")
    return value


def verify(manifest, pci=PCI, kfd=KFD, drm=DRM, boot=BOOT_ID, efi=EFI, runner=subprocess.run):
    require(not efi.exists(), "UEFI guest is outside the SeaBIOS qualification contract")
    initial_boot = boot_id(boot)
    first = pci_snapshot(manifest, pci)
    nodes = kfd_snapshot(manifest, pci, kfd, drm)
    kernel_log(runner)
    require(first == pci_snapshot(manifest, pci)
            and nodes == kfd_snapshot(manifest, pci, kfd, drm)
            and initial_boot == boot_id(boot) and not efi.exists(),
            "guest identity changed during verification")
    # Recheck diagnostics after the second PCI/KFD snapshot. New messages
    # may have arrived during readback; the final readable snapshot must
    # independently satisfy the error/loss policy. This is still not atomic.
    log = kernel_log(runner)
    require(initial_boot == boot_id(boot) and not efi.exists(),
            "guest identity changed during verification")
    return {"boot_id": initial_boot, **first, "kfd": nodes, "kernel_log": log}


def write_report(path, report):
    trusted_directory(path.parent, private=True)
    raw = report.encode("utf-8")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            os.fchmod(f.fileno(), 0o600)
            require(f.write(raw) == len(raw), "short guest report write")
            f.flush()
            os.fsync(f.fileno())
        dfd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("--manifest", type=Path, required=True)
    p.add_argument("--sha256", required=True, help="independently recorded reviewed host manifest digest")
    p.add_argument("--report", type=Path, help="optional new JSON evidence file; never overwrites")
    args = p.parse_args(argv)
    require(os.geteuid() == 0, "run as root in the guest to read config and kernel diagnostics")
    comp = compiler()
    manifest = read_manifest(args.manifest, args.sha256, comp)
    result = {"version": 1, "vmid": manifest["vmid"], "manifest_sha256": args.sha256,
              **verify(manifest)}
    report = json.dumps(result, indent=2, sort_keys=True, allow_nan=False) + "\n"
    require(boot_id() == result["boot_id"] and read_manifest(args.manifest, args.sha256, comp) == manifest,
            "guest boot or reviewed manifest changed before evidence publication")
    if args.report is not None:
        write_report(args.report, report)
    print(report, end="")
    print(f"VERIFY-IDENTITY: PASS vmid={manifest['vmid']} gpus={len(manifest['gpus'])} "
          f"boot_id={result['boot_id']}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"VERIFY-IDENTITY: FAIL: {exc}", file=sys.stderr)
        sys.exit(1)
