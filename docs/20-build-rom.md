# 20 · Build the identity ROM

## Reproducibility facts
- Base commit: `b52ca86e094d19b58e2304417787e96b940e39c6` (SeaBIOS v1.17.0 —
  identical to Proxmox VE 9's shipped SeaBIOS; verified byte-identical
  `src/fw/pciinit.c` against the PVE source package).
- Patch: `patches/seabios/0001-*.patch` — applies with zero fuzz (CI proves
  it on every push).
- Config: `patches/seabios/seabios-p2p.config` (the exact config the lab ROM
  was built with).

## Your tables first
Run `scripts/gen-vm-args.py` **on the host** (docs/30) → paste its two C
tables over the example tables in the patch (or edit the patch's table
lines; they are clearly delimited). Re-generate the diff only if you know
what you're doing — editing the .patch's table lines directly is fine.

## Build (any Linux box)
```
git clone https://github.com/coreboot/seabios && cd seabios
git checkout b52ca86e094d19b58e2304417787e96b940e39c6
patch -p1 < .../0001-pciinit-P2P-identity-BAR-placement.patch
cp .../seabios-p2p.config .config
make -j$(nproc)
sha256sum out/bios.bin        # record it; put it in your VM's -bios path
```
Deps: `build-essential python3 uuid-dev` (gcc ≥ 10, any distro).

## Or use the CI artifact
Actions → `build-rom` → `seabios-p2p.zip` (binary + SHA256SUMS). Releases
carry the same binary pinned by tag. Verify the checksum you flash:
`sha256sum -c SHA256SUMS`.

## Deploy (Proxmox host)
```
install -m 0644 out/bios.bin /var/lib/vz/template/qemu/seabios-p2p.bin
```
VM `args:` must contain `-bios /var/lib/vz/template/qemu/seabios-p2p.bin`.

## Sanity gate at next VM start (free, do it)
ROM `dprintf`s every decision to the debugcon log from gen-vm-args'
`-debugcon file:/tmp/p2p-sea.log`:
```
grep "P2P" /tmp/p2p-sea.log    # must list every identity BAR + every window
```
No lines = wrong ROM or patch tables didn't take effect.
