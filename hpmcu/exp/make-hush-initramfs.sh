#!/bin/sh
# Repack the minimal BusyBox initramfs used by the HPMCU hush image.
# Usage: ./make-hush-initramfs.sh [output.cpio]
set -e
HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
OUT=${1:-"$HERE/build/initramfs-hush16-final.cpio"}
( cd "$HERE/rootfs-hush-min" && find . -print | cpio -o -H newc ) > "$OUT"
echo "wrote $OUT ($(wc -c < "$OUT") bytes)"; sha256sum "$OUT" 2>/dev/null || shasum -a 256 "$OUT"
