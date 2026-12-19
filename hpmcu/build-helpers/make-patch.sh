#!/bin/bash
# Regenerate patch/hpmcu-linux-6.1.14.patch: unified diff of every kernel-tree
# file changed relative to the pristine linux-6.1.14 tarball, plus the added
# host-build helper host-compat/include/elf.h.
# Covers the complete final tree: port changes, lead's A-trap shim integration
# (head.S / entry.S) and the HPMCU bring-up instrumentation that was present in
# the boot-tested Image (HPMCU_MARK breadcrumbs in head.S, HPMCU_TRACE and the
# initcall log in init/main.c, timer debug counters in timer-clint.c).
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
SRC="$HERE/src/linux-6.1.14"
TAR="$HERE/src/linux-6.1.14.tar.xz"
OUT="$HERE/patch/hpmcu-linux-6.1.14.patch"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/hpmcu-patch.XXXXXX")"
FILES="
drivers/clocksource/timer-clint.c
drivers/tty/serial/8250/8250_early.c
drivers/tty/serial/8250/8250_port.c
arch/riscv/kernel/head.S
arch/riscv/kernel/entry.S
arch/riscv/Kconfig
arch/riscv/include/uapi/asm/unistd.h
init/main.c
scripts/mod/file2alias.c
"
# Files added by this work (outside the upstream kernel tree layout)
EXTRAS="host-compat/include/elf.h"
PATHS=""
for f in $FILES; do PATHS="$PATHS linux-6.1.14/$f"; done
echo "extracting pristine copies (one pass)..."
tar -xJf "$TAR" -C "$TMP" $PATHS || exit 1
: > "$OUT"
for f in $FILES; do
    cmp -s "$TMP/linux-6.1.14/$f" "$SRC/$f" && continue
    diff -u --label "a/$f" --label "b/$f" "$TMP/linux-6.1.14/$f" "$SRC/$f" >> "$OUT"
done
for f in $EXTRAS; do
    diff -u --label "/dev/null" --label "b/$f" /dev/null "$HERE/$f" >> "$OUT"
done
rm -rf "$TMP"
echo "wrote $OUT ($(wc -l < "$OUT") lines)"
