/* SPDX-License-Identifier: MIT */
/*
 * Trap-level dispatch for the HPMCU RV32A shim: pure C, host-testable.
 *
 * The assembly entry saves the interrupted context into hpmcu_trap_frame,
 * calls the target wrapper hpmcu_trap_handle_frame(), then:
 *   return 0 (HPMCU_TRAP_EMULATED): restores all GPRs + CSRs and executes mret
 *                                   (mepc already points at the next insn);
 *   return 1 (HPMCU_TRAP_FORWARD):  restores all GPRs + CSRs and jumps to the
 *                                   kernel's _hpmcu_fwd_stub -> handle_exception.
 */
#ifndef HPMCU_TRAP_DISPATCH_H
#define HPMCU_TRAP_DISPATCH_H

#include <stdint.h>
#include "atomic_emu.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Must match hpmcu_trap_layout.h; asserted in trap_dispatch.c. */
struct hpmcu_trap_frame {
	uint32_t regs[32]; /* x0..x31; regs[0] unused (always 0) */
	uint32_t mepc;
	uint32_t mcause;
	uint32_t mtval;
	uint32_t mstatus;
	uint32_t mscratch; /* interrupted context's kernel-owned mscratch */
};

#define HPMCU_TRAP_EMULATED 0
#define HPMCU_TRAP_FORWARD  1

#define HPMCU_MCAUSE_ILLEGAL_INSN 2u

/*
 * Handle one trap already saved in *frame.  Does not touch CSRs itself.
 * Returns HPMCU_TRAP_EMULATED or HPMCU_TRAP_FORWARD.
 *
 * Emulation policy:
 *   - mcause != 2 (interrupts, ecall, faults, ...): forward untouched; the
 *     LR/SC reservation is cleared (conservative, permitted by the ISA).
 *   - mcause == 2: fetch the 32-bit instruction at mepc (must be 4-byte
 *     aligned; there is no C in the kernel/userspace) and try RV32A:
 *       * valid LR.W/SC.W/AMO*.W, aligned EA: execute, mepc += 4, return
 *         EMULATED.  mcause/mtval/mstatus/mscratch are left as trapped.
 *       * valid RV32A but misaligned EA: the architectural consequence is
 *         a misaligned-address exception, so mcause is changed to 4 for
 *         LR.W (load address misaligned) or 6 for SC.W/AMO*.W (store/AMO
 *         address misaligned), mtval to the bad address, mepc stays at the
 *         instruction, reservation cleared, return FORWARD.  Linux maps
 *         both causes to SIGBUS/BUS_ADRALN (do_trap_load_misaligned /
 *         do_trap_store_misaligned in arch/riscv/kernel/traps.c).
 *       * anything else (non-A, LR.W with rs2!=0, .D/.B forms, compressed,
 *         invalid funct5): reservation cleared, return FORWARD so Linux's
 *         handle_exception sees the original mcause=2/mepc/mtval.
 */
int hpmcu_trap_dispatch(struct hpmcu_trap_frame *frame,
			const struct hpmcu_mem_ops *mem,
			struct hpmcu_reservation *res);

#ifdef __cplusplus
}
#endif

#endif /* HPMCU_TRAP_DISPATCH_H */
