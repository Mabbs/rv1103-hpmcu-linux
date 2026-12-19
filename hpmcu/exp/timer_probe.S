/* DDR payload at 0x03800000: verify trampoline enabled the 1 MHz SCR1 timer. */
    .section .text.start, "ax", @progbits
    .globl _start
    .type _start, @function
_start:
    li      s0, 0xFF6E0000          /* SRAM mailbox for ARM readback */
    li      t0, 0xFF1E0000          /* SCR1 timer */
    li      t1, 0x484D4355          /* "HMCU" ready */
    sw      t1, 0(s0)
    li      t1, 0x54494D52          /* "TIMR" */
    sw      t1, 4(s0)
    sw      zero, 8(s0)
    lw      t2, 0x08(t0)            /* MTIME low at payload entry */
    sw      t2, 0x10(s0)
    li      t3, 0
    li      t4, 50000
1:
    addi    t3, t3, 1
    blt     t3, t4, 1b
    lw      t2, 0x08(t0)            /* MTIME low after delay */
    sw      t2, 0x14(s0)
    lw      t2, 0x0C(t0)            /* MTIME high */
    sw      t2, 0x18(s0)
    li      t1, 0x11223344
    sw      t1, 0x1C(s0)
2:
    lw      t5, 0x08(t0)
    sw      t5, 8(s0)
    j       2b
    .size _start, .-_start
