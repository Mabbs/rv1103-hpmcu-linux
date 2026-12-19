> **2026-12-20 硬件更正（优先阅读）**：真实 HPMCU 是 M-mode-only（`mstatus.MPP` 写 0 仍读回 M），且 `mtvec` 只保留 [31:6]。最初的 shim 把 KS 经 `mtvec` 往返会截断低 6 位、并把硬件用户 trap 都看成 M→M；下文关于 U-mode 模拟/Unicorn 测试的描述是初版设计记录。实际硬件跑 BusyBox 的版本见 `src/trap_entry.S`：把完整 KS 暂存到全宽 `mtval`、不再改写 `mtvec`；它已在板端通过 syscall/定时器/A 指令模拟。代价是转发普通 fault 时原始 `mtval` 不再保留（模拟 A misaligned 自行填），旧 Unicorn 断言 forward mtval 的测试未针对新入口更新；内核侧 M-mode syscall 适配见 `hpmcu/exp/README.md` 第 0 节。

# HPMCU RV32A trap-and-emulate shim

M-mode firmware shim for the RV1103 HPMCU (Syntacore SCR1-class **RV32IMC, no A**).
It turns the hardware `mcause=2` illegal-instruction trap on every RV32A
instruction into architecturally correct single-hart atomic semantics, and
forwards every other trap (interrupts, ecall, faults, non-A illegal insns) to
Linux 6.1.14's `handle_exception` with all 32 GPRs and all trap CSRs restored.

No A instructions are used anywhere in the shim, and the kernel/userspace are
expected to contain no C extension (plain 32-bit RV32A encodings at 4-byte
aligned `mepc`), per the 6.1.14 `CONFIG_RISCV_ISA_C=n` rv32ima build.

Status: **built, host-tested, dynamically executed under Unicorn RISC-V emulation, and linked into the lead's kernel build** (System.map: `_hpmcu_fwd_stub = 0x03801c48`). Not yet run on the HPMCU board itself (owned by lead).

---

## 1. TL;DR integration contract

| Item | Value |
|---|---|
| Shim load address (`_hpmcu_trap_entry`) | **`0xFF6C1000`** (SRAM) |
| `shim.bin` size / end | **4260 B**, spans `0xFF6C1000 .. 0xFF6C20A4` |
| Combined image | `linux_boot.bin` padded to `0x1000` + `shim.bin` (lead's trampoline at `0xFF6C0000`) |
| `mtvec` | set by the patched kernel itself in `setup_trap_vector`: `li a0, 0xFF6C1000; csrw CSR_TVEC, a0` |
| Fixed hand-off slot | `0xFF6C1800` = saved original `t0` (written by shim); `0xFF6C1804` = address of `_hpmcu_fwd_stub` (read by shim, patchable) |
| Kernel stub | `_hpmcu_fwd_stub` in `arch/riscv/kernel/entry.S`, immediately before `handle_exception` |
| Kernel patch | `kernel-patch/0001-riscv-hpmcu-rv32a-trap-shim.patch` (2 files: `head.S`, `entry.S`) |
| Symbol exported to kernel | `_hpmcu_trap_entry` at `0xFF6C1000` (only needed if you prefer to install `mtvec` from assembly; the patch uses the literal) |
| Kernel symbol needed by shim | `_hpmcu_fwd_stub` = **`0x03801c48`** in the current kernel (`artifacts/linux-port/out/System.map`); baked in as `FWD_STUB=0x03801c48` (default in `build.sh`) at `shim.bin` offset `0x804`; re-pass `FWD_STUB=0x...` if the kernel is relinked, or binary-patch that word |

`shim.bin` is self-contained: code, the fixed hand-off slot, the save frame,
the LR/SC reservation and a private 2 KiB handler stack are all in `.data`
inside the loaded image (no BSS zeroing, no kernel stack, no user stack, no
`gp`/`mscratch` ownership taken from Linux).

### Exact steps for the lead

1. Apply `kernel-patch/0001-riscv-hpmcu-rv32a-trap-shim.patch` to the kernel
   tree (`patch -p1 < .../0001-riscv-hpmcu-rv32a-trap-shim.patch`; dry-run and
   apply verified against pristine `linux-6.1.14`).
2. Build the kernel. Find the stub address:
   ```sh
   awk '$3 == "_hpmcu_fwd_stub" { print "0x" $1 }' System.map
   ```
3. Set that address in `shim.bin` — either:
   - **rebuild (preferred):** `cd hpmcu/exp/shim && FWD_STUB=0x03xxxxxx ./build.sh`
     (build.sh re-runs host tests, cross-builds, and asserts the word at
     `0xFF6C1804`). The checked-in build already uses the current kernel's
     `0x03801c48` and is the default in `build.sh`, so plain `./build.sh`
     reproduces `build/shim.bin` byte-for-byte while the kernel is unchanged, or
   - **no rebuild:** write the 4 bytes little-endian at `shim.bin` offset
     `0x804` (equivalently combined-image offset `0x1804` from `0xFF6C0000`),
     e.g. `printf '%08x' "$STUB" | sed ...`; or let the trampoline `sw` the
     value to `0xFF6C1804` before entering the kernel.
4. Load `trampoline(4 KiB) || shim.bin` so that `shim.bin` lands at
   `0xFF6C1000`. If the trampoline sets `mtvec = 0xFF6C1000`, fine; the
   patched `setup_trap_vector` re-installs the same value after the PMP probe.
   Nothing else about the firmware/timer/UART is changed by this shim.

---

## 2. Kernel patch (exact, 2 hunks)

`kernel-patch/0001-riscv-hpmcu-rv32a-trap-shim.patch`:

**`arch/riscv/kernel/head.S`** — in `setup_trap_vector` (line ~176 in 6.1.14):

```diff
 setup_trap_vector:
 	/* Set trap vector to exception handler */
-	la a0, handle_exception
+	/* HPMCU: install the SRAM RV32A trap shim (firmware at 0xFF6C1000) ... */
+	li a0, 0xFF6C1000
 	csrw CSR_TVEC, a0
```

`csrw CSR_TVEC, a0` is kept; `csrw CSR_SCRATCH, zero` is kept. The patched
`li a0, 0xFF6C1000` assembles to `lui a0,0xff6c1` + `csrw mtvec,a0`.

**`arch/riscv/kernel/entry.S`** — insert immediately before
`ENTRY(handle_exception)` (line 21):

```asm
ENTRY(_hpmcu_fwd_stub)
	li	t0, 0xFF6C1800
	lw	t0, 0(t0)
	j	handle_exception
END(_hpmcu_fwd_stub)
```

Assembled (xPack GCC 15.2.0, `-march=rv32ima_zicsr_zifencei -mabi=ilp32 -mcmodel=medlow`):

```
lui   t0,0xff6c2
addi  t0,t0,-2048      # t0 = 0xFF6C1800
lw    t0,0(t0)         # restore interrupted context's original t0
jal   zero,<handle_exception>   # PC-relative, adjacent: always in range
```

### Why only these two hunks? (verified on exact linux-6.1.14 source)

- Grep of the whole `arch/riscv` tree: on the M-mode nommu **UP** path the
  only `csrw mtvec` writers that execute are (a) the M-mode PMP probe in
  `_start_kernel` (`la a0,pmp_done; csrw CSR_TVEC,a0; csrw pmpaddr0; csrw
  pmpcfg0; pmp_done:`) and (b) `setup_trap_vector` called later from
  `_start_kernel`. Other writes are inside `CONFIG_SMP`/`CONFIG_MMU`/XIP
  secondary paths, compiled out here.
- **PMP probe needs no patch if `setup_trap_vector` installs the shim.**
  Upstream deliberately points `mtvec` at `pmp_done` so that a trap from the
  `pmpaddr0`/`pmpcfg0` writes on a PMP-less hart lands on `pmp_done` and
  skips the remaining PMP writes. That trap is self-handled before the shim
  is installed; afterwards `setup_trap_vector` overwrites `mtvec` with the
  shim address. (If the HPMCU silently ignores PMP CSR writes, the probe
  just falls through.) Do **not** delete only the PMP probe's `csrw
  mtvec,a0`: that would send an illegal-PMP trap to the shim before Linux
  is ready. Either keep the whole probe untouched (recommended, tested
  patch) or delete the whole probe block.
- **No RV32A instruction executes before `setup_trap_vector`** in this
  config: the only A in `head.S` is the `CONFIG_RISCV_BOOT_SPINWAIT` lottery
  (`amoadd.w`/`amoswap.w`), and `RISCV_BOOT_SPINWAIT` `depends on SMP`; the
  target config has `# CONFIG_SMP is not set`. (`reset_regs` uses plain
  moves/`csrw mscratch,0`; `fence.i` is supported on the HPMCU.) If someone
  later enables SMP/BOOT_SPINWAIT, the lottery `amoswap.w` at head.S:264 runs
  before `setup_trap_vector` and this patch is insufficient (the trampoline
  would have to install `mtvec` before entering `_start`, and this shim is
  single-hart only).
- `setup_trap_vector` also does `csrw CSR_SCRATCH, zero`; it stays, so Linux's
  invariant "mscratch == 0 in kernel mode / kernel tp in user mode" holds.

Result: at every trap, `mtvec == 0xFF6C1000 == _hpmcu_trap_entry`, and Linux
still owns `mscratch` as before.

---

## 3. Why a kernel-side `_hpmcu_fwd_stub` is needed

The shim lives in SRAM (`0xFF6C1xxx`), Linux lives in DDR (`0x038xxxxx`).
After a forwarded trap every GPR must be exactly the interrupted value when
`handle_exception` starts. On RV32 there is no register-free far jump
(`jal` is ±1 MiB, `jalr` needs a register), and only `t0` may be clobbered for
the jump. Therefore:

1. On **every** trap entry the shim saves original `t0` (from `mscratch`) into
   frame slot `x5` **and** into the fixed SRAM word `0xFF6C1800`
   (`hpmcu_forward_slot[0]`).
2. On a forwarded trap it restores `mepc/mcause/mtval/mstatus/mscratch`, and
   all GPRs **except `t0`**; then it loads `t0 = *(uint32_t *)0xFF6C1804`
   (`hpmcu_fwd_stub_ptr`, = `_hpmcu_fwd_stub`) and does `jalr x0, 0(t0)`.
3. `_hpmcu_fwd_stub` (in kernel text next to `handle_exception`) does
   `lw t0, 0xFF6C1800` and `j handle_exception`. Only `t0` was ever non-original
   and it is reloaded before the jump; no other register or CSR is touched.
   `handle_exception` therefore sees hardware-trap-entry state exactly.

`0xFF6C1800` and `0xFF6C1804` are the first two words of the shim's `.data`
(`shim.ld` asserts `hpmcu_forward_slot == 0xFF6C1800`).

---

## 4. Shim design

### 4.1 Entry: saving all GPRs with none free

On trap entry `mcause=2`, `mepc` at the instruction, `mtval` arbitrary, and
`mstatus.MIE=0`, `MPIE=old MIE`, `MPP=old privilege`; **no GPR is free**.
`mscratch` is Linux-owned and must be preserved; `mtvec` is our own known
constant.

```
csrrw t0, mscratch, t0     # t0 = KS (old kernel mscratch), mscratch = old t0
csrw  mtvec, t0            # park KS in mtvec (value is the known constant 0xFF6C1000)
la t0, hpmcu_frame         # t0 is now a free base pointer
sw  x1..x31 (except x5), ...   # 30 stores into fixed SRAM frame
csrr t1, mscratch; sw t1, frame.x5; la t2, hpmcu_forward_slot; sw t1, 0(t2)
csrr t1, mtvec; sw t1, frame.mscratch
la t1, _hpmcu_trap_entry; csrw mtvec, t1      # restore mtvec immediately
csrr/save mepc, mcause, mtval, mstatus
la sp, hpmcu_trap_stack; add sp, sp, 2048; mv a0, t0
call hpmcu_trap_handle_frame
```

- `mscratch` holds old `t0` for the duration of the handler and is restored
  from `frame.mscratch` (= KS) before every exit; Linux never observes a
  changed value. KS may be 0 (kernel mode) or kernel `tp` (user mode, or the
  special `restore_all` SC path) — it is preserved bit-exactly, never assumed.
- `mtvec` holds KS for ~12 instructions (stores to the shim's own SRAM only,
  none can fault); it is restored before any C code runs and before every exit.
- The handler runs on a private 2 KiB stack inside shim `.data`; MIE=0 from
  hardware trap entry, and the C code never enables interrupts. The kernel or
  user stack is never written.
- The frame layout (`src/hpmcu_trap_layout.h`, 0x94 bytes) is shared with
  assembly; `trap_dispatch.c` `_Static_assert`s every offset against the C
  struct. `regs[0]` is never written; only `regs[rd]` changes on emulation.
- No `mtval` dependency: the instruction word is read from `*(uint32_t *)mepc`.

### 4.2 Exit

Common restore (from `frame`): `mepc`, `mcause`, `mtval`, `mstatus`,
`mscratch`, then GPRs `x1..x31` except `x5`/`x10`; branch on dispatch result
(kept in `a0`):

- **emulated (0):** `lw a0, frame.x10; lw t0=frame.x5; mret` → returns with
  `mepc` advanced by 4, `mstatus`/`MPIE`/`MPP` exactly as hardware set at
  trap entry.
- **forward (1):** `lw a0, frame.x10; li t0, 0xFF6C1804; lw t0, 0(t0); jr t0`
  → `_hpmcu_fwd_stub` reloads `t0` and jumps to `handle_exception`.

Code: `src/trap_entry.S`; disassembly: `build/shim.disasm.txt`.

### 4.3 Emulation semantics (`src/atomic_emu.c`, `src/trap_dispatch.c`)

Decode: opcode `0101111` (`0x2f`), funct3 `010`; funct5 = `insn[31:27]`,
`.aq`/`.rl` = bits 26/25 accepted for all four values and treated as ordering
hints (single hart, MIE=0 trap handler, in-order core: no extra work needed).

| funct5 | insn | behaviour |
|---|---|---|
| 0x02 | `lr.w` | requires `rs2==0`; load word at `regs[rs1]`, `rd=old` (unless rd=x0), reservation := `{addr, valid=1}`; 1 read, 0 writes |
| 0x03 | `sc.w` | EA=`regs[rs1]`, value=`regs[rs2]`; if `valid && res.addr==EA`: store value, `rd=0`; else no memory access and `rd=1`; rd=x0 still stores on success and ignores result; reservation always cleared; 0 reads, 1 write on success only |
| 0x00,0x01,0x04,0x08,0x0c,0x10,0x14,0x18,0x1c | `amoadd/amoswap/amoxor/amoand/amoor/amomin/amomax/amominu/amomaxu.w` | `old=mem[EA]`, `new=f(old,src)`, `mem[EA]=new`, `rd=old` (ignored if rd=x0); 1 read + 1 write; reservation cleared (conservative, allowed) |
| anything else | — | **not emulated**: original trap forwarded (mcause=2 unchanged, mepc at insn, mtval unchanged, reservation cleared) |

Details covered by tests:

- **rd/rs2/rs1 aliasing:** EA and source are captured from `regs[rs1]`/
  `regs[rs2]` before `rd` is written (`rd==rs1`, `rd==rs2`, `rs1==rs2`,
  `rd==x0`, `rs2==x0` all handled). `rs1==x0` means EA=0, a valid RAM word on
  the HPMCU (not special-cased).
- `min/max` signed compare as `int32_t`, `minu/maxu` unsigned; verified on
  `0x80000000` vs `0x7fffffff`, `0xffffffff` etc.
- `lr.w` with `rs2!=0` (reserved encoding), `.D`/`.B` forms (funct3≠010),
  invalid funct5, RVC-looking/other opcodes → forwarded as illegal instruction.
- **Misaligned EA** for a valid RV32A insn is translated into what an
  A-capable hart would have raised: `mcause=4` (load address misaligned) for
  `lr.w`, `mcause=6` (store/AMO address misaligned) for `sc.w`/AMOs,
  `mtval=EA`, `mepc` remains at the instruction, no data access, registers
  unchanged, reservation cleared, forward. Linux maps both to
  `SIGBUS/BUS_ADRALN` in user mode (`do_trap_load_misaligned`/
  `do_trap_store_misaligned`).
- **Reservation lifecycle (single hart):** only `lr.w` sets it (last LR wins);
  cleared by every `sc.w` (success or failure, matching the ISA), every AMO,
  every misaligned RV32A access, and **every forwarded trap** (interrupts,
  ecall, non-A illegal insn). So an LR/SC sequence interrupted by the timer
  tick, or scheduled out, fails its SC and Linux retries — never spuriously
  succeeds. Interrupts stay pending during emulation (MIE=0) and are taken
  after `mret`; the forwarded trap then clears the reservation.
- Linux's own `restore_all` executes `sc.w x0, a2, PT_EPC(sp)` on every
  exception return, and `REG_AMOSWAP_AQ sp,sp,(sp)` in the VMAP_STACK
  overflow path: both are handled correctly (rd=x0 SC, rd/rs2/rs1-aliased
  AMOSWAP; `CONFIG_VMAP_STACK` is off in the target config anyway).

### 4.4 Memory map of the loaded shim (also `build/shim.nm.txt`)

```
0xFF6C1000  _hpmcu_trap_entry        TXT  entry/save/restore/tail-jump
0xFF6C11B8  hpmcu_atomic_exec        TXT  pure RV32A decode/execute
0xFF6C146C  hpmcu_trap_dispatch      TXT  trap-level dispatch (pure C)
0xFF6C153C  target_read32 / target_write32   TXT  direct volatile word access
0xFF6C154C  hpmcu_trap_handle_frame  TXT  target wrapper (static reservation)
0xFF6C15B8  target_mem_ops           data-in-text (.rodata: 3 pointers)
0xFF6C1800  hpmcu_forward_slot       DATA saved original t0  [kernel stub reads this]
0xFF6C1804  hpmcu_fwd_stub_ptr       DATA _hpmcu_fwd_stub address [patchable]
0xFF6C1808  hpmcu_reservation        DATA {addr, valid}
0xFF6C1810  hpmcu_trap_stack         DATA 2048 bytes (16-byte aligned)
0xFF6C2010  hpmcu_frame              DATA 0x94 bytes
0xFF6C20A4  hpmcu_shim_end           end of shim.bin
```

ELF size: text 1476 B, data 2212 B, bss 0. `shim.bin` = 4260 B (includes the
0x800 zero-filled gap between `.text` end region and `.data` at 0xFF6C1800).
Fits well inside the 60 KiB SRAM load window `0xFF6C1000..0xFF6CFFFF`; no
overlap with the lead's trampoline (`0xFF6C0000..0xFF6C0FFF`) or console ring
(`0xFF6F0004`). `shim.ld` `ASSERT`s both the end bound and the slot address.

---

## 5. Build & test

```sh
cd hpmcu/exp/shim
./build.sh                              # tests + RV32 build; default FWD_STUB=0x03801c48 (current kernel)
FWD_STUB=0x0380xxxx ./build.sh          # if the kernel was relinked: new _hpmcu_fwd_stub from System.map
./build.sh --no-tests --fwd-stub 0x...  # cross-build only
```

Current build: `FWD_STUB=0x03801c48` (the real `_hpmcu_fwd_stub` in
`artifacts/linux-port/out/System.map`), which `build.sh` now uses by default.
It reproduces the same `build/shim.bin` the lead built (`sha256
003d2314c3e15759de767c1cbbc0ff7865c36c11b99d036394b34ee9b6fe96ee`).

Toolchain: xPack `riscv-none-elf-gcc 15.2.0` from
`third_party/xpack/xpack-riscv-none-elf-gcc-15.2.0-1/bin` (override with
`RISCV_PREFIX`). Flags: `-march=rv32im_zicsr -mabi=ilp32 -mcmodel=medany
-mno-relax`; C: `-msmall-data-limit=0` (never address globals through Linux's
`gp`), `-Os -ffreestanding -fno-builtin -fno-common -fno-stack-protector
-fno-asynchronous-unwind-tables -Wall -Wextra -Werror`. The shim uses no
64-bit arithmetic, no division and no libgcc/libc calls (no undefined symbols
in `shim.elf`). It also builds unchanged with `-march=rv32imc_zicsr`; plain
`rv32im_zicsr` was chosen so every instruction is a simple 32-bit word.

`build.sh` performs these static checks and fails on any violation:

1. no undefined symbols in `shim.elf`;
2. no `lr.*`/`sc.*`/`amo*` mnemonic in `build/shim.disasm.txt`;
3. no unintended `gp`-relative access in the C code (only save/restore of `gp`);
4. `_hpmcu_trap_entry == 0xFF6C1000`, `hpmcu_forward_slot == 0xFF6C1800`;
5. word at `shim.bin` offset `0x804` equals `FWD_STUB` (little-endian).

### Host unit tests (`tests/test_atomic_emu.c`)

Compiled natively (x86_64, Apple clang 17 / `cc -std=c11 -O2 -Wall -Wextra
-Werror`) together with the **same** `src/atomic_emu.c` and
`src/trap_dispatch.c` that go into `shim.elf`; a simulated 4 KiB RAM with
counting read/write callbacks stands in for the HPMCU memory. This exercises
the complete decode/execute/dispatch logic; only the ~90-instruction assembly
trampoline is not executed on the host (it is covered by disassembly review,
the no-A/no-gp/undefined-symbol checks, and the layout `_Static_assert`s).

```
$ ./build.sh
== host unit tests ==
test_atomic_emu: 134484 checks, 0 failures
RESULT: PASS
== cross build: rv32im_zicsr at 0xFF6C1000, _hpmcu_fwd_stub=0x03801c48 ==
...
shim.bin:     4260 bytes  (loaded at 0xFF6C1000; ends 0xff6c20a4)
ok
```

Coverage (134,484 assertions):

- **AMOs:** all 9 ops × all 4 `.aq/.rl` combinations × 16 operand pairs
  (overflow wraparound, `INT_MIN`/`INT_MAX`, signed-vs-unsigned min/max
  discriminators) at instruction level; plus aliasing matrix (`rd=x0`,
  `rd=rs1`, `rd=rs2`, `rs1==rs2`, `rs2=x0`, `rs1=x0`→EA 0, `rd=x0 & rs2=x0`)
  for every op; exact read/write counts and old/new memory/rd checks.
- **LR/SC:** LR all aq/rl × rd={a0,x0,rs1}; LR with rs2≠0 reserved; SC
  success/no-reservation/wrong-address × all aq/rl × rd={a0,x0,rs1,rs2}
  including verifying a failed SC performs **zero** memory accesses and
  leaves memory/rd=1; double SC; reservation replaced by later LR; AMO
  clearing; misaligned LR clearing; LR→SC success with `rd=x0`; address 0.
- **Invalid encodings:** every wrong funct3 (including `.D`/`.B`), every
  invalid funct5, wrong opcodes → `NOT_ATOMIC`, zero memory access, all
  registers/reservation untouched.
- **Misaligned:** all 9 AMOs + LR + SC × misaligned offsets → cause 4 (LR) /
  6 (others), `mtval=EA`, no access, no register change, reservation cleared.
- **Trap dispatch:** every AMO × aq/rl through `hpmcu_trap_dispatch` with
  full-frame comparison (only `rd` changes; `mcause`, `mtval`, `mstatus`,
  `mscratch` preserved; `mepc += 4`; fetch+data access counts); LR/SC pair;
  SC failure; rd=x0; EA=0; forwarding for 15 non-illegal causes (interrupt
  `0x80000007`/`0x8000000b`, ecall 8/9, faults 0/1/3/4/5/6/7/11/12/13/15)
  with full-frame `memcmp` (even when `mepc` points at a valid AMO — must not
  be decoded), zero accesses, reservation cleared; 20 non-A illegal
  encodings forwarded untouched; misaligned `mepc` not fetched; misaligned
  AMO/LR/SC translated to causes 4/6 with fields checked; reservation
  lifecycle across timer IRQ, non-A illegal insn, ecall, AMO, misaligned
  access and successful/failed SC.
- **Randomized differential:** 20,000 random AMOs (random funct5, aq/rl,
  aliased registers, EA including 0, overflow values) vs reference;
  50,000 random trap-dispatch steps (misaligned AMO/LR/SC, AMO, LR, SC,
  non-A illegal, interrupts/ecalls) maintaining reference memory, registers
  and reservation; compares return code, `mepc`, `mcause`, `mtval`, whole
  GPR file, whole data RAM, reservation and read/write counts.

### Dynamic execution of the real machine code (Unicorn RISC-V emulation)

`tests/test_trap_asm_unicorn.py` loads the actual `build/shim.bin` at
`0xFF6C1000` into Unicorn 2.1.4 (`UC_ARCH_RISCV`, `UC_MODE_RISCV32`) together
with a test kernel stub (`tests/unicorn_kernel_stub.S`, the exact 3-instruction
`_hpmcu_fwd_stub` at `0x03801000` + a `handle_exception` marker at
`0x03801010`) and executes the **real assembly trampoline + C code**, not a
reimplementation. Since an A-capable emulator would execute A instructions
natively, a code hook injects the exact hardware trap state at each monitored
A instruction address (`mepc=addr`, `mcause=2`, `mtval=insn`,
`mstatus.MIE=0/MPIE=old MIE/MPP=old privilege`, `PC=0xFF6C1000`); `mret`
returns to `mepc+4` and the program continues. Forwarded traps run through the
real shim entry/exit and the real `_hpmcu_fwd_stub`; a hook at
`handle_exception` snapshots all GPRs + CSRs before the stub's `j` target
executes. The test points the runtime-patchable word `0xFF6C1804` at its own
stub, which also exercises that override.

`unicorn` is a test-only dependency (`pip install unicorn`), not needed for
`build.sh`:

```
$ PYTHONPATH=/tmp/pylib python3 tests/test_trap_asm_unicorn.py
test_trap_asm_unicorn: unicorn 2.1.4, shim.bin 4260 bytes, kernel stub at 0x03801000
  amo_kernel: 6 traps/mrets, regs+mem+CSRs OK (final mstatus=0x88)
  lr_sc_kernel: 9 traps/mrets, LR/SC success/fail/alias/rd=x0 OK
  lr_irq: LR emulated -> timer IRQ forwarded -> SC fails (reservation cleared)
  fwd_nonA: mcause=2/mtval/regs/t0/mstatus/mscratch intact for 8 kernel/user x mscratch cases
  fwd_other: 9 trap causes forwarded with exact GPR/CSR frame
  fwd_misaligned: AMO/SC -> mcause=6, LR -> mcause=4, mtval=EA, regs/t0/mem intact
  user_emulated: AMO trapped from U-mode (MPP=U, mscratch=0x12345678) emulated; mret -> U at PC=0x3802004; regs+mem OK
  t0 edge cases: t0=0/0xFFFFFFFF/0xFF6C1800 forwarded exactly; t0 as rd & EA=0 emulated
test_trap_asm_unicorn: 1084 checks, 0 failures
RESULT: PASS
```

What it verifies dynamically: save/restore of all 31 GPRs across 6 AMOs and 9
LR/SC trap/mret cycles (including `rd=t0/t1/s0/t2/a7`, `rd=x0`); AMO/LR/SC
results and memory; `mcause/mtval/mstatus/mscratch/mtvec/mepc` after `mret`
(`mstatus=0x88`: MIE restored to 1, MPIE=1); forwarded traps
(`0x80000007`, `0x8000000b`, ecall 8/9, faults, non-A illegal) arriving at
`handle_exception` with all 32 GPRs (including `t0`) and all CSRs bit-exact for
kernel (`mstatus=0x1880/0x1800`, `mscratch=0`/`0x12345678`) and user
(`mstatus=0x80/0x0`) traps; misaligned AMO/SC → `mcause=6` and LR →
`mcause=4` with `mtval=EA`, registers/t0/memory intact; LR → forwarded timer
IRQ → later SC fails (reservation cleared across the forward path); U-mode
trap emulated with `mscratch=0x12345678` preserved and `mret` returning to
`mepc+4` in U-mode. (Unicorn returns bogus values when reading M-mode CSRs
from U-mode, so post-`mret` CSRs are checked in the M-mode cases; the U-mode
trap-entry frame is checked in the forwarded U-mode cases.)

### Collected evidence (final build, `FWD_STUB=0x03801c48`)

```
$ shasum -a 256 build/shim.bin build/shim.elf
003d2314c3e15759de767c1cbbc0ff7865c36c11b99d036394b34ee9b6fe96ee  build/shim.bin
0d0f20352030527905ce4c624f84ee804a8bf9baa3687d08d29a2e1f0c2d787e  build/shim.elf
$ riscv-none-elf-size build/shim.elf
   text    data     bss     dec     hex filename
   1476    2212       0    3688     e68 build/shim.elf
$ od -An -tx1 -j 2052 -N 4 build/shim.bin     # 0xFF6C1804: forward target
 48 1c 80 03                                  # 0x03801c48 little-endian
```

The lead's kernel already contains the patched code. `artifacts/linux-port/out/System.map`:

```
03800000 T _start
03801c48 T _hpmcu_fwd_stub
03801c58 T handle_exception
```

`artifacts/linux-port/out/vmlinux.disasm.txt`:

```
03800040 <setup_trap_vector>:
 3800040: ff6c1537  lui  a0,0xff6c1
 3800044: 30551073  csrw mtvec,a0          # mtvec = 0xFF6C1000 (shim)
 3800048: 34001073  csrw mscratch,zero      # Linux kernel-mode invariant
 380004c: 00008067  ret

03801c48 <_hpmcu_fwd_stub>:
 3801c48: ff6c22b7  lui  t0,0xff6c2
 3801c4c: 80028293  addi t0,t0,-2048        # 0xFF6C1800 (saved original t0)
 3801c50: 0002a283  lw   t0,0(t0)           # restore original t0
 3801c54: 0040006f  j    3801c58 <handle_exception>
03801c58 <handle_exception>:
 3801c58: 34021273  csrrw tp,mscratch,tp    # unchanged upstream entry
```

`build/shim.bin` from this tree (`sha256 003d2314…`) is byte-identical to the
one the lead built with the real stub address (`FWD_STUB=0x03801c48`).

Key disassembly (`build/shim.disasm.txt`; `-M no-aliases`):

```
ff6c1000 <_hpmcu_trap_entry>:
ff6c1000: 340292f3  csrrw   t0,mscratch,t0
ff6c1004: 30529073  csrrw   zero,mtvec,t0
ff6c1008: 00001297  auipc   t0,0x1
ff6c100c: 00828293  addi    t0,t0,8         # ff6c2010 <hpmcu_frame>
... 30 stores of x1..x31 except x5 ...
ff6c1088: 34002373  csrrs   t1,mscratch,zero
ff6c108c: 0062aa23  sw      t1,20(t0)       # frame.x5 = original t0
ff6c1090: 00000397  auipc   t2,0x0
ff6c1094: 77038393  addi    t2,t2,1904      # ff6c1800 <hpmcu_forward_slot>
ff6c1098: 0063a023  sw      t1,0(t2)        # publish original t0 for stub
ff6c109c: 30502373  csrrs   t1,mtvec,zero   # parked KS
ff6c10a0: 0862a823  sw      t1,144(t0)      # frame.mscratch
ff6c10a4: 00000317  auipc   t1,0x0
ff6c10a8: f5c30313  addi    t1,t1,-164      # ff6c1000 <_hpmcu_trap_entry>
ff6c10ac: 30531073  csrrw   zero,mtvec,t1   # restore mtvec
... save mepc/mcause/mtval/mstatus, switch to private stack, call ...
...
ff6c1194: 00051863  bne     a0,zero,ff6c11a4
ff6c1198: 0282a503  lw      a0,40(t0)       # emulated: restore a0
ff6c119c: 0142a283  lw      t0,20(t0)       # restore original t0
ff6c11a0: 30200073  mret
ff6c11a4: 0282a503  lw      a0,40(t0)       # forward: restore a0
ff6c11a8: ff6c22b7  lui     t0,0xff6c2
ff6c11ac: 80428293  addi    t0,t0,-2044     # ff6c1804 <hpmcu_fwd_stub_ptr>
ff6c11b0: 0002a283  lw      t0,0(t0)        # t0 = _hpmcu_fwd_stub
ff6c11b4: 00028067  jalr    zero,0(t0)
```

Kernel-side snippets assembled with the kernel ISA flags:

```
_hpmcu_fwd_stub:
   0: ff6c22b7  lui   t0,0xff6c2
   4: 80028293  addi  t0,t0,-2048      # 0xFF6C1800
   8: 0002a283  lw    t0,0(t0)
   c: ff5ff06f  jal   zero,<handle_exception>   # relocation, adjacent in entry.o
setup_trap_vector (head.S replacement):
  10: ff6c1537  lui   a0,0xff6c1
  14: 30551073  csrrw zero,mtvec,a0
```

Patch apply check:

```
$ (cd /tmp/patchtest && patch -p1 --dry-run < .../0001-riscv-hpmcu-rv32a-trap-shim.patch)
patching file 'arch/riscv/kernel/head.S'
patching file 'arch/riscv/kernel/entry.S'
PATCH_APPLIED_OK
```

---

## 6. Assumptions, limitations, risks

- **Not run on HPMCU hardware yet.** Evidence so far: 134,484 host unit-test
  checks, 1084 dynamic checks executing the real shim machine code under
  Unicorn (incl. the real stub → `handle_exception` hand-off), static checks
  and disassembly of both shim and the linked kernel. The first real hardware
  exercise is the kernel boot with timer/console traps forwarded through
  `_hpmcu_fwd_stub`.
- **No C in kernel/userspace:** decode reads one 32-bit word at `mepc`; if
  `mepc` is not 4-byte aligned, or the word is not a valid RV32A encoding,
  the original `mcause=2` trap is forwarded unchanged. Compressed A
  instructions do not exist in RV32 (only `.W`), so 32-bit decode is complete
  for RV32A.
- **Single hart only.** The reservation is a global `{addr, valid}` pair;
  `.aq/.rl` are no-ops beyond single-hart ordering (trap has MIE=0). Fine for
  one HPMCU. A second bus master modifying the word cannot be observed
  through a reservation (the HPMCU has no A anyway).
- **Direct M-mode memory access.** LR/SC/AMO read/write through
  `*(volatile uint32_t *)EA`. Linux atomics target normal cached DDR RAM;
  no fault recovery is attempted if EA hits an invalid/non-RAM address (an
  M-mode exception inside the handler would re-enter `_hpmcu_trap_entry` with
  the frame live — unrecoverable). Misaligned EAs are rejected before any
  access; device MMIO must not use AMOs (same as normal Linux).
- **mtvec window:** for ~12 instructions at entry `mtvec` holds KS instead of
  `0xFF6C1000`. Only stores to the shim's own SRAM / CSR reads occur in that
  window; no fault is possible there. `mtvec` is restored before any C code.
- **Forwarding depends on `_hpmcu_fwd_stub` existing** in the kernel (patch
  hunk 2) and on `*(uint32_t *)0xFF6C1804` pointing to it. If the address is
  wrong, only forwarded traps (timer IRQ, ecall, faults) fail; emulated
  atomics still work, so a wrong stub address would show up first as a hang
  or crash on the first tick/ecall.
- **No timer/UART/other trap emulation here** (by scope): only RV32A
  instructions are intercepted; everything else is Linux's.
- Rebuild `shim.bin` with the real `FWD_STUB` after any kernel relink, or patch
  offset `0x804`. Current checked-in `build/shim.bin` targets the current
  kernel's `_hpmcu_fwd_stub = 0x03801c48` (also the default in `build.sh`);
  `build/shim.elf` carries it as an absolute symbol.
- Keep the combined image ≤ 60 KiB window: trampoline 4 KiB + shim 4260 B
  ends at `0xFF6C20A4`; the rest is free.

---

## 7. File map

```
hpmcu/exp/shim/
├── README.md                              this file
├── build.sh                               tests + RV32 build + static checks
├── shim.ld                                fixed layout: .text @0xFF6C1000, .data @0xFF6C1800
├── kernel-patch/
│   └── 0001-riscv-hpmcu-rv32a-trap-shim.patch   exact 6.1.14 head.S + entry.S changes (applied in lead's build)
├── src/
│   ├── hpmcu_trap_layout.h                frame offsets + fixed hand-off addresses (C & asm)
│   ├── atomic_emu.h / atomic_emu.c        pure RV32A decode/execute, LR/SC reservation
│   ├── trap_dispatch.h / trap_dispatch.c  pure trap-level dispatch + C struct layout asserts
│   ├── trap_target.c                      target RAM ops, frame/stack/reservation, wrapper
│   └── trap_entry.S                       _hpmcu_trap_entry save/restore/forward + .fwd_slot
├── tests/
│   ├── test_atomic_emu.c                  x86_64 host unit + randomized differential tests
│   ├── test_trap_asm_unicorn.py           optional dynamic test of real shim.bin under Unicorn (1084 checks)
│   └── unicorn_kernel_stub.S              test-only _hpmcu_fwd_stub + handle_exception marker at 0x03801000
└── build/
    ├── shim.bin  shim.elf  shim.disasm.txt  shim.nm.txt  shim.map  shim.sections.txt  shim.size.txt
    ├── trap_entry.o atomic_emu.o trap_dispatch.o trap_target.o
    ├── test_atomic_emu                    host test executable
    └── unicorn/                           test kernel stub elf/bin
```
