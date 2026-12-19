/*
 * Tiny RV32I user-mode payload, patched over the entry point of the existing
 * bFLT hello binary. Writes ASCII "USER\nOK\n" directly to the HPMCU SRAM
 * debug word at 0xFF6F2800, proving userspace execution without needing a
 * console device, then loops forever.
 */
    .section .text, "ax", @progbits
    .globl _start
    .type _start, @function
_start:
    lui     t0, 0xFF6F3
    addi    t0, t0, -2048           /* 0xFF6F2800 */
    lui     t1, 0x52455
    addi    t1, t1, 0x355           /* 0x52455355 = "USER" little-endian */
    sw      t1, 0(t0)
    lui     t1, 0x0A4B5
    addi    t1, t1, -0x0F6          /* 0x0A4B4F0A = "\nOK\n" little-endian */
    sw      t1, 4(t0)
loop:
    j       loop
    .size _start, .-_start
