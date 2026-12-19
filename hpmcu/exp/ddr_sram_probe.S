/*
 * Runs from SRAM at 0xFF6C0000. Writes markers into the reserved DDR region
 * 0x03800000..0x03ffffff and reports readback through the SRAM mailbox used
 * by hpmcu_ctl.py. Pure RV32IMC, cache bypassed, no stack use.
 */
    .section .text.start, "ax", @progbits
    .globl _start
    .type _start, @function
_start:
    li      t0, 0xFF6E0000          /* SRAM mailbox */
    li      t1, 0x484D4355          /* "HMCU" */
    sw      t1, 0(t0)               /* ready */
    li      t1, 0x52563332          /* "RV32" */
    sw      t1, 4(t0)               /* heartbeat/info */
    sw      zero, 8(t0)
    li      s0, 0x03800000          /* DDR mailbox base */
    li      t1, 0x44445221          /* "DDR!" */
    sw      t1, 0x20(s0)            /* write DDR */
    lw      t2, 0x20(s0)            /* read back */
    sw      t2, 0x10(t0)            /* report to ARM via SRAM */
    li      s1, 0x03FFF800          /* last page of 8MB region */
    li      t1, 0xCAFEBABE
    sw      t1, 0(s1)               /* write far end */
    lw      t2, 0(s1)
    sw      t2, 0x14(t0)            /* report */
    li      s1, 0x03900000
    li      t1, 0x13579BDF
    sw      t1, 0(s1)
    lw      t2, 0(s1)
    sw      t2, 0x18(t0)
    li      t1, 0x11223344
    sw      t1, 0x1c(t0)            /* completion marker */
loop:
    lw      t3, 8(t0)
    addi    t3, t3, 1
    sw      t3, 8(t0)
    j       loop
    .size _start, .-_start
