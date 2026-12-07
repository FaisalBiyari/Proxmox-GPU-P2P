#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Build the two CI-only firmware variants from a clean exported source tree.
# A local host-specific deployment is deliberately outside this interface.
set -euo pipefail
umask 077
export LC_ALL=C TZ=UTC
if [[ $# != 4 ]]; then
    echo "usage: $0 PINNED_UPSTREAM PROJECT disabled|synthetic NEW_BUILD_DIR" >&2
    exit 2
fi
up="$(realpath -e -- "$1")"
project="$(realpath -e -- "$2")"
variant="$3"
dest="$(realpath -m -- "$4")"
base=b52ca86e094d19b58e2304417787e96b940e39c6
patch=patches/seabios/0001-pciinit-P2P-identity-BAR-placement.patch
case "$variant" in disabled|synthetic) ;; *) exit 2 ;; esac
test "$dest" != "$up" && test "$dest" != "$project"
test "$(git -C "$up" rev-parse HEAD)" = "$base"
test -z "$(git -C "$up" status --porcelain)"
test -z "$(git -C "$project" status --porcelain --untracked-files=no)"
# Export, rather than compiling a dirty Git checkout: upstream buildversion.py
# uses the .version file and a nonempty EXTRAVERSION for a clean tarball build.
# Its time/hostname fallback is rejected below, not silently accepted.
revision="$(git -C "$project" rev-parse HEAD)"
[[ "$revision" =~ ^[0-9a-f]{40}$ ]]
mkdir -- "$dest"
git -C "$up" archive "$base" | tar -xf - -C "$dest"
(
    cd "$dest"
    git apply --check "$project/$patch"
    git apply "$project/$patch"
)
if [[ "$variant" = synthetic ]]; then
    python3 "$project/scripts/compile-rom-profile.py" \
        "$project/tests/fixtures/synthetic-rom-profile.json" \
        --output "$dest/src/fw/p2p-profile.h"
fi
printf '%s\n' "$base" > "$dest/.version"
cp "$project/patches/seabios/seabios-p2p.config" "$dest/.config"
extra="-p2p-$revision-$variant"
# Avoid inherited make overrides, compiler wrappers and build environment.
# Use the same explicit environment for every invocation.
build() {
    env -i PATH=/usr/bin:/bin LC_ALL=C TZ=UTC PYTHONDONTWRITEBYTECODE=1 HOME="$dest" \
        /usr/bin/make PYTHON=python3 CC=gcc EXTRAVERSION="$extra" -j1 "$@"
}
(
    cd "$dest"
    build olddefconfig
    build out/autoconf.h
    build
)
test -s "$dest/out/bios.bin"
grep -Fx "#define BUILD_VERSION \"$base$extra\"" "$dest/out/autoversion.h"
printf 'CLEAN EXPORT BUILD: %s %s\n' "$revision" "$variant"
sha256sum "$dest/out/bios.bin"
