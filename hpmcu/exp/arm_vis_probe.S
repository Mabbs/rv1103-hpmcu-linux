/* SRAM-resident: read words ARM wrote to reserved DDR, report in SRAM mailbox. */
    .section .text.start, "ax", @progbits
    .globl _start
    .type _start, @function
_start:
    li      t0, 0xFF6E0000
    li      t1, 0x484D4355
    sw      t1, 0(t0)
    li      t1, 0x52563332
    sw      t1, 4(t0)
    sw      zero, 8(t0)
    li      t1, 0x03800020
    lw      t2, 0(t1)
    sw      t2, 16(t0)
    li      t1, 0x03800040
    lw      t2, 0(t1)
    sw      t2, 20(t0)
    li      t1, 0x03800000
    lw      t2, 0(t1)
    sw      t2, 24(t0)
    li      t1, 0x03900000
    lw      t2, 0(t1)
    sw      t2, 28(t0)
loop:
    lw      t3, 8(t0)
    addi    t3, t3, 1
    sw      t3, 8(t0)
    j       loop
    .size _start, .-_start
