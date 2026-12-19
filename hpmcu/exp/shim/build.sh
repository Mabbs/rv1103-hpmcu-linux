#!/bin/sh
# SPDX-License-Identifier: MIT
#
# Build the HPMCU RV32A trap shim (RV32IM, no A) and its host unit tests.
#
# Usage:
#   ./build.sh [--fwd-stub ADDR] [--no-tests]
#   FWD_STUB=0x03801c48 ./build.sh        # default = current kernel's _hpmcu_fwd_stub
#
# FWD_STUB is the link address of _hpmcu_fwd_stub in the patched kernel
# (arch/riscv/kernel/entry.S).  Find it after linking vmlinux/Image:
#   awk '$3 == "_hpmcu_fwd_stub" { print "0x" $1 }' System.map
# The value is baked into shim.bin at the runtime-patchable word 0xFF6C1804
# (shim.bin offset 0x804); rebuild with FWD_STUB=<addr> whenever
# _hpmcu_fwd_stub moves, or binary-patch that word in the combined image.
#
# Outputs in build/:
#   shim.bin          raw image to load at 0xFF6C1000 (after 4 KiB trampoline)
#   shim.elf          linked ELF (symbols, fixed addresses)
#   shim.disasm.txt   objdump -d (shows every instruction; no RV32A used)
#   shim.nm.txt       symbols
#   shim.sections.txt readelf -S
#   test_atomic_emu   x86_64 host unit tests (run automatically)
set -eu

HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$HERE"

FWD_STUB=${FWD_STUB:-0x03801c48}   # current kernel: artifacts/linux-port/out/System.map
RUN_TESTS=1
while [ $# -gt 0 ]; do
    case "$1" in
        --fwd-stub) FWD_STUB=$2; shift 2 ;;
        --fwd-stub=*) FWD_STUB=${1#*=}; shift ;;
        --no-tests) RUN_TESTS=0; shift ;;
        -h|--help) sed -n '3,28p' "$0"; exit 0 ;;
        *) echo "unknown argument: $1" >&2; exit 2 ;;
    esac
done

# xPack RISC-V toolchain (same one as ../build and ../../Makefile).
if [ -z "${RISCV_PREFIX:-}" ]; then
    for cand in \
        "$HERE/../../../third_party/xpack/xpack-riscv-none-elf-gcc-15.2.0-1/bin/riscv-none-elf-" \
        "$HERE/../../../../third_party/xpack/xpack-riscv-none-elf-gcc-15.2.0-1/bin/riscv-none-elf-"; do
        if [ -x "${cand}gcc" ]; then RISCV_PREFIX=$cand; break; fi
    done
fi
if [ -z "${RISCV_PREFIX:-}" ] || [ ! -x "${RISCV_PREFIX:-}gcc" ]; then
    echo "error: RISC-V toolchain not found; set RISCV_PREFIX=/path/to/riscv-none-elf-" >&2
    exit 1
fi
CC=${RISCV_PREFIX}gcc
OBJCOPY=${RISCV_PREFIX}objcopy
OBJDUMP=${RISCV_PREFIX}objdump
NM=${RISCV_PREFIX}nm
READELF=${RISCV_PREFIX}readelf
SIZE=${RISCV_PREFIX}size

# No A in -march: any accidental A instruction fails the build / scan.
ARCH_FLAGS="-march=rv32im_zicsr -mabi=ilp32 -mcmodel=medany -mno-relax"
# -msmall-data-limit=0: never address globals via gp (gp belongs to Linux).
CFLAGS="$ARCH_FLAGS -msmall-data-limit=0 -Os -ffreestanding -fno-builtin \
        -fno-common -fno-stack-protector -fno-asynchronous-unwind-tables \
        -fno-unwind-tables -ffunction-sections -fdata-sections \
        -Wall -Wextra -Werror -Isrc"
LDFLAGS="$ARCH_FLAGS -nostdlib -nostartfiles -Wl,--no-relax -Wl,-T,shim.ld \
         -Wl,-Map=build/shim.map -Wl,--defsym,_hpmcu_fwd_stub=$FWD_STUB"

mkdir -p build
rm -f build/shim.elf build/shim.bin build/*.o build/test_atomic_emu

echo "== host unit tests =="
if [ "$RUN_TESTS" = 1 ]; then
    HOSTCC=${HOSTCC:-cc}
    $HOSTCC -std=c11 -O2 -g -Wall -Wextra -Werror -Isrc \
        tests/test_atomic_emu.c src/atomic_emu.c src/trap_dispatch.c \
        -o build/test_atomic_emu
    ./build/test_atomic_emu
fi

echo "== cross build: rv32im_zicsr at 0xFF6C1000, _hpmcu_fwd_stub=$FWD_STUB =="
for f in atomic_emu trap_dispatch trap_target; do
    $CC $CFLAGS -c "src/$f.c" -o "build/$f.o"
done
$CC $ARCH_FLAGS -Isrc -c src/trap_entry.S -o build/trap_entry.o

$CC $ARCH_FLAGS $LDFLAGS build/trap_entry.o build/atomic_emu.o \
    build/trap_dispatch.o build/trap_target.o -o build/shim.elf

$OBJCOPY -O binary build/shim.elf build/shim.bin
$OBJDUMP -d -M no-aliases build/shim.elf > build/shim.disasm.txt
$NM -n build/shim.elf > build/shim.nm.txt
$READELF -S build/shim.elf > build/shim.sections.txt
$READELF -l build/shim.elf > build/shim.segments.txt
$SIZE build/shim.elf > build/shim.size.txt

# --- static safety checks -------------------------------------------------
# 1. No undefined symbols left.
if $NM -u build/shim.elf | grep -q .; then
    echo "error: undefined symbols in shim.elf:" >&2
    $NM -u build/shim.elf >&2
    exit 1
fi
# 2. No RV32A mnemonic in the generated code (grep the disassembly mnemonics).
if grep -E '^[[:space:]]*[0-9a-f]+:[[:space:]]+[0-9a-f]+[[:space:]]+(lr\.|sc\.|amo)' build/shim.disasm.txt; then
    echo "error: RV32A instruction found in shim disassembly" >&2
    exit 1
fi
# 3. No gp-relative data accesses in C code (gp belongs to Linux).
if grep -E '\((gp)\)' build/shim.disasm.txt | grep -v -E '^[0-9a-f]+ <_hpmcu_trap_entry>|sw[[:space:]]+gp,|lw[[:space:]]+gp,' | grep -q .; then
    echo "error: unexpected gp-relative access in shim:" >&2
    grep -E '\((gp)\)' build/shim.disasm.txt >&2
    exit 1
fi
# 4. _hpmcu_trap_entry must be at 0xFF6C1000, slot at 0xFF6C1800.
ENTRY_ADDR=$(awk '$3 == "_hpmcu_trap_entry" { print $1 }' build/shim.nm.txt)
SLOT_ADDR=$(awk '$3 == "hpmcu_forward_slot" { print $1 }' build/shim.nm.txt)
if [ "$ENTRY_ADDR" != "ff6c1000" ] || [ "$SLOT_ADDR" != "ff6c1800" ]; then
    echo "error: unexpected layout: _hpmcu_trap_entry=$ENTRY_ADDR hpmcu_forward_slot=$SLOT_ADDR" >&2
    exit 1
fi
# 5. The runtime-patchable forward-target word at shim.bin offset 0x804 must
#    equal FWD_STUB (little-endian).  Kernel-side _hpmcu_fwd_stub jumps here.
WANT_LE=$(printf '%08x' "$((FWD_STUB))" | sed 's/\(..\)\(..\)\(..\)\(..\)/\4\3\2\1/')
GOT_LE=$(od -An -tx1 -j 2052 -N 4 build/shim.bin | tr -d ' \n')
if [ "$WANT_LE" != "$GOT_LE" ]; then
    echo "error: forward-target word @0xFF6C1804 is $GOT_LE, expected $WANT_LE for FWD_STUB=$FWD_STUB" >&2
    exit 1
fi

echo "== summary =="
echo "size:"
cat build/shim.size.txt
echo "symbols:"
awk '$3 == "_hpmcu_trap_entry" || $3 == "hpmcu_forward_slot" || $3 == "_hpmcu_fwd_stub" || $3 == "hpmcu_frame" || $3 == "hpmcu_trap_stack" || $3 == "hpmcu_shim_end" || $3 == "hpmcu_trap_handle_frame" { print "  " $1 " " $2 " " $3 }' build/shim.nm.txt
echo "forward stub target: $FWD_STUB  (word at 0xFF6C1804 = byte offset 0x804 of shim.bin; patchable without rebuild)"
echo "shim.bin: $(wc -c < build/shim.bin) bytes  (loaded at 0xFF6C1000; ends 0x$(printf '%x' $((0xFF6C1000 + $(wc -c < build/shim.bin)))))"
echo "ok"
