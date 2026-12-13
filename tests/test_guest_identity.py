# SPDX-License-Identifier: MIT
"""Synthetic guest PCI configuration, sysfs, KFD and kernel-log tests."""
import copy
import hashlib
import importlib.util
import json
import os
import py_compile
import stat
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("guest_identity", ROOT / "scripts/verify-identity.py")
v = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(v)
COMP = v.compiler()
PROFILE = json.loads((ROOT / "tests/fixtures/synthetic-rom-profile.json").read_text())
LO, SIZE, GPUS = COMP.parse(PROFILE)
UP = "0000:00:05.0"
BOOT = "00000000-0000-0000-0000-000000000001"
CLEAN = b"[    0.000000] Linux version 6.17.0-fixture\n[    2.000000] amdgpu: initialized\n"


def manifest():
    return {"version": 2, "vmid": "1003", "hole_start": LO, "hole_size": SIZE,
            "upstream_slot": 5, "gpus": [
                {**g, "bdf": f"0000:{g['bus']:02x}:00.0",
                 "host_bdf": f"0000:{0x26+i*3:02x}:00.0",
                 "subsystem_vendor": 0x1002, "subsystem_device": 0x1234}
                for i, g in enumerate(GPUS)]}


class ManifestTests(unittest.TestCase):
    def test_companion_loader_ignores_stale_bytecode(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"compiler.py"
            path.write_text("VALUE=1\n")
            old=path.stat()
            py_compile.compile(str(path),doraise=True)
            path.write_text("VALUE=2\n")
            os.utime(path,ns=(old.st_atime_ns,old.st_mtime_ns))
            self.assertEqual(v.load_compiler(path).VALUE,2)

    def test_companion_loader_refuses_symlink_hardlink_fifo_and_writable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            path=root/"compiler.py"
            other=root/"other.py"
            other.write_text("raise RuntimeError('must not run')\n")
            for make in (lambda:path.symlink_to(other),lambda:os.link(other,path),
                         lambda:os.mkfifo(path)):
                make()
                with self.subTest(make=make), self.assertRaises((OSError,v.Refuse)):
                    v.load_compiler(path)
                path.unlink()
            path.write_text("raise RuntimeError('must not run')\n")
            path.chmod(0o666)
            with self.assertRaises(v.Refuse):
                v.load_compiler(path)

    def test_report_is_exclusive_private_and_refuses_unsafe_parent(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory=Path(tmp)
            path=directory/"report.json"
            v.write_report(path,"{}\n")
            self.assertEqual(path.read_text(),"{}\n")
            self.assertEqual(stat.S_IMODE(path.stat().st_mode),0o600)
            with self.assertRaises(FileExistsError):
                v.write_report(path,"changed")
            directory.chmod(0o755)
            with self.assertRaises(v.Refuse):
                v.write_report(directory/"other","{}\n")

    def test_report_directory_sync_failure_removes_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"report.json"
            real_sync=os.fsync
            def fail_dir(fd):
                if stat.S_ISDIR(os.fstat(fd).st_mode):
                    raise OSError("injected report directory sync failure")
                real_sync(fd)
            with patch.object(v.os,"fsync",side_effect=fail_dir):
                with self.assertRaisesRegex(OSError,"report directory sync"):
                    v.write_report(path,"{}\n")
            self.assertFalse(path.exists())

    def test_generated_profile_contract(self):
        m = manifest()
        self.assertEqual(v.parse_manifest(m, COMP), m)

    def test_invalid_manifest(self):
        for key, value in (("version", 1), ("vmid", "0"), ("upstream_slot", True),
                           ("hole_size", 3 << 30), ("hole_start", "0xc0000000000"),
                           ("gpus", [])):
            with self.subTest(key=key), self.assertRaises((ValueError, v.Refuse)):
                v.parse_manifest({**manifest(), key: value}, COMP)

    def test_duplicate_and_wrong_gpu_identity(self):
        for key, value in (("host_bdf", manifest()["gpus"][0]["host_bdf"]),
                           ("bdf", "0000:02:00.0"), ("vendor", 0x10de),
                           ("subsystem_vendor", 0xffff), ("size0", True),
                           ("doorbell", manifest()["gpus"][0]["doorbell"])):
            m = manifest()
            m["gpus"][1][key] = value
            with self.subTest(key=key), self.assertRaises((ValueError, v.Refuse)):
                v.parse_manifest(m, COMP)

    def test_symlink_and_fifo_manifest_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p/"real").write_text("{}")
            (p/"link").symlink_to(p/"real")
            os.mkfifo(p/"fifo")
            with self.assertRaises(OSError):
                v.read_manifest(p/"link", "0"*64, COMP)
            with self.assertRaises(v.Refuse):
                v.read_manifest(p/"fifo", "0"*64, COMP)

    def test_digest_and_duplicate_json_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "manifest.json"
            raw = json.dumps(manifest()).encode()
            p.write_bytes(raw)
            digest = hashlib.sha256(raw).hexdigest()
            self.assertEqual(v.read_manifest(p, digest, COMP), manifest())
            with self.assertRaisesRegex(v.Refuse, "SHA-256"):
                v.read_manifest(p, "0"*64, COMP)
            raw = b'{"version":2,' + raw[1:]
            p.write_bytes(raw)
            with self.assertRaises(ValueError):
                v.read_manifest(p, hashlib.sha256(raw).hexdigest(), COMP)


class GuestTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.pci = self.root / "pci"
        self.phys = self.root / "physical" / "pci0000:00"
        self.kfd = self.root / "kfd"
        self.drm = self.root / "drm"
        for d in (self.pci, self.phys, self.kfd, self.drm):
            d.mkdir(parents=True)
        self.boot = self.root / "boot_id"
        self.boot.write_text(BOOT + "\n")
        self.efi = self.root / "efi"
        self.m = v.parse_manifest(manifest(), COMP)
        self.devices = {}
        self.log = CLEAN
        self.stderr = b""
        self.log_error = None
        self.add("0000:00:00.0", self.phys, 0x8086, 0x29c0, 0x0600)
        # An unrelated emulated VGA is normal in a Proxmox guest.
        self.add("0000:00:02.0", self.phys, 0x1234, 0x1111, 0x0300)
        up = self.bridge(UP, self.phys, True, 0, 1, len(GPUS)+1, LO, GPUS[-1]["hi"])
        cpu = self.kfd / "0"
        cpu.mkdir()
        (cpu / "gpu_id").write_text("0\n")
        for i, g in enumerate(self.m["gpus"]):
            port = self.bridge(f"0000:01:{i:02x}.0", up, False, 1, g["bus"], g["bus"],
                               g["lo"], g["hi"])
            self.gpu(g, port)
            node = self.kfd / str(i+1)
            node.mkdir()
            (node / "gpu_id").write_text(str(100+i))
            (node / "properties").write_text(
                f"domain 0\nlocation_id {g['bus'] << 8}\nvendor_id {g['vendor']}\n"
                f"device_id {g['device']}\ndrm_render_minor {128+i}\n")
            render = self.drm / f"renderD{128+i}"
            render.mkdir()
            (render / "device").symlink_to(self.devices[g["bdf"]])

    def add(self, bdf, parent, vendor, device, cls, header=0, drv=None):
        d = parent / bdf
        d.mkdir()
        (self.pci / bdf).symlink_to(d)
        self.devices[bdf] = d
        for key, value in (("vendor", f"0x{vendor:04x}"), ("device", f"0x{device:04x}"),
                           ("class", f"0x{cls<<8:06x}")):
            (d / key).write_text(value+"\n")
        raw = bytearray(256)
        struct.pack_into("<HHHHI", raw, 0, vendor, device, 6, 0x10, cls << 16)
        raw[0x0e] = header
        raw[0x34] = 0x40
        raw[0x40] = 0x10
        if drv:
            (d / "driver").symlink_to("/sys/bus/pci/drivers/"+drv)
        (d / "config").write_bytes(raw)
        self.write_resources(d, [(0,0,0)]*7)
        return d

    def write_resources(self, d, rows):
        (d / "resource").write_text("".join(
            " ".join(f"{x:#018x}" for x in row)+"\n" for row in rows))

    def edit_config(self, d, offset, fmt, value):
        raw = bytearray((d / "config").read_bytes())
        struct.pack_into(fmt, raw, offset, value)
        (d / "config").write_bytes(raw)

    def bridge(self, bdf, parent, upstream, primary, secondary, subordinate, lo, hi):
        d = self.add(bdf, parent, 0x104c, 0x8232 if upstream else 0x8233,
                     0x0604, header=1, drv="pcieport")
        self.edit_config(d, 0x42, "<H", (5 if upstream else 6)<<4 | 2)
        self.edit_config(d, 0x18, "<I", primary | secondary<<8 | subordinate<<16)
        self.edit_config(d, 0x24, "<H", ((lo>>16)&0xfff0)|1)
        self.edit_config(d, 0x26, "<H", (((hi-1)>>16)&0xfff0)|1)
        self.edit_config(d, 0x28, "<I", lo>>32)
        self.edit_config(d, 0x2c, "<I", (hi-1)>>32)
        # CONFIG_PCI_IOV changes the window indices; never assume 9 or 15.
        self.write_resources(d, [(0,0,0)]*(15 if upstream else 9)
                             + [(lo,hi-1,0x102201),(0,0,0)])
        return d

    def gpu(self, g, port):
        d = self.add(g["bdf"], port, g["vendor"], g["device"], g["class"], drv="amdgpu")
        for key in ("subsystem_vendor", "subsystem_device"):
            (d / key).write_text(f"0x{g[key]:04x}\n")
        self.edit_config(d, 0x2c, "<H", g["subsystem_vendor"])
        self.edit_config(d, 0x2e, "<H", g["subsystem_device"])
        rows = [(0,0,0)]*7
        for bar, addr, size in ((0,g["bar0"],g["size0"]),(g["db_bar"],g["doorbell"],g["db_size"])):
            self.edit_config(d, 0x10+4*bar, "<I", (addr&0xffffffff)|0xc)
            self.edit_config(d, 0x14+4*bar, "<I", addr>>32)
            rows[bar] = (addr,addr+size-1,0x10220c)
        self.write_resources(d, rows)

    def runner(self, argv, **kwargs):
        self.assertEqual(argv, ["/usr/bin/dmesg", "--color=never"])
        self.assertEqual(kwargs["env"], {"PATH":"/usr/sbin:/usr/bin:/sbin:/bin","LC_ALL":"C"})
        self.assertEqual(kwargs["stdin"],subprocess.DEVNULL)
        self.assertTrue(kwargs["check"])
        if self.log_error:
            raise self.log_error
        return subprocess.CompletedProcess(argv, 0, self.log, self.stderr)

    def verify(self):
        return v.verify(self.m, self.pci, self.kfd, self.drm, self.boot, self.efi, self.runner)

    @property
    def gpu0(self):
        return self.devices[self.m["gpus"][0]["bdf"]]

    def test_valid_guest(self):
        result = self.verify()
        self.assertEqual(len(result["gpus"]), 2)
        self.assertEqual(len(result["bridges"]), 3)
        self.assertEqual(len(result["kfd"]), 2)
        self.assertEqual(result["boot_id"], BOOT)

    def test_missing_gpu(self):
        (self.pci / self.m["gpus"][0]["bdf"]).unlink()
        with self.assertRaisesRegex(v.Refuse,"inventory mismatch"):
            self.verify()

    def test_extra_gpu(self):
        self.add("0000:00:06.0",self.phys,0x1002,0x73a1,0x0300)
        with self.assertRaisesRegex(v.Refuse,"inventory mismatch"):
            self.verify()

    def test_foreign_switch_function(self):
        self.add("0000:02:00.1", self.gpu0.parent, 0x1002, 0xab28, 0x0403)
        with self.assertRaisesRegex(v.Refuse,"switch subtree"):
            self.verify()

    def test_truncated_config_refused(self):
        (self.gpu0/"config").write_bytes((self.gpu0/"config").read_bytes()[:64])
        with self.assertRaisesRegex(v.Refuse,"incomplete/inaccessible"):
            self.verify()

    def test_other_gpu_vendor_refused(self):
        self.add("0000:00:06.0",self.phys,0x10de,0x1234,0x0300)
        with self.assertRaisesRegex(v.Refuse,"inventory mismatch"):
            self.verify()

    def test_wrong_subsystem(self):
        (self.gpu0 / "subsystem_device").write_text("0x4321")
        with self.assertRaisesRegex(v.Refuse,"subsystem"):
            self.verify()

    def test_unbound_gpu(self):
        (self.gpu0 / "driver").unlink()
        with self.assertRaisesRegex(v.Refuse,"amdgpu not bound"):
            self.verify()

    def test_bus_master_off(self):
        self.edit_config(self.gpu0,4,"<H",2)
        with self.assertRaisesRegex(v.Refuse,"bus mastering"):
            self.verify()

    def test_bar_size_type_or_assignment(self):
        original = v.resources(self.gpu0)
        for idx,row in ((0,(0,0,0)),(0,(original[0][0],original[0][1]-1,original[0][2])),
                        (0,(original[0][0],original[0][1],0x2200)),
                        (2,(original[2][0]+0x100000,original[2][1]+0x100000,original[2][2])),
                        (2,(original[2][0],original[2][1],original[2][2]|0x20000000))):
            rows = original.copy()
            rows[idx] = row
            self.write_resources(self.gpu0,rows)
            with self.subTest(idx=idx,row=row), self.assertRaisesRegex(v.Refuse,"range/type mismatch"):
                self.verify()
        self.write_resources(self.gpu0,original)

    def test_bar_config_disagrees_with_sysfs(self):
        self.edit_config(self.gpu0,0x14,"<I",0)
        with self.assertRaisesRegex(v.Refuse,"config type/address"):
            self.verify()

    def test_unexpected_prefetch_bar(self):
        rows=v.resources(self.gpu0)
        rows[4]=(0x100000000,0x1000fffff,0x102200)
        self.write_resources(self.gpu0,rows)
        with self.assertRaisesRegex(v.Refuse,"unexpected prefetch"):
            self.verify()

    def test_wrong_upstream_slot(self):
        self.m["upstream_slot"]=6
        with self.assertRaisesRegex(v.Refuse,"slot mismatch"):
            self.verify()

    def test_wrong_bus_range(self):
        self.edit_config(self.devices[UP],0x1a,"<B",9)
        with self.assertRaisesRegex(v.Refuse,"bus mismatch"):
            self.verify()

    def test_bridge_config_window(self):
        self.edit_config(self.devices["0000:01:00.0"],0x28,"<I",0)
        with self.assertRaisesRegex(v.Refuse,"config window"):
            self.verify()

    def test_bridge_kernel_window(self):
        d=self.devices["0000:01:00.0"]
        rows=v.resources(d)
        rows[9]=(rows[9][0]+0x100000,rows[9][1],rows[9][2])
        self.write_resources(d,rows)
        with self.assertRaisesRegex(v.Refuse,"range/type mismatch"):
            self.verify()

    def test_capability_loop(self):
        self.edit_config(self.devices[UP],0x41,"<B",0x40)
        with self.assertRaisesRegex(v.Refuse,"capability list"):
            self.verify()

    def test_missing_kfd_node(self):
        (self.kfd/"1"/"gpu_id").write_text("0")
        with self.assertRaisesRegex(v.Refuse,"missing KFD"):
            self.verify()

    def test_duplicate_kfd_gpu_id(self):
        (self.kfd/"2"/"gpu_id").write_text("100")
        with self.assertRaisesRegex(v.Refuse,"duplicate KFD"):
            self.verify()

    def test_drm_mapping_mismatch(self):
        link=self.drm/"renderD128"/"device"
        link.unlink()
        link.symlink_to(self.devices[self.m["gpus"][1]["bdf"]])
        with self.assertRaisesRegex(v.Refuse,"KFD/DRM"):
            self.verify()

    def test_missing_dmesg(self):
        self.log_error=subprocess.CalledProcessError(1,["dmesg"])
        with self.assertRaises(subprocess.CalledProcessError):
            self.verify()

    def test_truncated_and_error_logs(self):
        for log in (b"[ 1.0] amdgpu ready\n", CLEAN+b"[ 2.0] amdgpu: PSP load kdb failed\n",
                    CLEAN+b"[ 3.0] kernel: 17 messages dropped\n",
                    CLEAN+b"[ 4.0] ring gfx test failed\n",
                    CLEAN+b"[ 5.0] AMD-Vi: IO_PAGE_FAULT\n"):
            self.log=log
            with self.subTest(log=log), self.assertRaises(v.Refuse):
                self.verify()

    def test_dmesg_diagnostics(self):
        self.stderr=b"dmesg: read kernel buffer failed"
        with self.assertRaisesRegex(v.Refuse,"kernel log"):
            self.verify()

    def test_boot_or_device_drift(self):
        orig=self.runner
        def mutate(*args,**kwargs):
            self.boot.write_text("00000000-0000-0000-0000-000000000002")
            return orig(*args,**kwargs)
        with self.assertRaisesRegex(v.Refuse,"changed during verification"):
            v.verify(self.m,self.pci,self.kfd,self.drm,self.boot,self.efi,mutate)

    def test_noncanonical_kfd_node_alias_refused(self):
        (self.kfd / "2").rename(self.kfd / "01")
        with self.assertRaisesRegex(v.Refuse, "noncanonical KFD"):
            self.verify()

    def test_kfd_node_outside_unsigned_range_refused(self):
        (self.kfd / "2").rename(self.kfd / "4294967296")
        with self.assertRaisesRegex(v.Refuse, "noncanonical KFD"):
            self.verify()

    def test_zero_boot_id_refused(self):
        self.boot.write_text("00000000-0000-0000-0000-000000000000")
        with self.assertRaisesRegex(v.Refuse, "invalid guest boot ID"):
            self.verify()

    def test_late_kernel_diagnostic_refused(self):
        original = self.runner
        calls = 0
        def mutate(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                self.log += b"[ 3.0] amdgpu: GPU reset failed\n"
            return original(*args, **kwargs)
        with self.assertRaisesRegex(v.Refuse, "kernel diagnostic"):
            v.verify(self.m, self.pci, self.kfd, self.drm, self.boot, self.efi, mutate)
        self.assertEqual(calls, 2)

    def test_late_efi_state_change_refused(self):
        original = self.runner
        calls = 0
        def mutate(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                self.efi.mkdir()
            return original(*args, **kwargs)
        with self.assertRaisesRegex(v.Refuse, "changed during verification"):
            v.verify(self.m, self.pci, self.kfd, self.drm, self.boot, self.efi, mutate)

    def test_uefi_refused(self):
        self.efi.mkdir()
        with self.assertRaisesRegex(v.Refuse,"UEFI"):
            self.verify()


if __name__ == "__main__":
    unittest.main()
