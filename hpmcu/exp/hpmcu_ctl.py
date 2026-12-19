#!/usr/bin/env python3
"""Load and talk to firmware on the Rockchip RV1103/RV1106 HPMCU (RISC-V).

Run this ON THE BOARD as root. It only uses the Python standard library and
/dev/mem. Designed for the Luckfox Pico Plus (RV1103G1) running the stock
5.10.110 Alpine image, but the register sequence is the one used by Rockchip's
U-Boot for RV1106/RV1103.

    ./hpmcu_ctl.py status
    ./hpmcu_ctl.py load firmware/mailbox-demo.bin
    ./hpmcu_ctl.py ping 0x12345678
    ./hpmcu_ctl.py led on
    ./hpmcu_ctl.py led off
    ./hpmcu_ctl.py calc "(12+30)*3 - 7/2"
    ./hpmcu_ctl.py calc              # interactive calculator (reads stdin)
    ./hpmcu_ctl.py stop

`load` snapshots the whole 256 KiB on-chip SRAM, the registers it changes, and
the Linux LED trigger in /dev/shm. `stop` resets the HPMCU and puts the whole
SRAM snapshot and the saved registers back, verifying its SHA-256. The snapshot
lives in tmpfs, so a reboot always clears it.
"""

import argparse
import hashlib
import json
import mmap
import os
import struct
import sys
import time

# ---------------------------------------------------------------------------
# Hardware constants (RV1106/RV1103)
# ---------------------------------------------------------------------------
CORE_GRF = 0xFF040000
REG_CACHE_PERI_START = CORE_GRF + 0x24
REG_CACHE_PERI_END = CORE_GRF + 0x28
REG_MCU_CACHE_MISC = CORE_GRF + 0x2C
REG_MCU_CACHE_STATUS = CORE_GRF + 0x30
REG_RESET = 0xFF3B8A04               # CORECRU_CORESOFTRST_CON01
REG_HPMCU_BOOT_ADDR = 0xFF076044     # CORE_SGRF_HPMCU_BOOT_ADDR
REG_GPIO3_DR_H = 0xFF550004          # LED = GPIO3_C6 = bank3 pin22 = bit6

RESET_ASSERT = 0x001E001E
RESET_RELEASE = 0x001E0000
CACHE_START_VALUE = 0x000FF000       # uncached peripheral window 0xFF000000..
CACHE_END_VALUE = 0x000FFC00         # ..0xFFC00000

SRAM_BASE = 0xFF6C0000
SRAM_SIZE = 0x40000
LOAD_ADDR = 0xFF6C0000
STACK_TOP = 0xFF6D0000
# Leave room for the downward-growing stack between the image and 0xFF6D0000.
MAX_FW_SIZE = (STACK_TOP - LOAD_ADDR) - 0x1000

LED_MASK = 1 << 6
LED_TRIGGER_PATH = "/sys/class/leds/work/trigger"
LED_BRIGHTNESS_PATH = "/sys/class/leds/work/brightness"

SHARED_BASE = 0xFF6E0000             # must match main.c
SHARED_SIZE = 0x1000
MAGIC = 0x484D4355                   # "HMCU"
CALC_MAGIC = 0x43414C43              # calculator.bin

# calculator.bin shared-page layout (see src/calc_main.c)
CALC_REQ_SEQ = 0x08
CALC_ACK_SEQ = 0x0C
CALC_RESULT = 0x10
CALC_STATUS = 0x14
CALC_EXPR_LEN = 0x20
CALC_ERROR_POS = 0x24
CALC_EXPR = 0x28
CALC_EXPR_MAX = 128
CALC_ERR_SYNTAX = 1
CALC_STATUS_TEXT = {
    0: "ok",
    1: "syntax error",
    2: "division by zero",
    3: "32-bit signed overflow",
    4: "expression too long",
    5: "empty expression",
}

CMD_PING = 1
CMD_LED_ON = 2
CMD_LED_OFF = 3
CMD_LED_TOGGLE = 4
CMD_INFO = 5
CMD_ADD = 6

STATE_DIR = "/dev/shm" if os.path.isdir("/dev/shm") else "/tmp"
BACKUP_SRAM = os.path.join(STATE_DIR, "hpmcu-orig-sram.bin")
STATE_JSON = os.path.join(STATE_DIR, "hpmcu-orig.json")


def eprint(*a):
    print(*a, file=sys.stderr)


def boot_id():
    try:
        with open("/proc/sys/kernel/random/boot_id", "r") as f:
            return f.read().strip()
    except OSError:
        return ""


class Mem:
    """Tiny /dev/mem accessor using page-sized mmap() calls."""

    def __init__(self):
        self.fd = os.open("/dev/mem", os.O_RDWR | os.O_SYNC)

    def close(self):
        os.close(self.fd)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def map(self, addr, length):
        return mmap.mmap(self.fd, length, mmap.MAP_SHARED,
                         mmap.PROT_READ | mmap.PROT_WRITE, offset=addr)

    def read32(self, addr):
        base = addr & ~0xFFF
        off = addr - base
        m = mmap.mmap(self.fd, 4096, mmap.MAP_SHARED,
                      mmap.PROT_READ | mmap.PROT_WRITE, offset=base)
        try:
            return struct.unpack_from("<I", m, off)[0]
        finally:
            m.close()

    def write32(self, addr, value):
        base = addr & ~0xFFF
        off = addr - base
        m = mmap.mmap(self.fd, 4096, mmap.MAP_SHARED,
                      mmap.PROT_READ | mmap.PROT_WRITE, offset=base)
        try:
            m[off:off + 4] = struct.pack("<I", value & 0xFFFFFFFF)
        finally:
            m.close()


def read_led_trigger():
    try:
        with open(LED_TRIGGER_PATH, "r") as f:
            raw = f.read().strip()
    except OSError:
        return None, None
    active = None
    for token in raw.split():
        if token.startswith("[") and token.endswith("]"):
            active = token[1:-1]
    return raw, active


def read_led_brightness():
    try:
        with open(LED_BRIGHTNESS_PATH, "r") as f:
            return f.read().strip()
    except OSError:
        return None


def parse_shared(mem):
    """Read the 32-byte mailbox page. Reading SRAM is harmless."""
    m = mem.map(SHARED_BASE, SHARED_SIZE)
    try:
        vals = struct.unpack_from("<8I", m, 0)
    finally:
        m.close()
    keys = ("ready", "heartbeat", "cmd", "arg", "ack", "result",
            "fault_cause", "fault_epc")
    return dict(zip(keys, vals))


def parse_calc(mem):
    """Read the calculator mailbox fields (ready..error_pos)."""
    m = mem.map(SHARED_BASE, SHARED_SIZE)
    try:
        vals = struct.unpack_from("<10I", m, 0)
    finally:
        m.close()
    keys = ("ready", "heartbeat", "req_seq", "ack_seq", "result_u",
            "status", "fault_cause", "fault_epc", "expr_len", "error_pos")
    d = dict(zip(keys, vals))
    ru = d.pop("result_u")
    d["result"] = ru - 0x100000000 if ru & 0x80000000 else ru
    return d


def print_status(mem):
    reset = mem.read32(REG_RESET)
    boot_addr = mem.read32(REG_HPMCU_BOOT_ADDR)
    cstart = mem.read32(REG_CACHE_PERI_START)
    cend = mem.read32(REG_CACHE_PERI_END)
    cmisc = mem.read32(REG_MCU_CACHE_MISC)
    cstat = mem.read32(REG_MCU_CACHE_STATUS)
    drh = mem.read32(REG_GPIO3_DR_H)
    raw_trigger, active_trigger = read_led_trigger()
    brightness = read_led_brightness()

    held = (reset & 0x1E) != 0
    print("HPMCU reset reg 0x%08x = 0x%08x  -> %s" %
          (REG_RESET, reset, "held in reset" if held else "out of reset"))
    print("HPMCU boot addr 0x%08x = 0x%08x" % (REG_HPMCU_BOOT_ADDR, boot_addr))
    print("cache window start/end/misc = 0x%08x / 0x%08x / 0x%08x" %
          (cstart, cend, cmisc))
    print("MCU_CACHE_STATUS = 0x%08x (ndm_rst_n_out=%d wfi_halted=%d "
          "flush_ack=%d cache_idle=%d)" %
          (cstat, (cstat >> 3) & 1, (cstat >> 2) & 1,
           (cstat >> 1) & 1, cstat & 1))
    print("GPIO3_DR_H = 0x%08x -> work LED bit %s" %
          (drh, "ON" if drh & LED_MASK else "OFF"))
    print("Linux LED: trigger_active=%s brightness=%s" %
          (active_trigger, brightness))

    sh = parse_shared(mem)
    calc = parse_calc(mem)
    if sh["ready"] == MAGIC and held:
        print("mailbox @0x%08x: stale READY magic in SRAM (HPMCU is held in "
              "reset; not running)" % SHARED_BASE)
    elif sh["ready"] == MAGIC:
        print("mailbox @0x%08x: READY heartbeat=0x%08x cmd=0x%x ack=0x%x "
              "result=0x%08x" %
              (SHARED_BASE, sh["heartbeat"], sh["cmd"], sh["ack"],
               sh["result"]))
        if sh["fault_cause"] or sh["fault_epc"]:
            print("  !! trap recorded: mcause=0x%08x mepc=0x%08x" %
                  (sh["fault_cause"], sh["fault_epc"]))
    elif calc["ready"] == CALC_MAGIC and held:
        print("calculator @0x%08x: stale READY magic in SRAM (HPMCU is held "
              "in reset; not running)" % SHARED_BASE)
    elif calc["ready"] == CALC_MAGIC:
        print("calculator @0x%08x: READY heartbeat=0x%08x req=0x%x ack=0x%x "
              "result=%d status=%d" %
              (SHARED_BASE, calc["heartbeat"], calc["req_seq"],
               calc["ack_seq"], calc["result"], calc["status"]))
        if calc["fault_cause"] or calc["fault_epc"]:
            print("  !! trap recorded: mcause=0x%08x mepc=0x%08x" %
                  (calc["fault_cause"], calc["fault_epc"]))
    else:
        print("mailbox @0x%08x: no mailbox/calculator firmware (ready=0x%08x)" %
              (SHARED_BASE, sh["ready"]))
    if os.path.exists(BACKUP_SRAM):
        print("backup present: %s" % BACKUP_SRAM)
    else:
        print("backup: none")


def save_original(mem):
    """Snapshot everything needed to undo a load. Never overwrite a live backup."""
    current_boot = boot_id()
    if os.path.exists(BACKUP_SRAM) and os.path.exists(STATE_JSON):
        try:
            with open(STATE_JSON) as f:
                meta = json.load(f)
            if meta.get("boot_id") == current_boot and \
                    os.path.getsize(BACKUP_SRAM) == SRAM_SIZE:
                return meta
        except (OSError, ValueError):
            pass

    m = mem.map(SRAM_BASE, SRAM_SIZE)
    try:
        original = bytes(m[:])
    finally:
        m.close()
    raw_trigger, active_trigger = read_led_trigger()
    meta = {
        "boot_id": current_boot,
        "sram_sha256": hashlib.sha256(original).hexdigest(),
        "regs": {
            "cache_start": mem.read32(REG_CACHE_PERI_START),
            "cache_end": mem.read32(REG_CACHE_PERI_END),
            "cache_misc": mem.read32(REG_MCU_CACHE_MISC),
            "boot_addr": mem.read32(REG_HPMCU_BOOT_ADDR),
            "gpio3_dr_h": mem.read32(REG_GPIO3_DR_H),
        },
        "trigger_raw": raw_trigger,
        "trigger_active": active_trigger,
    }
    with open(BACKUP_SRAM, "wb") as f:
        f.write(original)
    with open(STATE_JSON, "w") as f:
        json.dump(meta, f, indent=2)
    return meta


def cmd_load(args):
    try:
        with open(args.file, "rb") as f:
            fw = f.read()
    except OSError as exc:
        eprint("cannot read firmware: %s" % exc)
        return 1
    entry = int(args.entry, 0)
    if not fw:
        eprint("empty firmware")
        return 1
    if len(fw) > MAX_FW_SIZE:
        eprint("firmware too large: %d bytes (max %d to keep stack at 0x%08x)" %
               (len(fw), MAX_FW_SIZE, STACK_TOP))
        return 1
    if entry % 4:
        eprint("entry must be 4-byte aligned")
        return 1
    if not (SRAM_BASE <= entry and entry + len(fw) <= STACK_TOP):
        eprint("entry/image must fit in 0x%08x..0x%08x" % (SRAM_BASE, STACK_TOP))
        return 1

    with Mem() as mem:
        meta = save_original(mem)
        # The stock LED trigger is already [none]; stop it from fighting us.
        if meta.get("trigger_active") not in (None, "none"):
            try:
                with open(LED_TRIGGER_PATH, "w") as f:
                    f.write("none\n")
            except OSError as exc:
                eprint("warning: could not set LED trigger to none: %s" % exc)

        m = mem.map(SRAM_BASE, SRAM_SIZE)
        try:
            # Same order as Rockchip U-Boot's fit_standalone_release("hpmcu").
            mem.write32(REG_CACHE_PERI_START, CACHE_START_VALUE)
            mem.write32(REG_CACHE_PERI_END, CACHE_END_VALUE)
            mem.write32(REG_RESET, RESET_ASSERT)
            time.sleep(0.05)
            off = entry - SRAM_BASE
            m[off:off + len(fw)] = fw
            mem.write32(REG_HPMCU_BOOT_ADDR, entry)
            mem.write32(REG_RESET, RESET_RELEASE)
        finally:
            m.close()
        time.sleep(0.08)
        reset = mem.read32(REG_RESET)
        cstat = mem.read32(REG_MCU_CACHE_STATUS)
        print("loaded %d bytes at 0x%08x, entry 0x%08x" %
              (len(fw), entry, entry))
        print("reset reg=0x%08x cache_status=0x%08x" % (reset, cstat))
        sh = parse_shared(mem)
        if sh["ready"] == MAGIC:
            print("mailbox READY: heartbeat=0x%08x" % sh["heartbeat"])
        else:
            calc = parse_calc(mem)
            if calc["ready"] == CALC_MAGIC:
                print("calculator READY: heartbeat=0x%08x" %
                      calc["heartbeat"])
            else:
                print("core released (no mailbox/calculator magic; expected "
                      "for third-party firmware)")
    return 0


def cmd_stop(args):
    with Mem() as mem:
        mem.write32(REG_RESET, RESET_ASSERT)
        time.sleep(0.05)
        restored = False
        sram_ok = True
        if os.path.exists(STATE_JSON):
            try:
                with open(STATE_JSON) as f:
                    meta = json.load(f)
            except (OSError, ValueError):
                meta = None
            if meta and meta.get("boot_id") == boot_id():
                regs = meta.get("regs", {})
                for reg, key in ((REG_CACHE_PERI_START, "cache_start"),
                                 (REG_CACHE_PERI_END, "cache_end"),
                                 (REG_MCU_CACHE_MISC, "cache_misc"),
                                 (REG_HPMCU_BOOT_ADDR, "boot_addr")):
                    if key in regs:
                        mem.write32(reg, int(regs[key]))
                if os.path.exists(BACKUP_SRAM) and \
                        os.path.getsize(BACKUP_SRAM) == SRAM_SIZE:
                    with open(BACKUP_SRAM, "rb") as f:
                        original = f.read()
                    m = mem.map(SRAM_BASE, SRAM_SIZE)
                    try:
                        # Restore the complete 256 KiB snapshot. Running an
                        # HPMCU image can also make hardware/scratch writes
                        # outside the image and mailbox (e.g. 0xFF6FD680).
                        want = meta.get("sram_sha256")
                        sram_ok = False
                        for attempt in range(6):
                            m[:] = original
                            time.sleep(0.03)
                            if not want or \
                                    hashlib.sha256(bytes(m[:])).hexdigest() == want:
                                sram_ok = True
                                break
                    finally:
                        m.close()
                    if not sram_ok:
                        eprint("warning: SRAM readback still differs from the "
                               "snapshot; backup kept in /dev/shm for retry")
                if "gpio3_dr_h" in regs:
                    # GPIO data registers are write-masked. Restore all 16
                    # high-bank output bits from the saved readback value.
                    old_dr = int(regs["gpio3_dr_h"]) & 0xFFFF
                    mem.write32(REG_GPIO3_DR_H, (0xFFFF << 16) | old_dr)
                trig = meta.get("trigger_active")
                if trig and trig != "none":
                    try:
                        with open(LED_TRIGGER_PATH, "w") as f:
                            f.write(trig + "\n")
                    except OSError as exc:
                        eprint("warning: could not restore LED trigger: %s" % exc)
                if sram_ok:
                    restored = True
                    for path in (BACKUP_SRAM, STATE_JSON):
                        try:
                            os.unlink(path)
                        except OSError:
                            pass
        print("HPMCU reset asserted: 0x%08x; cache_status=0x%08x" %
              (mem.read32(REG_RESET), mem.read32(REG_MCU_CACHE_STATUS)))
        print("GPIO3_DR_H=0x%08x; original state %s" %
              (mem.read32(REG_GPIO3_DR_H),
               "restored" if restored else "not restored (no backup)"))
    return 0 if sram_ok else 1


def mailbox_transaction(mem, cmd, arg):
    m = mem.map(SHARED_BASE, SHARED_SIZE)
    try:
        ready = struct.unpack_from("<I", m, 0)[0]
        if ready != MAGIC:
            eprint("mailbox firmware is not running (ready=0x%08x). "
                   "Load firmware/mailbox-demo.bin first." % ready)
            return None
        hb1 = struct.unpack_from("<I", m, 4)[0]
        time.sleep(0.02)
        hb2 = struct.unpack_from("<I", m, 4)[0]
        if hb1 == hb2:
            fault, epc = struct.unpack_from("<II", m, 24)
            if fault or epc:
                eprint("HPMCU heartbeat stopped; trap mcause=0x%08x mepc=0x%08x"
                       % (fault, epc))
            else:
                eprint("HPMCU heartbeat is not advancing (stopped?)")
            return None
        # Clear the previous acknowledgement before submitting a new command.
        # The firmware clears cmd before it raises ack, and leaves ack set.
        struct.pack_into("<I", m, 16, 0)
        struct.pack_into("<I", m, 12, arg & 0xFFFFFFFF)
        struct.pack_into("<I", m, 8, cmd & 0xFFFFFFFF)
        deadline = time.time() + 2.0
        ack = 0
        while time.time() < deadline:
            ack = struct.unpack_from("<I", m, 16)[0]
            if ack == (cmd & 0xFFFFFFFF):
                result = struct.unpack_from("<I", m, 20)[0]
                return result
            time.sleep(0.001)
        fault, epc = struct.unpack_from("<II", m, 24)
        eprint("timeout waiting for ack 0x%x (last ack=0x%x fault=0x%x epc=0x%x)"
               % (cmd, ack, fault, epc))
        return None
    finally:
        m.close()


def cmd_send(args):
    with Mem() as mem:
        res = mailbox_transaction(mem, args.cmd, args.arg)
        if res is None:
            return 1
        print("cmd=0x%x arg=0x%08x -> result=0x%08x" % (args.cmd, args.arg, res))
    return 0


def cmd_ping(args):
    expected = args.arg ^ 0x5A5AA5A5
    with Mem() as mem:
        res = mailbox_transaction(mem, CMD_PING, args.arg)
        if res is None:
            return 1
        ok = res == expected
        print("PING arg=0x%08x -> 0x%08x (expected 0x%08x) %s" %
              (args.arg, res, expected, "OK" if ok else "MISMATCH"))
        return 0 if ok else 1


def cmd_led(args):
    if args.action == "status":
        with Mem() as mem:
            drh = mem.read32(REG_GPIO3_DR_H)
            print("GPIO3_DR_H=0x%08x -> work LED %s; Linux brightness=%s" %
                  (drh, "ON" if drh & LED_MASK else "OFF",
                   read_led_brightness()))
            return 0
    cmds = {"on": CMD_LED_ON, "off": CMD_LED_OFF, "toggle": CMD_LED_TOGGLE}
    with Mem() as mem:
        res = mailbox_transaction(mem, cmds[args.action], 0)
        if res is None:
            return 1
        drh = mem.read32(REG_GPIO3_DR_H)
        print("LED %s: firmware returned 0x%08x, GPIO3_DR_H=0x%08x (%s)" %
              (args.action, res, drh, "ON" if drh & LED_MASK else "OFF"))
        return 0


def cmd_heartbeat(args):
    with Mem() as mem:
        m = mem.map(SHARED_BASE, SHARED_SIZE)
        try:
            ready = struct.unpack_from("<I", m, 0)[0]
            if ready not in (MAGIC, CALC_MAGIC):
                eprint("no mailbox/calculator firmware (ready=0x%08x)" % ready)
                return 1
            vals = []
            for _ in range(args.samples):
                vals.append(struct.unpack_from("<I", m, 4)[0])
                if len(vals) < args.samples:
                    time.sleep(args.interval)
        finally:
            m.close()
    print("heartbeat samples:", " ".join("0x%08x" % v for v in vals))
    advancing = len(set(vals)) > 1
    print("advancing:", "YES" if advancing else "NO")
    return 0 if advancing else 1


def calculator_transaction(mem, expr, timeout=2.0):
    """Send one expression to calculator.bin; return a result dict or None."""
    try:
        raw = expr.encode("ascii")
    except UnicodeEncodeError:
        return {"ok": False, "status": CALC_ERR_SYNTAX, "error_pos": 0,
                "message": "only ASCII expressions are supported"}
    if len(raw) > CALC_EXPR_MAX:
        return {"ok": False, "status": 4, "error_pos": None,
                "message": "expression too long (max %d characters)" %
                           CALC_EXPR_MAX}

    m = mem.map(SHARED_BASE, SHARED_SIZE)
    try:
        ready = struct.unpack_from("<I", m, 0)[0]
        if ready != CALC_MAGIC:
            eprint("calculator firmware is not running (ready=0x%08x). "
                   "Load firmware/calculator.bin first." % ready)
            return None
        hb1 = struct.unpack_from("<I", m, 4)[0]
        time.sleep(0.02)
        hb2 = struct.unpack_from("<I", m, 4)[0]
        fault, epc = struct.unpack_from("<II", m, 24)
        if fault or epc:
            eprint("HPMCU trap recorded: mcause=0x%08x mepc=0x%08x" %
                   (fault, epc))
            return None
        if hb1 == hb2:
            eprint("HPMCU heartbeat is not advancing (stopped?)")
            return None

        ack = struct.unpack_from("<I", m, 0x0C)[0]
        seq = (ack + 1) & 0xFFFFFFFF
        struct.pack_into("<I", m, CALC_EXPR_LEN, len(raw))
        struct.pack_into("<I", m, CALC_ERROR_POS, 0)
        m[CALC_EXPR:CALC_EXPR + len(raw)] = raw
        m[CALC_EXPR + len(raw)] = 0
        # Publish last, after the whole expression is in place.
        struct.pack_into("<I", m, CALC_REQ_SEQ, seq)

        deadline = time.time() + timeout
        while time.time() < deadline:
            got = struct.unpack_from("<I", m, CALC_ACK_SEQ)[0]
            if got == seq:
                status = struct.unpack_from("<I", m, CALC_STATUS)[0]
                result_u = struct.unpack_from("<I", m, CALC_RESULT)[0]
                errpos = struct.unpack_from("<I", m, CALC_ERROR_POS)[0]
                fault, epc = struct.unpack_from("<II", m, 24)
                if fault or epc:
                    eprint("HPMCU trap recorded: mcause=0x%08x mepc=0x%08x" %
                           (fault, epc))
                    return None
                if status == 0:
                    result = result_u - 0x100000000 \
                        if result_u & 0x80000000 else result_u
                    return {"ok": True, "value": result}
                return {"ok": False, "status": status, "error_pos": errpos,
                        "message": CALC_STATUS_TEXT.get(
                            status, "unknown error %d" % status)}
            time.sleep(0.001)

        fault, epc = struct.unpack_from("<II", m, 24)
        eprint("timeout waiting for calculator ack 0x%x (fault=0x%x epc=0x%x)"
               % (seq, fault, epc))
        return None
    finally:
        m.close()


def format_calc_result(expr, res, interactive=False):
    if res["ok"]:
        v = res["value"]
        if interactive:
            return "= %d (0x%08x)" % (v, v & 0xFFFFFFFF)
        return "%s = %d (0x%08x)" % (expr, v, v & 0xFFFFFFFF)
    status = res.get("status")
    msg = res.get("message") or CALC_STATUS_TEXT.get(status, "unknown error")
    pos = res.get("error_pos")
    if pos is not None and status in (1, 2, 3):
        msg += " (column %d)" % (pos + 1)
    if interactive:
        return "error: %s" % msg
    return "%s -> error: %s" % (expr, msg)


def cmd_calc(args):
    """Run expressions on calculator.bin. With no args, read stdin / REPL."""
    with Mem() as mem:
        if args.expr:
            all_ok = True
            for expr in args.expr:
                res = calculator_transaction(mem, expr)
                if res is None:
                    return 1
                print(format_calc_result(expr, res))
                all_ok = all_ok and res["ok"]
            return 0 if all_ok else 1

        interactive = sys.stdin.isatty()
        all_ok = True
        if interactive:
            print("HPMCU signed 32-bit calculator: + - * / % ( ), unary +/-")
            print("Enter an expression, or 'quit' to exit.")
        while True:
            try:
                if interactive:
                    try:
                        line = input("calc> ")
                    except EOFError:
                        print()
                        break
                    except KeyboardInterrupt:
                        print()
                        break
                else:
                    line = sys.stdin.readline()
                    if line == "":
                        break
                    line = line.rstrip("\r\n")
            except KeyboardInterrupt:
                if interactive:
                    print()
                break

            text = line.strip()
            if not text:
                continue
            if interactive and text.lower() in ("quit", "exit", "q"):
                break
            if interactive and text in ("help", "?"):
                print("Operators: + - * / % ( ), unary +/-, 32-bit signed integers.")
                print("Example: (12+30)*3 - 7/2")
                continue
            res = calculator_transaction(mem, line)
            if res is None:
                return 1
            all_ok = all_ok and res["ok"]
            print(format_calc_result(line, res, interactive=interactive),
                  flush=True)
        return 0 if (interactive or all_ok) else 1


def cmd_status(args):
    with Mem() as mem:
        print_status(mem)
    return 0


def main():
    ap = argparse.ArgumentParser(
        description="Load bare-metal firmware on the RV1103/RV1106 HPMCU and "
                    "talk to the mailbox / calculator demos. Run as root on "
                    "the board.")
    sub = ap.add_subparsers(dest="command", required=True)

    p = sub.add_parser("status", help="show HPMCU, LED and mailbox state")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("load", help="load a raw RISC-V firmware and release reset")
    p.add_argument("file")
    p.add_argument("--entry", default=hex(LOAD_ADDR),
                   help="entry/boot address (default 0xff6c0000)")
    p.set_defaults(func=cmd_load)

    p = sub.add_parser("stop", help="assert reset and restore saved state")
    p.set_defaults(func=cmd_stop)

    p = sub.add_parser("send", help="send a raw mailbox command")
    p.add_argument("cmd", type=lambda x: int(x, 0))
    p.add_argument("arg", nargs="?", type=lambda x: int(x, 0), default=0)
    p.set_defaults(func=cmd_send)

    p = sub.add_parser("ping", help="mailbox round-trip test")
    p.add_argument("arg", nargs="?", type=lambda x: int(x, 0), default=0x12345678)
    p.set_defaults(func=cmd_ping)

    p = sub.add_parser("led", help="control the onboard work LED from the HPMCU")
    p.add_argument("action", choices=["on", "off", "toggle", "status"])
    p.set_defaults(func=cmd_led)

    p = sub.add_parser("heartbeat", help="sample the firmware heartbeat counter")
    p.add_argument("--samples", type=int, default=5)
    p.add_argument("--interval", type=float, default=0.05)
    p.set_defaults(func=cmd_heartbeat)

    p = sub.add_parser("calc",
                       help="evaluate integer expressions on the HPMCU "
                            "(load firmware/calculator.bin first)")
    # REMAINDER keeps leading '-' expressions such as "-5+2" from being
    # mistaken for option flags by argparse.
    p.add_argument("expr", nargs=argparse.REMAINDER,
                   help="expression(s); with none, read stdin or run a REPL")
    p.set_defaults(func=cmd_calc)

    args = ap.parse_args()
    if os.geteuid() != 0:
        eprint("must run as root (needs /dev/mem)")
        return 1
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
