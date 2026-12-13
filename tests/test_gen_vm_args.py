# SPDX-License-Identifier: MIT
"""Synthetic host inventory, allocation and deployment bundle regression tests."""
import copy
import contextlib
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


g = load("generator", "scripts/gen-vm-args.py")
guard = load("guard", "hooks/vm-guard.py")
compiler = load("compiler", "scripts/compile-rom-profile.py")
A, B = "0000:26:00.0", "0000:29:00.0"
BR = "0000:01:00.0"
BASE = 0xc0000000000
S = 32 << 30
D = 2 << 20
DATA = {"GPUS": f"{A} {B}", "P2P_VMIDS": "1003", "GPU_REGEX": "1002:73a1",
        "SET_A": f"{A} {B}", "OWNER_1003": "SET_A", "P2P_ENABLED": "NO",
        "BAR0_SIZE_STR": "32G"}


def item(base, length=S, doorbell=D, bdf=A):
    return {"bdf": bdf, "bar0": base, "size0": length, "db_size": doorbell,
            "vendor": 0x1002, "device": 0x73a1, "class": 0x0300}


class SolverTests(unittest.TestCase):
    def solve(self, entries, floor=4*g.GIB, limit=1<<44, extra=g.GIB):
        profile = g.solve(entries, 2, floor, limit, extra)
        compiler.parse(profile)
        return profile

    def test_two_adjacent_bars(self):
        p = self.solve([item(BASE), item(BASE+S, bdf=B)])
        self.assertLess(p["gpus"][0]["doorbell"], BASE)
        self.assertGreaterEqual(p["gpus"][1]["doorbell"], BASE+2*S)

    def test_three_adjacent_unsolvable(self):
        with self.assertRaises(g.Refuse):
            self.solve([item(BASE+i*S, bdf=f"0000:{i+16:02x}:00.0") for i in range(3)])

    def test_different_sizes(self):
        p = self.solve([item(BASE), item(BASE+2*S, length=S//2, doorbell=4*D, bdf=B)])
        self.assertEqual([e["size0"] for e in p["gpus"]], [S, S//2])
        self.assertEqual([e["db_size"] for e in p["gpus"]], [D, 4*D])

    def test_doorbell_alignment(self):
        p = self.solve([item(BASE, length=g.GIB, doorbell=2*g.GIB),
                        item(BASE+8*g.GIB, length=g.GIB, doorbell=2*g.GIB, bdf=B)])
        self.assertTrue(all(e["doorbell"] % e["db_size"] == 0 for e in p["gpus"]))

    def test_aperture_boundary(self):
        p = self.solve([item(BASE-S), item(BASE+S, bdf=B)])
        lo, size = p["hole_start"], p["hole_size"]
        self.assertEqual(lo % size, 0)
        self.assertGreaterEqual(lo+size, p["gpus"][-1]["hi"]+g.GIB)

    def test_no_aperture_below_floor(self):
        with self.assertRaises(g.Refuse):
            self.solve([item(BASE), item(BASE+S,bdf=B)], floor=BASE)

    def test_address_width(self):
        with self.assertRaises(g.Refuse):
            self.solve([item(BASE), item(BASE+2*S,bdf=B)], limit=1<<43)

    def test_overlap(self):
        with self.assertRaises(g.Refuse):
            self.solve([item(BASE), item(BASE,bdf=B)])

    def test_eight_gpus(self):
        p = self.solve([item(BASE+i*2*S,bdf=f"0000:{i+16:02x}:00.0") for i in range(8)])
        self.assertEqual([e["bus"] for e in p["gpus"]], list(range(2,10)))

    def test_reference_four_gpu_strides(self):
        entries = [item(BASE+i*S,bdf=f"0000:{16+i:02x}:00.0")
                   for i in (0,2,3,5)]
        p = self.solve(entries)
        self.assertEqual([e["bar0"] for e in p["gpus"]], [e["bar0"] for e in entries])
        self.assertEqual(p, self.solve(entries))

    def test_reject_inputs(self):
        for x in (f"{A},{A}", f"{A},", f"{A},29:00.0", f"{A},0000:26:00.1",
                  f"{A},0000:FF:00.0", "bad"):
            with self.subTest(x=x), self.assertRaises(g.Refuse):
                g.canonical_gpus(x)
        for x in ("1.5G", "0", "32GB", "-1", "18446744073709551616"):
            with self.subTest(x=x), self.assertRaises(g.Refuse):
                g.size_arg(x)


class InventoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.pci = self.root/"pci"
        self.pci.mkdir()
        self.bridge = self.root/BR
        self.bridge.mkdir()
        (self.bridge/"class").write_text("0x060400\n")
        (self.pci/BR).symlink_to(self.bridge)
        # Deliberately reverse physical BAR order vs BDF order.
        self.devices = {A: self.add(A, BASE+2*S), B: self.add(B, BASE)}
        self.meta = {"vmid": "1003", "guest_phys_bits": 44, "guest_reserved_end": 64*g.GIB,
                     "extra_high_mmio": g.GIB, "db_bar": 2, "chassis_start": 41,
                     "upstream_slot": None, "rom": "/var/lib/vz/template/qemu/seabios-p2p-1003.bin",
                     "debug_log": "/var/log/proxmox-gpu-p2p/vm-1003.log"}

    def add(self, bdf, base):
        d = self.bridge/bdf
        d.mkdir()
        (self.pci/bdf).symlink_to(d)
        for k,v in (("vendor","0x1002"),("device","0x73a1"),("class","0x030000"),
                    ("subsystem_vendor","0x1002"),("subsystem_device","0x0001")):
            (d/k).write_text(v+"\n")
        i = int(bdf[5:7],16)
        bars = [[base,base+S-1,0x102200],[0,0,0],
                [0x100000000+i*D,0x100000000+(i+1)*D-1,0x102200],[0,0,0],
                [0,0,0],[0,0,0]]
        self.write_bars(d,bars)
        grp = self.root/("group-"+bdf)
        (grp/"devices").mkdir(parents=True)
        (grp/"devices"/bdf).symlink_to(d)
        (d/"iommu_group").symlink_to(grp)
        (d/"driver").symlink_to("/sys/bus/pci/drivers/vfio-pci")
        return d

    def write_bars(self,d,bars):
        (d/"resource").write_text("".join(" ".join(f"{v:#018x}" for v in row)+"\n" for row in bars))

    def read(self,data=DATA,selected=None,assertion=None):
        return g.inventory(data,"1003",{A,B} if selected is None else selected,2,self.pci,guard,assertion)

    def files(self):
        return g.artifacts(self.meta,DATA,self.read(),compiler)

    def test_sorted_inventory_and_guest_mapping(self):
        self.assertEqual([e["bdf"] for e in self.read()],[B,A])
        files=self.files()
        manifest=json.loads(files["guest-expected.json"])
        profile=json.loads(files["profile.json"])
        self.assertEqual(manifest["version"],2)
        self.assertEqual(manifest["vmid"],"1003")
        self.assertEqual(manifest["hole_start"],profile["hole_start"])
        self.assertEqual(manifest["hole_size"],profile["hole_size"])
        guest=manifest["gpus"]
        self.assertEqual(guest[0]["subsystem_vendor"],0x1002)
        self.assertEqual(guest[0]["subsystem_device"],1)
        self.assertEqual(guest[0]["host_bdf"], B)
        self.assertEqual(guest[0]["bdf"], "0000:02:00.0")
        self.assertEqual(files["verify-identity.args"],
                         "--manifest guest-expected.json --sha256 " +
                         g.digest(files["guest-expected.json"]) + "\n")
        self.assertIn(f"vfio-pci,host={B},bus=dsp0,addr=0x0,rombar=0",files["qemu-args.txt"])
        self.assertNotIn("pci-hole64-start",files["qemu-args.txt"])
        self.assertEqual(files,self.files())

    def test_subset_rejected(self):
        with self.assertRaises(g.Refuse):
            self.read(selected={A})

    def test_wrong_bar_flags(self):
        bars=g.resources(self.devices[A])
        bars[0][2]=0x2200
        self.write_bars(self.devices[A],bars)
        with self.assertRaises(g.Refuse):
            self.read()

    def test_zero_padded_bar(self):
        bars=g.resources(self.devices[A])
        bars[0]=[0,S-1,0x102200]
        self.write_bars(self.devices[A],bars)
        with self.assertRaises(g.Refuse):
            self.read()

    def test_bad_upper_half(self):
        bars=g.resources(self.devices[A])
        bars[1]=[1,2,0]
        self.write_bars(self.devices[A],bars)
        with self.assertRaises(g.Refuse):
            self.read()

    def test_extra_prefetch(self):
        bars=g.resources(self.devices[A])
        bars[4]=[0x200000000,0x200000000+D-1,0x102200]
        self.write_bars(self.devices[A],bars)
        with self.assertRaises(g.Refuse):
            self.read()

    def test_identity_drift(self):
        (self.devices[A]/"device").write_text("0x1234")
        with self.assertRaises(g.Refuse):
            self.read()

    def test_broad_regex_cannot_admit_non_amd_gpu(self):
        (self.devices[A]/"vendor").write_text("0x10de")
        with self.assertRaisesRegex(g.Refuse, "identity/class"):
            self.read(data={**DATA, "GPU_REGEX": ".*"})

    def test_invalid_subsystem_cannot_generate_unverifiable_manifest(self):
        for name, value in (("subsystem_vendor","0x0000"),
                            ("subsystem_vendor","0xffff"),
                            ("subsystem_device","0xffff")):
            with self.subTest(name=name, value=value):
                path = self.devices[A]/name
                before = path.read_text()
                path.write_text(value)
                with self.assertRaisesRegex(g.Refuse, "subsystem identity"):
                    self.read()
                path.write_text(before)

    def test_partitioned_device_refused(self):
        for name, value in (("physfn", ""), ("sriov_numvfs","1"), ("virtfn0","")):
            with self.subTest(name=name):
                path = self.devices[A]/name
                path.write_text(value)
                with self.assertRaises(g.Refuse):
                    self.read()
                path.unlink()

    def test_deployment_requires_distinct_slots_and_supported_count(self):
        for selected in ({A}, {A, "0000:26:00.1"}):
            text = " ".join(sorted(selected))
            data = {**DATA, "GPUS": text, "SET_A": text}
            with self.subTest(selected=selected), self.assertRaisesRegex(g.Refuse, "distinct physical PCI slots"):
                self.read(data=data, selected=selected)

    def test_wrong_driver(self):
        d=self.devices[A]/"driver"
        d.unlink()
        d.symlink_to("/sys/bus/pci/drivers/amdgpu")
        with self.assertRaises(g.Refuse):
            self.read()

    def test_foreign_group(self):
        group=(self.devices[A]/"iommu_group").resolve()
        (group/"devices"/"0000:77:00.0").symlink_to(self.devices[B])
        with self.assertRaises(g.Refuse):
            self.read()

    def test_assertion_and_recovery_map(self):
        with self.assertRaises(g.Refuse):
            self.read(assertion=4*D)
        data={**DATA,"BAR_RESCAN_EXPECTED_SET_A":f"{A}={BASE:#x} {B}={BASE+2*S:#x}"}
        with self.assertRaises(g.Refuse):
            self.read(data=data)

    def test_physical_overlap(self):
        bars=g.resources(self.devices[A])
        bars[0]=[BASE,BASE+S-1,0x102200]
        self.write_bars(self.devices[A],bars)
        with self.assertRaises(g.Refuse):
            self.read()

    def test_write_and_verify_bundle(self):
        target=self.root/"bundle"
        files=self.files()
        with patch.object(g,"checked_directory"), \
             patch.object(guard,"secure_open",side_effect=lambda p, flags: os.open(p,flags)):
            g.write_bundle(target,files)
            self.assertEqual(g.verify_bundle(target,DATA,"1003",self.pci,guard,compiler)[0],self.meta)
            with self.assertRaises(FileExistsError):
                g.write_bundle(target,files)
            (target/"qemu-args.txt").write_text("changed")
            with self.assertRaises(g.Refuse):
                g.verify_bundle(target,DATA,"1003",self.pci,guard,compiler)

    @contextlib.contextmanager
    def fixture_files(self):
        # Stub production root ancestry/ownership only; keep actual
        # descriptor reads, writes, fsync, hashes and marker semantics.
        with patch.object(g, "checked_directory"), \
             patch.object(guard, "secure_open", side_effect=lambda p, flags: os.open(
                 p, flags | os.O_NOFOLLOW | os.O_NONBLOCK)):
            yield

    def bundle(self):
        target = self.root / "bundle"
        g.write_bundle(target, self.files())
        return target

    def verify(self, target):
        return g.verify_bundle(target, DATA, "1003", self.pci, guard, compiler)

    def rom_meta(self):
        rom = self.root / "rom-1003.bin"
        rom.write_bytes(b"\0" * g.ROM_BYTES)
        return {**self.meta, "rom": str(rom)}

    def test_bundle_incomplete_or_extra_members_refused(self):
        with self.fixture_files():
            target = self.bundle()
            for name in (".bundle-pending", ".seal-pending", "unexpected"):
                p = target / name
                p.touch()
                with self.subTest(name=name), self.assertRaises(g.Refuse):
                    self.verify(target)
                p.unlink()
            (target / ".bundle-pending").symlink_to(self.root / "absent")
            with self.assertRaises(g.Refuse):
                self.verify(target)

    def test_bundle_modes_and_bounded_reads(self):
        with self.fixture_files():
            target = self.bundle()
            target.chmod(0o755)
            with self.assertRaisesRegex(g.Refuse, "private"):
                self.verify(target)
            target.chmod(0o700)
            path = target / "host-map.json"
            path.chmod(0o644)
            with self.assertRaisesRegex(g.Refuse, "private"):
                self.verify(target)
            path.chmod(0o600)
            path.write_bytes(b"x" * (g.MAX_BUNDLE_FILE+1))
            with self.assertRaisesRegex(g.Refuse, "size"):
                self.verify(target)

    def test_bundle_symlink_hardlink_fifo_refused(self):
        with self.fixture_files():
            target = self.bundle()
            path = target / "profile.json"
            other = self.root / "other"
            path.rename(other)
            for make in (lambda: path.symlink_to(other), lambda: os.link(other,path),
                         lambda: os.mkfifo(path)):
                make()
                with self.assertRaises((g.Refuse,OSError)):
                    self.verify(target)
                path.unlink()

    def test_stable_read_refuses_same_size_metadata_drift(self):
        path = self.root / "data"
        path.write_text("abc")
        fd = os.open(path,os.O_RDONLY)
        original = os.fstat(fd)
        altered = SimpleNamespace(**{k:getattr(original,k) for k in (
            "st_dev","st_ino","st_uid","st_gid","st_mode","st_nlink","st_size","st_mtime_ns","st_ctime_ns")})
        altered.st_mtime_ns += 1
        with patch.object(g.os,"fstat",side_effect=[original,altered]):
            with self.assertRaisesRegex(g.Refuse,"changed while reading"):
                g.stable_bytes(fd,100,"fixture")

    def test_generation_failure_leaves_pending_and_no_verification(self):
        with self.fixture_files():
            target = self.root/"bundle"
            real_write = g.write_new
            def fail(path,text):
                if path.name == "guest-expected.json":
                    raise OSError("injected write failure")
                real_write(path,text)
            with patch.object(g,"write_new",side_effect=fail):
                with self.assertRaisesRegex(OSError,"injected"):
                    g.write_bundle(target,self.files())
            self.assertTrue((target/".bundle-pending").exists())
            with self.assertRaisesRegex(g.Refuse,"incomplete"):
                self.verify(target)

    def test_generation_final_sync_failure_restores_marker(self):
        with self.fixture_files():
            target = self.root/"bundle"
            real_sync = g.sync_dir
            failed = False
            def fail_once(path):
                nonlocal failed
                if path == target and not (target/".bundle-pending").exists() and not failed:
                    failed = True
                    raise OSError("final directory fsync failed")
                real_sync(path)
            with patch.object(g,"sync_dir",side_effect=fail_once):
                with self.assertRaisesRegex(OSError,"fsync"):
                    g.write_bundle(target,self.files())
            self.assertTrue(failed)
            self.assertTrue((target/".bundle-pending").exists())
            with self.assertRaises(g.Refuse):
                self.verify(target)

    def test_generation_late_drift_blocks_publication(self):
        with self.fixture_files():
            target = self.root/"bundle"
            def drift():
                (target/"profile.json").write_text("unreviewed")
            with self.assertRaisesRegex(g.Refuse,"changed before publication"):
                g.write_bundle(target,self.files(),recheck=drift)
            self.assertTrue((target/".bundle-pending").exists())

    def test_verify_bundle_refuses_drift_between_inventory_snapshots(self):
        with self.fixture_files():
            target=self.bundle()
            observed=self.read()
            changed=copy.deepcopy(observed)
            changed[0]["bar0"] += S
            with patch.object(g,"inventory",side_effect=[observed,changed]):
                with self.assertRaisesRegex(g.Refuse,"PCI map changed"):
                    self.verify(target)

    def test_seal_success_and_exclusive_no_overwrite(self):
        with self.fixture_files():
            target=self.bundle()
            meta=self.rom_meta()
            g.seal_rom(target,meta,guard,lambda:None,hashlib.sha256(b"\0"*g.ROM_BYTES).hexdigest())
            receipt=target/"ROM.sha256"
            self.assertEqual(receipt.read_text(),g.rom_digest(meta,guard))
            self.assertEqual(stat.S_IMODE(receipt.stat().st_mode),0o600)
            self.assertFalse((target/".seal-pending").exists())
            with self.assertRaisesRegex(g.Refuse,"already sealed"):
                g.seal_rom(target,meta,guard,lambda:None,hashlib.sha256(b"\0"*g.ROM_BYTES).hexdigest())

    def test_seal_refuses_unreviewed_digest_before_marker(self):
        with self.fixture_files():
            target=self.bundle()
            meta=self.rom_meta()
            for digest in ("0"*64, "invalid", None):
                with self.subTest(digest=digest), self.assertRaises(g.Refuse):
                    g.seal_rom(target,meta,guard,lambda:None,digest)
                self.assertFalse((target/".seal-pending").exists())
                self.assertFalse((target/"ROM.sha256").exists())

    def test_seal_cli_digest_required_and_only_for_seal(self):
        with patch.object(g.os,"geteuid",return_value=0), \
             patch.object(g,"locked_companions",side_effect=AssertionError("must refuse before locking")):
            for args in (["--seal-rom","/unused"],
                         ["--seal-rom","/unused","--rom-sha256","bad"],
                         ["--verify-bundle","/unused","--rom-sha256","0"*64]):
                with self.subTest(args=args), self.assertRaisesRegex(g.Refuse,"--rom-sha256"):
                    g.main(["--vmid","1003",*args])

    def test_seal_rom_drift_leaves_pending(self):
        with self.fixture_files():
            target=self.bundle()
            meta=self.rom_meta()
            def drift():
                if (target/"ROM.sha256").exists():
                    Path(meta["rom"]).write_bytes(b"\1"*g.ROM_BYTES)
            with self.assertRaisesRegex(g.Refuse,"changed during sealing"):
                g.seal_rom(target,meta,guard,drift,hashlib.sha256(b"\0"*g.ROM_BYTES).hexdigest())
            self.assertTrue((target/".seal-pending").exists())
            with self.assertRaisesRegex(g.Refuse,"incomplete ROM seal"):
                self.verify(target)

    def test_seal_final_sync_failure_restores_marker(self):
        with self.fixture_files():
            target=self.bundle()
            meta=self.rom_meta()
            real_sync=g.sync_dir
            failed=False
            def fail_once(path):
                nonlocal failed
                if path == target and (target/"ROM.sha256").exists() and not (target/".seal-pending").exists() and not failed:
                    failed=True
                    raise OSError("final seal fsync failed")
                real_sync(path)
            with patch.object(g,"sync_dir",side_effect=fail_once):
                with self.assertRaisesRegex(OSError,"seal fsync"):
                    g.seal_rom(target,meta,guard,lambda:None,hashlib.sha256(b"\0"*g.ROM_BYTES).hexdigest())
            self.assertTrue(failed)
            self.assertTrue((target/".seal-pending").exists())
            with self.assertRaises(g.Refuse):
                self.verify(target)

    def test_caller_configuration_mismatch_refused_before_pci(self):
        with patch.object(g.os,"geteuid",return_value=0), \
             patch.object(g,"locked_companions",side_effect=lambda _: contextlib.nullcontext((guard,compiler))), \
             patch.object(guard,"require_no_rescan_failure"), \
             patch.object(guard,"config_snapshot",return_value=DATA), \
             patch.object(g,"inventory",side_effect=AssertionError("must not inspect PCI")):
            with self.assertRaisesRegex(g.Refuse,"configuration differs from caller"):
                g.main(["--vmid","1003","--verify-bundle","/unused",
                        "--expected-config-sha256","0"*64])

    def test_generation_late_configuration_drift_leaves_pending(self):
        target=self.root/"bundle"
        changed=dict(DATA,P2P_ENABLED="YES")
        with self.fixture_files(), patch.object(g.os,"geteuid",return_value=0), \
             patch.object(g,"locked_companions",side_effect=lambda _: contextlib.nullcontext((guard,compiler))), \
             patch.object(guard,"require_no_rescan_failure"), \
             patch.object(guard,"config_snapshot",side_effect=[DATA,DATA,changed]), \
             patch.object(g,"PCI",self.pci), patch.object(g,"stopped"):
            with self.assertRaisesRegex(g.Refuse,"configuration or boot changed"):
                g.main(["--vmid","1003","--gpus",f"{A},{B}",
                        "--guest-phys-bits","44","--guest-reserved-end",str(64*g.GIB),
                        "--output-dir",str(target)])
            self.assertTrue((target/".bundle-pending").exists())
            with self.assertRaisesRegex(g.Refuse,"incomplete"):
                self.verify(target)

    def test_stale_host_bar_map(self):
        target=self.root/"bundle"
        files=self.files()
        with patch.object(g,"checked_directory"), \
             patch.object(guard,"secure_open",side_effect=lambda p, flags: os.open(p,flags)):
            g.write_bundle(target,files)
            bars=g.resources(self.devices[A])
            bars[0]=[BASE+4*S,BASE+5*S-1,0x102200]
            self.write_bars(self.devices[A],bars)
            with self.assertRaises(g.Refuse):
                g.verify_bundle(target,DATA,"1003",self.pci,guard,compiler)

    def test_effective_command_and_collision(self):
        argv=shlex.split(self.files()["qemu-args.txt"])
        config="bios: seabios\nmachine: q35\nmemory: 4096\nargs: "+shlex.join(argv)+"\n"
        extra=[]
        def runner(cmd):
            if cmd[1]=="config":
                return config
            return shlex.join(["/usr/bin/kvm",*extra,*argv])
        g.verify_vm("1003",argv,guard,self.meta,runner=runner,effective=True)
        extra.extend(["-device","pci-bridge,id=other,chassis_nr=41"])
        with self.assertRaisesRegex(g.Refuse,"chassis collision"):
            g.verify_vm("1003",argv,guard,self.meta,runner=runner,effective=True)

    def test_effective_command_rejects_alias_and_json_duplicates(self):
        argv=shlex.split(self.files()["qemu-args.txt"])
        config="bios: seabios\nmachine: q35\nmemory: 4096\nargs: "+shlex.join(argv)+"\n"
        # All are valid alternate option/device syntaxes or redundant globals.
        # A set-only GPU ownership check would miss a duplicate identical BDF.
        extras = [
            ["--bios", "/tmp/other.bin"],
            ["--device", "vfio-pci,host="+A],
            ["-device", "driver=vfio-pci,host="+A],
            ["-device", json.dumps({"driver":"vfio-pci","host":A})],
            ["--global", "q35-pcihost.pci-hole64-size=0x1"],
            ["--device", "pci-bridge,id=other,chassis_nr=41"],
        ]
        for extra in extras:
            def runner(cmd):
                return config if cmd[1]=="config" else shlex.join(["/usr/bin/kvm",*argv,*extra])
            with self.subTest(extra=extra), self.assertRaises((g.Refuse, guard.Refuse)):
                g.verify_vm("1003",argv,guard,self.meta,runner=runner,effective=True)

    def test_effective_command_query_failure(self):
        argv=shlex.split(self.files()["qemu-args.txt"])
        config="bios: seabios\nmachine: q35\nmemory: 4096\nargs: "+shlex.join(argv)+"\n"
        def runner(cmd):
            if cmd[1]=="config":
                return config
            raise guard.Refuse("qm showcmd failed")
        with self.assertRaisesRegex(guard.Refuse,"qm showcmd failed"):
            g.verify_vm("1003",argv,guard,self.meta,runner=runner,effective=True)

    def test_legacy_chassis_wrapper_rejects_invalid_arguments(self):
        for args in ([], ["0"], ["1003", "extra"], ["../1003"], ["1003;id"]):
            with self.subTest(args=args):
                r=subprocess.run(["/bin/bash",str(ROOT/"scripts/chassis-check.sh"),*args],
                                 capture_output=True,text=True,timeout=5)
                self.assertEqual(r.returncode,2)
                self.assertIn("Usage:",r.stderr)
                self.assertNotIn("free chassis",r.stdout)

    def test_vm_config_mismatch(self):
        argv=shlex.split(self.files()["qemu-args.txt"])
        config="machine: q35\nmemory: 4096\nargs: "+shlex.join(argv)+"\n"
        for text in (config.replace("q35\n","i440fx\n"),config.replace("4096","999999"),
                     config+"hostpci0: 26:00.0\n",config.replace("rombar=0","rombar=1")):
            with self.subTest(text=text), self.assertRaises(g.Refuse):
                g.vm_config_args(text,argv,self.meta)

    def test_unique_paths(self):
        self.assertNotEqual(g.paths("1002"),g.paths("1003"))
        for name in ("/tmp/shared.bin","/tmp/../tmp/rom-1003.bin","/tmp/rom-1003.bin;id"):
            with self.assertRaises(g.Refuse):
                g.paths("1003",rom=name)

    def test_stopped_required(self):
        with patch.object(guard, "PID_DIR", self.root):
            g.stopped("1003",guard,runner=lambda args:"status: stopped")
            with self.assertRaises(g.Refuse):
                g.stopped("1003",guard,runner=lambda args:"status: running")
            (self.root/"1003.pid").touch()
            with self.assertRaises(g.Refuse):
                g.stopped("1003",guard,runner=lambda args:"status: stopped")
            (self.root/"1003.pid").unlink()
            (self.root/"1003.pid").symlink_to(self.root/"missing")
            with self.assertRaises(g.Refuse):
                g.stopped("1003",guard,runner=lambda args:"status: stopped")

    def test_rom_digest_changes(self):
        rom=self.root/"rom-1003.bin"
        meta={**self.meta,"rom":str(rom)}
        rom.write_bytes(b"\0"*262144)
        with patch.object(g,"checked_directory"), \
             patch.object(guard,"secure_open",side_effect=lambda p,flags: os.open(p,flags)):
            before=g.rom_digest(meta,guard)
            rom.write_bytes(b"\1"*262144)
            self.assertNotEqual(before,g.rom_digest(meta,guard))
            rom.write_bytes(b"bad")
            with self.assertRaises(g.Refuse):
                g.rom_digest(meta,guard)


class CompanionTests(unittest.TestCase):
    def test_installed_companion_never_falls_back(self):
        with patch.object(g,"HERE",Path("/usr/local/sbin")):
            self.assertEqual(g.guard_path(),Path("/usr/local/sbin/gpu-p2p-vm-guard.py"))
        with patch.object(g,"HERE",ROOT/"scripts"):
            self.assertEqual(g.guard_path(),ROOT/"hooks/vm-guard.py")

    def test_loader_refuses_fifo_symlink_writable_and_hardlink(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(g,"checked_directory"):
            path=Path(tmp)/"module.py"
            target=Path(tmp)/"target.py"
            target.write_text("raise RuntimeError('must not execute')\n")
            for make in (lambda:os.mkfifo(path), lambda:path.symlink_to(target),
                         lambda:os.link(target,path)):
                make()
                with self.assertRaises((g.Refuse,OSError)):
                    g.load("fixture",path)
                path.unlink()
            path.write_text("raise RuntimeError('must not execute')\n")
            path.chmod(0o666)
            with self.assertRaises(g.Refuse):
                g.load("fixture",path)

    def test_load_executes_checked_bytes_not_cached_bytecode(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(g,"checked_directory"):
            path=Path(tmp)/"module.py"
            path.write_text("VALUE = 23\n")
            real_fstat=os.fstat
            def rooted(fd):
                st=real_fstat(fd)
                fields=("st_dev","st_ino","st_gid","st_mode","st_nlink","st_size","st_mtime_ns","st_ctime_ns")
                return SimpleNamespace(st_uid=0,**{k:getattr(st,k) for k in fields})
            # Simulate root-owned fixture in unprivileged CI. The bytes are
            # read from a real descriptor and compiled directly.
            with patch.object(g.os,"fstat",side_effect=rooted):
                self.assertEqual(g.load("fixture",path).VALUE,23)

    def test_lock_order_and_hook_verification_does_not_reacquire(self):
        for mutating in (True,False):
            events=[]
            @contextlib.contextmanager
            def lock(label):
                events.append("enter "+label)
                try:
                    yield
                finally:
                    events.append("exit "+label)
            bootstrap=SimpleNamespace(host_lock=lambda:lock("host"))
            acs=SimpleNamespace(locked_state=lambda:lock("acs"))
            def load_current(name,path):
                events.append(name)
                return acs if name=="p2p_lock_acs" else bootstrap
            def companions():
                self.assertEqual(events[-1],"enter acs")
                events.append("current companions")
                return guard,compiler
            with patch.object(g,"load",side_effect=load_current), \
                 patch.object(g,"companions",side_effect=companions):
                with g.locked_companions(mutating) as pair:
                    self.assertEqual(pair,(guard,compiler))
                    events.append("body")
            expected=["p2p_lock_guard"]
            if mutating: expected+=["enter host"]
            expected+=["p2p_lock_acs","enter acs","current companions","body","exit acs"]
            if mutating: expected+=["exit host"]
            self.assertEqual(events,expected)


if __name__ == "__main__":
    unittest.main()
