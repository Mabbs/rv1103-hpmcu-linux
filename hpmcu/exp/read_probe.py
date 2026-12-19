#!/usr/bin/env python3
"""Read HPMCU SRAM mailbox and DDR probe markers via /dev/mem (no register writes)."""
import mmap, os, struct, sys, time

fd = os.open("/dev/mem", os.O_RDWR | os.O_SYNC)

def rd(addr, n):
    base = addr & ~4095
    off = addr - base
    m = mmap.mmap(fd, n + off, mmap.MAP_SHARED, mmap.PROT_READ | mmap.PROT_WRITE, offset=base)
    d = m[:]
    m.close()
    return d[off:off + n]

def dump(tag):
    print("=== %s ===" % tag)
    for name, addr, n in [("SRAM mailbox", 0xFF6E0000, 32), ("DDR mailbox", 0x03800000, 48), ("DDR code", 0x03900000, 16), ("DDR far", 0x03FFF800, 8)]:
        try:
            d = rd(addr, n)
            print("%-13s @%#x: %s" % (name, addr, " ".join("%08x" % v for v in struct.unpack("<%dI" % (len(d) // 4), d))))

        except Exception as e:
            print("%-13s @%#x: ERROR %r" % (name, addr, e))

if __name__ == "__main__":
    for i in range(int(sys.argv[1]) if len(sys.argv) > 1 else 1):
        dump("sample %d" % (i + 1))
        if i + 1 < int(sys.argv[1]) if len(sys.argv) > 1 else 0:
            time.sleep(0.1)
    os.close(fd)
