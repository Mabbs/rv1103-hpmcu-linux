#!/usr/bin/env python3
"""Boot the HPMCU 16 MB BusyBox image and talk to a real tty (/dev/ttyHPM0).

Run on the ARM side as root from /opt/hpmcu-linux:

    python3 -u hpmcu_hush.py                  # boot, then raw interactive tty
    python3 -u hpmcu_hush.py --cmd 'echo hi' --cmd 'pwd'
    printf 'echo hi\\npwd\\nexit\\n' | python3 -u hpmcu_hush.py

Guest side: drivers/tty/hpmcucon.c registers a proper tty driver "hpmcu_tty"
(/dev/ttyHPM0) over two polling SRAM rings and uses the normal tty flip
buffers + n_tty line discipline.  /init runs BusyBox hush with stdin/stdout/
stderr on that tty, so hush prints its own prompt, echoes input, performs
line editing and is a tty to isatty()/termios.

ARM side (this script): forwards bytes between the SRAM rings and this
terminal.  In interactive mode the local terminal is put in raw mode so
every keystroke reaches the guest tty line discipline.  Press Ctrl-] to ask
hush to exit and stop the session; typing "exit" also ends it via a sentinel
printed by /init after hush returns.

SRAM rings (see hpmcucon.c):
    0xFF6F4000 TX: HPMCU -> ARM    {u32 head; u32 tail; u8 data[2048];}
    0xFF6F5000 RX: ARM -> HPMCU
"""
import argparse
import mmap
import os
import re
import select
import struct
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CTL = os.path.join(HERE, "hpmcu_ctl.py")
RUNNER = os.path.join(HERE, "hpmcu_linux_run.py")
OUT_ADDR = 0xFF6F4000
IN_ADDR = 0xFF6F5000
CAP = 2048
MASK = CAP - 1
SENTINEL = b"[hush exited rc="


class Ring:
    """One SRAM ring; mem is a page mapping starting exactly at the ring."""

    def __init__(self, mem):
        self.m = mem
        self.tail = struct.unpack_from("<I", mem, 4)[0]

    def _put(self, off, val):
        struct.pack_into("<I", self.m, off, val)

    def read_output(self):
        """Drain guest output (TX ring), advancing the ARM consumer tail."""
        h = struct.unpack_from("<I", self.m, 0)[0]
        t = struct.unpack_from("<I", self.m, 4)[0]
        if h - t > CAP:
            t = h - CAP  # recover from guest overrun
        data = bytearray()
        while t != h:
            data.append(self.m[8 + (t & MASK)])
            t = (t + 1) & 0xFFFFFFFF
        if data:
            self._put(4, t)
        self.tail = t
        return bytes(data)

    def send(self, data):
        """Queue bytes in the guest RX ring (we are the sole producer)."""
        for ch in data:
            while True:
                h = struct.unpack_from("<I", self.m, 0)[0]
                t = struct.unpack_from("<I", self.m, 4)[0]
                if h - t < CAP:
                    break
                time.sleep(0.01)
            self.m[8 + (h & MASK)] = ch
            self._put(0, (h + 1) & 0xFFFFFFFF)


def write_stdout(data):
    if data:
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()


def drain(out_ring, idle=0.22, max_wait=4.0):
    """Collect guest output until the tty has been idle for `idle` seconds."""
    buf = bytearray()
    start = last = time.time()
    while time.time() - start < max_wait:
        chunk = out_ring.read_output()
        if chunk:
            buf.extend(chunk)
            last = time.time()
        elif time.time() - last >= idle:
            break
        time.sleep(0.01)
    return bytes(buf)


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--attach-only", action="store_true",
                    help="attach to an already-booted HPMCU (use --keep)")
    ap.add_argument("--boot-wait", type=float, default=18.0,
                    help="seconds of boot capture before attaching (default 18)")
    ap.add_argument("--cmd", action="append", default=[],
                    help="send a command line to hush (repeatable)")
    ap.add_argument("--keep", action="store_true", help="leave HPMCU running")
    ap.add_argument("--show-boot-log", action="store_true")
    args = ap.parse_args()

    if not args.attach_only:
        print("== booting HPMCU through hpmcu_linux_run.py --keep ==", flush=True)
        r = subprocess.run([sys.executable, "-u", RUNNER, "--seconds",
                            str(args.boot_wait), "--keep"], text=True,
                           stdout=None if args.show_boot_log else subprocess.PIPE,
                           stderr=subprocess.STDOUT)
        if r.returncode != 0:
            sys.exit("boot runner failed rc=%d\n%s" % (r.returncode, r.stdout or ""))
        if not args.show_boot_log and r.stdout:
            for line in r.stdout.splitlines():
                if any(k in line for k in ("hpmcucon:", "HPMCU-BOOT:", "Run /init")):
                    print(line, flush=True)
        print("== attaching to ttyHPM0 via SRAM rings ==", flush=True)

    fd = os.open("/dev/mem", os.O_RDWR | os.O_SYNC)

    def mm(addr):
        return mmap.mmap(fd, 0x1000, mmap.MAP_SHARED,
                         mmap.PROT_READ | mmap.PROT_WRITE, offset=addr)

    outm, inm = mm(OUT_ADDR), mm(IN_ADDR)
    out_ring, in_ring = Ring(outm), Ring(inm)
    saw_sentinel = False

    def emit(data):
        nonlocal saw_sentinel
        write_stdout(data)
        if SENTINEL in data:
            saw_sentinel = True

    try:
        # Whatever the tty already produced (prompt/echo/banner).  A fresh
        # hush normally leaves its prompt in the TX ring while detached.  If
        # a previous bridge already consumed it, send one bare newline so the
        # resident hush re-prints the prompt before we start the session.
        initial = drain(out_ring, idle=0.08, max_wait=0.8)
        emit(initial)
        if not re.search(rb"[#$] $", initial[-96:]):
            in_ring.send(b"\n")
            emit(drain(out_ring, idle=0.08, max_wait=0.8))

        if args.cmd:
            for line in args.cmd:
                in_ring.send((line + "\n").encode())
                emit(drain(out_ring, idle=0.8, max_wait=8.0))
                if line.strip() in ("exit", "logout"):
                    break
            else:
                in_ring.send(b"exit\n")
            # Wait for /init's "[hush exited rc=..]" sentinel after hush exits.
            deadline = time.time() + 5.0
            while not saw_sentinel and time.time() < deadline:
                emit(drain(out_ring, idle=0.15, max_wait=0.8))
        elif sys.stdin.isatty():
            import termios
            import tty
            local_fd = sys.stdin.fileno()
            old_attrs = termios.tcgetattr(local_fd)
            tty.setraw(local_fd)
            print("== raw tty attached (HPMCU stays resident); 'exit' or Ctrl-] detaches ==",
                  file=sys.stderr, flush=True)
            try:
                while not saw_sentinel:
                    r, _, _ = select.select([local_fd], [], [], 0.02)
                    if r:
                        data = os.read(local_fd, 1024)
                        if not data:
                            in_ring.send(b"exit\n")
                            break
                        if b"\x1d" in data:  # local Ctrl-] escape
                            in_ring.send(b"exit\n")
                            data = data.split(b"\x1d", 1)[0]
                        if data:
                            in_ring.send(data)
                    emit(out_ring.read_output())
                # If this was only a logout (sentinel seen), stop reading
                # immediately: /init sleeps 1 s and respawns hush for the next
                # attach, so its new prompt stays queued for that session.
                if not saw_sentinel:
                    end = time.time() + 0.3
                    while time.time() < end:
                        emit(out_ring.read_output())
                        time.sleep(0.02)
            finally:
                termios.tcsetattr(local_fd, termios.TCSADRAIN, old_attrs)
        else:
            # Piped input: forward line by line, showing tty echo/output.
            for raw in sys.stdin:
                line = raw.rstrip("\r\n")
                in_ring.send((line + "\n").encode())
                emit(drain(out_ring, idle=0.8, max_wait=8.0))
                if line.strip() in ("exit", "logout"):
                    break
            else:
                in_ring.send(b"exit\n")
            deadline = time.time() + 5.0
            while not saw_sentinel and time.time() < deadline:
                emit(drain(out_ring, idle=0.15, max_wait=0.8))
        # One last short drain for non-logout exits; after a logout keep the
        # next session's prompt untouched in the ring.
        if not saw_sentinel:
            end = time.time() + 0.3
            while time.time() < end:
                emit(out_ring.read_output())
                time.sleep(0.02)
    finally:
        try:
            outm.close()
            inm.close()
        except Exception:
            pass
        try:
            os.close(fd)
        except Exception:
            pass
        if not args.keep:
            print("\n== stop HPMCU and restore ARM/SRAM state ==", flush=True)
            subprocess.run([sys.executable, "-u", CTL, "stop"], check=False)


if __name__ == "__main__":
    main()
