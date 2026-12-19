#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""
Optional dynamic test of the REAL shim machine code (build/shim.bin), including
the assembly trap trampoline (src/trap_entry.S), the kernel-side forward stub
(tests/unicorn_kernel_stub.S) and the C emulation logic, using Unicorn 2.x's
RISC-V 32-bit emulation (QEMU TCG).

A 32-bit A instruction would execute natively in Unicorn, so the test never
lets it run: at each monitored A instruction address a UC_HOOK_CODE callback
injects the exact hardware trap state the HPMCU would produce for a missing A
extension (mepc=addr, mcause=2, mtval=insn, mstatus.MIE=0/MPIE=oldMIE/MPP=old
privilege, PC=mtvec) and lets the shim take over.  mret returns to mepc+4 and
the program continues.  Forwarded traps run into the real kernel-side stub at
0x03801000; a second callback at handle_exception (0x03801010) snapshots all
GPRs and CSRs and stops the emulator, so the test checks the complete
entry -> forward -> _hpmcu_fwd_stub -> handle_exception state hand-off.

Requires: pip install unicorn  (test-only dependency; not needed to build the
shim).  Run:  python3 tests/test_trap_asm_unicorn.py
"""
import os
import struct
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
BUILD = os.path.join(ROOT, "build")
UNI = os.path.join(BUILD, "unicorn")
SHIM_BIN = os.path.join(BUILD, "shim.bin")

try:
    import unicorn
    from unicorn import Uc, UC_ARCH_RISCV, UC_MODE_RISCV32, UC_HOOK_CODE, UC_HOOK_MEM_INVALID
    from unicorn import riscv_const as rc
except Exception as exc:  # pragma: no cover
    print("SKIP: unicorn not installed (%s)" % exc)
    sys.exit(0)

SRAM_BASE, SRAM_SIZE = 0xFF6C0000, 0x10000
DDR_BASE, DDR_SIZE = 0x03800000, 0x40000
SHIM_ADDR = 0xFF6C1000
FWD_SLOT = 0xFF6C1800
FWD_STUB_PTR = 0xFF6C1804
STUB_ADDR = 0x03801000
HANDLE_EXC = 0x03801010
CODE = 0x03802000
STACK_TOP = 0x0383F000
KS = 0x12345678  # kernel-owned mscratch value at trap time (user-mode trap)


def reg(name):
    return getattr(rc, "UC_RISCV_REG_" + name)


def xreg(i):
    for cand in ("UC_RISCV_REG_X%d" % i,):
        if hasattr(rc, cand):
            return getattr(rc, cand)
    abi = ["ZERO", "RA", "SP", "GP", "TP", "T0", "T1", "T2", "S0", "S1",
           "A0", "A1", "A2", "A3", "A4", "A5", "A6", "A7", "S2", "S3", "S4",
           "S5", "S6", "S7", "S8", "S9", "S10", "S11", "T3", "T4", "T5", "T6"]
    return reg(abi[i])


X = [xreg(i) for i in range(32)]
CSR = {n: reg(n) for n in ("MSTATUS", "MEPC", "MCAUSE", "MTVAL", "MSCRATCH", "MTVEC")}

# ABI register numbers
ZERO, RA, SP, GP, TP, T0, T1, T2, S0, S1 = range(10)
A0, A1, A2, A3, A4, A5, A6, A7 = range(10, 18)
S2, S3, S4, S5, S6, S7, S8, S9, S10, S11 = range(18, 28)
T3, T4, T5, T6 = range(28, 32)

F5_AMOADD, F5_AMOSWAP, F5_LR, F5_SC = 0x00, 0x01, 0x02, 0x03
F5_AMOXOR, F5_AMOOR, F5_AMOAND = 0x04, 0x08, 0x0C
F5_AMOMIN, F5_AMOMAX, F5_AMOMINU, F5_AMOMAXU = 0x10, 0x14, 0x18, 0x1C


def enc(funct5, aq, rl, rs2, rs1, rd):
    return (((funct5 & 31) << 27) | ((aq & 1) << 26) | ((rl & 1) << 25) |
            ((rs2 & 31) << 20) | ((rs1 & 31) << 15) | (2 << 12) |
            ((rd & 31) << 7) | 0x2F)


def enc_lr(aq, rl, rs1, rd):
    return enc(F5_LR, aq, rl, 0, rs1, rd)


def enc_sc(aq, rl, rs2, rs1, rd):
    return enc(F5_SC, aq, rl, rs2, rs1, rd)


def enc_amo(f5, aq, rl, rs2, rs1, rd):
    return enc(f5, aq, rl, rs2, rs1, rd)


def u32(v):
    return v & 0xFFFFFFFF


def s32(v):
    v &= 0xFFFFFFFF
    return v - 0x100000000 if v & 0x80000000 else v


def ref_amo(f5, old, src):
    old, src = u32(old), u32(src)
    if f5 == F5_AMOADD:
        return u32(old + src)
    if f5 == F5_AMOSWAP:
        return src
    if f5 == F5_AMOXOR:
        return old ^ src
    if f5 == F5_AMOAND:
        return old & src
    if f5 == F5_AMOOR:
        return old | src
    if f5 == F5_AMOMIN:
        return old if s32(old) < s32(src) else src
    if f5 == F5_AMOMAX:
        return old if s32(old) > s32(src) else src
    if f5 == F5_AMOMINU:
        return old if old < src else src
    if f5 == F5_AMOMAXU:
        return old if old > src else src
    raise ValueError(f5)


def build_kernel_stub():
    """Assemble tests/unicorn_kernel_stub.S at 0x03801000."""
    os.makedirs(UNI, exist_ok=True)
    prefix = None
    for cand in (
        os.path.join(ROOT, "..", "..", "..", "third_party", "xpack",
                     "xpack-riscv-none-elf-gcc-15.2.0-1", "bin", "riscv-none-elf-"),
        os.environ.get("RISCV_PREFIX", ""),
    ):
        if cand and os.path.exists(cand + "gcc"):
            prefix = cand
            break
    if prefix is None:
        raise SystemExit("RISC-V toolchain not found; set RISCV_PREFIX")
    elf = os.path.join(UNI, "kernel_stub.elf")
    binf = os.path.join(UNI, "kernel_stub.bin")
    subprocess.check_call([
        prefix + "gcc", "-march=rv32ima_zicsr_zifencei", "-mabi=ilp32",
        "-mcmodel=medlow", "-mno-relax", "-nostdlib", "-nostartfiles",
        "-Wl,-Ttext=0x03801000", "-Wl,--no-relax",
        os.path.join(HERE, "unicorn_kernel_stub.S"), "-o", elf,
    ], stderr=subprocess.DEVNULL)
    subprocess.check_call([prefix + "objcopy", "-O", "binary", elf, binf])
    return open(binf, "rb").read()


class Machine:
    def __init__(self, shim, kernel):
        self.uc = Uc(UC_ARCH_RISCV, UC_MODE_RISCV32)
        self.uc.mem_map(SRAM_BASE, SRAM_SIZE)
        self.uc.mem_map(DDR_BASE, DDR_SIZE)
        self.uc.mem_map(0x0, 0x1000)  # HPMCU physical address 0 is RAM (EA=0 tests)
        self.uc.mem_write(SHIM_ADDR, shim)
        self.uc.mem_write(STUB_ADDR, kernel)
        # The linked forward-target word at 0xFF6C1804 may hold the real
        # kernel's _hpmcu_fwd_stub (built with FWD_STUB=0x03xxxxxx).  For this
        # self-contained test we point it at the test kernel stub via the same
        # runtime-patchable word, exercising that override path.
        self.linked_fwd_target = struct.unpack("<I", self.uc.mem_read(FWD_STUB_PTR, 4))[0]
        self.uc.mem_write(FWD_STUB_PTR, struct.pack("<I", STUB_ADDR))
        self.trap_points = {}
        self.done = None
        self.injected = []
        self.handle_state = None
        self.final_state = None
        self.stopped = False
        self.trace = []
        self.uc.hook_add(UC_HOOK_CODE, self._hook)
        self.uc.hook_add(UC_HOOK_MEM_INVALID, self._mem_invalid)
        self.ks = KS
        self.pre_mstatus = 0x8  # MIE=1
        self.mpp = 3            # traps come from M-mode unless set to 0

    def _mem_invalid(self, uc, access, address, size, value, user_data):
        print("  MEM_INVALID access=%d addr=0x%08x size=%d value=0x%x" %
              (access, address, size, value))
        return False

    def _snapshot(self):
        g = [self.uc.reg_read(X[i]) for i in range(32)]
        c = {n: self.uc.reg_read(CSR[n]) for n in CSR}
        return g, c

    def _hook(self, uc, address, size, user_data):
        if self.trace:
            self.trace.append(address)
        if address in self.trap_points and address not in self.injected:
            spec = self.trap_points[address]
            self.injected.append(address)
            mstatus = uc.reg_read(CSR["MSTATUS"])
            old_mie = (mstatus >> 3) & 1
            spec["pre_mie"] = old_mie
            trap_mstatus = (old_mie << 7) | ((spec.get("mpp", self.mpp)) << 11)
            spec["trap_mstatus"] = trap_mstatus
            uc.reg_write(CSR["MEPC"], address)
            uc.reg_write(CSR["MCAUSE"], spec["mcause"])
            uc.reg_write(CSR["MTVAL"], spec.get("mtval", 0))
            uc.reg_write(CSR["MSTATUS"], trap_mstatus)
            uc.reg_write(X[0], 0)
            uc.reg_write(reg("PC"), SHIM_ADDR)
            return
        if address == HANDLE_EXC and not self.stopped:
            self.handle_state = self._snapshot()
            self.handle_state[1]["PC"] = address
            self.stopped = True
            uc.emu_stop()
            return
        if self.done is not None and address == self.done and not self.stopped:
            self.final_state = self._snapshot()
            self.final_state[1]["PC"] = address
            self.stopped = True
            uc.emu_stop()
            return

    def run(self, words, trap_points, init=None, mem=None, ks=KS,
            pre_mstatus=0x8, mpp=3, start_offset=0, done_offset=None,
            max_insns=200000):
        """Load `words` at CODE, set up state, run from CODE+start_offset."""
        uc = self.uc
        self.trap_points = {CODE + off: dict(spec) for off, spec in trap_points.items()}
        self.injected = []
        self.handle_state = None
        self.final_state = None
        self.stopped = False
        self.trace = []
        self.ks = ks
        self.pre_mstatus = pre_mstatus
        self.mpp = mpp
        self.done = CODE + (done_offset if done_offset is not None else 4 * len(words))
        # program words (pad up to done with nops so a stray fall-through is visible)
        prog = bytearray()
        for i in range(len(words) + 1):
            w = words[i] if i < len(words) else 0x00000013
            prog += struct.pack("<I", w)
        uc.mem_write(CODE, bytes(prog))
        # registers: distinct pattern for every GPR
        vals = [0] * 32
        for i in range(1, 32):
            vals[i] = u32(0x10000000 + i * 0x00010101)
        vals[SP] = STACK_TOP
        vals[GP] = 0x0383A000
        vals[TP] = 0x0383B000
        vals[T0] = 0xDEADBEEF
        if init:
            for k, v in init.items():
                vals[k] = u32(v)
        vals[0] = 0
        for i in range(32):
            uc.reg_write(X[i], vals[i])
        uc.reg_write(CSR["MTVEC"], SHIM_ADDR)
        uc.reg_write(CSR["MSCRATCH"], ks)
        uc.reg_write(CSR["MEPC"], 0)
        uc.reg_write(CSR["MCAUSE"], 0)
        uc.reg_write(CSR["MTVAL"], 0)
        uc.reg_write(CSR["MSTATUS"], pre_mstatus)
        if mem:
            for addr, val in mem.items():
                uc.mem_write(addr, struct.pack("<I", u32(val)))
        self.init_vals = vals
        uc.emu_start(CODE + start_offset, 0, count=max_insns)
        if not self.stopped:
            raise AssertionError("emulation did not reach handle_exception/DONE (PC=0x%08x)" %
                                 uc.reg_read(reg("PC")))
        return self.handle_state if self.handle_state is not None else self.final_state


PASS = 0
FAIL = 0
CHECKS = 0


def check(cond, what):
    global PASS, FAIL, CHECKS
    CHECKS += 1
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print("FAIL:", what)


def check_eq(got, want, what):
    check(u32(got) == u32(want), "%s: got 0x%08x want 0x%08x" % (what, u32(got), u32(want)))


def check_regs(got, want, what, skip=()):
    for i in range(1, 32):
        if i in skip:
            continue
        check_eq(got[i], want[i], "%s: x%d" % (what, i))


def check_csrs(got, mepc, mcause, mtval, mstatus, mscratch, mtvec, what):
    check_eq(got["MEPC"], mepc, what + " mepc")
    check_eq(got["MCAUSE"], mcause, what + " mcause")
    check_eq(got["MTVAL"], mtval, what + " mtval")
    check_eq(got["MSTATUS"], mstatus, what + " mstatus")
    check_eq(got["MSCRATCH"], mscratch, what + " mscratch")
    check_eq(got["MTVEC"], mtvec, what + " mtvec")


EA = 0x03803000
EA2 = 0x03803004


def test_amo_kernel(shim, kernel):
    """6 AMOs executed via real traps/mret; covers rd=t0/t1/s0/t2/a7, signed/unsigned min/max."""
    m = Machine(shim, kernel)
    words = [
        enc_amo(F5_AMOADD, 1, 1, A2, A1, A0),   # a0 = old, mem += a2
        enc_amo(F5_AMOSWAP, 0, 1, A3, A1, T0),  # t0 = old, mem = a3
        enc_amo(F5_AMOXOR, 1, 0, A4, A1, T1),   # t1 = old, mem ^= a4
        enc_amo(F5_AMOMAXU, 1, 1, A5, A1, S0),  # s0 = old, mem = maxu(old, a5)
        enc_amo(F5_AMOMIN, 0, 0, A6, A1, T2),   # t2 = old, mem = min(old, a6)
        enc_amo(F5_AMOAND, 1, 1, A2, A1, A7),   # a7 = old, mem &= a2
    ]
    init = {A1: EA, A2: 0x100, A3: 0xCAFEBABE, A4: 0x55, A5: 0xFFFFFFFF,
            A6: 0xFFFFFFFE}
    mem = {EA: 0x7FFFFFF0}
    traps = {4 * i: {"mcause": 2, "mtval": 0} for i in range(6)}
    g, c = m.run(words, traps, init=init, mem=mem)
    # reference model, in instruction order
    memv = 0x7FFFFFF0
    r = {i: m.init_vals[i] for i in range(32)}
    r.update(init)
    r[A0] = memv; memv = ref_amo(F5_AMOADD, memv, 0x100)
    r[T0] = memv; memv = ref_amo(F5_AMOSWAP, memv, 0xCAFEBABE)
    r[T1] = memv; memv = ref_amo(F5_AMOXOR, memv, 0x55)
    r[S0] = memv; memv = ref_amo(F5_AMOMAXU, memv, 0xFFFFFFFF)
    r[T2] = memv; memv = ref_amo(F5_AMOMIN, memv, 0xFFFFFFFE)
    r[A7] = memv; memv = ref_amo(F5_AMOAND, memv, 0x100)
    check_regs(g, r, "amo_kernel")
    check_eq(struct.unpack("<I", m.uc.mem_read(EA, 4))[0], memv, "amo_kernel: final memory")
    check_eq(memv, 0x100, "amo_kernel: expected final value 0x100")
    check_csrs(c, CODE + 24, 2, 0, c["MSTATUS"], KS, SHIM_ADDR, "amo_kernel")
    check_eq(c["MSTATUS"] & 0x8, 0x8, "amo_kernel: MIE restored after mret")
    check_eq(c["MSTATUS"] & 0x80, 0x80, "amo_kernel: MPIE=1 after mret")
    print("  amo_kernel: 6 traps/mrets, regs+mem+CSRs OK (final mstatus=0x%x)" % c["MSTATUS"])


def test_lr_sc_kernel(shim, kernel):
    """LR/SC sequences through real traps/mret, incl. rd=x0 SC and fail paths."""
    m = Machine(shim, kernel)
    words = [
        enc_lr(1, 1, A1, A0),        # +0  a0 = mem[EA], res=EA
        enc_sc(1, 1, A2, A1, A3),    # +4  success: mem[EA]=a2, a3=0
        enc_sc(0, 0, A2, A1, A4),    # +8  fail: a4=1, no write
        enc_lr(0, 0, A1, T0),        # +12 t0 = mem[EA], res=EA
        enc_lr(1, 0, A5, T1),        # +16 t1 = mem[EA2], res=EA2
        enc_sc(1, 1, A2, A1, A6),    # +20 fail (wrong addr): a6=1, res cleared
        enc_sc(0, 1, A2, A5, A7),    # +24 fail (no res): a7=1
        enc_lr(1, 1, A1, ZERO),      # +28 rd=x0 LR sets reservation
        enc_sc(1, 0, A2, A1, ZERO),  # +32 rd=x0 SC succeeds and stores
    ]
    init = {A1: EA, A5: EA2, A2: 0xAABBCCDD, A3: 0x33333333, A4: 0x44444444,
            A6: 0x66666666, A7: 0x77777777}
    mem = {EA: 0x11112222, EA2: 0x33334444}
    traps = {4 * i: {"mcause": 2, "mtval": 0} for i in range(9)}
    g, c = m.run(words, traps, init=init, mem=mem)
    r = {i: m.init_vals[i] for i in range(32)}
    r.update(init)
    r[A0] = 0x11112222
    r[A3] = 0
    r[A4] = 1
    r[T0] = 0xAABBCCDD
    r[T1] = 0x33334444
    r[A6] = 1
    r[A7] = 1
    # x0 slot in capture: Unicorn may report x0 != 0? hardware x0 is always 0.
    check_eq(g[0], 0, "lr_sc_kernel: x0")
    check_regs(g, r, "lr_sc_kernel")
    check_eq(struct.unpack("<I", m.uc.mem_read(EA, 4))[0], 0xAABBCCDD, "lr_sc_kernel: mem[EA]")
    check_eq(struct.unpack("<I", m.uc.mem_read(EA2, 4))[0], 0x33334444, "lr_sc_kernel: mem[EA2]")
    check_csrs(c, CODE + 36, 2, 0, c["MSTATUS"], KS, SHIM_ADDR, "lr_sc_kernel")
    print("  lr_sc_kernel: 9 traps/mrets, LR/SC success/fail/alias/rd=x0 OK")


def test_lr_interrupt_sc(shim, kernel):
    """LR emulated; timer interrupt forwarded (stub path); SC afterwards must fail."""
    m = Machine(shim, kernel)
    words = [
        enc_lr(0, 0, A1, A0),        # +0 a0 = mem[EA], res=EA
        enc_sc(0, 0, A2, A1, A3),    # +4 interrupted before executing: timer IRQ
        enc_amo(F5_AMOADD, 0, 0, A2, A1, A4),  # +8 would run after IRQ; not reached
    ]
    init = {A1: EA, A2: 0x55667788, A3: 0x33333333}
    mem = {EA: 0x11112222}
    # run 1: trap at +0 is A; trap at +4 is a timer interrupt (forwarded)
    g, c = m.run(words, {0: {"mcause": 2, "mtval": 0},
                         4: {"mcause": 0x80000007, "mtval": 0}},
                 init=init, mem=mem)
    r = {i: m.init_vals[i] for i in range(32)}
    r.update(init)
    r[A0] = 0x11112222  # LR was emulated before the interrupt
    check_regs(g, r, "lr_irq: state at handle_exception")
    check_eq(c["MEPC"] if "MEPC" in c else c["MEPC"], CODE + 4, "lr_irq: mepc")
    check_csrs(c, CODE + 4, 0x80000007, 0, 0x1880, KS, SHIM_ADDR, "lr_irq")
    check_eq(g[T0], 0xDEADBEEF, "lr_irq: original t0 restored by _hpmcu_fwd_stub")
    # run 2 on the SAME machine (reservation lives in shim SRAM .data):
    # the forwarded interrupt must have cleared the reservation -> SC fails.
    # Program for run 2: only the SC at CODE (it must fail because the
    # forwarded interrupt cleared the reservation); init GPRs/memory afresh.
    g2, c2 = m.run([enc_sc(0, 0, A2, A1, A3)], {0: {"mcause": 2, "mtval": 0}},
                   init=init, mem=mem)
    r2 = {i: m.init_vals[i] for i in range(32)}
    r2.update(init)
    r2[A3] = 1  # SC failed: rd=1
    check_regs(g2, r2, "lr_irq: SC after forwarded IRQ must fail")
    check_eq(struct.unpack("<I", m.uc.mem_read(EA, 4))[0], 0x11112222,
             "lr_irq: failed SC did not write memory")
    check_csrs(c2, CODE + 4, 2, 0, c2["MSTATUS"], KS, SHIM_ADDR, "lr_irq: post-SC")
    print("  lr_irq: LR emulated -> timer IRQ forwarded -> SC fails (reservation cleared)")


def test_forward_non_a(shim, kernel):
    """Non-A illegal instruction: forwarded with mcause=2, mtval, regs, t0, mstatus intact."""
    for ks in (KS, 0):
        m = Machine(shim, kernel)
        for mpp, pre, exp_mstatus, label in (
            (3, 0x8, 0x1880, "kernel/MIE=1"),
            (3, 0x0, 0x1800, "kernel/MIE=0"),
            (0, 0x8, 0x0080, "user/MIE=1"),
            (0, 0x0, 0x0000, "user/MIE=0"),
        ):
            words = [0x00000013, 0x00000013, 0x00000013]  # addi x0,x0,0 (not A)
            g, c = m.run(words, {0: {"mcause": 2, "mtval": 0x12345678, "mpp": mpp}},
                         ks=ks, pre_mstatus=pre, mpp=mpp)
            check_regs(g, m.init_vals, "fwd_nonA[%s,ks=0x%x]" % (label, ks))
            check_csrs(c, CODE, 2, 0x12345678, exp_mstatus, ks, SHIM_ADDR,
                       "fwd_nonA[%s,ks=0x%x]" % (label, ks))
            check_eq(g[T0], 0xDEADBEEF, "fwd_nonA[%s]: t0 via stub" % label)
    print("  fwd_nonA: mcause=2/mtval/regs/t0/mstatus/mscratch intact for 8 kernel/user x mscratch cases")


def test_forward_other_traps(shim, kernel):
    """ecall (8/9), load/store faults, breakpoint, timer IRQ: forwarded untouched."""
    m = Machine(shim, kernel)
    words = [0x00000073, 0x00000073, 0x00000073]
    cases = [
        (0x80000007, 0x1880, 3, 0x8, "timer IRQ from M"),
        (0x8000000B, 0x1880, 3, 0x8, "external IRQ from M"),
        (8, 0x0080, 0, 0x8, "ecall from U"),
        (9, 0x1800, 3, 0x0, "ecall from M (MIE=0)"),
        (2, 0x1880, 3, 0x8, "illegal insn from M"),
        (0x00000000, 0x0080, 0, 0x8, "insn misaligned? mcause=0 from U"),
        (4, 0x0080, 0, 0x8, "load misaligned from U"),
        (6, 0x0080, 0, 0x8, "store misaligned from U"),
        (12, 0x0080, 0, 0x8, "insn page fault from U"),
    ]
    for mcause, exp_mstatus, mpp, pre, label in cases:
        mtval = 0xABCD0000 | (mcause & 0xFFFF)
        g, c = m.run(words, {0: {"mcause": mcause, "mtval": mtval, "mpp": mpp}},
                     pre_mstatus=pre, mpp=mpp)
        check_regs(g, m.init_vals, "fwd[%s]" % label)
        check_csrs(c, CODE, mcause, mtval, exp_mstatus, KS, SHIM_ADDR, "fwd[%s]" % label)
    print("  fwd_other: 9 trap causes forwarded with exact GPR/CSR frame")


def test_forward_misaligned(shim, kernel):
    """Misaligned AMO/LR: shim converts mcause=2 to 6/4 with mtval=EA, regs/t0 intact."""
    for name, word, init, exp_cause in (
        ("amoadd.w misaligned", enc_amo(F5_AMOADD, 1, 1, A2, A1, A0), {A1: EA + 2, A2: 7}, 6),
        ("amoswap.w misaligned", enc_amo(F5_AMOSWAP, 0, 0, A2, A1, A0), {A1: EA + 3, A2: 7}, 6),
        ("sc.w misaligned", enc_sc(0, 1, A2, A1, A0), {A1: EA + 1, A2: 7}, 6),
        ("lr.w misaligned", enc_lr(1, 1, A1, A0), {A1: EA + 2}, 4),
    ):
        m = Machine(shim, kernel)
        mem = {EA: 0xCAFEF00D}
        g, c = m.run([word, 0x00000013], {0: {"mcause": 2, "mtval": 0}}, init=init, mem=mem)
        r = {i: m.init_vals[i] for i in range(32)}
        r.update(init)
        check_regs(g, r, "misaligned[%s]" % name)
        ea = init[A1]
        check_csrs(c, CODE, exp_cause, ea, 0x1880, KS, SHIM_ADDR, "misaligned[%s]" % name)
        check_eq(struct.unpack("<I", m.uc.mem_read(EA, 4))[0], 0xCAFEF00D,
                 "misaligned[%s]: memory untouched" % name)
        check_eq(g[T0], 0xDEADBEEF, "misaligned[%s]: t0 restored" % name)
    print("  fwd_misaligned: AMO/SC -> mcause=6, LR -> mcause=4, mtval=EA, regs/t0/mem intact")


def test_user_mode_emulated(shim, kernel):
    """Trap taken from U-mode (MPP=U, MPIE=1, mscratch=kernel tp); mret returns to U.
    GPRs, memory and PC (CODE+4, i.e. the instruction after the AMO) are checked
    after the mret.  Unicorn returns bogus values for M-mode CSRs once the hart is
    in U-mode, so post-mret mstatus is covered by the M-mode mret tests above
    (MIE restored, MPIE=1) and by the forwarded U-mode tests (trap-entry mstatus
    0x80 preserved through the shim)."""
    m = Machine(shim, kernel)
    words = [enc_amo(F5_AMOADD, 1, 1, A2, A1, A0)]  # single AMO; DONE = CODE+4
    init = {A1: EA, A2: 0x10}
    g, c = m.run(words, {0: {"mcause": 2, "mtval": 0, "mpp": 0}},
                 init=init, mem={EA: 0x40}, ks=KS, pre_mstatus=0x8, mpp=0)
    r = {i: m.init_vals[i] for i in range(32)}
    r.update(init)
    r[A0] = 0x40
    check_eq(c["PC"], CODE + 4, "user_emulated: returned to mepc+4 in U-mode")
    check_regs(g, r, "user_emulated")
    check_eq(g[0], 0, "user_emulated: x0")
    check_eq(struct.unpack("<I", m.uc.mem_read(EA, 4))[0], 0x50, "user_emulated: mem")
    print("  user_emulated: AMO trapped from U-mode (MPP=U, mscratch=0x12345678) emulated; mret -> U at PC=0x%x; regs+mem OK" % c["PC"])


def test_t0_zero_case(shim, kernel):
    """Interrupted t0 = 0 and t0 = 0xFFFFFFFF: forward path must restore t0 exactly."""
    for t0val in (0, 0xFFFFFFFF, 0xFF6C1800):
        m = Machine(shim, kernel)
        g, c = m.run([0x00000013], {0: {"mcause": 2, "mtval": 0}}, init={T0: t0val})
        check_eq(g[T0], t0val, "t0=0x%08x restored at handle_exception" % t0val)
        check_regs(g, m.init_vals, "t0=0x%08x forward" % t0val)
    # emulated path: t0 as rd and t0=0 as rs1 address (EA=0)
    m = Machine(shim, kernel)
    words = [enc_amo(F5_AMOADD, 0, 0, A2, ZERO, T0)]  # t0 = old mem[0], mem[0]+=a2
    g, c = m.run(words, {0: {"mcause": 2, "mtval": 0}}, init={A2: 5, T0: 0}, mem={0: 0x1000})
    check_eq(g[T0], 0x1000, "t0 as rd with rs1=x0 (EA=0): t0=old")
    check_eq(struct.unpack("<I", m.uc.mem_read(0, 4))[0], 0x1005, "EA=0 AMO: mem[0] updated")
    check_eq(g[A2], 5, "EA=0 AMO: a2 preserved")
    print("  t0 edge cases: t0=0/0xFFFFFFFF/0xFF6C1800 forwarded exactly; t0 as rd & EA=0 emulated")


def main():
    if not os.path.exists(SHIM_BIN):
        raise SystemExit("build/shim.bin missing; run ./build.sh first")
    shim = open(SHIM_BIN, "rb").read()
    kernel = build_kernel_stub()
    print("test_trap_asm_unicorn: unicorn %s, shim.bin %d bytes, kernel stub at 0x03801000" %
          (unicorn.__version__, len(shim)))
    test_amo_kernel(shim, kernel)
    test_lr_sc_kernel(shim, kernel)
    test_lr_interrupt_sc(shim, kernel)
    test_forward_non_a(shim, kernel)
    test_forward_other_traps(shim, kernel)
    test_forward_misaligned(shim, kernel)
    test_user_mode_emulated(shim, kernel)
    test_t0_zero_case(shim, kernel)
    print("test_trap_asm_unicorn: %d checks, %d failures" % (CHECKS, FAIL))
    if FAIL:
        print("RESULT: FAIL")
        return 1
    print("RESULT: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
