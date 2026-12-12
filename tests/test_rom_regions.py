# SPDX-License-Identifier: MIT
"""Exercise the actual patched firmware preflight and empty-window helpers.

A CPU-only register/list fixture; no QEMU device model or real PCI access.
The full firmware build and smoke boots remain separate required CI jobs.
"""
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PATCH = ROOT / "patches/seabios/0001-pciinit-P2P-identity-BAR-placement.patch"


class FirmwareRegions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        root = Path(temp.name)
        patch = PATCH.read_text()
        arithmetic = patch.split("+/* P2P_CHECKED_ARITHMETIC_BEGIN */\n", 1)[1].split(
            "+/* P2P_CHECKED_ARITHMETIC_END */", 1)[0]
        header = patch.split("diff --git a/src/fw/p2p-identity.h", 1)[1].split(
            "diff --git a/src/fw/p2p-profile.h", 1)[0]
        header = "\n".join(line[1:] for line in header.splitlines()
                           if line.startswith("+") and not line.startswith("+++"))
        intervals = header[header.index("static int\np2p_contains("):
                           header.index("static struct pci_device *\np2p_device(")]
        helpers = header[header.index("static void\np2p_check_region("):
                         header.index("static void\np2p_verify_entry(")]
        arithmetic = "\n".join(line[1:] for line in arithmetic.splitlines())
        source = r"""
#include <stdint.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;
#define P2P_MIB (1ULL << 20)
#define P2P_4G (1ULL << 32)
#define P2P_HOLE_START 0xc0000000000ULL
#define P2P_HOLE_SIZE (1ULL << 36)
enum { PCI_REGION_TYPE_IO, PCI_REGION_TYPE_MEM, PCI_REGION_TYPE_PREFMEM,
       PCI_REGION_TYPE_COUNT };
enum { PCI_IO_BASE=0x1c, PCI_IO_LIMIT=0x1d, PCI_MEMORY_BASE=0x20,
       PCI_MEMORY_LIMIT=0x22, PCI_PREF_MEMORY_BASE=0x24,
       PCI_PREF_MEMORY_LIMIT=0x26, PCI_PREF_BASE_UPPER32=0x28,
       PCI_PREF_LIMIT_UPPER32=0x2c, PCI_IO_BASE_UPPER16=0x30,
       PCI_IO_LIMIT_UPPER16=0x32 };
struct pci_device { u16 bdf; int secondary_bus; };
struct pci_region_entry {
    struct pci_device *dev;
    int bar;
    u64 size, align, fixed_addr;
    int is64, type;
    struct pci_region_entry *next;
};
struct pci_region {
    u64 base;
    struct { struct pci_region_entry *first; } list;
    u64 p2p_limit;
    int p2p_claimed;
};
struct pci_bus {
    struct pci_region r[PCI_REGION_TYPE_COUNT];
    struct pci_device *bus_dev;
};
#define hlist_for_each_entry(e, head, node) \
    for ((e)=(head)->first; (e); (e)=(e)->next)
static int MaxPCIBus=2;
static u64 pcimem_start=0x80000000, pcimem_end=0xf0000000;
static u64 pci_io_low_end=0xa000;
static u8 config[256];
static int ignore_writes;
static void pci_config_writeb(u16 bdf, int offset, u8 v) {
    (void)bdf; if (!ignore_writes) config[offset]=v;
}
static void pci_config_writew(u16 bdf, int offset, u16 v) {
    pci_config_writeb(bdf,offset,v);
    pci_config_writeb(bdf,offset+1,v>>8);
}
static void pci_config_writel(u16 bdf, int offset, u32 v) {
    pci_config_writew(bdf,offset,v);
    pci_config_writew(bdf,offset+2,v>>16);
}
static u8 pci_config_readb(u16 bdf, int offset) {
    (void)bdf; return config[offset];
}
static u16 pci_config_readw(u16 bdf, int offset) {
    return pci_config_readb(bdf,offset) | ((u16)pci_config_readb(bdf,offset+1)<<8);
}
static u32 pci_config_readl(u16 bdf, int offset) {
    return pci_config_readw(bdf,offset) | ((u32)pci_config_readw(bdf,offset+2)<<16);
}
static void p2p_require(int ok, const char *reason) {
    if (!ok) { fprintf(stderr, "%s\n", reason); exit(42); }
}
static int p2p_pow2(u64 n) { return n && !(n & (n-1)); }
""" + arithmetic + "\n" + intervals + "\n" + helpers + r"""
int main(int argc, char **argv) {
    if (argc != 2) return 2;
    if (p2p_checked_align(P2P_HOLE_START, P2P_MIB) != P2P_HOLE_START ||
        p2p_checked_sub(P2P_HOLE_START+P2P_MIB,P2P_HOLE_START) != P2P_MIB)
        return 3;
    const char *mode=argv[1];
    struct pci_bus bus[3]={0};
    struct pci_region high_mem={0}, high_pref={0};
    struct pci_device upstream={0x08,1}, empty={0x10,2}, gpu={0x100,0};
    struct pci_region_entry empty_win={
        .dev=&empty,.bar=-1,.align=P2P_MIB,.is64=1,.type=PCI_REGION_TYPE_PREFMEM};
    struct pci_region_entry fixed_win={
        .dev=&upstream,.bar=-1,.size=2*P2P_MIB,.align=32*P2P_MIB,
        .fixed_addr=P2P_HOLE_START,.is64=1,.type=PCI_REGION_TYPE_PREFMEM,
        .next=&empty_win};
    struct pci_region_entry fixed_bar={
        .dev=&gpu,.bar=0,.size=P2P_MIB,.align=P2P_MIB,
        .fixed_addr=P2P_HOLE_START,.is64=1,.type=PCI_REGION_TYPE_PREFMEM};
    struct pci_region_entry io_win={
        .dev=&upstream,.bar=-1,.size=0x1000,.align=0x1000,.type=PCI_REGION_TYPE_IO};
    struct pci_region_entry io_bar={
        .dev=&gpu,.bar=4,.size=0x100,.align=0x100,.type=PCI_REGION_TYPE_IO};
    bus[1].bus_dev=&upstream;
    bus[2].bus_dev=&empty;
    bus[0].r[PCI_REGION_TYPE_IO].base=0xc000;
    bus[0].r[PCI_REGION_TYPE_IO].list.first=&io_win;
    bus[1].r[PCI_REGION_TYPE_IO].list.first=&io_bar;
    bus[1].r[PCI_REGION_TYPE_PREFMEM].list.first=&fixed_bar;
    high_pref.list.first=&fixed_win;

    if (!strcmp(mode,"disable") || !strcmp(mode,"disable-refuse")) {
        for (int type=0;type<PCI_REGION_TYPE_COUNT;type++) {
            memset(config,0xff,sizeof(config));
            empty_win.type=type;
            ignore_writes=!strcmp(mode,"disable-refuse");
            p2p_disable_window(&empty_win);
        }
        puts("PASS"); return 0;
    }
    if (!strcmp(mode,"escape"))
        fixed_bar.fixed_addr+=2*P2P_MIB;
    else if (!strcmp(mode,"empty-child"))
        bus[2].r[PCI_REGION_TYPE_PREFMEM].list.first=&fixed_bar;
    else if (!strcmp(mode,"misaligned"))
        bus[0].r[PCI_REGION_TYPE_IO].base=0xc100;
    else if (!strcmp(mode,"overlap")) {
        empty_win.size=P2P_MIB; empty_win.fixed_addr=P2P_HOLE_START;
    } else if (!strcmp(mode,"mixed")) {
        empty_win.size=P2P_MIB;
    } else if (!strcmp(mode,"duplicate")) {
        empty_win.dev=&upstream;
    } else if (!strcmp(mode,"bad-bus")) {
        empty.secondary_bus=3;
    } else if (!strcmp(mode,"granularity")) {
        fixed_win.size=P2P_MIB+1;
    } else if (!strcmp(mode,"width")) {
        fixed_bar.is64=0;
    } else if (strcmp(mode,"valid")) return 2;
    p2p_check_all_regions(bus,&high_mem,&high_pref);
    if (bus[1].r[PCI_REGION_TYPE_IO].base != 0xc000 ||
        bus[1].r[PCI_REGION_TYPE_PREFMEM].p2p_limit != P2P_HOLE_START+2*P2P_MIB ||
        bus[2].r[PCI_REGION_TYPE_PREFMEM].p2p_limit != 0)
        return 3;
    puts("PASS"); return 0;
}
"""
        (root / "regions.c").write_text(source)
        cls.binary = root / "regions"
        subprocess.run(["gcc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
                        "-fsanitize=undefined", "-fno-sanitize-recover=all",
                        str(root / "regions.c"), "-o", str(cls.binary)],
                       check=True, capture_output=True, text=True, timeout=30)

    def check_case(self, mode, reason=None):
        result = subprocess.run([str(self.binary), mode], capture_output=True,
                                text=True, timeout=5)
        if reason is None:
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "PASS")
        else:
            self.assertEqual(result.returncode, 42, result.stderr)
            self.assertIn(reason, result.stderr)

    def test_valid_separate_packed_pinned_and_empty(self):
        self.check_case("valid")

    def test_child_must_fit_parent(self):
        for mode in ("escape", "empty-child"):
            with self.subTest(mode=mode):
                self.check_case(mode, "parent containment")

    def test_alignment_and_bridge_granularity(self):
        self.check_case("misaligned", "alignment")
        self.check_case("granularity", "unrepresentable bridge size")

    def test_overlap_and_mixed_packing(self):
        self.check_case("overlap", "overlapping fixed")
        self.check_case("mixed", "mixed fixed and packed")

    def test_parent_bus_and_duplicate_window(self):
        self.check_case("bad-bus", "invalid child bus")
        self.check_case("duplicate", "duplicate parent window")

    def test_32_bit_resource_cannot_be_high(self):
        self.check_case("width", "32-bit resource above 4GiB")

    def test_empty_register_window_disabled(self):
        self.check_case("disable")

    def test_failed_empty_window_readback_refused(self):
        self.check_case("disable-refuse", "empty I/O window did not disable")


if __name__ == "__main__":
    unittest.main()
