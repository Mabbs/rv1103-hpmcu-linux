/* SPDX-License-Identifier: MIT */
/*
 * Target-side (RV32IM HPMCU) glue for the RV32A trap shim.
 *
 * This is the only translation unit that knows about real memory and real
 * linker symbols.  It is NOT used by the host x86_64 unit tests.
 */
#include "trap_dispatch.h"
#include "atomic_emu.h"
#include "hpmcu_trap_layout.h"

/*
 * Fixed two-word hand-off slot at 0xFF6C1800, defined in trap_entry.S
 * (.fwd_slot, placed first in .data by shim.ld):
 *
 *   0xFF6C1800  hpmcu_forward_slot[0]  original t0 of the interrupted
 *                                      context; written by every trap entry
 *   0xFF6C1804  hpmcu_forward_slot[1]  kernel return stub address; filled at
 *                                      shim link time from --fwd-stub and
 *                                      also overridable by patching these
 *                                      4 bytes at shim.bin offset 0x804
 *
 * On a forwarded trap the shim restores every GPR except t0 and jumps to
 * the stub address with t0 = stub address.  The stub (arch/riscv/kernel/
 * entry.S: _hpmcu_fwd_stub) reloads original t0 from 0xFF6C1800 and does a
 * PC-relative `j handle_exception`.
 */

/* Save area filled by _hpmcu_trap_entry (fixed-address, not on any stack). */
struct hpmcu_trap_frame hpmcu_frame __attribute__((aligned(16))) =
	{ { 0u }, 0u, 0u, 0u, 0u, 0u };

/* Private M-mode handler stack: never the kernel stack, never the user stack. */
uint8_t hpmcu_trap_stack[HPMCU_TRAP_STACK_SIZE] __attribute__((aligned(16))) = { 0u };

/* Single-hart LR/SC reservation (zero-initialised in the loaded image). */
static struct hpmcu_reservation hpmcu_reservation = { 0u, 0u };

static uint32_t target_read32(void *ctx, uint32_t addr)
{
	(void)ctx;
	return *(const volatile uint32_t *)(uintptr_t)addr;
}

static void target_write32(void *ctx, uint32_t addr, uint32_t value)
{
	(void)ctx;
	*(volatile uint32_t *)(uintptr_t)addr = value;
}

static const struct hpmcu_mem_ops target_mem_ops = {
	target_read32,
	target_write32,
	(void *)0
};

/*
 * Called by _hpmcu_trap_entry with a0 = &hpmcu_frame and a0/ra/etc. free to
 * clobber.  Returns 0 (emulated, mret) or 1 (forward to Linux).
 */
int hpmcu_trap_handle_frame(struct hpmcu_trap_frame *frame)
{
	return hpmcu_trap_dispatch(frame, &target_mem_ops, &hpmcu_reservation);
}
