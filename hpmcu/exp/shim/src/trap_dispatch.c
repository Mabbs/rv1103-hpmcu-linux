/* SPDX-License-Identifier: MIT */
/*
 * Trap-level dispatch (pure C; shared by the target and the host tests).
 */
#include "trap_dispatch.h"
#include "atomic_emu.h"
#include "hpmcu_trap_layout.h"

#include <stddef.h>

/* The assembly save/restore offsets are generated from hpmcu_trap_layout.h;
 * make sure the C struct layout used here is exactly the same. */
_Static_assert(sizeof(struct hpmcu_trap_frame) == HPMCU_FRAME_SIZE,
	       "hpmcu_trap_frame size mismatch with hpmcu_trap_layout.h");
_Static_assert(offsetof(struct hpmcu_trap_frame, regs) == HPMCU_FRAME_X0,
	       "regs offset mismatch");
_Static_assert(offsetof(struct hpmcu_trap_frame, regs[1]) == HPMCU_FRAME_X1,
	       "x1 offset mismatch");
_Static_assert(offsetof(struct hpmcu_trap_frame, regs[5]) == HPMCU_FRAME_X5,
	       "x5 offset mismatch");
_Static_assert(offsetof(struct hpmcu_trap_frame, regs[6]) == HPMCU_FRAME_X6,
	       "x6 offset mismatch");
_Static_assert(offsetof(struct hpmcu_trap_frame, regs[10]) == HPMCU_FRAME_X10,
	       "x10 offset mismatch");
_Static_assert(offsetof(struct hpmcu_trap_frame, regs[31]) == HPMCU_FRAME_X31,
	       "x31 offset mismatch");
_Static_assert(offsetof(struct hpmcu_trap_frame, mepc) == HPMCU_FRAME_MEPC,
	       "mepc offset mismatch");
_Static_assert(offsetof(struct hpmcu_trap_frame, mcause) == HPMCU_FRAME_MCAUSE,
	       "mcause offset mismatch");
_Static_assert(offsetof(struct hpmcu_trap_frame, mtval) == HPMCU_FRAME_MTVAL,
	       "mtval offset mismatch");
_Static_assert(offsetof(struct hpmcu_trap_frame, mstatus) == HPMCU_FRAME_MSTATUS,
	       "mstatus offset mismatch");
_Static_assert(offsetof(struct hpmcu_trap_frame, mscratch) == HPMCU_FRAME_MSCRATCH,
	       "mscratch offset mismatch");

static void drop_reservation(struct hpmcu_reservation *res)
{
	res->addr = 0u;
	res->valid = 0u;
}

int hpmcu_trap_dispatch(struct hpmcu_trap_frame *frame,
			const struct hpmcu_mem_ops *mem,
			struct hpmcu_reservation *res)
{
	uint32_t insn, status, cause = 0u, tval = 0u;

	if (frame->mcause != HPMCU_MCAUSE_ILLEGAL_INSN) {
		/* Interrupt, ecall, fault, ...: straight to Linux.  A trap may
		 * clear the reservation; do so conservatively so an LR/SC
		 * sequence interrupted by a timer tick or a context switch
		 * cannot spuriously succeed. */
		drop_reservation(res);
		return HPMCU_TRAP_FORWARD;
	}

	if ((frame->mepc & 3u) != 0u || mem == NULL || mem->read32 == NULL ||
	    mem->write32 == NULL) {
		/* No C in kernel/userspace, so mepc is always 4-byte aligned;
		 * stay safe if a caller violates that. */
		drop_reservation(res);
		return HPMCU_TRAP_FORWARD;
	}

	/* Do not rely on mtval: fetch the faulting instruction at mepc. */
	insn = mem->read32(mem->ctx, frame->mepc);
	status = hpmcu_atomic_exec(insn, frame->regs, mem, res, &cause, &tval);

	if (status == HPMCU_A_EMULATED) {
		frame->mepc += 4u;
		return HPMCU_TRAP_EMULATED;
	}

	if (status == HPMCU_A_MISALIGNED) {
		/* An A-capable hart would have raised mcause=4 for a
		 * misaligned LR.W (load) or mcause=6 for a misaligned SC.W /
		 * AMO*.W, with mtval=bad address and mepc at the instruction.
		 * Present exactly that to Linux; it handles kernel/user
		 * misaligned accesses (SIGBUS/BUS_ADRALN in user mode). */
		frame->mcause = cause;
		frame->mtval = tval;
		return HPMCU_TRAP_FORWARD;
	}

	/* Not an RV32A instruction: forward the original illegal-instruction
	 * trap (mcause=2, mepc at the instruction, original mtval). */
	drop_reservation(res);
	return HPMCU_TRAP_FORWARD;
}
