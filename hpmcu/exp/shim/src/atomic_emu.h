/* SPDX-License-Identifier: MIT */
/*
 * Pure, host-testable RV32A instruction emulation for the HPMCU trap shim.
 *
 * hpmcu_atomic_exec() has no target dependencies: registers are a plain
 * uint32_t[32], memory and the LR/SC reservation are explicit arguments.
 * The same object is compiled for the RV32IM HPMCU and for the x86_64 host
 * unit tests.
 */
#ifndef HPMCU_ATOMIC_EMU_H
#define HPMCU_ATOMIC_EMU_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Return codes of hpmcu_atomic_exec(). */
#define HPMCU_A_EMULATED    0u /* valid RV32A insn executed; mepc += 4 by caller */
#define HPMCU_A_NOT_ATOMIC  1u /* not a valid RV32A .W insn: forward original trap */
#define HPMCU_A_MISALIGNED  2u /* valid RV32A insn, misaligned EA: forward as mcause=4 (LR) / 6 (SC, AMO) */

/* RV32A major opcode and funct3. */
#define HPMCU_OPCODE_AMO    0x2fu
#define HPMCU_FUNCT3_AMO_W  0x2u
#define HPMCU_MCAUSE_LOAD_MISALIGNED       4u /* misaligned LR.W (a load) */
#define HPMCU_MCAUSE_STORE_AMO_MISALIGNED  6u /* misaligned SC.W / AMO*.W */

/* funct5 field (insn[31:27]) values. */
#define HPMCU_F5_AMOADD   0x00u
#define HPMCU_F5_AMOSWAP  0x01u
#define HPMCU_F5_LR       0x02u
#define HPMCU_F5_SC       0x03u
#define HPMCU_F5_AMOXOR   0x04u
#define HPMCU_F5_AMOOR    0x08u
#define HPMCU_F5_AMOAND   0x0cu
#define HPMCU_F5_AMOMIN   0x10u
#define HPMCU_F5_AMOMAX   0x14u
#define HPMCU_F5_AMOMINU  0x18u
#define HPMCU_F5_AMOMAXU  0x1cu

/*
 * Single-hart LR/SC reservation.
 *   valid != 0  <=>  an LR.W is outstanding at word address 'addr'.
 * Conservative but architecturally permitted: the reservation is cleared by
 * SC.W (success or failure), by every AMO, by every forwarded trap (including
 * interrupts), and by a misaligned RV32A access.  Only LR.W sets it.
 */
struct hpmcu_reservation {
	uint32_t addr;  /* word address registered by LR.W */
	uint32_t valid; /* 1 = reservation outstanding, 0 = none */
};

typedef uint32_t (*hpmcu_read32_fn)(void *ctx, uint32_t addr);
typedef void (*hpmcu_write32_fn)(void *ctx, uint32_t addr, uint32_t value);

struct hpmcu_mem_ops {
	hpmcu_read32_fn read32;   /* aligned 32-bit load; target: normal RAM word */
	hpmcu_write32_fn write32; /* aligned 32-bit store */
	void *ctx;                /* opaque, passed back unchanged */
};

/*
 * Execute one trapped instruction word if it is RV32A.
 *
 * insn       the 32-bit instruction at mepc (host: the raw encoding)
 * regs       x0..x31; regs[0] is never written; all other entries except the
 *            destination register(s) are left untouched
 * mem        memory accessors (LR: 1 read; SC: 1 write on success, no access
 *            on failure; AMO: 1 read + 1 write)
 * res        reservation state updated as described above
 * trap_cause optional out; set to mcause on HPMCU_A_MISALIGNED (4 for the
 *            load LR.W, 6 for SC.W/AMO*.W), else 0
 * trap_tval  optional out; set to the faulting address on HPMCU_A_MISALIGNED
 *
 * .aq/.rl bits are accepted and validated as part of the encoding, but need
 * no extra work here: the HPMCU is single-hart and the trap handler runs with
 * MIE=0, so the emulated read-modify-write is atomic and strongly ordered.
 * LR.W with rs2 != 0 is a reserved encoding and is reported as NOT_ATOMIC so
 * the original illegal-instruction trap is forwarded to Linux.
 */
uint32_t hpmcu_atomic_exec(uint32_t insn, uint32_t regs[32],
			   const struct hpmcu_mem_ops *mem,
			   struct hpmcu_reservation *res,
			   uint32_t *trap_cause, uint32_t *trap_tval);

#ifdef __cplusplus
}
#endif

#endif /* HPMCU_ATOMIC_EMU_H */
