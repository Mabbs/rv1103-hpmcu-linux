#!/usr/bin/env python3
"""Verify artifacts/linux-port/out/* for the HPMCU Linux 6.1.14 port.

Run from artifacts/linux-port:  python3 verify.py | tee out/verify.txt

out/Image is the canonical boot-proven raw Image (copy taken from the board).
out/vmlinux, out/System.map, out/.config and out/hpmcu.disasm are the build
from the current source tree. If out/Image was copied back from the board and
differs from the tree build, section 3 reports the exact byte delta.
"""
import hashlib, os, re, struct, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "out")
XP = os.path.join(HERE, "../../third_party/xpack/xpack-riscv-none-elf-gcc-15.2.0-1/bin/riscv-none-elf-")
OBJDUMP = XP + "objdump"
READELF = XP + "readelf"
DTC = os.path.join(HERE, "../../artifacts/tf/dtc-src/dtc")
IMG = os.path.join(OUT, "Image")
VMLINUX = os.path.join(OUT, "vmlinux")
SYSMAP = os.path.join(OUT, "System.map")
CFG = os.path.join(OUT, ".config")
initramfs = open(os.path.join(HERE, "initramfs.cpio"), "rb").read()

def sha(b): return hashlib.sha256(b).hexdigest()
def sec(t):
    print("\n" + "=" * 78 + "\n" + t + "\n" + "=" * 78)

def run(cmd):
    return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout

img = open(IMG, "rb").read()
vm = open(VMLINUX, "rb").read()
sysmap_txt = open(SYSMAP).read()

# ---- parse System.map
sym = {}       # name -> addr
syms_sorted = []  # (addr, type, name)
for line in sysmap_txt.splitlines():
    p = line.split()
    if len(p) == 3:
        a = int(p[0], 16); sym[p[2]] = a; syms_sorted.append((a, p[1], p[2]))
syms_sorted.sort()

# ---- disassemble
dis = run([OBJDUMP, "-d", VMLINUX])
open(os.path.join(OUT, "vmlinux.disasm.txt"), "w").write(dis)
funcs = []   # (addr, name, [lines])
cur = None
for line in dis.splitlines():
    m = re.match(r"^([0-9a-f]+) <([^>]+)>:$", line)
    if m:
        cur = [int(m.group(1), 16), m.group(2), []]
        funcs.append(cur)
        continue
    m2 = re.match(r"^\s*([0-9a-f]+):\s", line)
    if m2 and cur is not None:
        cur[2].append(line)
def faddr(name): return sym.get(name)
def fblock_by_name(name):
    for a, n, lines in funcs:
        if n == name: return a, lines
    return None, []
def func_containing(addr):
    lo, hi = 0, len(funcs) - 1
    best = None
    for a, n, lines in funcs:
        if a <= addr: best = (a, n, lines)
        else: break
    return best

# ---- 1. files
sec("1. Artifacts / hashes")
for f in ["Image", "vmlinux", "System.map", ".config", "hpmcu.dtb", "hpmcu.dts", "hpmcu-linux-6.1.14.patch"]:
    p = os.path.join(OUT, f)
    if os.path.exists(p):
        print("%-28s %10d B  sha256 %s" % (f, os.path.getsize(p), sha(open(p, "rb").read())))
    else:
        print("%-28s MISSING" % f)
print("%-28s %10d B  sha256 %s (embedded in out/Image; see section 5)" % ("initramfs.cpio", len(initramfs), sha(initramfs)))
cnl = os.path.join(HERE, "initramfs-original-cnlohr.cpio")
if os.path.exists(cnl):
    c = open(cnl, "rb").read()
    print("%-28s %10d B  sha256 %s (%s)" % ("initramfs-original-cnlohr.cpio", len(c), sha(c), "pristine cnlohr carve" if c == open(os.path.join(HERE, "initramfs.cpio"), "rb").read() else "original cnlohr busybox archive, kept for reference"))
tree_img_path = os.path.join(HERE, "src/linux-6.1.14/arch/riscv/boot/Image")
if os.path.exists(tree_img_path):
    ti = open(tree_img_path, "rb").read()
    print("%-28s %10d B  sha256 %s (current source-tree build reference)" % ("tree build Image", len(ti), sha(ti)))

# ---- 2. ELF
sec("2. vmlinux ELF header")
hdr = run([READELF, "-h", VMLINUX])
for line in hdr.splitlines():
    if any(k in line for k in ("Class:", "Data:", "Type:", "Machine:", "Entry point", "Flags:", "Number of program headers", "Number of section headers")):
        print(line.strip())
print("\nKey symbols (out/System.map):")
for n in ["_start", "_stext", "setup_trap_vector", "_start_kernel", "pmp_done", "_hpmcu_fwd_stub", "handle_exception",
          "_etext", "__init_begin", "__init_end", "_sdata", "__end_rodata", "__bss_start", "__bss_stop", "_end",
          "clint_clock_next_event", "clint_get_cycles64", "clint_timer_init_dt", "clint_timer_interrupt"]:
    if n in sym: print("  %-28s 0x%08x" % (n, sym[n]))
    else: print("  %-28s (absent)" % n)

# ---- 3. raw Image
sec("3. Raw Image (arch/riscv/boot/Image) header")
print("size: %d B (%.3f MiB); sha256 %s" % (len(img), len(img) / 1048576.0, sha(img)))
w0 = struct.unpack_from("<I", img, 0)[0]
load_off, eff_size, flags = struct.unpack_from("<QQQ", img, 0x08)
print("first word: 0x%08x -> %s (expected: j _start_kernel = 0x0580006f)" % (w0, "j _start_kernel" if w0 == 0x0580006f else "UNEXPECTED"))
print("image load offset @0x08 : 0x%x (M-mode: 0)" % load_off)
print("effective image size @0x10: 0x%x (%d B)  (_end - _start = 0x%x)" % (eff_size, eff_size, sym["_end"] - sym["_start"]))
print("flags @0x18             : 0x%x" % flags)
print("magic @0x30             : %r (RISCV\\0\\0)" % img[0x30:0x38])
print("first 16 bytes          : %s" % img[:16].hex(" "))
# confirm raw Image == objcopy of vmlinux text/data: entry bytes == vmlinux .head.text bytes
print("entry decode: objdump vmlinux @ _start:")
a, lines = fblock_by_name("_start")
for l in lines[:3]: print("   " + l.strip())
# canonical out/Image vs current source-tree build
ti = open(os.path.join(HERE, "src/linux-6.1.14/arch/riscv/boot/Image"), "rb").read() if os.path.exists(os.path.join(HERE, "src/linux-6.1.14/arch/riscv/boot/Image")) else b""
print("\nCanonical Image vs current tree build:")
print("  out/Image            : %d B sha256 %s" % (len(img), sha(img)))
if ti:
    print("  tree arch/riscv/boot/Image: %d B sha256 %s" % (len(ti), sha(ti)))
    if img == ti:
        print("  => byte-identical: out/Image IS the current tree build (boot-proven copy).")
    else:
        d = [i for i in range(min(len(img), len(ti))) if img[i] != ti[i]]
        print("  => differs from tree build in %d byte(s) at Image offsets %s" % (len(d), ", ".join(hex(x) for x in d[:24])))
        if d:
            runs = []
            s0 = p0 = d[0]
            for x in d[1:]:
                if x == p0 + 1: p0 = x
                else: runs.append((s0, p0)); s0 = p0 = x
            runs.append((s0, p0))
            for a0, a1 in runs:
                print("     run Image 0x%x..0x%x (VA 0x%08x): out=%s tree=%s" % (a0, a1, 0x03800000 + a0, img[a0:a1+1].hex(), ti[a0:a1+1].hex()))
            print("     NOTE: out/Image is the canonical board-proven copy; out/vmlinux/System.map are the tree build.")

# ---- 4. banner
sec("4. Version banner")
# The real banner is the linux_banner symbol. There is also an unused weak
# template string with an empty build number earlier in .rodata, so prefer a
# string that carries "#<n> <date>".
lb = sym.get("linux_banner")
lo = lb - 0x03800000 if lb else -1
cands = [m for m in re.finditer(rb"Linux version 6\.1\.14-hpmcu[^\x00]*", img)]
banner_bytes = None
if lo >= 0 and img[lo:lo+14] == b"Linux version ":
    banner_bytes = img[lo:img.find(b"\x00", lo)]
for m in cands:
    if re.search(rb"#\d+ ", m.group(0)):
        banner_bytes = m.group(0)
if banner_bytes is None and cands:
    banner_bytes = cands[-1].group(0)
if banner_bytes is not None:
    off = img.find(banner_bytes)
    print("linux_banner (Image offset 0x%x):" % off)
    print("  " + banner_bytes.decode("ascii", "replace"))
    open(os.path.join(OUT, "banner.txt"), "w").write(banner_bytes.decode("ascii", "replace") + "\n")
else:
    print("linux_banner not found")
for m in cands:
    if m.group(0) != banner_bytes:
        print("other template string @ Image offset 0x%x: ...%s" % (m.start(), m.group(0)[-24:].decode("ascii", "replace")))

# ---- 5. initramfs
sec("5. Embedded initramfs")
idx = img.find(initramfs[:64])
if idx >= 0 and img[idx:idx + len(initramfs)] == initramfs:
    print("initramfs.cpio embedded verbatim at Image offset 0x%x..0x%x (%d B)" % (idx, idx + len(initramfs), len(initramfs)))
    carved = img[idx:idx + len(initramfs)]
    p = subprocess.run(["cpio", "-it"], input=carved, capture_output=True)
    names = [n.lstrip("./") for n in p.stdout.decode("utf-8", "replace").split()]
    print("cpio -it on carved archive: %d entries, rc=%d, has 'init': %s, has 'bin/busybox': %s" %
          (len(names), p.returncode, "init" in names, "bin/busybox" in names))
    if os.path.exists(cnl):
        c = open(cnl, "rb").read()
        if c == initramfs:
            print("initramfs.cpio == pristine cnlohr busybox archive (shell-script /init)")
        else:
            print("initramfs.cpio is the bring-up variant (replaces /init with a 34 KiB bFLT user-mode hello binary;")
            print("  busybox files remain; original cnlohr archive preserved as initramfs-original-cnlohr.cpio)")
else:
    print("ERROR: initramfs not found verbatim in Image")

# ---- 6. memory fit
sec("6. Memory fit in 8 MiB window 0x03800000..0x03FFFFFF (DTB at 0x03FF0000)")
DTB_ADDR = 0x03FF0000
end = sym["_end"]; img_end = sym["_start"] + len(img)
print("Image load range     : 0x%08x .. 0x%08x (%d B)" % (sym["_start"], img_end, len(img)))
print("kernel _end          : 0x%08x (bss end; includes __initmem and .bss)" % end)
print("DTB load address     : 0x%08x .. 0x%08x (dtb %d B, top 64 KiB page reserved by runner)" % (DTB_ADDR, DTB_ADDR + os.path.getsize(os.path.join(OUT, "hpmcu.dtb")), os.path.getsize(os.path.join(OUT, "hpmcu.dtb"))))
print("margin _end -> DTB   : 0x%x (%d B)" % (DTB_ADDR - end, DTB_ADDR - end))
print("check _end <= 0x03FF0000: %s" % ("PASS" if end <= DTB_ADDR else "FAIL"))
print("check Image end <= DTB  : %s" % ("PASS" if img_end <= DTB_ADDR else "FAIL"))
print("RAM from _end to top    : 0x%x (%d B = %.2f MiB), of which DTB page 0x03FF0000..0x03FFFFFF is reserved by memblock" %
      (0x04000000 - end, 0x04000000 - end, (0x04000000 - end) / 1048576.0))
print("usable heap ~ RAM top - _end - 64KiB DTB : %d B (%.2f MiB)" % (0x04000000 - end - 0x10000, (0x04000000 - end - 0x10000) / 1048576.0))

# ---- 7. timer
sec("7. SCR1 timer adaptation evidence (objdump of vmlinux)")
a, lines = fblock_by_name("clint_get_cycles64")
print("clint_get_cycles64 @ 0x%08x  (reads mtime: hi at ptr+4 first, then lo, then hi again):" % a)
for l in lines:
    if any(k in l for k in ("clint_timer_val", "lw\t", "bne\t")):
        print("   " + l.strip())
a, lines = fblock_by_name("clint_clock_next_event")
print("\nclint_clock_next_event @ 0x%08x  (mtimecmp: two 32-bit stores, lo then hi, from clint_timer_cmp):" % a)
for l in lines:
    if any(k in l for k in ("clint_timer_cmp", "csrs\tmie", "sw\t", "addi\ts2,s2,4", "jal\t")):
        print("   " + l.strip())
a, lines = fblock_by_name("clint_timer_init_dt")
print("\nclint_timer_init_dt @ 0x%08x  (base+0x10 -> mtimecmp, base+0x8 -> mtime; no store to base+0):" % a)
for i, l in enumerate(lines):
    if ("clint_timer_cmp" in l or "clint_timer_val" in l or "clint_time_val" in l or "of_iomap" in l
            or re.search(r"addi\ta[0-9],a0,16\b", l) or re.search(r"addi\ta0,a0,8\b", l)):
        print("   " + l.strip())
# check no store at offset 0 of the timer base in the init function
bad = [l for l in lines if re.search(r"\bsw\b.*,\s*0\(a0\)", l) or re.search(r"csrw\b", l)]
print("   suspicious stores to 0(a0)/csrw inside clint_timer_init_dt: %s" % ("NONE" if not bad else bad))
print("   clint_send_ipi/clint_clear_ipi symbols present: %s (source no-ops; UP has no IPI consumer, compiler emits none)" %
      (any(n in sym for n in ("clint_send_ipi", "clint_clear_ipi"))))
dbg = [l.strip() for l in dis.splitlines() if re.search(r"ff6f218[04]", l)]
print("   bring-up timer debug counters @0xFF6F2180 (delivered timer IRQs: lw/addi/sw increment) / 0xFF6F2184 (clockevent starting marker):")
for l in dbg[:4]: print("     " + l)

# ---- 8. trap/shim
sec("8. A-trap shim integration / mtvec write sites (objdump of vmlinux)")
mtvec = []
for a, n, lines in funcs:
    for l in lines:
        if re.search(r"csrw\s+(mtvec|0x305)", l):
            m = re.match(r"^\s*([0-9a-f]+):\s+([0-9a-f]+)\s+(.*)$", l)
            mtvec.append((int(m.group(1), 16), n, m.group(3).strip()))
print("csrw mtvec instructions in linked vmlinux: %d" % len(mtvec))
for ad, n, insn in mtvec:
    print("  0x%08x  %-38s in <%s>" % (ad, insn, n))
# setup_trap_vector dump
a, lines = fblock_by_name("setup_trap_vector")
print("\nsetup_trap_vector @ 0x%08x:" % a)
for l in lines[:7]: print("   " + l.strip())
a, lines = fblock_by_name("_hpmcu_fwd_stub")
if a is not None:
    print("\n_hpmcu_fwd_stub @ 0x%08x  (shim FWD_STUB target):" % a)
    for l in lines: print("   " + l.strip())
    print("handle_exception @ 0x%08x" % sym["handle_exception"])
    print("shim must be rebuilt with FWD_STUB=0x%08x and loaded at 0xFF6C1000" % sym["_hpmcu_fwd_stub"])
else:
    print("\n_hpmcu_fwd_stub: absent (baseline build without shim edits)")
# early fence.i before mtvec
a, lines = fblock_by_name("_start_kernel")
print("\nEarly _start_kernel sequence (mtvec still at reset value until 'csrw mtvec,pmp_done'):")
for l in lines:
    if any(k in l for k in ("csrw\tmie", "csrw\tmip", "fence.i", "reset_regs", "pmp_done", "csrw\tmtvec", "pmpaddr0", "pmpcfg0", "mhartid", "HPMCU")):
        print("   " + l.strip())

# ---- 9. A instructions / fence.i / rdtime
sec("9. Instruction audit of linked vmlinux")
acount = {}
for m in re.finditer(r"\b(amo[a-z]+\.w|lr\.w|sc\.w)(\.[aqrl]+)?\b", dis):
    k = m.group(1); acount[k] = acount.get(k, 0) + 1
tot = sum(acount.values())
print("RV32A instructions in vmlinux code (must be trap-emulated by shim): %d" % tot)
print("  " + ", ".join("%s=%d" % kv for kv in sorted(acount.items(), key=lambda x: -x[1])))
rt = [l.strip() for l in dis.splitlines() if re.search(r"\b(rdtime|rdcycle|rdinstret)\b|csrr\s+[a-z0-9]+,(time|cycle|instret)\b", l)]
print("rdtime/rdcycle/rdinstret (CSR time/cycle) reads: %d  (timer is MMIO-only, no rdtime dependency)" % len(rt))
fi = []
for a, n, lines in funcs:
    for l in lines:
        if re.search(r"\bfence\.i\b", l):
            m = re.match(r"^\s*([0-9a-f]+):", l); fi.append((int(m.group(1), 16), n))
print("fence.i sites: %d" % len(fi))
for ad, n in fi: print("  0x%08x in <%s>" % (ad, n))
print("NOTE: first fence.i sits in _start_kernel BEFORE 'csrw mtvec,pmp_done'; if SCR1 ever traps on fence.i it needs a trampoline-installed mtvec handler.")

# ---- 10. config
sec("10. Final .config key values")
cfg = {}
for line in open(CFG):
    m = re.match(r"^(CONFIG_[A-Z0-9_]+)=(.*)$", line.strip())
    if m: cfg[m.group(1)] = m.group(2)
    m = re.match(r"^# (CONFIG_[A-Z0-9_]+) is not set$", line.strip())
    if m: cfg[m.group(1)] = "n"
for k in ["CONFIG_ARCH_RV32I", "CONFIG_64BIT", "CONFIG_MMU", "CONFIG_RISCV_M_MODE", "CONFIG_RISCV_SBI", "CONFIG_SMP", "CONFIG_MODULES",
          "CONFIG_RISCV_ISA_C", "CONFIG_CMODEL_MEDLOW", "CONFIG_CMODEL_MEDANY", "CONFIG_NONPORTABLE", "CONFIG_PHYS_RAM_BASE_FIXED", "CONFIG_PHYS_RAM_BASE",
          "CONFIG_PAGE_OFFSET", "CONFIG_CLINT_TIMER", "CONFIG_RISCV_INTC", "CONFIG_SIFIVE_PLIC", "CONFIG_HVC_RISCV_MINIRV32", "CONFIG_VIRTIO",
          "CONFIG_HVC_DRIVER", "CONFIG_SERIAL_8250", "CONFIG_SERIAL_8250_CONSOLE", "CONFIG_SERIAL_8250_NR_UARTS", "CONFIG_SERIAL_EARLYCON", "CONFIG_SERIAL_8250_DW",
          "CONFIG_CMDLINE", "CONFIG_CMDLINE_FORCE", "CONFIG_INITRAMFS_SOURCE", "CONFIG_INITRAMFS_COMPRESSION_NONE", "CONFIG_RD_GZIP",
          "CONFIG_LOCALVERSION", "CONFIG_DEBUG_INFO_NONE", "CONFIG_FRAME_POINTER", "CONFIG_SMP", "CONFIG_NR_CPUS", "CONFIG_BINFMT_ELF"]:
    if k in cfg: print("  %-38s %s" % (k, cfg[k]))
print("\nExpected-state assertions:")
checks = [
 ("MMU off", cfg.get("CONFIG_MMU") == "n"),
 ("M-mode", cfg.get("CONFIG_RISCV_M_MODE") == "y"),
 ("no SBI", cfg.get("CONFIG_RISCV_SBI") != "y"),
 ("SMP off", cfg.get("CONFIG_SMP") == "n"),
 ("modules off", cfg.get("CONFIG_MODULES") == "n"),
 ("RV32I base", cfg.get("CONFIG_ARCH_RV32I") == "y" and cfg.get("CONFIG_64BIT") != "y"),
 ("C ext off -> rv32ima", cfg.get("CONFIG_RISCV_ISA_C") == "n"),
 ("medlow", cfg.get("CONFIG_CMODEL_MEDLOW") == "y"),
 ("PHYS_RAM_BASE_FIXED", cfg.get("CONFIG_PHYS_RAM_BASE_FIXED") == "y"),
 ("PHYS_RAM_BASE=0x03800000", cfg.get("CONFIG_PHYS_RAM_BASE") == "0x03800000"),
 ("PAGE_OFFSET=0x03800000", cfg.get("CONFIG_PAGE_OFFSET") == "0x03800000"),
 ("CLINT_TIMER adapts", cfg.get("CONFIG_CLINT_TIMER") == "y"),
 ("RISCV_INTC", cfg.get("CONFIG_RISCV_INTC") == "y"),
 ("no SIFIVE_PLIC", cfg.get("CONFIG_SIFIVE_PLIC") == "n"),
 ("no HVC_RISCV_MINIRV32", cfg.get("CONFIG_HVC_RISCV_MINIRV32") != "y"),
 ("no VIRTIO", cfg.get("CONFIG_VIRTIO") != "y"),
 ("8250 + console", cfg.get("CONFIG_SERIAL_8250") == "y" and cfg.get("CONFIG_SERIAL_8250_CONSOLE") == "y"),
 ("earlycon", cfg.get("CONFIG_SERIAL_EARLYCON") == "y"),
 ("DEBUG_INFO_NONE", cfg.get("CONFIG_DEBUG_INFO_NONE") == "y"),
 ("CMDLINE_FORCE", cfg.get("CONFIG_CMDLINE_FORCE") == "y"),
 ("initramfs uncompressed", cfg.get("CONFIG_INITRAMFS_COMPRESSION_NONE") == "y"),
]
for n, ok in checks: print("  [%s] %s" % ("PASS" if ok else "FAIL", n))
print("  note: CONFIG_FRAME_POINTER=%s, CONFIG_SMP=%s, CONFIG_NR_CPUS absent=%s (UP nommu has NR_CPUS default 1)" % (cfg.get("CONFIG_FRAME_POINTER"), cfg.get("CONFIG_SMP"), "CONFIG_NR_CPUS" not in cfg))

# ---- 11. DTB
sec("11. DTB (out/hpmcu.dtb)")
dtb = open(os.path.join(OUT, "hpmcu.dtb"), "rb").read()
print("size %d B (fits 0x1000 at 0x03FF0000); magic %s; totalsize %d; sha256 %s" % (len(dtb), dtb[:4].hex(), struct.unpack(">I", dtb[4:8])[0], sha(dtb)))
try:
    dts = run([DTC, "-I", "dtb", "-O", "dts", os.path.join(OUT, "hpmcu.dtb")])
    for pat in [r"bootargs = .*", r"reg = <0x00 0x3800000 0x00 0x800000>", r"timebase-frequency = .*", r"riscv,isa = .*", r"mmu-type = .*",
                r"compatible = \"sifive,clint0.*", r"compatible = \"riscv,cpu-intc\"", r"compatible = \"ns16850\"", r"clock-frequency = <0x16e3600>",
                r"reg = <0x00 0xff1e0000 0x00 0x100>", r"reg = <0x00 0xff4c0000 0x00 0x100>", r"interrupts-extended = .*"]:
        m = re.search(pat, dts)
        print("  %-58s %s" % (pat[:58], m.group(0) if m else "NOT FOUND"))
    uartblk = dts[dts.find("uart@ff4c0000"):] if "uart@ff4c0000" in dts else ""
    print("  runtime 8250 probe disabled (uart status=\"disabled\"): %s  [earlycon=uart8250,mmio32,0xff4c0000 still drives UART2 from cmdline]" % ("YES" if 'status = "disabled"' in uartblk.split("};")[0] else "NO"))
except Exception as e:
    print("dtc decompile failed:", e)
print("\nDONE")
