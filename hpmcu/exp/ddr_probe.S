/*
 * Minimal HPMCU DDR probe: linked to run from DDR at 0x03900000.
 * Mailbox at 0x03800000 (first page of the 8 MB reserved region).
 * Pure RV32IMC, no stack usage beyond setting sp, cache stays bypassed.
 */
    .section .text.start, "ax", @progbits
    .globl _start
    .type _start, @function
_start:
    li      sp, 0x03FFF000
    li      t0, 0x03800000          /* mailbox base */
    li      t1, 0x484D4355          /* "HMCU" */
    sw      t1, 0(t0)               /* magic: code fetched/executed from DDR */
    li      t1, 0x52563332          /* "RV32" */
    sw      t1, 4(t0)
    sw      zero, 8(t0)             /* heartbeat */
    li      t1, 0x44445221          /* "DDR!" marker at top of reserved RAM */
    li      t2, 0x03FFF800
    sw      t1, 0(t2)
    lw      t3, 0(t2)
    sw      t3, 12(t0)              /* readback of far-end DDR write */
loop:
    lw      t4, 8(t0)
    addi    t4, t4, 1
    sw      t4, 8(t0)               /* heartbeat */
    lw      t5, 16(t0)              /* input from ARM */
    li      t6, 0xA5A55A5A
    xor     t5, t5, t6
    sw      t5, 20(t0)              /* result */
    j       loop
    .size _start, .-_start
