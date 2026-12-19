/* SPDX-License-Identifier: MIT */
/*
 * Test-only stand-in for the patched kernel's forward target, linked at
 * 0x03801000 for tests/test_trap_asm_unicorn.py:
 *   _hpmcu_fwd_stub : the exact 3-instruction stub intended for
 *                     arch/riscv/kernel/entry.S (see kernel-patch/)
 *   handle_exception: a marker; the Python Unicorn hook stops when the PC
 *                     reaches it and snapshots all GPRs and CSRs, so this
 *                     instruction is never executed.
 */
	.text
	.balign 4
	.globl _hpmcu_fwd_stub
	.type _hpmcu_fwd_stub, @function
_hpmcu_fwd_stub:
	li	t0, 0xFF6C1800
	lw	t0, 0(t0)
	j	handle_exception
	.size	_hpmcu_fwd_stub, .-_hpmcu_fwd_stub

	.balign 4
	.globl handle_exception
	.type	handle_exception, @function
handle_exception:
	j	handle_exception
	.size	handle_exception, .-handle_exception
