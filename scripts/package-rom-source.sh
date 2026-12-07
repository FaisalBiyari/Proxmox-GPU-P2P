#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Prepare a reviewable, variant-specific matching source archive for CI.
# Not a release publisher or a claim of bit-for-bit reproducibility.
set -euo pipefail
umask 077
if [[ $# -ne 5 ]]; then
    echo "usage: $0 PINNED_UPSTREAM PROJECT_TREE disabled|synthetic OUTPUT_DIR CLEAN_BUILD_DIR" >&2
    exit 2
fi
up="$(realpath -e -- "$1")"
project="$(realpath -e -- "$2")"
variant="$3"
out="$(realpath -e -- "$4")"
built="$(realpath -e -- "$5")"
base=b52ca86e094d19b58e2304417787e96b940e39c6
patch=patches/seabios/0001-pciinit-P2P-identity-BAR-placement.patch
case "$variant" in
    disabled) binary=seabios-p2p-disabled.bin ;;
    synthetic) binary=seabios-p2p-synthetic-test-only.bin ;;
    *) echo "unsupported CI variant" >&2; exit 2 ;;
esac
test "$(git -C "$up" rev-parse HEAD)" = "$base"
test -z "$(git -C "$project" status --porcelain --untracked-files=no)"
test ! -e "$built/.git"
test -s "$built/out/bios.bin"
cmp "$built/out/bios.bin" "$out/$binary"
cmp "$up/COPYING" "$project/LICENSES/GPL-3.0-only.txt"
cmp "$up/COPYING.LESSER" "$project/LICENSES/LGPL-3.0-only.txt"
# Independently reconstruct the clean build inputs from the pinned tree.
test -z "$(git -C "$up" status --porcelain)"
temp="$(mktemp -d)"
trap 'rm -rf -- "$temp"' EXIT
mkdir "$temp/seabios" "$temp/project"
git -C "$up" archive "$base" | tar -xf - -C "$temp/seabios"
# Ensure the archived source includes every tracked blob, with no
# omitted submodules or other source inputs.
git -C "$up" ls-files -z > "$temp/tracked"
while IFS= read -r -d '' path; do
    test -f "$temp/seabios/$path"
    if [[ "$path" != src/fw/pciinit.c ]]; then
        cmp "$built/$path" "$temp/seabios/$path"
    fi
done < "$temp/tracked"
rm "$temp/tracked"
(
    cd "$temp/seabios"
    git apply --check "$project/$patch"
    git apply "$project/$patch"
)
if [[ "$variant" = synthetic ]]; then
    python3 "$project/scripts/compile-rom-profile.py" \
        "$project/tests/fixtures/synthetic-rom-profile.json" \
        --output "$temp/seabios/src/fw/p2p-profile.h"
fi
for path in src/fw/pciinit.c src/fw/p2p-identity.h src/fw/p2p-profile.h; do
    cmp "$built/$path" "$temp/seabios/$path"
done
cp "$built/.config" "$temp/seabios/.config"
mkdir "$temp/build-evidence"
cp "$built/out/autoversion.h" "$temp/build-evidence/autoversion.h"
cp "$built/out/autoconf.h" "$temp/build-evidence/autoconf.h"
python3 "$project/scripts/audit-firmware-notices.py" "$up" \
    --source-tree "$built" --output "$temp/build-evidence/upstream-notices.json" > "$temp/build-evidence/notice-review.txt"
printf '%s\n' "$base" > "$temp/seabios/.version"
cmp "$built/.version" "$temp/seabios/.version"
revision="$(git -C "$project" rev-parse HEAD)"
extra="-p2p-$revision-$variant"
grep -Fx "#define BUILD_VERSION \"$base$extra\"" "$built/out/autoversion.h"
# All source files in the export must match the independent reconstruction.
# Only build outputs and the Kconfig-generated backup may be additional.
diff -qr --exclude=out --exclude=.config.old "$built" "$temp/seabios"
# The build metadata is evidence, not a promise that a later toolchain or
# time/hostname will generate identical bytes.
{
    printf 'variant=%s\nupstream_commit=%s\nproject_commit=%s\n' \
        "$variant" "$base" "$(git -C "$project" rev-parse HEAD)"
    printf 'binary=%s\n' "$binary"
    (cd "$out" && sha256sum "$binary")
    gcc --version
    ld --version
    as --version
    objcopy --version
    python3 --version
    make --version
    printf 'EXTRAVERSION=%s\n' "$extra"
    printf 'Build commands: env -i PATH=/usr/bin:/bin LC_ALL=C TZ=UTC PYTHONDONTWRITEBYTECODE=1 HOME=<source> make PYTHON=python3 CC=gcc EXTRAVERSION=<above> -j1 olddefconfig; repeat for out/autoconf.h and default target\n'
} > "$temp/build-evidence/build.txt"
for path in LICENSE LICENSING.md THIRD_PARTY_NOTICES.md LICENSES \
    "$patch" patches/seabios/seabios-p2p.config scripts/compile-rom-profile.py \
    scripts/package-rom-source.sh scripts/audit-firmware-notices.py \
    scripts/build-ci-rom.sh scripts/verify-rom-evidence.py \
    docs/20-build-rom.md .github/workflows/build-rom.yml; do
    mkdir -p "$temp/project/$(dirname "$path")"
    cp -R "$project/$path" "$temp/project/$path"
done
if [[ "$variant" = synthetic ]]; then
    mkdir -p "$temp/project/tests/fixtures"
    cp "$project/tests/fixtures/synthetic-rom-profile.json" "$temp/project/tests/fixtures/"
fi
cat > "$temp/README.txt" <<'EOF'
Modified SeaBIOS CI test firmware -- not for deployment or public release.
The complete patched source is in seabios/, with the actual .config and
profile header. Upstream COPYING and COPYING.LESSER and original notices
are retained. Project licensing/third-party review: project/LICENSING.md
and project/THIRD_PARTY_NOTICES.md. The upstream tree contains additional
file-specific license terms; review these before external distribution.

Build using a compatible GNU toolchain and Python 3:
  cd seabios
  # Use the exact EXTRAVERSION recorded in build-evidence/build.txt.
  # Set EXTRAVERSION in the shell before these commands.
  env -i PATH=/usr/bin:/bin LC_ALL=C TZ=UTC PYTHONDONTWRITEBYTECODE=1 HOME="$PWD" make PYTHON=python3 CC=gcc EXTRAVERSION="$EXTRAVERSION" -j1 olddefconfig
  env -i PATH=/usr/bin:/bin LC_ALL=C TZ=UTC PYTHONDONTWRITEBYTECODE=1 HOME="$PWD" make PYTHON=python3 CC=gcc EXTRAVERSION="$EXTRAVERSION" -j1 out/autoconf.h
  env -i PATH=/usr/bin:/bin LC_ALL=C TZ=UTC PYTHONDONTWRITEBYTECODE=1 HOME="$PWD" make PYTHON=python3 CC=gcc EXTRAVERSION="$EXTRAVERSION" -j1

The patched source can be modified and rebuilt. build-evidence/ records
the original build inputs, versions and binary SHA-256. The clean export uses a deterministic version identifier. The CI rebuild
receipt compares two separate exports in the same toolchain environment;
this does not establish cross-toolchain reproducibility. The project workflow is also included for reference.
EOF
archive="$out/seabios-p2p-$variant-source.tar.gz"
test ! -e "$archive"
tar --sort=name --mtime="@0" --owner=0 --group=0 --numeric-owner -cf - -C "$temp" . | gzip -n > "$archive"
# Verify archive integrity and mandatory files before upload.
gzip -t "$archive"
tar -tzf "$archive" > "$temp/archive-list"
for path in ./seabios/COPYING ./seabios/COPYING.LESSER \
    ./seabios/src/fw/pciinit.c ./seabios/src/fw/p2p-profile.h \
    ./seabios/src/fw/p2p-identity.h ./seabios/.config ./seabios/Makefile \
    ./project/LICENSES/GPL-2.0-only.txt ./project/LICENSING.md \
    ./project/THIRD_PARTY_NOTICES.md ./build-evidence/build.txt \
    ./build-evidence/upstream-notices.json; do
    grep -Fx "$path" "$temp/archive-list" >/dev/null
done
printf 'Source archive review inputs verified for %s\n' "$variant"
