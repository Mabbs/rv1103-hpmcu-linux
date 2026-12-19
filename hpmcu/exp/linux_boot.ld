OUTPUT_ARCH(riscv)
ENTRY(_start)

/* The RISC-V HPMCU is loaded into the first 64 KiB of the on-chip SRAM.
 * Link addresses are physical addresses as seen by the HPMCU.
 */
MEMORY
{
    HPMCU_RAM (rwx) : ORIGIN = 0xFF6C0000, LENGTH = 0x10000
}

SECTIONS
{
    .text : {
        KEEP(*(.text.start))
        *(.text .text.*)
        *(.rodata .rodata.*)
        *(.srodata .srodata.*)
    } > HPMCU_RAM

    .data : {
        *(.data .data.*)
        *(.sdata .sdata.*)
    } > HPMCU_RAM

    .bss (NOLOAD) : ALIGN(4) {
        __bss_start = .;
        *(.bss .bss.*)
        *(.sbss .sbss.*)
        *(COMMON)
        __bss_end = .;
    } > HPMCU_RAM

    /* Stack grows down from 0xFF6D0000 towards the image. */
    _stack_top = 0xFF6D0000;

    /DISCARD/ : {
        *(.comment)
        *(.riscv.attributes)
        *(.eh_frame*)
    }
}
