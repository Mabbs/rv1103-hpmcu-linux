# RV1103 HPMCU native RISC-V Linux 6.1.14 port

This directory contains the out-of-tree boot, trap-emulation, console, test and
runtime-management code for running a **recompiled Linux 6.1.14 kernel natively
on the RV1103 HPMCU** (the SCR1-class RV32IMC auxiliary core found on the
Luckfox Pico Plus / RV1103 SoC), while the ARM Cortex-A7 side keeps running its
original Alpine Linux.

The parent of the port commit is upstream stable **Linux v6.1.14**
(`7d54cb2c26dad1264ecca85992bfe8984df4b7b5`).  The fork's previous
`v7.4-rc7` master was rolled back to that base before adding this port.

## What works (verified on real hardware)

- HPMCU boots a freshly compiled Linux **6.1.14-hpmcu** from a **16 MB reserved
  DDR window** at `0x03000000..0x03ffffff`; the ARM side reserves it with
  `no-map` in the boot DTB (`reserved-memory/hpmcu_ram@3000000`).
- The kernel is linked at `0x03000000`, has **no MMU, no FPU, no C extension in
  kernel code, no A extension**, runs in M mode and uses the HPMCU's SCR1
  machine timer at `0xFF1E0000`.
- Missing RV32A atomics (`lr/sc`, AMO) are trap-emulated by an M-mode shim in
  SRAM at `0xFF6C1000`; other traps are forwarded to Linux.
- The HPMCU is **M-mode only**: `mstatus.MPP` is hard-wired to M.  The port
  adapts the kernel trap/return path so userspace runs as an M-mode context,
  normalises user `ecall` (`mcause=11`) to the syscall path, and the shim
  preserves the full kernel `tp`/`mscratch` value.
- A real tty driver (`drivers/tty/hpmcucon.c`) registers **`/dev/ttyHPM0`**
  using `tty_port`, the normal flip buffers and the n_tty line discipline.
  The transport is two 2 KiB polling rings in HPMCU SRAM bridged to an ARM
  terminal.  Prompts, echo, canonical line editing, `isatty(0)` and termios
  semantics work.
- The original 684,648-byte BusyBox bFLT from the cnlohr Buildroot image runs
  unmodified in the 16 MB window.  BusyBox `hush` is the login shell; external
  applets (`ls`, `id`, `uname`, `cat`, `head`, `free`, `ps`, `df`, pipes)
  fork/exec successfully.
- A resident-service CLI on the ARM side (**`hpmcu-linux`**) can start the
  guest detached, attach/re-attach a terminal, report status, and stop it.
  Exiting `hush` only logs out that terminal session: PID1 stays resident and
  spawns a fresh shell for the next attach; only `hpmcu-linux stop` resets the
  HPMCU.

## Repository layout

```
arch/riscv/...             modified kernel support (see below)
drivers/clocksource/timer-clint.c
drivers/tty/hpmcucon.c     new tty driver (tty_port + flip buffers + SRAM rings)
drivers/tty/Makefile       builds hpmcucon.o
drivers/tty/serial/8250/{8250_early.c,8250_port.c}  earlycon mirror to SRAM ring
init/main.c                bring-up breadcrumbs + initcall address log
scripts/mod/file2alias.c   macOS host build fix (uuid_t conflict)
hpmcu/
  README.md                this file
  docs/DEVELOPMENT.md      full development report (Chinese) with measurements
  docs/evidence/           selected final hardware transcripts
  exp/                     boot firmware, trap shim, bridge tools, rootfs init
    linux_boot16.S         SRAM trampoline: timer init, DTB a1, jump 0x03000000
    linux_boot.S           8 MB historical trampoline (jump 0x03800000)
    csr_probe.S/csr_probe2.S  bare-metal CSR WARL probes used for bring-up
    user_hello.S           first 34 KiB bFLT userspace proof
    hpmcu_ctl.py           SRAM load / release / stop / snapshot control
    hpmcu_linux_run.py     ARM loader: Image+DTB via /dev/mem, capture console
    hpmcu_hush.py          raw tty <-> SRAM rings bridge; detach on logout
    hpmcu_service.py       hpmcu-linux start/enter/status/logs/stop/restart
    hpmcu-linux            /usr/bin wrapper for hpmcu_service.py
    rootfs-hush-min/init   PID1 getty loop + `busybox --install -s`
    make-hush-initramfs.sh repack minimal initramfs
    shim/                  RV32A trap emulator (C + RV32 asm), tests, docs
    kernel-ref/            original cnlohr no-MMU kernel reference patches
    *.patch                incremental bring-up patches kept for reference
  dts/
    hpmcu16.dts            HPMCU Linux DTS: 16 MB memory@3000000, CLINT, UART disabled
    boot-patched-v5.dts    ARM boot DTB with 16 MB no-map reserved-memory
    hpmcu-8m-noserial.dts  earlier 8 MB HPMCU DTS
  config/
    linux-6.1.14-hpmcu.config  final defconfig-style full .config (see note below)
    cnlohr_custom_kernel_config.orig  upstream starting config
  build/host-compat/include/elf.h  glibc ELF header used with clang on macOS
  build-helpers/           original make-patch.sh / verify.py / shim_symbols.py
  tf/make-boot-v5.py       recipe for patching FIT/resource hashes of boot image
```

No binaries, build outputs, BusyBox binary, initramfs archive or runtime logs
are committed.  Selected small text transcripts are in `docs/evidence/`.
The detailed Chinese report `docs/DEVELOPMENT.md` was written against the
original development workspace, so its `artifacts/...` and `logs/...` paths
refer to that workspace; source code is mirrored here under `hpmcu/exp/`.

## Kernel changes relative to v6.1.14

1. **RV32 no-MMU support** — RISC-V 32-bit no-MMU enablement derived from
   cnlohr/buildroot-tiny-rv32ima's experimental 6.1.14 patches
   (`hpmcu/exp/kernel-ref/`): `arch/riscv/Kconfig` no longer forces MMU for
   `ARCH_RV32I`, UAPI unistd fixes, `PAGE_OFFSET` for `!MMU` set to
   `0x03000000`, fixed physical base `0x03000000`.
2. **SCR1 timer** — `timer-clint.c` uses mtime `+0x08/+0x0c`, mtimecmp
   `+0x10/+0x14`; IPI helpers are no-ops (writing offset 0 would stop the SCR1
   timer).  Bring-up tick/clockevent counters are retained.
3. **M-mode-only userspace support** — `entry.S` tracks whether a trap came
   from the software user context via the existing `mscratch` convention,
   records that in the saved `PT_STATUS.MPP` bits, and maps user-origin
   `mcause=11` (M-mode ecall) to `EXC_SYSCALL`.  `_hpmcu_fwd_stub` jumps to the
   kernel's `handle_exception` via the relocated address in SRAM.
4. **PMP/mtvec alignment and breadcrumbs** — `pmp_done` is 256-byte aligned
   (SCR1 masks low `mtvec` bits); early boot writes progress markers to SRAM.
5. **Early console mirroring** — 8250 early/regular console writes are also
   copied to an SRAM ring at `0xFF6F0000` so the ARM side can read kernel logs
   without a physical serial wire.  UART runtime probe stays disabled in DTB.
6. **`drivers/tty/hpmcucon.c`** — real tty driver `hpmcu_tty` → `/dev/ttyHPM0`:
   `tty_port` + `tty_operations`, TX ring `0xFF6F4000`, RX ring `0xFF6F5000`,
   10 ms polling timer, `tty_insert_flip_char`/`tty_flip_buffer_push`,
   `tty_wakeup`, standard termios via n_tty.
7. **Host build fixes** — `scripts/mod/file2alias.c` avoids Darwin `uuid_t`
   clash; `hpmcu/build/host-compat/include/elf.h` supplies `<elf.h>` when
   building on macOS with clang.
8. **Bring-up instrumentation** — `init/main.c` initcall address log and
   breadcrumbs, timer debug counters, early trap record; useful for bring-up,
   can be removed for production.

## Hardware/firmware contract

- ARM boot DTB v5 reserves 16 MB no-map at `0x03000000..0x03ffffff`; ARM
  `/proc/iomem` ends at `0x02ffffff`, `MemTotal` ≈ 42784 kB.
- Image is loaded at `0x03000000`; DTB at `0x03FF0000`; initial trampoline SP
  `0x03FE0000`.  `_end` ≈ `0x032d1828`.
- SRAM: trampoline at `0xFF6C0000`, early trap at `0xFF6C0100`, RV32A shim at
  `0xFF6C1000..0xFF6C20A4`, debug console ring at `0xFF6F0000`, footer at
  `0xFF6F2000`, tty rings at `0xFF6F4000`/`0xFF6F5000`.
- HPMCU has no U mode, no A extension, no usable runtime 8250 tty, cache stays
  in bypass (uncached).  The kernel is a bring-up/PoC image, not a production
  hardened port.  Job control/controlling-tty setup is not fully validated.

## Rebuilding

Prerequisites used: xPack GNU RISC-V Embedded GCC 15.2.0 (`riscv-none-elf-`),
GNU make 4.4.1 on macOS x86_64, Apple clang as `HOSTCC`.  GNU make 3.81 is too
old for this kernel.

```sh
# from the repository root
export PATH=/path/to/make-4.4.1/bin:/path/to/xpack-riscv-none-elf-gcc/bin:$PATH
make -j4 ARCH=riscv CROSS_COMPILE=riscv-none-elf- HOSTCC=clang \
  HOSTCFLAGS="-I$PWD/hpmcu/build/host-compat/include" Image
```

The committed `hpmcu/config/linux-6.1.14-hpmcu.config` is the final working
configuration; copy it to `.config` and adjust `CONFIG_INITRAMFS_SOURCE` to
the actual initramfs cpio path before `make olddefconfig`/`make Image`.

Minimal initramfs: place the original cnlohr BusyBox bFLT (`684,648` bytes,
SHA-256 `4a2fb8b46fc38ee8ba25e891ee40b9981050ea175cdb68c4b8e4768c137328e4`) at
`hpmcu/exp/rootfs-hush-min/bin/busybox`, then run
`hpmcu/exp/make-hush-initramfs.sh hpmcu/exp/rootfs-hush-min/initramfs.cpio`.
The init script mounts devtmpfs/proc/sysfs, installs all applet symlinks with
`busybox --install -s`, and loops `hush` on `/dev/ttyHPM0`.

Firmware components (not committed as binaries; build from sources):

```sh
TC=/path/to/xpack/bin/riscv-none-elf-
# SRAM trampoline (linked at 0xFF6C0000, early trap at 0xFF6C0100)
$TC-gcc -march=rv32imc_zicsr -mabi=ilp32 -mcmodel=medany -mno-relax -Os \
  -ffreestanding -nostdlib -nostartfiles -Wl,-T,hpmcu/exp/linux_boot.ld \
  -Wl,--no-relax -Wl,--gc-sections -o linux_boot16.elf hpmcu/exp/linux_boot16.S
$TC-objcopy -O binary linux_boot16.elf linux_boot16.bin
# RV32A shim: see hpmcu/exp/shim/README.md.  For the 16 MB kernel build with
# FWD_STUB=0x03001c48 (the address of _hpmcu_fwd_stub in the final Image).
# Combined trampoline+shim image = trampoline padded to 0x1000 + shim.bin
# (8356 bytes); loaded at SRAM 0xFF6C0000.
```

## Running on the board

The board ARM Alpine root needs `/dev/mem`, Python 3, root SSH.  Install
`hpmcu_ctl.py`, `hpmcu_linux_run.py`, `hpmcu_hush.py`, `hpmcu_service.py`,
`hpmcu-linux`, `Image`, `hpmcu.dtb`, and `firmware/linux_boot.bin` into
`/opt/hpmcu-linux/`, and symlink `hpmcu-linux` into `/usr/bin`.

```sh
hpmcu-linux start      # boot 16 MB HPMCU Linux detached/resident (~19 s)
hpmcu-linux enter      # attach a real tty; exit/Ctrl-D only logs out
hpmcu-linux status     # reset/boot registers, guest timer ticks
hpmcu-linux logs       # captured boot console
hpmcu-linux stop       # reset HPMCU + restore SRAM snapshot
hpmcu-linux restart
```

Final tested image hashes (development artifacts, not in git):

```
Image                        31881c6c16c553a4904727b65c2573441ddaa13326cd7024553afe2bfb64ebcb
hpmcu16.dtb                  c97e86934af361b4ca69178713b29ce8a0dc27b2ce7eaf4a192a23d5aaf08582
firmware/linux_boot.bin      eb43f2379f04e2b7a1ed745583b042f4cc06e7f8b13df3a575ee9554300b3dbe
boot-patched-v5.img          e63cc7c236e167f321c52d756c794afcfcdd2fa13d2b4945b39c08fe1be2dc53
```

## Attribution / license

The kernel tree is Linux 6.1.14 under GPL-2.0 (with its normal licenses).
The no-MMU groundwork comes from cnlohr/buildroot-tiny-rv32ima and the
experimental RISC-V 32-bit no-MMU patches kept in `exp/kernel-ref/`; the
BusyBox binary used for testing comes from that project's Buildroot image and
is not redistributed here.  The HPMCU-specific shim, tty driver, firmware,
bridge and service code in this repository are provided under GPL-2.0 where
they link with the kernel, and MIT for the standalone shim test code as noted
in its source headers.
