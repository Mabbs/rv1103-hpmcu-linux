/* SPDX-License-Identifier: MIT */
/*
 * Fixed memory layout of the HPMCU RV32A trap shim.
 *
 * Shared by trap_entry.S (preprocessed by GCC) and the C dispatch code.
 * The C side asserts every offset with _Static_assert (trap_dispatch.c).
 *
 * struct hpmcu_trap_frame, 0x94 bytes:
 *   0x00 .. 0x7c  regs[x1] .. regs[x31], regs[xN] at 4*N (slot 0 unused)
 *   0x80          mepc
 *   0x84          mcause
 *   0x88          mtval
 *   0x8c          mstatus
 *   0x90          mscratch   (the interrupted context's kernel-owned value)
 *
 * No C code is used in the kernel/userspace, so 32-bit instruction words at
 * 4-byte-aligned mepc are the only A encodings we ever have to decode.
 */
#ifndef HPMCU_TRAP_LAYOUT_H
#define HPMCU_TRAP_LAYOUT_H

#define HPMCU_FRAME_X0       0x00
#define HPMCU_FRAME_X1       0x04
#define HPMCU_FRAME_X2       0x08
#define HPMCU_FRAME_X3       0x0c
#define HPMCU_FRAME_X4       0x10
#define HPMCU_FRAME_X5       0x14
#define HPMCU_FRAME_X6       0x18
#define HPMCU_FRAME_X7       0x1c
#define HPMCU_FRAME_X8       0x20
#define HPMCU_FRAME_X9       0x24
#define HPMCU_FRAME_X10      0x28
#define HPMCU_FRAME_X11      0x2c
#define HPMCU_FRAME_X12      0x30
#define HPMCU_FRAME_X13      0x34
#define HPMCU_FRAME_X14      0x38
#define HPMCU_FRAME_X15      0x3c
#define HPMCU_FRAME_X16      0x40
#define HPMCU_FRAME_X17      0x44
#define HPMCU_FRAME_X18      0x48
#define HPMCU_FRAME_X19      0x4c
#define HPMCU_FRAME_X20      0x50
#define HPMCU_FRAME_X21      0x54
#define HPMCU_FRAME_X22      0x58
#define HPMCU_FRAME_X23      0x5c
#define HPMCU_FRAME_X24      0x60
#define HPMCU_FRAME_X25      0x64
#define HPMCU_FRAME_X26      0x68
#define HPMCU_FRAME_X27      0x6c
#define HPMCU_FRAME_X28      0x70
#define HPMCU_FRAME_X29      0x74
#define HPMCU_FRAME_X30      0x78
#define HPMCU_FRAME_X31      0x7c
#define HPMCU_FRAME_MEPC     0x80
#define HPMCU_FRAME_MCAUSE   0x84
#define HPMCU_FRAME_MTVAL    0x88
#define HPMCU_FRAME_MSTATUS  0x8c
#define HPMCU_FRAME_MSCRATCH 0x90
#define HPMCU_FRAME_SIZE     0x94

/* Size of the private M-mode handler stack (inside shim.bin's .data). */
#define HPMCU_TRAP_STACK_SIZE 2048

/*
 * Fixed SRAM hand-off slot at the very start of the shim's .data (0xFF6C1800):
 *   0xFF6C1800  original t0 of the interrupted context (read by kernel stub)
 *   0xFF6C1804  kernel _hpmcu_fwd_stub address (read by the forward path)
 * Kernel patch and shim.ld assume these exact addresses.
 */
#define HPMCU_FWD_SLOT_ADDR      0xFF6C1800u
#define HPMCU_FWD_STUB_PTR_ADDR  0xFF6C1804u

#endif /* HPMCU_TRAP_LAYOUT_H */
