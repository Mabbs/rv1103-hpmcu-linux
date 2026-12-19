#!/usr/bin/env python3
"""Rebuild the ARM boot image with a 16 MB HPMCU reserved-memory node.

Input is the previously patched v4 boot image (TF enabled + 8 MB reservation)
and the v5 DTB compiled from hpmcu/dts/boot-patched-v5.dts.  The Rockchip
boot container is two-layered: a FIT header/copy A at 0x800 and a resource
copy B at 0x2a7000.  Both DTB slots are 0x87c4 bytes (zero padded); three
digests must be refreshed: FIT fdt SHA-256, resource SHA-256, and the
resource entry's SHA-1 of the padded B slot.

Usage: make-boot-v5.py BASE-V4.img hpmcu-v5.dtb OUT.img
"""
import hashlib
import sys

SLOT = 0x87C4
FIT_FDT_OFF = 0x800
RES_OFF = 0x2A6800
RES_SIZE = 0x11C00
FIT_FDT_SHA_OFF = 0x154
RES_SHA_OFF = 0x2FC
ENTRY_SHA1_OFF = RES_OFF + 0x2E0
COPY_B_OFF = RES_OFF + 0x800


def main():
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    base = bytearray(open(sys.argv[1], "rb").read())
    dtb = open(sys.argv[2], "rb").read()
    if len(base) != 0x400000 or len(dtb) > SLOT:
        sys.exit("unexpected image/DTB size")
    if dtb[:4] != b"\xd0\x0d\xfe\xed":
        sys.exit("not a DTB")
    slot = dtb + b"\0" * (SLOT - len(dtb))
    # FIT /images/fdt: copy A + SHA-256 over the full padded slot
    base[FIT_FDT_OFF:FIT_FDT_OFF + SLOT] = slot
    base[FIT_FDT_SHA_OFF:FIT_FDT_SHA_OFF + 32] = hashlib.sha256(slot).digest()
    # resource rk-kernel.dtb: copy B + SHA-1 over the full padded slot
    base[COPY_B_OFF:COPY_B_OFF + SLOT] = slot
    base[ENTRY_SHA1_OFF:ENTRY_SHA1_OFF + 20] = hashlib.sha1(slot).digest()
    # FIT /images/resource SHA-256 over the whole resource data area
    base[RES_SHA_OFF:RES_SHA_OFF + 32] = hashlib.sha256(
        base[RES_OFF:RES_OFF + RES_SIZE]).digest()
    open(sys.argv[3], "wb").write(base)
    print("wrote", sys.argv[3], "sha256", hashlib.sha256(base).hexdigest())


if __name__ == "__main__":
    main()
