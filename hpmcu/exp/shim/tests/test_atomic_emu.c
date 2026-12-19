/* SPDX-License-Identifier: MIT */
/*
 * Host (x86_64) unit tests for the HPMCU RV32A trap shim's pure C core:
 *   - src/atomic_emu.c    instruction-level LR.W / SC.W / AMO*.W semantics
 *   - src/trap_dispatch.c trap-level dispatch, mepc handling, forwarding,
 *                         misaligned-AMO translation, reservation clearing
 *
 * The exact same atomic_emu.c / trap_dispatch.c objects are compiled for
 * rv32im_zicsr into build/shim.elf; this harness only supplies a simulated
 * RAM with read/write callbacks (and counts every access).
 *
 * Memory model: 1024 words at addresses 0x000..0xFFC, little-endian words,
 * aligned access only.  Code under test lives at CODE=0x200, data at 0x100.
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "atomic_emu.h"
#include "trap_dispatch.h"

#define RAM_WORDS 1024u
#define RAM_BYTES (RAM_WORDS * 4u)
#define CODE_ADDR 0x200u
#define DATA_ADDR 0x100u
#define DATA_ADDR2 0x180u

static uint32_t ram[RAM_WORDS];
static uint32_t g_reads, g_writes, g_last_waddr, g_last_wval;
static int g_checks, g_fail;

#define CHECK(cond)                                                            \
	do {                                                                   \
		g_checks++;                                                    \
		if (!(cond)) {                                                 \
			g_fail++;                                              \
			fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, \
				#cond);                                        \
		}                                                              \
	} while (0)

#define CHECK_EQ(got, want)                                                    \
	do {                                                                   \
		uint32_t g_ = (uint32_t)(got), w_ = (uint32_t)(want);          \
		g_checks++;                                                    \
		if (g_ != w_) {                                                \
			g_fail++;                                              \
			fprintf(stderr,                                        \
				"FAIL %s:%d: %s = 0x%08x, want 0x%08x\n",      \
				__FILE__, __LINE__, #got, g_, w_);             \
		}                                                              \
	} while (0)

static void die(const char *why, uint32_t addr)
{
	fprintf(stderr, "FATAL: %s at 0x%08x\n", why, addr);
	exit(2);
}

static uint32_t sim_read(void *ctx, uint32_t addr)
{
	(void)ctx;
	if ((addr & 3u) || addr >= RAM_BYTES)
		die("sim_read: bad address", addr);
	g_reads++;
	return ram[addr >> 2];
}

static void sim_write(void *ctx, uint32_t addr, uint32_t val)
{
	(void)ctx;
	if ((addr & 3u) || addr >= RAM_BYTES)
		die("sim_write: bad address", addr);
	g_writes++;
	g_last_waddr = addr;
	g_last_wval = val;
	ram[addr >> 2] = val;
}

static const struct hpmcu_mem_ops sim_ops = { sim_read, sim_write, NULL };

static void sim_reset(void)
{
	memset(ram, 0, sizeof(ram));
	g_reads = g_writes = 0;
	g_last_waddr = g_last_wval = 0;
}

/* RV32A encoder: opcode 0101111, funct3 010. */
static uint32_t enc_a(uint32_t funct5, uint32_t aq, uint32_t rl, uint32_t rs2,
		      uint32_t rs1, uint32_t rd)
{
	return (funct5 << 27) | ((aq & 1u) << 26) | ((rl & 1u) << 25) |
	       ((rs2 & 31u) << 20) | ((rs1 & 31u) << 15) | (0x2u << 12) |
	       ((rd & 31u) << 7) | 0x2fu;
}

static uint32_t enc_lr(uint32_t aq, uint32_t rl, uint32_t rs2, uint32_t rs1,
		       uint32_t rd)
{
	return enc_a(HPMCU_F5_LR, aq, rl, rs2, rs1, rd);
}

static uint32_t enc_sc(uint32_t aq, uint32_t rl, uint32_t rs2, uint32_t rs1,
		       uint32_t rd)
{
	return enc_a(HPMCU_F5_SC, aq, rl, rs2, rs1, rd);
}

static uint32_t enc_amo(uint32_t funct5, uint32_t aq, uint32_t rl, uint32_t rs2,
			uint32_t rs1, uint32_t rd)
{
	return enc_a(funct5, aq, rl, rs2, rs1, rd);
}

/* Register numbers used by name. */
enum {
	X_RA = 1, X_SP = 2, X_GP = 3, X_TP = 4, X_T0 = 5, X_T1 = 6, X_T2 = 7,
	X_S0 = 8, X_S1 = 9, X_A0 = 10, X_A1 = 11, X_A2 = 12, X_A3 = 13,
	X_A4 = 14, X_A5 = 15, X_A6 = 16, X_A7 = 17, X_S2 = 18,
	X_T3 = 28, X_T4 = 29, X_T5 = 30, X_T6 = 31
};

static const uint32_t amo_funct5s[9] = {
	HPMCU_F5_AMOADD, HPMCU_F5_AMOSWAP, HPMCU_F5_AMOXOR,
	HPMCU_F5_AMOAND, HPMCU_F5_AMOOR,  HPMCU_F5_AMOMIN,
	HPMCU_F5_AMOMAX, HPMCU_F5_AMOMINU, HPMCU_F5_AMOMAXU
};

static const char *amo_names[9] = { "amoadd.w", "amoswap.w", "amoxor.w",
				    "amoand.w", "amoor.w",   "amomin.w",
				    "amomax.w", "amominu.w", "amomaxu.w" };

static uint32_t ref_amo(uint32_t funct5, uint32_t old, uint32_t src)
{
	switch (funct5) {
	case HPMCU_F5_AMOADD:  return old + src;
	case HPMCU_F5_AMOSWAP: return src;
	case HPMCU_F5_AMOXOR:  return old ^ src;
	case HPMCU_F5_AMOAND:  return old & src;
	case HPMCU_F5_AMOOR:   return old | src;
	case HPMCU_F5_AMOMIN:  return (int32_t)old < (int32_t)src ? old : src;
	case HPMCU_F5_AMOMAX:  return (int32_t)old > (int32_t)src ? old : src;
	case HPMCU_F5_AMOMINU: return old < src ? old : src;
	case HPMCU_F5_AMOMAXU: return old > src ? old : src;
	default:               return 0xdeadbeefu; /* invalid funct5 */
	}
}

static void fill_regs(uint32_t regs[32], uint32_t seed)
{
	uint32_t i;
	regs[0] = 0u;
	for (i = 1; i < 32; i++)
		regs[i] = 0x5a000000u ^ (seed * 0x00010101u) ^ (i * 0x00010004u);
}

/* Check that only regs[rd] (when rd != 0) differs from the snapshot. */
static void check_only_rd_changed(const uint32_t *before, const uint32_t *after,
				  uint32_t rd, const char *what)
{
	uint32_t i;
	for (i = 0; i < 32; i++) {
		if (i == 0) {
			if (after[0] != 0u) {
				g_fail++;
				fprintf(stderr, "FAIL %s: x0 changed to 0x%08x\n",
					what, after[0]);
			}
		} else if (i == rd) {
			/* may have changed */
		} else if (after[i] != before[i]) {
			g_fail++;
			fprintf(stderr,
				"FAIL %s: x%u clobbered 0x%08x -> 0x%08x\n",
				what, i, before[i], after[i]);
		}
		g_checks++;
	}
}

static const uint32_t amo_pairs[][2] = {
	{ 0x00000000u, 0x00000000u }, { 0x00000001u, 0x00000002u },
	{ 0xffffffffu, 0x00000001u }, { 0x00000001u, 0xffffffffu },
	{ 0x80000000u, 0x7fffffffu }, { 0x7fffffffu, 0x80000000u },
	{ 0x80000000u, 0xffffffffu }, { 0xffffffffu, 0x80000000u },
	{ 0x80000000u, 0x80000000u }, { 0x7fffffffu, 0x7fffffffu },
	{ 0x12345678u, 0x9abcdef0u }, { 0x9abcdef0u, 0x12345678u },
	{ 0xffffffffu, 0xffffffffu }, { 0x00000000u, 0xffffffffu },
	{ 0xffffffffu, 0x00000000u }, { 0x00000001u, 0x00000001u },
};
#define N_PAIRS (sizeof(amo_pairs) / sizeof(amo_pairs[0]))

/* ====================================================================== */
/* 1. Instruction-level AMO tests (hpmcu_atomic_exec directly)            */
/* ====================================================================== */
static void test_amo_all(void)
{
	size_t fi, pi;
	uint32_t aqrl;

	for (fi = 0; fi < 9; fi++) {
		for (aqrl = 0; aqrl < 4; aqrl++) {
			for (pi = 0; pi < N_PAIRS; pi++) {
				uint32_t regs[32], before[32];
				uint32_t old = amo_pairs[pi][0];
				uint32_t src = amo_pairs[pi][1];
				uint32_t newv = ref_amo(amo_funct5s[fi], old, src);
				uint32_t insn = enc_amo(amo_funct5s[fi], aqrl >> 1,
							aqrl & 1u, X_A2, X_A1, X_A0);
				uint32_t status, cause = 0x1111, tval = 0x2222;
				struct hpmcu_reservation res;
				char what[64];

				sim_reset();
				ram[DATA_ADDR >> 2] = old;
				fill_regs(regs, (uint32_t)(fi * 7 + pi + aqrl));
				regs[X_A1] = DATA_ADDR;
				regs[X_A2] = src;
				memcpy(before, regs, sizeof(regs));
				res.addr = 0x12345678u;
				res.valid = 1u; /* an AMO must clear any reservation */

				status = hpmcu_atomic_exec(insn, regs, &sim_ops,
							   &res, &cause, &tval);
				snprintf(what, sizeof(what), "%s aq=%u rl=%u pair=%zu",
					 amo_names[fi], aqrl >> 1, aqrl & 1u, pi);
				CHECK_EQ(status, HPMCU_A_EMULATED);
				CHECK_EQ(cause, 0u);
				CHECK_EQ(tval, 0u);
				CHECK_EQ(regs[X_A0], old);
				CHECK_EQ(ram[DATA_ADDR >> 2], newv);
				CHECK_EQ(g_reads, 1u);
				CHECK_EQ(g_writes, 1u);
				CHECK_EQ(g_last_waddr, DATA_ADDR);
				CHECK_EQ(g_last_wval, newv);
				CHECK_EQ(res.valid, 0u);
				check_only_rd_changed(before, regs, X_A0, what);
			}
		}
	}
}

static void test_amo_operand_aliasing(void)
{
	size_t fi;
	uint32_t aqrl;
	uint32_t vals[][2] = { { 0x80000000u, 0x7fffffffu },
			       { 0xffffffffu, 0x00000001u },
			       { 0x0f0f0f0fu, 0x00ff00ffu } };
	size_t vi;

	for (fi = 0; fi < 9; fi++) {
		for (aqrl = 0; aqrl < 4; aqrl++) {
			for (vi = 0; vi < sizeof(vals) / sizeof(vals[0]); vi++) {
				uint32_t old = vals[vi][0], src = vals[vi][1];
				uint32_t newv = ref_amo(amo_funct5s[fi], old, src);
				uint32_t aq = aqrl >> 1, rl = aqrl & 1u;
				uint32_t regs[32], before[32];
				struct hpmcu_reservation res = { 0u, 0u };

				/* rd == x0: memory updated, no GPR written. */
				sim_reset();
				ram[DATA_ADDR >> 2] = old;
				fill_regs(regs, 1);
				regs[X_A1] = DATA_ADDR;
				regs[X_A2] = src;
				memcpy(before, regs, sizeof(regs));
				CHECK_EQ(hpmcu_atomic_exec(
						 enc_amo(amo_funct5s[fi], aq, rl, X_A2, X_A1, 0),
						 regs, &sim_ops, &res, NULL, NULL),
					 HPMCU_A_EMULATED);
				CHECK_EQ(ram[DATA_ADDR >> 2], newv);
				CHECK_EQ(g_writes, 1u);
				check_only_rd_changed(before, regs, 0, "amo rd=x0");

				/* rd == rs1: EA must be captured before rd write. */
				sim_reset();
				ram[DATA_ADDR >> 2] = old;
				fill_regs(regs, 2);
				regs[X_A1] = DATA_ADDR;
				regs[X_A2] = src;
				memcpy(before, regs, sizeof(regs));
				CHECK_EQ(hpmcu_atomic_exec(
						 enc_amo(amo_funct5s[fi], aq, rl, X_A2, X_A1, X_A1),
						 regs, &sim_ops, &res, NULL, NULL),
					 HPMCU_A_EMULATED);
				CHECK_EQ(ram[DATA_ADDR >> 2], newv);
				CHECK_EQ(regs[X_A1], old);
				CHECK_EQ(g_writes, 1u);
				check_only_rd_changed(before, regs, X_A1, "amo rd=rs1");

				/* rd == rs2: source must be captured before rd write. */
				sim_reset();
				ram[DATA_ADDR >> 2] = old;
				fill_regs(regs, 3);
				regs[X_A1] = DATA_ADDR;
				regs[X_A2] = src;
				memcpy(before, regs, sizeof(regs));
				CHECK_EQ(hpmcu_atomic_exec(
						 enc_amo(amo_funct5s[fi], aq, rl, X_A2, X_A1, X_A2),
						 regs, &sim_ops, &res, NULL, NULL),
					 HPMCU_A_EMULATED);
				CHECK_EQ(ram[DATA_ADDR >> 2], newv);
				CHECK_EQ(regs[X_A2], old);
				CHECK_EQ(g_writes, 1u);
				check_only_rd_changed(before, regs, X_A2, "amo rd=rs2");

				/* rs1 == rs2: EA is also the source operand. */
				sim_reset();
				ram[DATA_ADDR >> 2] = old;
				fill_regs(regs, 4);
				regs[X_A1] = DATA_ADDR;
				memcpy(before, regs, sizeof(regs));
				CHECK_EQ(hpmcu_atomic_exec(
						 enc_amo(amo_funct5s[fi], aq, rl, X_A1, X_A1, X_A0),
						 regs, &sim_ops, &res, NULL, NULL),
					 HPMCU_A_EMULATED);
				CHECK_EQ(ram[DATA_ADDR >> 2],
					 ref_amo(amo_funct5s[fi], old, DATA_ADDR));
				CHECK_EQ(regs[X_A0], old);
				check_only_rd_changed(before, regs, X_A0, "amo rs1=rs2");

				/* rs2 == x0: source value 0. */
				sim_reset();
				ram[DATA_ADDR >> 2] = old;
				fill_regs(regs, 5);
				regs[X_A1] = DATA_ADDR;
				memcpy(before, regs, sizeof(regs));
				CHECK_EQ(hpmcu_atomic_exec(
						 enc_amo(amo_funct5s[fi], aq, rl, 0, X_A1, X_A0),
						 regs, &sim_ops, &res, NULL, NULL),
					 HPMCU_A_EMULATED);
				CHECK_EQ(ram[DATA_ADDR >> 2], ref_amo(amo_funct5s[fi], old, 0u));
				CHECK_EQ(regs[X_A0], old);
				check_only_rd_changed(before, regs, X_A0, "amo rs2=x0");

				/* rs1 == x0: address 0 is a valid RAM word on the HPMCU. */
				sim_reset();
				ram[0] = old;
				fill_regs(regs, 6);
				regs[X_A2] = src;
				memcpy(before, regs, sizeof(regs));
				CHECK_EQ(hpmcu_atomic_exec(
						 enc_amo(amo_funct5s[fi], aq, rl, X_A2, 0, X_A0),
						 regs, &sim_ops, &res, NULL, NULL),
					 HPMCU_A_EMULATED);
				CHECK_EQ(ram[0], newv);
				CHECK_EQ(regs[X_A0], old);
				CHECK_EQ(g_writes, 1u);
				CHECK_EQ(g_last_waddr, 0u);
				check_only_rd_changed(before, regs, X_A0, "amo rs1=x0");

				/* rd == x0, rs2 == x0 together. */
				sim_reset();
				ram[DATA_ADDR >> 2] = old;
				fill_regs(regs, 7);
				regs[X_A1] = DATA_ADDR;
				memcpy(before, regs, sizeof(regs));
				CHECK_EQ(hpmcu_atomic_exec(
						 enc_amo(amo_funct5s[fi], aq, rl, 0, X_A1, 0),
						 regs, &sim_ops, &res, NULL, NULL),
					 HPMCU_A_EMULATED);
				CHECK_EQ(ram[DATA_ADDR >> 2], ref_amo(amo_funct5s[fi], old, 0u));
				check_only_rd_changed(before, regs, 0, "amo rd=x0 rs2=x0");
			}
		}
	}
}

/* ====================================================================== */
/* 2. LR.W / SC.W at instruction level                                    */
/* ====================================================================== */
static void test_lr(void)
{
	uint32_t aqrl, rd;
	uint32_t rds[] = { X_A0, 0, X_A1, X_S0 };

	for (aqrl = 0; aqrl < 4; aqrl++) {
		for (rd = 0; rd < sizeof(rds) / sizeof(rds[0]); rd++) {
			uint32_t regs[32], before[32], target = rds[rd];
			struct hpmcu_reservation res = { 0xdeadbeefu, 1u };
			uint32_t val = 0xcafebabeu ^ aqrl;

			sim_reset();
			ram[DATA_ADDR >> 2] = val;
			fill_regs(regs, 10 + aqrl);
			regs[X_A1] = DATA_ADDR;
			memcpy(before, regs, sizeof(regs));

			CHECK_EQ(hpmcu_atomic_exec(
					 enc_lr(aqrl >> 1, aqrl & 1u, 0, X_A1, target),
					 regs, &sim_ops, &res, NULL, NULL),
				 HPMCU_A_EMULATED);
			CHECK_EQ(g_reads, 1u);
			CHECK_EQ(g_writes, 0u);
			CHECK_EQ(res.valid, 1u);
			CHECK_EQ(res.addr, DATA_ADDR);
			if (target != 0)
				CHECK_EQ(regs[target], val);
			check_only_rd_changed(before, regs, target, "lr.w");
		}
	}

	/* LR.W with rs2 != 0 is a reserved encoding -> not emulated. */
	for (aqrl = 0; aqrl < 4; aqrl++) {
		uint32_t regs[32], before[32];
		struct hpmcu_reservation res = { 0x11111111u, 1u };
		sim_reset();
		fill_regs(regs, 11);
		regs[X_A1] = DATA_ADDR;
		memcpy(before, regs, sizeof(regs));
		CHECK_EQ(hpmcu_atomic_exec(
				 enc_lr(aqrl >> 1, aqrl & 1u, 1, X_A1, X_A0),
				 regs, &sim_ops, &res, NULL, NULL),
			 HPMCU_A_NOT_ATOMIC);
		CHECK_EQ(hpmcu_atomic_exec(
				 enc_lr(aqrl >> 1, aqrl & 1u, 31, X_A1, X_A0),
				 regs, &sim_ops, &res, NULL, NULL),
			 HPMCU_A_NOT_ATOMIC);
		CHECK_EQ(g_reads, 0u);
		CHECK_EQ(g_writes, 0u);
		CHECK_EQ(res.valid, 1u);
		CHECK_EQ(res.addr, 0x11111111u);
		CHECK(memcmp(before, regs, sizeof(regs)) == 0);
	}
}

static void test_sc(void)
{
	uint32_t aqrl;
	uint32_t rds[] = { X_A0, 0, X_A1, X_A2 };
	uint32_t vals[] = { 0x00000000u, 0xdeadbeefu, 0xffffffffu, 0x80000001u };

	for (aqrl = 0; aqrl < 4; aqrl++) {
		size_t di, vi;
		for (di = 0; di < sizeof(rds) / sizeof(rds[0]); di++) {
			for (vi = 0; vi < sizeof(vals) / sizeof(vals[0]); vi++) {
				uint32_t regs[32], before[32], target = rds[di];
				uint32_t val = vals[vi];
				struct hpmcu_reservation res;
				uint32_t insn = enc_sc(aqrl >> 1, aqrl & 1u, X_A2, X_A1, target);

				/* Success: matching valid reservation. */
				sim_reset();
				ram[DATA_ADDR >> 2] = 0x11223344u;
				fill_regs(regs, 20 + aqrl + vi);
				regs[X_A1] = DATA_ADDR;
				regs[X_A2] = val;
				memcpy(before, regs, sizeof(regs));
				res.addr = DATA_ADDR;
				res.valid = 1u;
				CHECK_EQ(hpmcu_atomic_exec(insn, regs, &sim_ops, &res, NULL, NULL),
					 HPMCU_A_EMULATED);
				CHECK_EQ(g_reads, 0u);
				CHECK_EQ(g_writes, 1u);
				CHECK_EQ(g_last_waddr, DATA_ADDR);
				CHECK_EQ(g_last_wval, val);
				CHECK_EQ(ram[DATA_ADDR >> 2], val);
				CHECK_EQ(res.valid, 0u);
				if (target != 0)
					CHECK_EQ(regs[target], 0u);
				check_only_rd_changed(before, regs, target, "sc.w success");

				/* Failure: no reservation. */
				sim_reset();
				ram[DATA_ADDR >> 2] = 0x11223344u;
				fill_regs(regs, 21 + aqrl + vi);
				regs[X_A1] = DATA_ADDR;
				regs[X_A2] = val;
				memcpy(before, regs, sizeof(regs));
				res.addr = 0u;
				res.valid = 0u;
				CHECK_EQ(hpmcu_atomic_exec(insn, regs, &sim_ops, &res, NULL, NULL),
					 HPMCU_A_EMULATED);
				CHECK_EQ(g_reads, 0u);
				CHECK_EQ(g_writes, 0u);
				CHECK_EQ(ram[DATA_ADDR >> 2], 0x11223344u);
				CHECK_EQ(res.valid, 0u);
				if (target != 0)
					CHECK_EQ(regs[target], 1u);
				check_only_rd_changed(before, regs, target, "sc.w fail (no res)");

				/* Failure: reservation at a different address. */
				sim_reset();
				ram[DATA_ADDR >> 2] = 0x11223344u;
				fill_regs(regs, 22 + aqrl + vi);
				regs[X_A1] = DATA_ADDR;
				regs[X_A2] = val;
				memcpy(before, regs, sizeof(regs));
				res.addr = DATA_ADDR2;
				res.valid = 1u;
				CHECK_EQ(hpmcu_atomic_exec(insn, regs, &sim_ops, &res, NULL, NULL),
					 HPMCU_A_EMULATED);
				CHECK_EQ(g_reads, 0u);
				CHECK_EQ(g_writes, 0u);
				CHECK_EQ(ram[DATA_ADDR >> 2], 0x11223344u);
				CHECK_EQ(res.valid, 0u);
				if (target != 0)
					CHECK_EQ(regs[target], 1u);
				check_only_rd_changed(before, regs, target, "sc.w fail (wrong addr)");
			}
		}
	}
}

static void test_reservation_core(void)
{
	uint32_t regs[32];
	struct hpmcu_reservation res = { 0u, 0u };

	/* LR A; SC A succeeds; second SC fails. */
	sim_reset();
	fill_regs(regs, 30);
	regs[X_A1] = DATA_ADDR;
	regs[X_A2] = 0x1234u;
	ram[DATA_ADDR >> 2] = 0xaaaa5555u;
	CHECK_EQ(hpmcu_atomic_exec(enc_lr(0, 0, 0, X_A1, X_A0), regs, &sim_ops, &res, NULL, NULL),
		 HPMCU_A_EMULATED);
	CHECK_EQ(regs[X_A0], 0xaaaa5555u);
	CHECK_EQ(hpmcu_atomic_exec(enc_sc(0, 0, X_A2, X_A1, X_A0), regs, &sim_ops, &res, NULL, NULL),
		 HPMCU_A_EMULATED);
	CHECK_EQ(regs[X_A0], 0u);
	CHECK_EQ(ram[DATA_ADDR >> 2], 0x1234u);
	regs[X_A0] = 0x77777777u;
	CHECK_EQ(hpmcu_atomic_exec(enc_sc(0, 0, X_A2, X_A1, X_A0), regs, &sim_ops, &res, NULL, NULL),
		 HPMCU_A_EMULATED);
	CHECK_EQ(regs[X_A0], 1u);
	CHECK_EQ(ram[DATA_ADDR >> 2], 0x1234u);
	CHECK_EQ(g_writes, 1u);

	/* LR A; LR B replaces reservation; SC A fails and clears it; SC B fails. */
	sim_reset();
	fill_regs(regs, 31);
	ram[DATA_ADDR >> 2] = 0x11111111u;
	ram[DATA_ADDR2 >> 2] = 0x22222222u;
	regs[X_A1] = DATA_ADDR;
	regs[X_A2] = DATA_ADDR2;
	regs[X_A3] = 0x33333333u;
	CHECK_EQ(hpmcu_atomic_exec(enc_lr(0, 0, 0, X_A2, X_A0), regs, &sim_ops, &res, NULL, NULL),
		 HPMCU_A_EMULATED);
	CHECK_EQ(res.addr, DATA_ADDR2);
	CHECK_EQ(hpmcu_atomic_exec(enc_lr(0, 0, 0, X_A1, X_A0), regs, &sim_ops, &res, NULL, NULL),
		 HPMCU_A_EMULATED);
	CHECK_EQ(res.addr, DATA_ADDR);
	CHECK_EQ(hpmcu_atomic_exec(enc_sc(0, 0, X_A3, X_A2, X_A0), regs, &sim_ops, &res, NULL, NULL),
		 HPMCU_A_EMULATED);
	CHECK_EQ(regs[X_A0], 1u);
	CHECK_EQ(ram[DATA_ADDR2 >> 2], 0x22222222u);
	CHECK_EQ(res.valid, 0u);
	CHECK_EQ(hpmcu_atomic_exec(enc_sc(0, 0, X_A3, X_A1, X_A0), regs, &sim_ops, &res, NULL, NULL),
		 HPMCU_A_EMULATED);
	CHECK_EQ(regs[X_A0], 1u);
	CHECK_EQ(ram[DATA_ADDR >> 2], 0x11111111u);
	CHECK_EQ(g_writes, 0u);

	/* LR A; LR B; SC B succeeds with B's address. */
	sim_reset();
	fill_regs(regs, 32);
	ram[DATA_ADDR >> 2] = 0x11111111u;
	ram[DATA_ADDR2 >> 2] = 0x22222222u;
	regs[X_A1] = DATA_ADDR;
	regs[X_A2] = DATA_ADDR2;
	regs[X_A3] = 0x44444444u;
	CHECK_EQ(hpmcu_atomic_exec(enc_lr(0, 0, 0, X_A1, X_A0), regs, &sim_ops, &res, NULL, NULL),
		 HPMCU_A_EMULATED);
	CHECK_EQ(hpmcu_atomic_exec(enc_lr(0, 0, 0, X_A2, X_A0), regs, &sim_ops, &res, NULL, NULL),
		 HPMCU_A_EMULATED);
	CHECK_EQ(hpmcu_atomic_exec(enc_sc(0, 0, X_A3, X_A2, X_A0), regs, &sim_ops, &res, NULL, NULL),
		 HPMCU_A_EMULATED);
	CHECK_EQ(regs[X_A0], 0u);
	CHECK_EQ(ram[DATA_ADDR2 >> 2], 0x44444444u);
	CHECK_EQ(ram[DATA_ADDR >> 2], 0x11111111u);

	/* An AMO clears the reservation (conservative). */
	sim_reset();
	fill_regs(regs, 33);
	ram[DATA_ADDR >> 2] = 5u;
	regs[X_A1] = DATA_ADDR;
	regs[X_A2] = 1u;
	CHECK_EQ(hpmcu_atomic_exec(enc_lr(0, 0, 0, X_A1, X_A0), regs, &sim_ops, &res, NULL, NULL),
		 HPMCU_A_EMULATED);
	CHECK_EQ(res.valid, 1u);
	CHECK_EQ(hpmcu_atomic_exec(enc_amo(HPMCU_F5_AMOADD, 0, 0, X_A2, X_A1, X_A0), regs,
				   &sim_ops, &res, NULL, NULL),
		 HPMCU_A_EMULATED);
	CHECK_EQ(res.valid, 0u);
	regs[X_A2] = 0x99u;
	CHECK_EQ(hpmcu_atomic_exec(enc_sc(0, 0, X_A2, X_A1, X_A0), regs, &sim_ops, &res, NULL, NULL),
		 HPMCU_A_EMULATED);
	CHECK_EQ(regs[X_A0], 1u);
	CHECK_EQ(ram[DATA_ADDR >> 2], 6u);

	/* A misaligned LR clears the reservation and reports cause 6 / addr. */
	sim_reset();
	fill_regs(regs, 34);
	ram[DATA_ADDR >> 2] = 7u;
	regs[X_A1] = DATA_ADDR;
	regs[X_A2] = 8u;
	CHECK_EQ(hpmcu_atomic_exec(enc_lr(0, 0, 0, X_A1, X_A0), regs, &sim_ops, &res, NULL, NULL),
		 HPMCU_A_EMULATED);
	CHECK_EQ(res.valid, 1u);
	regs[X_A1] = DATA_ADDR + 1u;
	{
		uint32_t cause = 0, tval = 0;
		CHECK_EQ(hpmcu_atomic_exec(enc_lr(0, 0, 0, X_A1, X_A0), regs, &sim_ops, &res,
					   &cause, &tval),
			 HPMCU_A_MISALIGNED);
		CHECK_EQ(cause, 4u); /* LR.W is a load: load-address-misaligned */
		CHECK_EQ(tval, DATA_ADDR + 1u);
	}
	CHECK_EQ(res.valid, 0u);
	regs[X_A1] = DATA_ADDR;
	CHECK_EQ(hpmcu_atomic_exec(enc_sc(0, 0, X_A2, X_A1, X_A0), regs, &sim_ops, &res, NULL, NULL),
		 HPMCU_A_EMULATED);
	CHECK_EQ(regs[X_A0], 1u);
	CHECK_EQ(ram[DATA_ADDR >> 2], 7u);
}

/* ====================================================================== */
/* 3. Invalid encodings: must be NOT_ATOMIC, no memory access, no state   */
/* ====================================================================== */
static void test_invalid_encodings_core(void)
{
	uint32_t regs[32], before[32];
	uint32_t f3, funct5;
	uint32_t valid_f5s[] = { 0x00, 0x01, 0x02, 0x03, 0x04, 0x08, 0x0c, 0x10, 0x14, 0x18, 0x1c };

	sim_reset();
	fill_regs(regs, 40);
	regs[X_A1] = DATA_ADDR;
	regs[X_A2] = DATA_ADDR2;
	ram[DATA_ADDR >> 2] = 0x12345678u;
	ram[CODE_ADDR >> 2] = enc_amo(HPMCU_F5_AMOADD, 1, 1, X_A2, X_A1, X_A0);

	/* opcode 0101111 but wrong funct3 (including .D/.B forms). */
	for (f3 = 0; f3 < 8; f3++) {
		uint32_t insn;
		struct hpmcu_reservation res = { 0x55u, 1u };
		if (f3 == 2)
			continue;
		memcpy(before, regs, sizeof(regs));
		insn = (HPMCU_F5_AMOADD << 27) | (X_A2 << 20) | (X_A1 << 15) | (f3 << 12) |
		       (X_A0 << 7) | 0x2fu;
		CHECK_EQ(hpmcu_atomic_exec(insn, regs, &sim_ops, &res, NULL, NULL), HPMCU_A_NOT_ATOMIC);
		CHECK(memcmp(before, regs, sizeof(regs)) == 0);
		CHECK_EQ(res.valid, 1u);
		CHECK_EQ(g_reads, 0u);
		CHECK_EQ(g_writes, 0u);
	}

	/* Right opcode/funct3, every invalid funct5. */
	for (funct5 = 0; funct5 < 32; funct5++) {
		uint32_t insn, i;
		int valid = 0;
		struct hpmcu_reservation res = { 0x66u, 1u };
		for (i = 0; i < sizeof(valid_f5s) / sizeof(valid_f5s[0]); i++)
			if (funct5 == valid_f5s[i])
				valid = 1;
		if (valid)
			continue;
		memcpy(before, regs, sizeof(regs));
		insn = enc_a(funct5, 1, 1, X_A2, X_A1, X_A0);
		CHECK_EQ(hpmcu_atomic_exec(insn, regs, &sim_ops, &res, NULL, NULL), HPMCU_A_NOT_ATOMIC);
		CHECK(memcmp(before, regs, sizeof(regs)) == 0);
		CHECK_EQ(res.valid, 1u);
		CHECK_EQ(g_reads, 0u);
		CHECK_EQ(g_writes, 0u);
	}

	/* Wrong opcode with AMO-looking low bits. */
	{
		uint32_t opcodes[] = { 0x00u, 0x0fu, 0x13u, 0x33u, 0x3bu, 0x2eu, 0x2du, 0x7fu };
		size_t i;
		for (i = 0; i < sizeof(opcodes) / sizeof(opcodes[0]); i++) {
			uint32_t insn = (ram[CODE_ADDR >> 2] & ~0x7fu) | opcodes[i];
			struct hpmcu_reservation res = { 0x77u, 1u };
			memcpy(before, regs, sizeof(regs));
			CHECK_EQ(hpmcu_atomic_exec(insn, regs, &sim_ops, &res, NULL, NULL),
				 HPMCU_A_NOT_ATOMIC);
			CHECK(memcmp(before, regs, sizeof(regs)) == 0);
			CHECK_EQ(res.valid, 1u);
			CHECK_EQ(g_reads, 0u);
			CHECK_EQ(g_writes, 0u);
		}
	}
}

/* ====================================================================== */
/* 4. Misaligned EA at instruction level (all A instructions)             */
/* ====================================================================== */
static void test_misaligned_core(void)
{
	size_t fi;
	uint32_t aqrl;
	uint32_t bad_offsets[] = { 1u, 2u, 3u, 0x101u, 0x102u, 0x103u };
	size_t oi;

	for (fi = 0; fi <= 9; fi++) {
		uint32_t funct5 = (fi == 9) ? HPMCU_F5_SC : amo_funct5s[fi];
		for (aqrl = 0; aqrl < 4; aqrl++) {
			for (oi = 0; oi < sizeof(bad_offsets) / sizeof(bad_offsets[0]); oi++) {
				uint32_t regs[32], before[32];
				struct hpmcu_reservation res = { DATA_ADDR, 1u };
				uint32_t bad = DATA_ADDR + bad_offsets[oi];
				uint32_t cause = 0xaaaa, tval = 0xbbbb;

				sim_reset();
				ram[DATA_ADDR >> 2] = 0x01020304u;
				ram[DATA_ADDR2 >> 2] = 0x05060708u;
				fill_regs(regs, 50 + (uint32_t)fi);
				regs[X_A1] = bad;
				regs[X_A2] = 0x99887766u;
				memcpy(before, regs, sizeof(regs));
				CHECK_EQ(hpmcu_atomic_exec(
						 enc_a(funct5, aqrl >> 1, aqrl & 1u, X_A2, X_A1, X_A0),
						 regs, &sim_ops, &res, &cause, &tval),
					 HPMCU_A_MISALIGNED);
				CHECK_EQ(cause, 6u);
				CHECK_EQ(tval, bad);
				CHECK_EQ(res.valid, 0u);
				CHECK_EQ(g_reads, 0u);
				CHECK_EQ(g_writes, 0u);
				CHECK(memcmp(before, regs, sizeof(regs)) == 0);
				CHECK_EQ(ram[DATA_ADDR >> 2], 0x01020304u);
				CHECK_EQ(ram[DATA_ADDR2 >> 2], 0x05060708u);
			}
		}
	}
	/* LR.W with rs2=0 is included as fi==0 above; AMOs are fi 1..9?  No:
	 * fi maps 0..8 -> AMO funct5s, fi==9 -> SC; LR is tested here too. */
	{
		uint32_t regs[32], before[32];
		struct hpmcu_reservation res = { DATA_ADDR, 1u };
		uint32_t cause = 0, tval = 0;
		sim_reset();
		fill_regs(regs, 59);
		regs[X_A1] = DATA_ADDR + 2u;
		memcpy(before, regs, sizeof(regs));
		CHECK_EQ(hpmcu_atomic_exec(enc_lr(1, 1, 0, X_A1, X_A0), regs, &sim_ops, &res,
					   &cause, &tval),
			 HPMCU_A_MISALIGNED);
		CHECK_EQ(cause, 4u); /* LR.W is a load */
		CHECK_EQ(tval, DATA_ADDR + 2u);
		CHECK_EQ(res.valid, 0u);
		CHECK_EQ(g_reads, 0u);
		CHECK_EQ(g_writes, 0u);
		CHECK(memcmp(before, regs, sizeof(regs)) == 0);
	}
}

/* ====================================================================== */
/* 5. Differential randomized AMO test vs a tiny reference model          */
/* ====================================================================== */
static uint32_t lcg_state = 0x31415926u;
static uint32_t lcg(void)
{
	lcg_state = lcg_state * 1664525u + 1013904223u;
	return lcg_state;
}

static void test_random_amo(void)
{
	int iter;
	const uint32_t candidates[] = { X_A0, X_A1, X_A2, X_A3, X_A4, X_T0, X_T1, X_T2, X_S0, 0 };

	for (iter = 0; iter < 20000; iter++) {
		uint32_t regs[32], expect[32], before[32];
		uint32_t fi = lcg() % 9u;
		uint32_t aqrl = lcg() & 3u;
		uint32_t rs1 = candidates[lcg() % (sizeof(candidates) / sizeof(candidates[0]))];
		uint32_t rs2 = candidates[lcg() % (sizeof(candidates) / sizeof(candidates[0]))];
		uint32_t rd = lcg() % 32u;
		uint32_t old = lcg() ^ (lcg() << 16);
		uint32_t addr = (lcg() % 64u) * 4u;
		uint32_t insn, status, src, newv;
		struct hpmcu_reservation res = { 0x55555555u, 1u };
		uint32_t i;

		sim_reset();
		fill_regs(regs, lcg());
		/* randomise all regs some more */
		for (i = 1; i < 32; i++)
			regs[i] ^= lcg();
		/* choose address: rs1 register value; if rs1==x0 the EA is 0. */
		if (rs1 == 0u)
			addr = 0u;
		ram[addr >> 2] = old;
		if (rs1 != 0u)
			regs[rs1] = addr;
		/* choose source: value in rs2 (or x0=0, or same reg as rs1). */
		if (rs2 == 0u)
			src = 0u;
		else if (rs2 == rs1)
			src = addr;
		else {
			src = lcg() ^ (lcg() << 13);
			regs[rs2] = src;
		}
		newv = ref_amo(amo_funct5s[fi], old, src);
		memcpy(before, regs, sizeof(regs));
		memcpy(expect, regs, sizeof(expect));
		if (rd != 0u)
			expect[rd] = old;

		insn = enc_amo(amo_funct5s[fi], aqrl >> 1, aqrl & 1u, rs2, rs1, rd);
		status = hpmcu_atomic_exec(insn, regs, &sim_ops, &res, NULL, NULL);
		if (status != HPMCU_A_EMULATED || memcmp(regs, expect, sizeof(regs)) != 0 ||
		    ram[addr >> 2] != newv || g_reads != 1u || g_writes != 1u ||
		    res.valid != 0u || g_last_waddr != addr || g_last_wval != newv) {
			g_fail++;
			fprintf(stderr,
				"FAIL random AMO iter=%d %s aq=%u rl=%u rs1=%u rs2=%u rd=%u "
				"addr=0x%x old=0x%08x src=0x%08x new=0x%08x got_mem=0x%08x\n",
				iter, amo_names[fi], aqrl >> 1, aqrl & 1u, rs1, rs2, rd,
				addr, old, src, newv, ram[addr >> 2]);
			return;
		}
		(void)before;
		g_checks++;
	}
}

/* ====================================================================== */
/* 6. Trap-level dispatch tests                                           */
/* ====================================================================== */
static uint32_t code_word_addr; /* address of the trapped instruction */
static uint32_t entry_pc;       /* value of frame.mepc for current case */

static void frame_init(struct hpmcu_trap_frame *f, uint32_t seed)
{
	uint32_t i;
	memset(f, 0, sizeof(*f));
	f->regs[0] = 0u;
	for (i = 1; i < 32; i++)
		f->regs[i] = 0x6b000000u ^ (seed * 0x01010101u) ^ (i * 0x00010004u);
	f->mepc = entry_pc;
	f->mcause = 2u;
	f->mtval = 0xdeadbeefu;
	f->mstatus = 0x00001880u; /* MPP=M(3), MPIE=1, MIE=0 as on trap entry */
	f->mscratch = 0x13572468u; /* arbitrary interrupted-context value */
}

static void put_code(uint32_t insn)
{
	code_word_addr = entry_pc;
	ram[code_word_addr >> 2] = insn;
}

static void test_dispatch_emulated(void)
{
	size_t fi;
	uint32_t aqrl;

	entry_pc = CODE_ADDR;
	/* All AMOs, all aq/rl, via full dispatch. */
	for (fi = 0; fi < 9; fi++) {
		for (aqrl = 0; aqrl < 4; aqrl++) {
			struct hpmcu_trap_frame f, fb;
			struct hpmcu_reservation res = { 0u, 0u };
			uint32_t old = 0x80000000u ^ (uint32_t)(fi * 0x11111111u);
			uint32_t src = 0x7fffffffu - (uint32_t)(fi * 0x01010101u);
			uint32_t insn = enc_amo(amo_funct5s[fi], aqrl >> 1, aqrl & 1u, X_A2, X_A1, X_A0);

			sim_reset();
			ram[DATA_ADDR >> 2] = old;
			frame_init(&f, (uint32_t)(100 + fi + aqrl));
			f.regs[X_A1] = DATA_ADDR;
			f.regs[X_A2] = src;
			put_code(insn);
			memcpy(&fb, &f, sizeof(f));

			CHECK_EQ(hpmcu_trap_dispatch(&f, &sim_ops, &res), HPMCU_TRAP_EMULATED);
			CHECK_EQ(f.mepc, CODE_ADDR + 4u);
			CHECK_EQ(f.regs[X_A0], old);
			CHECK_EQ(ram[DATA_ADDR >> 2], ref_amo(amo_funct5s[fi], old, src));
			CHECK_EQ(f.mcause, 2u);
			CHECK_EQ(f.mtval, 0xdeadbeefu);
			CHECK_EQ(f.mstatus, fb.mstatus);
			CHECK_EQ(f.mscratch, fb.mscratch);
			CHECK_EQ(g_reads, 2u); /* fetch + data load */
			CHECK_EQ(g_writes, 1u);
			CHECK_EQ(res.valid, 0u);
			check_only_rd_changed(fb.regs, f.regs, X_A0, amo_names[fi]);
		}
	}

	/* LR.W + SC.W pair through dispatch: success path and mepc advance. */
	{
		struct hpmcu_trap_frame f;
		struct hpmcu_reservation res = { 0u, 0u };
		uint32_t lr = enc_lr(1, 1, 0, X_A1, X_A0);
		uint32_t sc = enc_sc(1, 0, X_A2, X_A1, X_A0);

		sim_reset();
		ram[DATA_ADDR >> 2] = 0xfeedfaceu;
		ram[CODE_ADDR >> 2] = lr;
		frame_init(&f, 200);
		f.regs[X_A1] = DATA_ADDR;
		f.regs[X_A2] = 0x01020304u;
		CHECK_EQ(hpmcu_trap_dispatch(&f, &sim_ops, &res), HPMCU_TRAP_EMULATED);
		CHECK_EQ(f.mepc, CODE_ADDR + 4u);
		CHECK_EQ(f.regs[X_A0], 0xfeedfaceu);
		CHECK_EQ(res.valid, 1u);
		CHECK_EQ(res.addr, DATA_ADDR);
		CHECK_EQ(g_reads, 2u); /* fetch + load, no data write */
		CHECK_EQ(g_writes, 0u);

		/* SC at the next PC; rd=x0 via dispatch: store still happens. */
		ram[(CODE_ADDR + 4u) >> 2] = sc;
		entry_pc = CODE_ADDR + 4u;
		f.mepc = CODE_ADDR + 4u;
		f.regs[X_A0] = 0x99999999u;
		g_reads = g_writes = 0;
		/* Rebuild frame but keep the live reservation. */
		frame_init(&f, 201);
		f.regs[X_A1] = DATA_ADDR;
		f.regs[X_A2] = 0x01020304u;
		ram[(CODE_ADDR + 4u) >> 2] = enc_sc(0, 1, X_A2, X_A1, 0);
		CHECK_EQ(hpmcu_trap_dispatch(&f, &sim_ops, &res), HPMCU_TRAP_EMULATED);
		CHECK_EQ(f.mepc, CODE_ADDR + 8u);
		CHECK_EQ(f.regs[0], 0u);
		CHECK_EQ(ram[DATA_ADDR >> 2], 0x01020304u);
		CHECK_EQ(res.valid, 0u);
		CHECK_EQ(g_reads, 1u); /* fetch only */
		CHECK_EQ(g_writes, 1u);
	}

	/* SC failure through dispatch: rd=1, no data write, mepc += 4. */
	{
		struct hpmcu_trap_frame f, fb;
		struct hpmcu_reservation res = { 0u, 0u };
		sim_reset();
		ram[DATA_ADDR >> 2] = 0xaaaaaaaa;
		entry_pc = CODE_ADDR;
		put_code(enc_sc(1, 1, X_A2, X_A1, X_A0));
		frame_init(&f, 210);
		f.regs[X_A1] = DATA_ADDR;
		f.regs[X_A2] = 0x55555555u;
		memcpy(&fb, &f, sizeof(f));
		CHECK_EQ(hpmcu_trap_dispatch(&f, &sim_ops, &res), HPMCU_TRAP_EMULATED);
		CHECK_EQ(f.mepc, CODE_ADDR + 4u);
		CHECK_EQ(f.regs[X_A0], 1u);
		CHECK_EQ(ram[DATA_ADDR >> 2], 0xaaaaaaaa);
		CHECK_EQ(g_reads, 1u);
		CHECK_EQ(g_writes, 0u);
		check_only_rd_changed(fb.regs, f.regs, X_A0, "dispatch sc fail");
	}

	/* rd=x0 for LR and AMO through dispatch. */
	{
		struct hpmcu_trap_frame f, fb;
		struct hpmcu_reservation res = { 0u, 0u };
		sim_reset();
		ram[DATA_ADDR >> 2] = 0x2468ace0u;
		entry_pc = CODE_ADDR;
		put_code(enc_lr(0, 0, 0, X_A1, 0));
		frame_init(&f, 220);
		f.regs[X_A1] = DATA_ADDR;
		memcpy(&fb, &f, sizeof(f));
		CHECK_EQ(hpmcu_trap_dispatch(&f, &sim_ops, &res), HPMCU_TRAP_EMULATED);
		CHECK_EQ(f.mepc, CODE_ADDR + 4u);
		CHECK_EQ(res.valid, 1u);
		CHECK_EQ(res.addr, DATA_ADDR);
		CHECK_EQ(g_reads, 2u);
		CHECK_EQ(g_writes, 0u);
		check_only_rd_changed(fb.regs, f.regs, 0, "dispatch lr rd=x0");
	}

	/* rs1 == x0 -> address 0 is a real RAM word (LR then AMOADD). */
	{
		struct hpmcu_trap_frame f;
		struct hpmcu_reservation res = { 0u, 0u };
		sim_reset();
		ram[0] = 0x00000040u;
		entry_pc = CODE_ADDR;
		put_code(enc_amo(HPMCU_F5_AMOADD, 0, 0, X_A2, 0, X_A0));
		frame_init(&f, 230);
		f.regs[X_A2] = 0x00000002u;
		CHECK_EQ(hpmcu_trap_dispatch(&f, &sim_ops, &res), HPMCU_TRAP_EMULATED);
		CHECK_EQ(f.regs[X_A0], 0x40u);
		CHECK_EQ(ram[0], 0x42u);
		CHECK_EQ(f.mepc, CODE_ADDR + 4u);
	}
}

static void test_dispatch_forward_other(void)
{
	uint32_t mcause;
	uint32_t causes[] = { 0x80000007u, 0x8000000bu, 0u, 1u, 3u, 4u, 5u, 6u, 7u,
			      8u, 9u, 11u, 12u, 13u, 15u };
	size_t ci;

	entry_pc = CODE_ADDR;
	for (ci = 0; ci < sizeof(causes) / sizeof(causes[0]); ci++) {
		struct hpmcu_trap_frame f, fb;
		struct hpmcu_reservation res = { DATA_ADDR, 1u };
		mcause = causes[ci];
		sim_reset();
		/* Put a valid AMO at mepc: it must NOT be decoded for mcause != 2. */
		ram[CODE_ADDR >> 2] = enc_amo(HPMCU_F5_AMOADD, 0, 0, X_A2, X_A1, X_A0);
		ram[DATA_ADDR >> 2] = 0x12345678u;
		frame_init(&f, 300 + (uint32_t)ci);
		f.mcause = mcause;
		f.mepc = CODE_ADDR + 8u;
		f.mtval = 0x0badf00du;
		f.regs[X_A1] = DATA_ADDR;
		f.regs[X_A2] = 1u;
		memcpy(&fb, &f, sizeof(f));

		CHECK_EQ(hpmcu_trap_dispatch(&f, &sim_ops, &res), HPMCU_TRAP_FORWARD);
		CHECK(memcmp(&f, &fb, sizeof(f)) == 0);
		CHECK_EQ(res.valid, 0u);
		CHECK_EQ(res.addr, 0u);
		CHECK_EQ(g_reads, 0u);
		CHECK_EQ(g_writes, 0u);
		CHECK_EQ(ram[DATA_ADDR >> 2], 0x12345678u);
	}

	/* mcause=2 but not an RV32A instruction: original trap forwarded. */
	{
		uint32_t insns[] = {
			0x00000000u, /* all zero */
			0xffffffffu, /* all ones */
			0x00000013u, /* addi x0,x0,0 (nop) */
			0x00100093u, /* addi x1,x0,1 */
			0x00000073u, /* ecall */
			0x30200073u, /* mret */
			0x0000100fu, /* fence.i */
			0x0000000fu, /* fence */
			0x30001073u, /* csrw mstatus, x0 */
			0x30002573u, /* csrr a0, mstatus */
			0x00004501u, /* c.li a0,0 (compressed) */
			0x00000001u, /* c.nop */
			0x0000002fu, /* opcode 0x2f, funct3=0 (AMOADD.B-like) */
			0x0000002fu | (3u << 12), /* funct3=3 (.D-like) */
			0x1000002fu, /* opcode 0x2f, funct3=0 */
			0x0000202fu | (3u << 12) | (X_A1 << 15) | (X_A0 << 7), /* LR.D */
			0x0000002fu | (2u << 12), /* funct5=0 AMOADD? rs? funct3=2, rd=0,rs1=0,rs2=0 => valid AMOADD x0,x0,(x0), exclude below */
			(0x0du << 27) | (2u << 12) | (X_A2 << 20) | (X_A1 << 15) | (X_A0 << 7), /* invalid funct5=0x0d */
			(0x06u << 27) | (2u << 12) | (X_A2 << 20) | (X_A1 << 15) | (X_A0 << 7), /* invalid funct5=0x06 */
			(0x1du << 27) | (2u << 12) | (X_A2 << 20) | (X_A1 << 15) | (X_A0 << 7), /* invalid funct5=0x1d */
		};
		size_t i;
		for (i = 0; i < sizeof(insns) / sizeof(insns[0]); i++) {
			struct hpmcu_trap_frame f, fb;
			struct hpmcu_reservation res = { DATA_ADDR, 1u };
			if (insns[i] == (0x0000002fu | (2u << 12)))
				continue; /* that one is a valid amoadd.w x0,x0,(x0) */
			sim_reset();
			ram[CODE_ADDR >> 2] = insns[i];
			ram[DATA_ADDR >> 2] = 0x600d600du;
			entry_pc = CODE_ADDR;
			frame_init(&f, 400 + (uint32_t)i);
			f.regs[X_A1] = DATA_ADDR;
			f.regs[X_A2] = 0x77u;
			f.mtval = 0x00000000u; /* mtval may be 0 on SCR1; untouched */
			memcpy(&fb, &f, sizeof(f));

			CHECK_EQ(hpmcu_trap_dispatch(&f, &sim_ops, &res), HPMCU_TRAP_FORWARD);
			CHECK(memcmp(&f, &fb, sizeof(f)) == 0);
			CHECK_EQ(res.valid, 0u);
			CHECK_EQ(g_reads, 1u); /* only the instruction fetch */
			CHECK_EQ(g_writes, 0u);
			CHECK_EQ(ram[DATA_ADDR >> 2], 0x600d600du);
		}
	}

	/* mcause=2 with misaligned mepc: no fetch, forward untouched. */
	{
		struct hpmcu_trap_frame f, fb;
		struct hpmcu_reservation res = { DATA_ADDR, 1u };
		sim_reset();
		entry_pc = CODE_ADDR + 2u;
		ram[(CODE_ADDR + 2u) >> 2] = 0xdeadbeefu; /* would be a valid-looking word if read */
		frame_init(&f, 450);
		f.mepc = CODE_ADDR + 2u;
		f.regs[X_A1] = DATA_ADDR;
		memcpy(&fb, &f, sizeof(f));
		CHECK_EQ(hpmcu_trap_dispatch(&f, &sim_ops, &res), HPMCU_TRAP_FORWARD);
		CHECK(memcmp(&f, &fb, sizeof(f)) == 0);
		CHECK_EQ(res.valid, 0u);
		CHECK_EQ(g_reads, 0u);
		CHECK_EQ(g_writes, 0u);
	}
}

static void test_dispatch_misaligned(void)
{
	uint32_t round;
	uint32_t offs[] = { 1u, 2u, 3u };

	entry_pc = CODE_ADDR;
	/* AMOs, LR, SC with misaligned EA: forwarded as mcause=6, mtval=EA,
	 * mepc at the instruction, rd untouched, no data access, reservation
	 * cleared. */
	for (round = 0; round < 3; round++) {
		size_t oi, fi;
		for (oi = 0; oi < 3; oi++) {
			for (fi = 0; fi <= 10; fi++) {
				struct hpmcu_trap_frame f, fb;
				struct hpmcu_reservation res = { DATA_ADDR, 1u };
				uint32_t insn;
				uint32_t bad = DATA_ADDR + offs[oi];

				if (fi == 0)
					insn = enc_amo(amo_funct5s[0], 0, 0, X_A2, X_A1, X_A0);
				else if (fi <= 9)
					insn = enc_amo(amo_funct5s[fi - 1], (fi & 1u), (fi >> 1) & 1u, X_A2, X_A1, X_A0);
				else if (fi == 10)
					insn = enc_lr(1, 0, 0, X_A1, X_A0);
				else
					insn = enc_sc(0, 1, X_A2, X_A1, X_A0);

				sim_reset();
				ram[DATA_ADDR >> 2] = 0x0a0b0c0du;
				ram[DATA_ADDR2 >> 2] = 0x01020304u;
				put_code(insn);
				frame_init(&f, 500 + round * 31 + (uint32_t)fi + (uint32_t)oi);
				f.regs[X_A1] = bad;
				f.regs[X_A2] = 0x11223344u;
				memcpy(&fb, &f, sizeof(f));

				CHECK_EQ(hpmcu_trap_dispatch(&f, &sim_ops, &res), HPMCU_TRAP_FORWARD);
				CHECK_EQ(f.mepc, CODE_ADDR);
				/* LR.W is a load -> mcause=4; SC.W/AMO*.W -> mcause=6. */
				CHECK_EQ(f.mcause, (fi == 10) ? 4u : 6u);
				CHECK_EQ(f.mtval, bad);
				CHECK_EQ(f.mstatus, fb.mstatus);
				CHECK_EQ(f.mscratch, fb.mscratch);
				CHECK(memcmp(f.regs, fb.regs, sizeof(f.regs)) == 0);
				CHECK_EQ(res.valid, 0u);
				CHECK_EQ(g_reads, 1u); /* fetch only */
				CHECK_EQ(g_writes, 0u);
				CHECK_EQ(ram[DATA_ADDR >> 2], 0x0a0b0c0du);
				CHECK_EQ(ram[DATA_ADDR2 >> 2], 0x01020304u);
			}
		}
	}
}

/* Reservation lifecycle through dispatch:
 *  LR sets it; timer interrupt, other illegal insn, ecall, AMO, failed SC
 *  and misaligned AMO all clear it; SC then fails (no write, rd=1). */
static void test_dispatch_reservation_lifecycle(void)
{
	struct hpmcu_trap_frame f;
	struct hpmcu_reservation res = { 0u, 0u };
	uint32_t lr = enc_lr(0, 0, 0, X_A1, X_A0);
	uint32_t sc = enc_sc(0, 0, X_A2, X_A1, X_A0);
	uint32_t add = enc_amo(HPMCU_F5_AMOADD, 0, 0, X_A2, X_A1, X_A0);

	/* helper-like macro block: we just write sequences explicitly. */
	/* (a) LR; timer interrupt; SC must fail. */
	sim_reset();
	ram[CODE_ADDR >> 2] = lr;
	ram[(CODE_ADDR + 4u) >> 2] = sc;
	ram[DATA_ADDR >> 2] = 0x11111111u;
	entry_pc = CODE_ADDR;
	frame_init(&f, 600);
	f.regs[X_A1] = DATA_ADDR;
	f.regs[X_A2] = 0x22222222u;
	CHECK_EQ(hpmcu_trap_dispatch(&f, &sim_ops, &res), HPMCU_TRAP_EMULATED);
	CHECK_EQ(res.valid, 1u);
	/* timer interrupt at next PC, user/kernel mode as trapped */
	g_reads = g_writes = 0;
	f.mepc = CODE_ADDR + 4u;
	f.mcause = 0x80000007u;
	f.mtval = 0u;
	CHECK_EQ(hpmcu_trap_dispatch(&f, &sim_ops, &res), HPMCU_TRAP_FORWARD);
	CHECK_EQ(res.valid, 0u);
	CHECK_EQ(f.mepc, CODE_ADDR + 4u);
	CHECK_EQ(f.mcause, 0x80000007u);
	CHECK_EQ(g_reads, 0u);
	/* back at SC */
	f.mcause = 2u;
	f.mtval = 0xdeadbeefu;
	f.regs[X_A0] = 0x77777777u;
	CHECK_EQ(hpmcu_trap_dispatch(&f, &sim_ops, &res), HPMCU_TRAP_EMULATED);
	CHECK_EQ(f.regs[X_A0], 1u);
	CHECK_EQ(f.mepc, CODE_ADDR + 8u);
	CHECK_EQ(ram[DATA_ADDR >> 2], 0x11111111u);
	CHECK_EQ(g_writes, 0u);

	/* (b) LR; non-A illegal instruction forwarded; SC must fail. */
	sim_reset();
	ram[CODE_ADDR >> 2] = lr;
	ram[(CODE_ADDR + 4u) >> 2] = 0x00000013u; /* addi x0,x0,0 */
	ram[(CODE_ADDR + 8u) >> 2] = sc;
	ram[DATA_ADDR >> 2] = 0x11111111u;
	entry_pc = CODE_ADDR;
	frame_init(&f, 601);
	f.regs[X_A1] = DATA_ADDR;
	f.regs[X_A2] = 0x22222222u;
	CHECK_EQ(hpmcu_trap_dispatch(&f, &sim_ops, &res), HPMCU_TRAP_EMULATED);
	CHECK_EQ(res.valid, 1u);
	f.mepc = CODE_ADDR + 4u;
	f.mcause = 2u;
	CHECK_EQ(hpmcu_trap_dispatch(&f, &sim_ops, &res), HPMCU_TRAP_FORWARD);
	CHECK_EQ(res.valid, 0u);
	CHECK_EQ(f.mepc, CODE_ADDR + 4u);
	f.mepc = CODE_ADDR + 8u;
	f.regs[X_A0] = 0x77777777u;
	CHECK_EQ(hpmcu_trap_dispatch(&f, &sim_ops, &res), HPMCU_TRAP_EMULATED);
	CHECK_EQ(f.regs[X_A0], 1u);
	CHECK_EQ(ram[DATA_ADDR >> 2], 0x11111111u);
	CHECK_EQ(g_writes, 0u);

	/* (c) LR; ecall from U-mode (mcause=8, MPP=U); SC must fail. */
	sim_reset();
	ram[CODE_ADDR >> 2] = lr;
	ram[(CODE_ADDR + 4u) >> 2] = sc;
	ram[DATA_ADDR >> 2] = 0x11111111u;
	entry_pc = CODE_ADDR;
	frame_init(&f, 602);
	f.regs[X_A1] = DATA_ADDR;
	f.regs[X_A2] = 0x22222222u;
	CHECK_EQ(hpmcu_trap_dispatch(&f, &sim_ops, &res), HPMCU_TRAP_EMULATED);
	CHECK_EQ(res.valid, 1u);
	f.mepc = CODE_ADDR + 4u;
	f.mcause = 8u;
	f.mstatus = 0x00000000u; /* MPP=U, MPIE=0, MIE=0 */
	CHECK_EQ(hpmcu_trap_dispatch(&f, &sim_ops, &res), HPMCU_TRAP_FORWARD);
	CHECK_EQ(res.valid, 0u);
	CHECK_EQ(f.mcause, 8u);
	CHECK_EQ(f.mepc, CODE_ADDR + 4u);
	CHECK_EQ(ram[DATA_ADDR >> 2], 0x11111111u);

	/* (d) LR; AMOADD (other address); SC must fail. */
	sim_reset();
	ram[CODE_ADDR >> 2] = lr;
	ram[(CODE_ADDR + 4u) >> 2] = add;
	ram[(CODE_ADDR + 8u) >> 2] = sc;
	ram[DATA_ADDR >> 2] = 0x11111111u;
	ram[DATA_ADDR2 >> 2] = 0x33333333u;
	entry_pc = CODE_ADDR;
	frame_init(&f, 603);
	f.regs[X_A1] = DATA_ADDR;
	f.regs[X_A2] = 1u;
	CHECK_EQ(hpmcu_trap_dispatch(&f, &sim_ops, &res), HPMCU_TRAP_EMULATED);
	CHECK_EQ(res.valid, 1u);
	f.mepc = CODE_ADDR + 4u;
	f.regs[X_A1] = DATA_ADDR2;
	CHECK_EQ(hpmcu_trap_dispatch(&f, &sim_ops, &res), HPMCU_TRAP_EMULATED);
	CHECK_EQ(res.valid, 0u);
	CHECK_EQ(ram[DATA_ADDR2 >> 2], 0x33333334u);
	f.mepc = CODE_ADDR + 8u;
	f.regs[X_A1] = DATA_ADDR;
	f.regs[X_A2] = 0x22222222u;
	f.regs[X_A0] = 0x77777777u;
	CHECK_EQ(hpmcu_trap_dispatch(&f, &sim_ops, &res), HPMCU_TRAP_EMULATED);
	CHECK_EQ(f.regs[X_A0], 1u);
	CHECK_EQ(ram[DATA_ADDR >> 2], 0x11111111u);

	/* (e) LR; misaligned AMO forwarded as mcause=6; SC must fail. */
	sim_reset();
	ram[CODE_ADDR >> 2] = lr;
	ram[(CODE_ADDR + 4u) >> 2] = add;
	ram[(CODE_ADDR + 8u) >> 2] = sc;
	ram[DATA_ADDR >> 2] = 0x11111111u;
	entry_pc = CODE_ADDR;
	frame_init(&f, 604);
	f.regs[X_A1] = DATA_ADDR;
	f.regs[X_A2] = 1u;
	CHECK_EQ(hpmcu_trap_dispatch(&f, &sim_ops, &res), HPMCU_TRAP_EMULATED);
	CHECK_EQ(res.valid, 1u);
	f.mepc = CODE_ADDR + 4u;
	f.regs[X_A1] = DATA_ADDR + 2u;
	CHECK_EQ(hpmcu_trap_dispatch(&f, &sim_ops, &res), HPMCU_TRAP_FORWARD);
	CHECK_EQ(f.mcause, 6u);
	CHECK_EQ(f.mtval, DATA_ADDR + 2u);
	CHECK_EQ(f.mepc, CODE_ADDR + 4u);
	CHECK_EQ(res.valid, 0u);
	f.mepc = CODE_ADDR + 8u;
	f.mcause = 2u;
	f.regs[X_A1] = DATA_ADDR;
	f.regs[X_A2] = 0x22222222u;
	f.regs[X_A0] = 0x77777777u;
	CHECK_EQ(hpmcu_trap_dispatch(&f, &sim_ops, &res), HPMCU_TRAP_EMULATED);
	CHECK_EQ(f.regs[X_A0], 1u);
	CHECK_EQ(ram[DATA_ADDR >> 2], 0x11111111u);

	/* (f) LR; SC succeeds once; a second SC at the same address fails. */
	sim_reset();
	ram[CODE_ADDR >> 2] = lr;
	ram[(CODE_ADDR + 4u) >> 2] = sc;
	ram[(CODE_ADDR + 8u) >> 2] = sc;
	ram[DATA_ADDR >> 2] = 0x11111111u;
	entry_pc = CODE_ADDR;
	frame_init(&f, 605);
	f.regs[X_A1] = DATA_ADDR;
	f.regs[X_A2] = 0x22222222u;
	CHECK_EQ(hpmcu_trap_dispatch(&f, &sim_ops, &res), HPMCU_TRAP_EMULATED);
	f.mepc = CODE_ADDR + 4u;
	CHECK_EQ(hpmcu_trap_dispatch(&f, &sim_ops, &res), HPMCU_TRAP_EMULATED);
	CHECK_EQ(f.regs[X_A0], 0u);
	CHECK_EQ(ram[DATA_ADDR >> 2], 0x22222222u);
	CHECK_EQ(res.valid, 0u);
	g_writes = 0;
	f.mepc = CODE_ADDR + 8u;
	f.regs[X_A0] = 0x77777777u;
	CHECK_EQ(hpmcu_trap_dispatch(&f, &sim_ops, &res), HPMCU_TRAP_EMULATED);
	CHECK_EQ(f.regs[X_A0], 1u);
	CHECK_EQ(f.mepc, CODE_ADDR + 12u);
	CHECK_EQ(g_writes, 0u);
	CHECK_EQ(ram[DATA_ADDR >> 2], 0x22222222u);
}

/* ====================================================================== */
/* 7. Randomized trap-level LR/SC/AMO/forward differential test           */
/* ====================================================================== */
struct ref_state {
	uint32_t mem[RAM_WORDS];
	uint32_t regs[32];
	uint32_t res_addr;
	uint32_t res_valid;
};

static void test_random_dispatch(void)
{
	int iter;
	const uint32_t candidates[] = { 0, X_A0, X_A1, X_A2, X_A3, X_A4, X_T0, X_T1, X_T2, X_S0 };
	const uint32_t ncand = sizeof(candidates) / sizeof(candidates[0]);
	struct hpmcu_trap_frame f;
	struct hpmcu_reservation res = { 0u, 0u };
	uint32_t dat[64];
	uint32_t ref_valid = 0u, ref_addr = 0u, ref_dat[64];

	entry_pc = CODE_ADDR;
	memset(&f, 0, sizeof(f));
	memset(dat, 0, sizeof(dat));
	memset(ref_dat, 0, sizeof(ref_dat));
	frame_init(&f, 700);
	for (uint32_t i = 0; i < 32; i++) {
		if (i != 0)
			f.regs[i] = lcg() ^ (lcg() << 16);
	}
	for (uint32_t i = 0; i < 64u; i++)
		dat[i] = lcg() ^ (lcg() << 11);
	memcpy(ref_dat, dat, sizeof(dat));

	for (iter = 0; iter < 50000; iter++) {
		uint32_t kind = lcg() % 20u;
		uint32_t aqrl = lcg() & 3u;
		uint32_t rs1 = candidates[lcg() % ncand];
		uint32_t rs2 = candidates[lcg() % ncand];
		uint32_t rd = lcg() % 32u;
		uint32_t ea = (lcg() % 64u) * 4u;
		uint32_t src, addend = lcg(), insn = 0, status;
		uint32_t expect_regs[32], expect_dat[64];
		uint32_t expect_ret, expect_mepc = CODE_ADDR, expect_cause = 2u;
		uint32_t expect_mtval = 0xdeadbeefu;
		uint32_t expect_rvalid = 0u, expect_raddr = 0u;
		uint32_t expect_reads, expect_writes;
		uint32_t mis = 0, fn = 0;

		/* --- choose operands from the PRE-state register file --- */
		if (kind <= 2u) {
			/* misaligned AMO/LR/SC: rs1 must be a non-zero register */
			rs1 = candidates[1u + (lcg() % (ncand - 1u))];
		}
		if (rs1 == 0u)
			ea = 0u;
		if (rs1 != 0u)
			f.regs[rs1] = ea;
		if (rs2 == 0u) {
			src = 0u;
		} else if (rs2 == rs1) {
			src = ea;
		} else {
			src = addend;
			f.regs[rs2] = src;
		}
		if (kind <= 2u) {
			mis = 1u + (lcg() & 3u);
			f.regs[rs1] = ea + mis;
			if (rs2 == rs1)
				src = ea + mis;
		}

		/* --- reference result for the pre-state --- */
		memcpy(expect_regs, f.regs, sizeof(expect_regs));
		memcpy(expect_dat, dat, sizeof(expect_dat));
		expect_rvalid = ref_valid;
		expect_raddr = ref_addr;

		if (kind <= 2u) {
			uint32_t bad = ea + mis;
			if (kind == 0u) {
				fn = amo_funct5s[lcg() % 9u];
				insn = enc_amo(fn, aqrl >> 1, aqrl & 1u, rs2, rs1, rd);
			} else if (kind == 1u) {
				insn = enc_lr(aqrl >> 1, aqrl & 1u, 0, rs1, rd);
			} else {
				insn = enc_sc(aqrl >> 1, aqrl & 1u, rs2, rs1, rd);
			}
			expect_ret = HPMCU_TRAP_FORWARD;
			expect_cause = (kind == 1u) ? 4u : 6u; /* LR.W is a load */
			expect_mtval = bad;
			expect_rvalid = 0u;
			expect_raddr = 0u;
			expect_reads = 1u; /* fetch only */
			expect_writes = 0u;
		} else if (kind <= 6u) {
			uint32_t old = dat[ea >> 2];
			uint32_t newv;
			fn = amo_funct5s[lcg() % 9u];
			insn = enc_amo(fn, aqrl >> 1, aqrl & 1u, rs2, rs1, rd);
			newv = ref_amo(fn, old, src);
			expect_dat[ea >> 2] = newv;
			if (rd != 0u)
				expect_regs[rd] = old;
			expect_ret = HPMCU_TRAP_EMULATED;
			expect_mepc = CODE_ADDR + 4u;
			expect_rvalid = 0u;
			expect_raddr = 0u;
			expect_reads = 2u;
			expect_writes = 1u;
		} else if (kind <= 10u) {
			uint32_t old = dat[ea >> 2];
			insn = enc_lr(aqrl >> 1, aqrl & 1u, 0, rs1, rd);
			if (rd != 0u)
				expect_regs[rd] = old;
			expect_ret = HPMCU_TRAP_EMULATED;
			expect_mepc = CODE_ADDR + 4u;
			expect_rvalid = 1u;
			expect_raddr = ea;
			expect_reads = 2u;
			expect_writes = 0u;
		} else if (kind <= 15u) {
			int ok = ref_valid && (ref_addr == ea);
			insn = enc_sc(aqrl >> 1, aqrl & 1u, rs2, rs1, rd);
			if (ok)
				expect_dat[ea >> 2] = src;
			if (rd != 0u)
				expect_regs[rd] = ok ? 0u : 1u;
			expect_ret = HPMCU_TRAP_EMULATED;
			expect_mepc = CODE_ADDR + 4u;
			expect_rvalid = 0u;
			expect_raddr = 0u;
			expect_reads = 1u; /* fetch only: SC never reads data */
			expect_writes = ok ? 1u : 0u;
		} else if (kind <= 17u) {
			uint32_t nonA[] = { 0x00000000u, 0xffffffffu, 0x00000013u,
					    0x00004501u, 0x30002573u, (0x02u << 27) | (3u << 12) | (X_A1 << 15) | (X_A0 << 7) | 0x2fu,
					    (0x0du << 27) | 0x2fu };
			insn = nonA[lcg() % (sizeof(nonA) / sizeof(nonA[0]))];
			expect_ret = HPMCU_TRAP_FORWARD;
			expect_cause = 2u;
			expect_mtval = 0xdeadbeefu;
			expect_rvalid = 0u;
			expect_raddr = 0u;
			expect_reads = 1u;
			expect_writes = 0u;
		} else {
			uint32_t intr[] = { 0x80000007u, 0x8000000bu, 8u, 9u, 12u, 13u };
			insn = enc_amo(HPMCU_F5_AMOADD, 0, 0, X_A2, X_A1, X_A0); /* must not run */
			expect_cause = intr[lcg() % (sizeof(intr) / sizeof(intr[0]))];
			expect_ret = HPMCU_TRAP_FORWARD;
			expect_rvalid = 0u;
			expect_raddr = 0u;
			expect_reads = 0u;
			expect_writes = 0u;
		}

		/* --- run the shim's dispatch on the identical pre-state --- */
		sim_reset();
		memcpy(ram, dat, sizeof(dat));
		ram[CODE_ADDR >> 2] = insn;
		f.mepc = CODE_ADDR;
		f.mcause = (kind >= 18u) ? expect_cause : 2u;
		f.mtval = 0xdeadbeefu;
		f.mstatus = (lcg() & 1u) ? 0x00001880u : 0x00000080u;
		f.mscratch = (lcg() & 1u) ? 0u : (0x13570000u | (lcg() & 0xffffu));
		{
			uint32_t saved_mstatus = f.mstatus, saved_mscratch = f.mscratch;
			status = (uint32_t)hpmcu_trap_dispatch(&f, &sim_ops, &res);
			if (status != expect_ret || f.mepc != expect_mepc ||
			    f.mcause != expect_cause || f.mtval != expect_mtval ||
			    f.mstatus != saved_mstatus || f.mscratch != saved_mscratch ||
			    memcmp(f.regs, expect_regs, sizeof(expect_regs)) != 0 ||
			    memcmp(ram, expect_dat, sizeof(expect_dat)) != 0 ||
			    res.valid != expect_rvalid ||
			    (expect_rvalid && res.addr != expect_raddr) ||
			    g_reads != expect_reads || g_writes != expect_writes) {
				g_fail++;
				fprintf(stderr,
					"FAIL random dispatch iter=%d kind=%u ret=%u mepc=0x%x mcause=0x%x mtval=0x%x reads=%u writes=%u\n",
					iter, kind, status, f.mepc, f.mcause, f.mtval, g_reads, g_writes);
				if (res.valid != expect_rvalid || (expect_rvalid && res.addr != expect_raddr))
					fprintf(stderr, "  res got {0x%x,%u} want {0x%x,%u}\n",
						res.addr, res.valid, expect_raddr, expect_rvalid);
				for (uint32_t i = 0; i < 32; i++)
					if (f.regs[i] != expect_regs[i])
						fprintf(stderr, "  x%u got 0x%08x want 0x%08x\n",
							i, f.regs[i], expect_regs[i]);
				for (uint32_t i = 0; i < 64u; i++)
					if (ram[i] != expect_dat[i])
						fprintf(stderr, "  mem[0x%x] got 0x%08x want 0x%08x\n",
							i * 4u, ram[i], expect_dat[i]);
				return;
			}
		}
		g_checks++;

		/* --- advance both worlds to the post-state --- */
		memcpy(dat, expect_dat, sizeof(dat));
		ref_valid = expect_rvalid;
		ref_addr = expect_raddr;
		if (kind >= 18u) {
			/* leave the register file as-is: forwarded traps do not
			 * modify registers; next iteration builds on it. */
		}
		/* f.regs is now the post-state; keep it for the next iteration. */
	}
}

int main(void)
{
	uint32_t dummy[32];
	struct hpmcu_reservation r0 = { 0u, 0u };
	(void)dummy;
	(void)r0;

	sim_reset();
	test_amo_all();
	test_amo_operand_aliasing();
	test_lr();
	test_sc();
	test_reservation_core();
	test_invalid_encodings_core();
	test_misaligned_core();
	test_random_amo();
	test_dispatch_emulated();
	test_dispatch_forward_other();
	test_dispatch_misaligned();
	test_dispatch_reservation_lifecycle();
	test_random_dispatch();

	printf("test_atomic_emu: %d checks, %d failures\n", g_checks, g_fail);
	if (g_fail != 0) {
		printf("RESULT: FAIL\n");
		return 1;
	}
	printf("RESULT: PASS\n");
	return 0;
}
