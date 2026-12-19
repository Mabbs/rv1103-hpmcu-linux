/* SPDX-License-Identifier: MIT */
/*
 * HPMCU RV32A trap shim: M-mode trap vector _hpmcu_trap_entry.
 *
 * Linked at 0xFF6C1000 (SRAM), installed as mtvec by the patched Linux
 * head.S (setup_trap_vector: li a0, 0xFF6C1000; csrw mtvec, a0).
 *
 * Hardware enters here with:
 *   - mepc   = faulting/return PC
 *   - mcause = 2 for every RV32A insn (no A extension on the HPMCU)
 *   - mtval  = trap value (not relied upon)
 *   - mstatus.MIE = 0, MPIE = old MIE, MPP = old privilege
 *   - ALL 32 GPRs unchanged, no register free for scratch.
 * mscratch belongs to Linux: while in user mode it holds the kernel tp,
 * while in kernel mode it is 0.  We borrow it for exactly one instruction
 * (swap with t0) and restore the interrupted value on every exit path before
 * control reaches Linux.  mtvec is borrowed to park the old mscratch while
 * t0 becomes our base pointer, and is restored to the link address a few
 * instructions later, before any C code runs.
 *
 * Everything lives in fixed SRAM (no kernel stack, no user stack):
 *   0xFF6C1000  this code
 *   0xFF6C1800  hpmcu_forward_slot (original t0, read by _hpmcu_fwd_stub)
 *   after that  hpmcu_frame, reservation, private 2 KiB handler stack
 *
 * Exit paths:
 *   emulated: mepc/mcause/mtval/mstatus/mscratch and all 31 GPRs restored,
 *             mret (mepc already advanced by 4 or kept for a forwarded
 *             misaligned access).
 *   forward:  same CSR restore, GPRs x1..x31 except t0 restored, t0 loaded
 *             with the kernel-side _hpmcu_fwd_stub address, jr t0.  The stub
 *             reloads original t0 from 0xFF6C1800 and does `j handle_exception`.
 *             (A register-free far PC-relative jump from SRAM to DDR does not
 *             exist in RV32, hence the 3-instruction kernel stub.)
 */
#include "hpmcu_trap_layout.h"

	.section .text.entry, "ax", @progbits
	.globl _hpmcu_trap_entry
	.type _hpmcu_trap_entry, @function
	.balign 4
_hpmcu_trap_entry:
	/*
	 * HPMCU M-mode-only fix: do not park mscratch in mtvec.  mtvec WARL
	 * only keeps bits [31:6] (probe: 0x12345678 -> 0x12345640), so the
	 * old round-trip truncated the kernel tp saved in mscratch.
	 *
	 * Entry state:
	 *   t0..t31 original, mscratch = KS (kernel tp for a trap taken while
	 *   the software "user" context runs in M-mode; 0 for a kernel trap),
	 *   mtvec = SHIM_BASE = 0xFF6C1000, mepc/mcause/mtval valid.
	 *
	 * mtval is full-width writable (probe: 0xCAFEBABE read back exactly)
	 * and is unused by syscalls/interrupts, so it is our temporary full
	 * 32-bit parking slot for KS.  The original mtval for forwarded
	 * faults is not preserved (recorded as 0; misaligned A emulation
	 * supplies its own).  mepc, mcause, mstatus and mscratch are intact.
	 */
	csrrw	t0, mscratch, t0	/* t0=KS, mscratch=original t0 */
	csrw	mtval, t0		/* park full KS in full-width mtval */
	csrr	t0, mtvec		/* t0=SHIM_BASE (fixed constant) */
	/*
	 * Borrow two words at the bottom of the private trap stack as
	 * temporary spill slots for original t1/t2 (absolute SHIM_BASE+0x7f0
	 * and +0x7f4; the stack is not used until C runs below).
	 */
	sw	t1, 0x7f0(t0)
	sw	t2, 0x7f4(t0)
	la	t1, hpmcu_frame		/* t1 free: original t1 spilled */
	mv	t2, t1			/* t2 = frame pointer */
	lw	t1, 0x7f0(t0)		/* restore original t1 */
	sw	t1, HPMCU_FRAME_X6(t2)	/* save original t1 into frame */
	lw	t1, 0x7f4(t0)		/* original t2 */
	sw	t1, HPMCU_FRAME_X7(t2)	/* save original t2 into frame */

	/* Save every remaining GPR.  t0(original) is in mscratch; t1/t2 done. */
	sw	ra, HPMCU_FRAME_X1(t2)
	sw	sp, HPMCU_FRAME_X2(t2)
	sw	gp, HPMCU_FRAME_X3(t2)
	sw	tp, HPMCU_FRAME_X4(t2)
	sw	s0, HPMCU_FRAME_X8(t2)
	sw	s1, HPMCU_FRAME_X9(t2)
	sw	a0, HPMCU_FRAME_X10(t2)
	sw	a1, HPMCU_FRAME_X11(t2)
	sw	a2, HPMCU_FRAME_X12(t2)
	sw	a3, HPMCU_FRAME_X13(t2)
	sw	a4, HPMCU_FRAME_X14(t2)
	sw	a5, HPMCU_FRAME_X15(t2)
	sw	a6, HPMCU_FRAME_X16(t2)
	sw	a7, HPMCU_FRAME_X17(t2)
	sw	s2, HPMCU_FRAME_X18(t2)
	sw	s3, HPMCU_FRAME_X19(t2)
	sw	s4, HPMCU_FRAME_X20(t2)
	sw	s5, HPMCU_FRAME_X21(t2)
	sw	s6, HPMCU_FRAME_X22(t2)
	sw	s7, HPMCU_FRAME_X23(t2)
	sw	s8, HPMCU_FRAME_X24(t2)
	sw	s9, HPMCU_FRAME_X25(t2)
	sw	s10, HPMCU_FRAME_X26(t2)
	sw	s11, HPMCU_FRAME_X27(t2)
	sw	t3, HPMCU_FRAME_X28(t2)
	sw	t4, HPMCU_FRAME_X29(t2)
	sw	t5, HPMCU_FRAME_X30(t2)
	sw	t6, HPMCU_FRAME_X31(t2)

	/* Recover original t0 from mscratch; publish to frame and forward slot
	 * (hpmcu_forward_slot is the first word of .data at SHIM_BASE+0x800). */
	csrr	t1, mscratch
	sw	t1, HPMCU_FRAME_X5(t2)
	li	t0, 0xFF6C1800		/* hpmcu_forward_slot: fixed hand-off address */
	sw	t1, 0(t0)

	/* Save full-width KS from mtval into frame.MSCRATCH. */
	csrr	t1, mtval
	sw	t1, HPMCU_FRAME_MSCRATCH(t2)

	/* Save trap CSRs.  Original mtval was consumed as KS parking. */
	sw	zero, HPMCU_FRAME_MTVAL(t2)
	csrr	t1, mepc
	sw	t1, HPMCU_FRAME_MEPC(t2)
	csrr	t1, mcause
	sw	t1, HPMCU_FRAME_MCAUSE(t2)
	csrr	t1, mstatus
	sw	t1, HPMCU_FRAME_MSTATUS(t2)

	/* Switch to the private handler stack (MIE is 0 since trap entry). */
	mv	t0, t2			/* t0 = &hpmcu_frame for C/exit */
	la	sp, hpmcu_trap_stack
	li	t1, HPMCU_TRAP_STACK_SIZE
	add	sp, sp, t1

	/* hpmcu_trap_handle_frame(&hpmcu_frame) -> a0: 0=emulated, 1=forward */
	mv	a0, t0
	call	hpmcu_trap_handle_frame

	/* ---------------------------------------------------------------- */
	/* Common exit: restore CSRs from the (possibly updated) frame.     */
	/* ---------------------------------------------------------------- */
	la	t0, hpmcu_frame
	lw	t1, HPMCU_FRAME_MEPC(t0)
	csrw	mepc, t1
	lw	t1, HPMCU_FRAME_MCAUSE(t0)
	csrw	mcause, t1
	lw	t1, HPMCU_FRAME_MTVAL(t0)
	csrw	mtval, t1
	lw	t1, HPMCU_FRAME_MSTATUS(t0)
	csrw	mstatus, t1
	lw	t1, HPMCU_FRAME_MSCRATCH(t0)
	csrw	mscratch, t1

	/* Restore every GPR except t0 (base pointer) and a0 (holds the
	 * dispatch result until the final branch). */
	lw	ra, HPMCU_FRAME_X1(t0)
	lw	sp, HPMCU_FRAME_X2(t0)
	lw	gp, HPMCU_FRAME_X3(t0)
	lw	tp, HPMCU_FRAME_X4(t0)
	lw	t1, HPMCU_FRAME_X6(t0)
	lw	t2, HPMCU_FRAME_X7(t0)
	lw	s0, HPMCU_FRAME_X8(t0)
	lw	s1, HPMCU_FRAME_X9(t0)
	lw	a1, HPMCU_FRAME_X11(t0)
	lw	a2, HPMCU_FRAME_X12(t0)
	lw	a3, HPMCU_FRAME_X13(t0)
	lw	a4, HPMCU_FRAME_X14(t0)
	lw	a5, HPMCU_FRAME_X15(t0)
	lw	a6, HPMCU_FRAME_X16(t0)
	lw	a7, HPMCU_FRAME_X17(t0)
	lw	s2, HPMCU_FRAME_X18(t0)
	lw	s3, HPMCU_FRAME_X19(t0)
	lw	s4, HPMCU_FRAME_X20(t0)
	lw	s5, HPMCU_FRAME_X21(t0)
	lw	s6, HPMCU_FRAME_X22(t0)
	lw	s7, HPMCU_FRAME_X23(t0)
	lw	s8, HPMCU_FRAME_X24(t0)
	lw	s9, HPMCU_FRAME_X25(t0)
	lw	s10, HPMCU_FRAME_X26(t0)
	lw	s11, HPMCU_FRAME_X27(t0)
	lw	t3, HPMCU_FRAME_X28(t0)
	lw	t4, HPMCU_FRAME_X29(t0)
	lw	t5, HPMCU_FRAME_X30(t0)
	lw	t6, HPMCU_FRAME_X31(t0)

	bnez	a0, .Lhpmcu_forward

	/* Emulated: restore a0 and original t0, return to mepc (already +4,
	 * or still at the instruction for the misaligned-forward case which
	 * never takes this branch).  mstatus was restored above with MIE=0,
	 * MPIE/MPP exactly as hardware set them at trap entry. */
	lw	a0, HPMCU_FRAME_X10(t0)
	lw	t0, HPMCU_FRAME_X5(t0)
	mret

	/* Forwarded trap: t0 is the only GPR not yet original; it becomes the
	 * far jump target, loaded from the fixed hand-off word at 0xFF6C1804
	 * (hpmcu_forward_slot[1], filled with _hpmcu_fwd_stub at shim link
	 * time).  Original t0 was published to 0xFF6C1800 for the stub. */
.Lhpmcu_forward:
	lw	a0, HPMCU_FRAME_X10(t0)
	li	t0, HPMCU_FWD_STUB_PTR_ADDR
	lw	t0, 0(t0)
	jr	t0
	.size	_hpmcu_trap_entry, .-_hpmcu_trap_entry

/*
 * Two-word hand-off slot, must be the first thing in .data (shim.ld puts
 * .fwd_slot at 0xFF6C1800 and asserts the address):
 *   0xFF6C1800  [0] saved original t0 (written by entry code on every trap)
 *   0xFF6C1804  [1] address of the kernel-side _hpmcu_fwd_stub
 *                   (relocated from --defsym _hpmcu_fwd_stub=... at link;
 *                    may also be overwritten at runtime / binary-patched)
 */
	.section .fwd_slot, "aw", @progbits
	.balign 4
	.globl hpmcu_forward_slot
	.type hpmcu_forward_slot, @object
hpmcu_forward_slot:
	.word	0
	.globl hpmcu_fwd_stub_ptr
	.type hpmcu_fwd_stub_ptr, @object
hpmcu_fwd_stub_ptr:
	.word	_hpmcu_fwd_stub
	.size	hpmcu_forward_slot, 8
