#!/usr/bin/env python3
"""Write out/shim-symbols.txt: addresses and integration notes for the SRAM A-trap shim.
Run after verify.py (uses out/System.map, out/vmlinux.disasm.txt, out/banner.txt)."""
import os, re, hashlib
HERE = os.path.dirname(os.path.abspath(__file__)); OUT = os.path.join(HERE, "out")
sym = {}
for line in open(os.path.join(OUT, "System.map")):
    p = line.split()
    if len(p) == 3: sym[p[2]] = int(p[0], 16)
dis = open(os.path.join(OUT, "vmlinux.disasm.txt")).read()
banner = open(os.path.join(OUT, "banner.txt")).read().strip()
img = open(os.path.join(OUT, "Image"), "rb").read()
L = []
A = L.append
A("HPMCU Linux 6.1.14-hpmcu - A-trap shim & kernel interface notes")
A("=" * 72)
A("Image: %d B  sha256 %s" % (len(img), hashlib.sha256(img).hexdigest()))
A("Banner: " + banner)
A("")
A("SHIM CONTRACT")
A("  shim raw binary load address : 0xFF6C1000 (SRAM; after trampoline at 0xFF6C0000)")
A("  original t0 save slot used by forward path: 0xFF6C1800")
for n in ("_start", "_stext", "setup_trap_vector", "_start_kernel", "pmp_done", "_hpmcu_fwd_stub", "handle_exception", "_etext", "_end"):
    if n in sym: A("  %-28s = 0x%08x" % (n, sym[n]))
A("")
if "_hpmcu_fwd_stub" in sym:
    A("  >>> Rebuild shim with:  FWD_STUB=0x%08x ./build.sh   (in hpmcu/exp/shim)" % sym["_hpmcu_fwd_stub"])
    A("  Kernel stub at _hpmcu_fwd_stub (falls through to handle_exception):")
    lines = dis.splitlines(); on = False
    for l in lines:
        if re.match(r"^0*%x <_hpmcu_fwd_stub>:" % sym["_hpmcu_fwd_stub"], l): on = True
        elif on and re.match(r"^[0-9a-f]+ <[^>]+>:", l): break
        if on: A("    " + l.strip())
else:
    A("  _hpmcu_fwd_stub NOT PRESENT: this Image is a baseline build without shim integration.")
A("")
A("Kernel-side shim integration (included in final patch/hpmcu-linux-6.1.14.patch; shim sources in hpmcu/exp/shim):")
A("  1. arch/riscv/kernel/head.S setup_trap_vector: `li a0, 0xFF6C1000` then `csrw mtvec,a0`")
A("     (compiles to `lui a0,0xff6c1` + `csrw mtvec,a0`; mscratch=0 stays).")
A("  2. arch/riscv/kernel/entry.S: _hpmcu_fwd_stub immediately before ENTRY(handle_exception):")
A("       li t0, 0xFF6C1800 ; lw t0, 0(t0) ; j handle_exception")
A("     Shim enters with original trap CSRs (mepc/mcause/mtval/mstatus). It emulates A instructions")
A("     itself. On any other trap it writes original t0 to 0xFF6C1800, restores GPRs x1..x31 except")
A("     t0 and all CSRs, loads t0 from 0xFF6C1804 (hpmcu_fwd_stub_ptr = _hpmcu_fwd_stub, baked at")
A("     shim link time) and `jr t0`. The kernel stub then reloads original t0 from 0xFF6C1800 and")
A("     falls into handle_exception with complete state intact. Shim raw binary size: 4260 B, ends 0xFF6C20A4.")
A("")
A("ALL `csrw mtvec` INSTRUCTIONS IN THE LINKED KERNEL (objdump -d):")
cur = ""
for l in dis.splitlines():
    m = re.match(r"^([0-9a-f]+) <([^>]+)>:$", l)
    if m: cur = m.group(2); continue
    if re.search(r"csrw\s+(mtvec|0x305)", l):
        A("  " + l.strip() + "   in <%s>" % cur)
A("  Notes:")
A("   - 0x%08x in setup_trap_vector: installs shim 0xFF6C1000 (the permanent kernel vector)." % sym["setup_trap_vector"])
A("   - _start_kernel 'csrw mtvec,a0' with a0=pmp_done: temporary PMP-probe trap target, only")
A("     between that instruction and setup_trap_vector. It takes mtvec away from the shim for")
A("     that short window; the only instructions executed in the window are the two PMP csrw,")
A("     mhartid read, gp load, mstatus FS clear, BSS clear, boot_cpu_hartid store, setup_vm.")
A("   - No other mtvec writes exist in this build (MMU/SMP/SBI/BOOT_SPINWAIT paths not compiled).")
A("")
A("EARLY INSTRUCTION SEQUENCE BEFORE mtvec = pmp_done (no kernel trap handler installed yet):")
a = sym.get("_start_kernel", 0)
on = False
for l in dis.splitlines():
    if re.match(r"^0*%x <_start_kernel>:" % a, l): on = True
    elif on and re.match(r"^[0-9a-f]+ <[^>]+>:", l): break
    if on and re.search(r"csrw\s+(mie|mip|mtvec|mscratch|pmpaddr0|pmpcfg0)|fence\.i|jal\s+.*reset_regs|csrr\s+a0,mhartid", l):
        A("  " + l.strip())
A("  If firmware installs mtvec=early_trap before jr 0x03800000, traps on any of these land there.")
A("")
A("SRAM / MMIO CONSTANTS")
A("  timer        : 0xFF1E0000  CTRL=+0x00 DIV=+0x04 mtime lo/hi=+0x08/+0x0c mtimecmp lo/hi=+0x10/+0x14")
A("  UART2        : 0xFF4C0000  115200 8N1, 24 MHz (ns16850 / 8250, TX console only)")
A("  console ring : head u32 @0xFF6F0000; 4096-byte ring @0xFF6F0004..0xFF6F1003 (index head&0xFFF); magic u32 @0xFF6F1004=0x48504D43")
A("  lead debug   : breadcrumbs @0xFF6F2000.., early_trap record @0xFF6F2100 (debug builds only)")
A("  kernel RAM   : 0x03800000..0x03FEFFFF; DTB @0x03FF0000; Image end 0x%08x; _end 0x%08x" % (sym["_start"] + len(img), sym["_end"]))
open(os.path.join(OUT, "shim-symbols.txt"), "w").write("\n".join(L) + "\n")
print("wrote out/shim-symbols.txt (%d lines)" % len(L))
