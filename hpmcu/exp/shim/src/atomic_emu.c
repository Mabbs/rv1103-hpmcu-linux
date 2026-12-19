/* SPDX-License-Identifier: MIT */
/*
 * RV32A (A extension, .W only) instruction emulation.
 *
 * Targets: Syntacore SCR1-class RV32IMC HPMCU (rv32im_zicsr, no A) and the
 * x86_64 host unit-test build.  No libc, no 64-bit arithmetic, no division,
 * no switch tables: small enough to run from SRAM inside an M-mode trap.
 */
#include "atomic_emu.h"

/* Register numbers in the RISC-V encoding. */
#define RS1(insn) (((insn) >> 15) & 0x1fu)
#define RS2(insn) (((insn) >> 20) & 0x1fu)
#define RD(insn)  (((insn) >> 7) & 0x1fu)

static uint32_t amo_apply(uint32_t funct5, uint32_t old, uint32_t src)
{
	switch (funct5) {
	case HPMCU_F5_AMOADD:  return old + src;
	case HPMCU_F5_AMOSWAP: return src;
	case HPMCU_F5_AMOXOR:  return old ^ src;
	case HPMCU_F5_AMOAND:  return old & src;
	case HPMCU_F5_AMOOR:   return old | src;
	case HPMCU_F5_AMOMIN:
		return ((int32_t)old < (int32_t)src) ? old : src;
	case HPMCU_F5_AMOMAX:
		return ((int32_t)old > (int32_t)src) ? old : src;
	case HPMCU_F5_AMOMINU:
		return (old < src) ? old : src;
	case HPMCU_F5_AMOMAXU:
		return (old > src) ? old : src;
	default:
		return old; /* unreachable: caller validates funct5 first */
	}
}

static int is_amo_funct5(uint32_t funct5)
{
	switch (funct5) {
	case HPMCU_F5_AMOADD:
	case HPMCU_F5_AMOSWAP:
	case HPMCU_F5_AMOXOR:
	case HPMCU_F5_AMOAND:
	case HPMCU_F5_AMOOR:
	case HPMCU_F5_AMOMIN:
	case HPMCU_F5_AMOMAX:
	case HPMCU_F5_AMOMINU:
	case HPMCU_F5_AMOMAXU:
		return 1;
	default:
		return 0;
	}
}

static void clear_reservation(struct hpmcu_reservation *res)
{
	res->addr = 0u;
	res->valid = 0u;
}

uint32_t hpmcu_atomic_exec(uint32_t insn, uint32_t regs[32],
			   const struct hpmcu_mem_ops *mem,
			   struct hpmcu_reservation *res,
			   uint32_t *trap_cause, uint32_t *trap_tval)
{
	uint32_t opcode = insn & 0x7fu;
	uint32_t funct3 = (insn >> 12) & 0x7u;
	uint32_t funct5 = (insn >> 27) & 0x1fu;
	uint32_t rs1, rs2, rd, addr, old, src;

	if (trap_cause)
		*trap_cause = 0u;
	if (trap_tval)
		*trap_tval = 0u;

	/* Only AMO*.W / LR.W / SC.W: opcode 0101111, funct3 010. */
	if (opcode != HPMCU_OPCODE_AMO || funct3 != HPMCU_FUNCT3_AMO_W)
		return HPMCU_A_NOT_ATOMIC;

	rs1 = RS1(insn);
	rs2 = RS2(insn);
	rd = RD(insn);

	if (funct5 == HPMCU_F5_LR) {
		/* LR.W requires rs2 == x0; rs2 != 0 is a reserved encoding. */
		if (rs2 != 0u)
			return HPMCU_A_NOT_ATOMIC;
		addr = regs[rs1];
		if (addr & 3u) {
			clear_reservation(res);
			if (trap_cause)
				*trap_cause = HPMCU_MCAUSE_LOAD_MISALIGNED;
			if (trap_tval)
				*trap_tval = addr;
			return HPMCU_A_MISALIGNED;
		}
		old = mem->read32(mem->ctx, addr);
		if (rd != 0u)
			regs[rd] = old;
		res->addr = addr;
		res->valid = 1u;
		return HPMCU_A_EMULATED;
	}

	if (funct5 == HPMCU_F5_SC) {
		/* Read both operands before rd is written (rd may alias rs1/rs2). */
		addr = regs[rs1];
		src = regs[rs2];
		if (addr & 3u) {
			clear_reservation(res);
			if (trap_cause)
				*trap_cause = HPMCU_MCAUSE_STORE_AMO_MISALIGNED;
			if (trap_tval)
				*trap_tval = addr;
			return HPMCU_A_MISALIGNED;
		}
		if (res->valid && res->addr == addr) {
			/* Success: store, report 0.  rd == x0 is legal and
			 * still performs the store. */
			mem->write32(mem->ctx, addr, src);
			if (rd != 0u)
				regs[rd] = 0u;
		} else {
			/* Failure: no memory access at all, report 1. */
			if (rd != 0u)
				regs[rd] = 1u;
		}
		/* The reservation is always consumed, success or failure. */
		clear_reservation(res);
		return HPMCU_A_EMULATED;
	}

	if (!is_amo_funct5(funct5))
		return HPMCU_A_NOT_ATOMIC;

	/* AMO: capture address and source before any register write. */
	addr = regs[rs1];
	src = regs[rs2];
	if (addr & 3u) {
		clear_reservation(res);
		if (trap_cause)
			*trap_cause = HPMCU_MCAUSE_STORE_AMO_MISALIGNED;
		if (trap_tval)
			*trap_tval = addr;
		return HPMCU_A_MISALIGNED;
	}
	old = mem->read32(mem->ctx, addr);
	src = amo_apply(funct5, old, src);
	mem->write32(mem->ctx, addr, src);
	if (rd != 0u)
		regs[rd] = old;
	/* Conservative: any AMO invalidates an outstanding LR reservation. */
	clear_reservation(res);
	return HPMCU_A_EMULATED;
}
