# SPDX-License-Identifier: MIT
"""Synthetic host inventory, allocation and deployment bundle regression tests."""
import copy
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile
import unittest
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


if __name__ == "__main__":
    unittest.main()
