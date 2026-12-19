/* SPDX-License-Identifier: MIT */
/*
 * Linker script for the HPMCU RV32A trap shim, loaded as a raw binary at
 * SRAM 0xFF6C1000 (right after the lead's 4 KiB trap trampoline at
 * 0xFF6C0000..0xFF6C0FFF).
 *
 *   .text  0xFF6C1000 .. < 0xFF6C1800   entry + decode/dispatch code
 *   .data  0xFF6C1800 ..               fixed forward slot, save frame,
 *                                      reservation, private handler stack
 *
 * hpmcu_forward_slot is guaranteed to live at 0xFF6C1800 (start of .data,
 * .fwd_slot first): word 0 = saved original t0, word 1 = _hpmcu_fwd_stub
 * address (relocated from --defsym _hpmcu_fwd_stub=...).  The kernel-side
 * _hpmcu_fwd_stub loads original t0 from 0xFF6C1800.  If you move .data,
 * update the stub, HPMCU_FWD_SLOT_ADDR and HPMCU_FWD_STUB_PTR_ADDR.
 */
OUTPUT_ARCH(riscv)
ENTRY(_hpmcu_trap_entry)

MEMORY
{
    SHIM_TEXT (rwx) : ORIGIN = 0xFF6C1000, LENGTH = 0x800
    SHIM_DATA (rw)  : ORIGIN = 0xFF6C1800, LENGTH = 0x2800
}

SECTIONS
{
    .text : {
        KEEP(*(.text.entry))
        *(.text .text.*)
        *(.rodata .rodata.*)
        *(.srodata .srodata.*)
    } > SHIM_TEXT

    .data : ALIGN(16) {
        /* trap_entry.S .fwd_slot: [0]=saved t0 at 0xFF6C1800,
         * [1]=_hpmcu_fwd_stub address at 0xFF6C1804. */
        KEEP(*(.fwd_slot))
        *(.data .data.*)
        *(.sdata .sdata.*)
        *(.bss .bss.*)
        *(.sbss .sbss.*)
        *(COMMON)
    } > SHIM_DATA

    /* The whole shim must stay inside the 60 KiB SRAM load window that
     * starts at 0xFF6C1000 (0xFF6C1000..0xFF6CFFFF). */
    hpmcu_shim_end = .;
    ASSERT(hpmcu_shim_end <= 0xFF6D0000, "HPMCU shim exceeds SRAM window")
    ASSERT(hpmcu_forward_slot == 0xFF6C1800, "hpmcu_forward_slot must be at 0xFF6C1800")

    /DISCARD/ : {
        *(.comment)
        *(.riscv.attributes)
        *(.eh_frame*)
        *(.note*)
    }
}
