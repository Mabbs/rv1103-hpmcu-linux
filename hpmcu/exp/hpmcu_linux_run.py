#!/usr/bin/env python3
"""Run the HPMCU Linux kernel on the board and capture its mirrored console.

Runs on the ARM side as root from the hpmcu_ctl.py directory (default
/opt/hpmcu-linux). It writes Image+DTB into the reserved DDR window (16 MB at 0x03000000 in this build) via
/dev/mem, clears the debug ring in on-chip SRAM, then asks hpmcu_ctl.py to
load the small SRAM trampoline and release the HPMCU. Console bytes written
by the patched 8250 code appear in the SRAM ring at 0xFF6F0000.
"""
import argparse, mmap, os, struct, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
CTL = os.path.join(HERE, "hpmcu_ctl.py")
KERNEL_BASE = 0x03000000
DTB_ADDR = 0x03FF0000
RING_BASE = 0xFF6F0000
RING_SIZE = 0x1000
HEAD_BASE = RING_BASE
DATA_BASE = RING_BASE + 4
SW_BASE = 0xFF6C0000
SW_SIZE = 0x40000


def ctl(*args):
    return subprocess.run([sys.executable, "-u", CTL] + list(args), text=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", default=os.path.join(HERE, "Image"))
    ap.add_argument("--dtb", default=os.path.join(HERE, "hpmcu.dtb"))
    ap.add_argument("--trampoline", default=os.path.join(HERE, "firmware", "linux_boot.bin"))
    ap.add_argument("--seconds", type=float, default=8.0)
    ap.add_argument("--keep", action="store_true", help="leave HPMCU running on exit")
    ap.add_argument("--log", default="/tmp/hpmcu-linux-last.log")
    args = ap.parse_args()

    image = open(args.image, "rb").read()
    dtb = open(args.dtb, "rb").read()
    if KERNEL_BASE + len(image) > DTB_ADDR:
        sys.exit("Image overlaps DTB at %#x (image end %#x)" % (DTB_ADDR, KERNEL_BASE + len(image)))
    fd = os.open("/dev/mem", os.O_RDWR | os.O_SYNC)

    def mm(addr, n):
        return mmap.mmap(fd, n, mmap.MAP_SHARED, mmap.PROT_READ | mmap.PROT_WRITE, offset=addr)

    # Reset any previous HPMCU run and restore its SRAM snapshot first.
    print("== cleanup ==")
    ctl("stop")

    print("== load Image (%d bytes) @ %#x, DTB (%d bytes) @ %#x ==" % (len(image), KERNEL_BASE, len(dtb), DTB_ADDR))
    # Zero the debug area in SRAM before hpmcu_ctl snapshots/restores it.
    m = mm(RING_BASE, RING_SIZE + 0x3000)
    m[0:RING_SIZE + 0x3000] = b"\0" * (RING_SIZE + 0x3000)
    m.close()
    m = mm(KERNEL_BASE, len(image))
    m[0:len(image)] = image
    m.close()
    m = mm(DTB_ADDR, 0x1000)
    m[0:len(dtb)] = dtb
    m.close()
    print("Image+DTB written via /dev/mem")

    print("== release HPMCU with trampoline ==")
    r = ctl("load", args.trampoline)
    if r.returncode != 0:
        print("hpmcu_ctl load failed rc=%d" % r.returncode)

    rm = mm(RING_BASE, RING_SIZE + 0x1000)
    consumed = 0
    out = bytearray()
    t0 = time.time()
    last_report = t0
    try:
        while time.time() - t0 < args.seconds:
            time.sleep(0.025)
            head = struct.unpack_from("<I", rm, 0)[0]
            if head - consumed > RING_SIZE:
                consumed = head - RING_SIZE  # lost bytes due to overrun
            while consumed != head:
                out.append(rm[4 + (consumed & 0xFFF)])
                consumed = (consumed + 1) & 0xFFFFFFFF
            if time.time() - last_report >= 1.0:
                last_report = time.time()
                print("  [t=%.1fs head=%d bytes=%d]" % (last_report - t0, head, len(out)))
        # final drain
        head = struct.unpack_from("<I", rm, 0)[0]
        while consumed != head and head - consumed <= RING_SIZE:
            out.append(rm[4 + (consumed & 0xFFF)])
            consumed = (consumed + 1) & 0xFFFFFFFF
    finally:
        try:
            rm.close()
        except Exception:
            pass
        try:
            rm2 = mm(0xFF3B8000, 0x1000)
            reset = struct.unpack_from("<I", rm2, 0xA04)[0]
            rm2.close()
            rm3 = mm(0xFF040000, 0x1000)
            cstat = struct.unpack_from("<I", rm3, 0x30)[0]
            rm3.close()
            rm4 = mm(0xFF6F2000, 0x1000)
            crumbs = struct.unpack_from("<64I", rm4, 0)
            trap = struct.unpack_from("<4I", rm4, 0x100)
            tick = struct.unpack_from("<4I", rm4, 0x180)
            ino = struct.unpack_from("<I", rm4, 0x200)[0]
            ino = min(ino, 240)
            initcalls = struct.unpack_from("<%dI" % ino, rm4, 0x208) if ino else ()
            usermsg = bytes(rm4[0x800:0x808])
            rm4.close()
            print("HPMCU reset reg=%#x cache_status=%#x tainted=%s" % (reset, cstat, open("/proc/sys/kernel/tainted").read().strip()))
            marks = ["%d:%08x" % (i, v) for i, v in enumerate(crumbs) if v]
            print("breadcrumbs 0xFF6F2000:", " ".join(marks))
            print("  highest reached stage index=%d" % max([i for i, v in enumerate(crumbs) if v] or [-1]))
            print("early_trap @0xFF6F2100 [mcause,mepc,mtval,mstatus]:", " ".join("%08x" % v for v in trap))
            print("timer tick counter=%d, clockevent_start_marker=%#x, extra=%#x/%#x" % (tick[0], tick[1], tick[2], tick[3]))
            print("initcall log count=%d, last addresses: %s" % (ino, " ".join("%08x" % a for a in initcalls[-20:])))
            print("user-mode marker @0xFF6F2800: hex=%s ascii=%r" % (usermsg.hex(), usermsg))
        except Exception as e:
            print("register read error", repr(e))
        open(args.log, "wb").write(out)
        print("== captured %d console bytes -> %s ==" % (len(out), args.log))
        try:
            print(out.decode("utf-8", "replace"))
        except Exception:
            pass
        if not args.keep:
            print("== reset HPMCU ==", flush=True)
            r = subprocess.run([sys.executable, "-u", CTL, "stop"], text=True,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            print(r.stdout, end="", flush=True)
        os.close(fd)


if __name__ == "__main__":
    main()
