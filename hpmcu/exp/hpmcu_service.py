#!/usr/bin/env python3
"""hpmcu-linux - lifecycle/console manager for the resident HPMCU RISC-V Linux.

Runs on the ARM side as root (installed at /opt/hpmcu-linux/hpmcu_service.py
and /usr/local/bin/hpmcu-linux):

    hpmcu-linux start      boot the 16 MB HPMCU Linux and leave it resident
    hpmcu-linux enter      attach this terminal to ttyHPM0 (alias: console)
    hpmcu-linux status     running/stopped, reset/boot registers, guest ticks
    hpmcu-linux logs       print the captured boot console log
    hpmcu-linux stop       reset HPMCU and restore the saved SRAM snapshot
    hpmcu-linux restart    stop + start

The guest is a real resident system: once started, HPMCU keeps running
independently of any terminal.  /init (PID1) is a getty-like loop around
BusyBox hush on /dev/ttyHPM0.  Typing `exit` or Ctrl-D in the shell ends only
that terminal session; PID1 stays alive and spawns a fresh hush for the next
`hpmcu-linux enter`.  Ctrl-] in the local raw terminal asks the current hush
to exit and detaches; it never stops or resets the guest.

Only `stop`/`restart` (or ARM reboot) resets HPMCU.  The guest kernel's tty
driver and the ARM-side bridge are in hpmcucon.c and hpmcu_hush.py.
"""
import fcntl
import mmap
import os
import struct
import subprocess
import sys
import time

HERE = "/opt/hpmcu-linux"
CTL = os.path.join(HERE, "hpmcu_ctl.py")
RUNNER = os.path.join(HERE, "hpmcu_linux_run.py")
BRIDGE = os.path.join(HERE, "hpmcu_hush.py")
BOOT_LOG = os.path.join(HERE, "boot.log")
LAST_START = os.path.join(HERE, "last-start.log")
LOCK = "/run/hpmcu-linux.lock"

RESET_REG = 0xFF3B8A04
BOOTADDR_REG = 0xFF076044
TICK_REG = 0xFF6F2180
HPMCU_RESET_HELD = 0x1E
HPMCU_BOOT_ADDR = 0xFF6C0000


def read_u32(addr):
    page = addr & ~0xFFF
    off = addr - page
    fd = os.open("/dev/mem", os.O_RDWR | os.O_SYNC)
    try:
        m = mmap.mmap(fd, 0x1000, mmap.MAP_SHARED,
                      mmap.PROT_READ | mmap.PROT_WRITE, offset=page)
        try:
            return struct.unpack_from("<I", m, off)[0]
        finally:
            m.close()
    finally:
        os.close(fd)


def guest_state():
    reset = read_u32(RESET_REG)
    boot = read_u32(BOOTADDR_REG)
    running = ((reset & HPMCU_RESET_HELD) != HPMCU_RESET_HELD)
    return running, reset, boot


def acquire_lock():
    fd = os.open(LOCK, os.O_RDWR | os.O_CREAT, 0o644)
    fcntl.flock(fd, fcntl.LOCK_EX)
    return fd


def do_start(boot_wait):
    if guest_state()[0]:
        print("hpmcu-linux: already running (HPMCU out of reset)")
        return 0
    print("hpmcu-linux: starting resident HPMCU Linux (16 MB, boot wait %.0fs)..."
          % boot_wait, flush=True)
    t0 = time.time()
    r = subprocess.run([sys.executable, "-u", RUNNER, "--seconds",
                        str(boot_wait), "--keep", "--log", BOOT_LOG],
                       text=True, stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT)
    try:
        with open(LAST_START, "w") as f:
            f.write(r.stdout or "")
    except OSError:
        pass
    if r.returncode != 0:
        print(r.stdout or "")
        print("hpmcu-linux: boot runner failed rc=%d" % r.returncode)
        return 1
    running, reset, boot = guest_state()
    if not running:
        print((r.stdout or "")[-2000:])
        print("hpmcu-linux: HPMCU did not stay out of reset (reset=%#x boot=%#x)"
              % (reset, boot))
        return 1
    for line in (r.stdout or "").splitlines():
        if any(k in line for k in ("hpmcucon:", "Run /init",
                                   "HPMCU-BOOT:", "captured ")):
            print("  " + line.strip())
    tick = read_u32(TICK_REG)
    print("hpmcu-linux: started in %.1fs; resident and detached from this terminal."
          % (time.time() - t0))
    print("  HPMCU out of reset, boot address %#x, timer ticks=%d"
          % (boot, tick))
    print("  enter with: hpmcu-linux enter   (exit in hush only logs out)")
    print("  stop with:  hpmcu-linux stop")
    return 0


def do_stop():
    running, reset, boot = guest_state()
    if not running:
        print("hpmcu-linux: already stopped (HPMCU reset=%#x)" % reset)
        return 0
    print("hpmcu-linux: stopping resident HPMCU Linux...", flush=True)
    r = subprocess.run([sys.executable, "-u", CTL, "stop"], text=True,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if r.stdout:
        for line in r.stdout.splitlines():
            if line.strip():
                print("  " + line.rstrip())
    running, reset, boot = guest_state()
    if running:
        print("hpmcu-linux: stop failed (reset=%#x boot=%#x)" % (reset, boot))
        return 1
    print("hpmcu-linux: stopped (HPMCU held in reset, SRAM state restored)")
    return 0


def do_status():
    running, reset, boot = guest_state()
    if running:
        tick = read_u32(TICK_REG)
        print("hpmcu-linux: running (resident)")
        print("  HPMCU reset register: %#010x (out of reset)" % reset)
        print("  boot address:         %#010x" % boot)
        print("  timer ticks:          %d  (HZ=100; guest uptime about %.1f s)"
              % (tick, tick / 100.0))
        print("  console:              /dev/ttyHPM0 via 'hpmcu-linux enter'")
        return 0
    print("hpmcu-linux: stopped (HPMCU reset register %#010x)" % reset)
    return 3


def do_enter():
    if not guest_state()[0]:
        print("hpmcu-linux: not running; use 'hpmcu-linux start' first")
        return 1
    # The bridge only borrows the terminal. --attach-only --keep guarantees
    # that a shell logout/detach can never reset HPMCU.
    return subprocess.run([sys.executable, "-u", BRIDGE,
                           "--attach-only", "--keep"]).returncode


def do_logs():
    try:
        data = open(BOOT_LOG, "rb").read()
    except OSError as e:
        print("hpmcu-linux: no boot log (%s)" % e)
        return 1
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()
    return 0


USAGE = """usage: hpmcu-linux <command>

  start      boot HPMCU Linux (16 MB) and leave it resident in the background
  enter      attach this terminal to /dev/ttyHPM0 (alias: console, attach)
  status     show running/stopped, boot registers and guest timer ticks
  logs       print captured guest boot console
  stop       reset HPMCU and restore its saved SRAM snapshot
  restart    stop then start
  help       this text

Inside hush: `exit` or Ctrl-D logs out only this terminal; HPMCU Linux and
its PID1 stay resident and a fresh shell is ready for the next `enter`.
In the local raw terminal Ctrl-] also detaches without stopping the guest.
"""


def main():
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help", "help"):
        print(USAGE, end="")
        return 0
    cmd = sys.argv[1]
    if cmd in ("start", "boot", "up"):
        fd = acquire_lock()
        try:
            return do_start(17.0)
        finally:
            os.close(fd)
    if cmd in ("stop", "halt", "down", "shutdown"):
        fd = acquire_lock()
        try:
            return do_stop()
        finally:
            os.close(fd)
    if cmd in ("restart", "reboot"):
        fd = acquire_lock()
        try:
            rc = do_stop()
            if rc:
                return rc
            return do_start(17.0)
        finally:
            os.close(fd)
    if cmd in ("enter", "console", "attach", "shell", "tty"):
        return do_enter()
    if cmd in ("status", "stat"):
        return do_status()
    if cmd in ("logs", "log", "dmesg"):
        return do_logs()
    print("hpmcu-linux: unknown command %r\n\n%s" % (cmd, USAGE), end="",
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nhpmcu-linux: interrupted (detached; guest state unchanged)")
        sys.exit(130)
