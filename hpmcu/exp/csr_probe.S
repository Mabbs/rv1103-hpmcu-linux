/* Probe SCR1 CSR readback/WARL behavior from SRAM. Reports at 0xFF6E0000. */
    .section .text.start, "ax", @progbits
    .globl _start
    .type _start, @function
_start:
    li      s0, 0xFF6E0000
    li      t0, 0x484D4355          /* ready magic */
    sw      t0, 0(s0)

    li      t0, 0x12345678
    csrw    mtvec, t0
    csrr    t1, mtvec
    sw      t1, 4(s0)               /* [1] mtvec readback of 0x12345678 */

    li      t0, 0x123456A4
    csrw    mtvec, t0
    csrr    t1, mtvec
    sw      t1, 8(s0)               /* [2] mtvec readback of ...A4 */

    li      t0, 0xDEADBEEF
    csrw    mscratch, t0
    csrr    t1, mscratch
    sw      t1, 12(s0)              /* [3] mscratch readback */

    li      t0, 0x12345678
    csrw    mepc, t0
    csrr    t1, mepc
    sw      t1, 16(s0)              /* [4] mepc readback */

    li      t0, 0xCAFEBABE
    csrw    mtval, t0
    csrr    t1, mtval
    sw      t1, 20(s0)              /* [5] mtval readback */

    csrr    t1, mstatus
    sw      t1, 24(s0)              /* [6] mstatus */

    /* write mstatus MPP=U(0), MPIE=1, MIE=0 -> 0x80, read back */
    li      t0, 0x80
    csrw    mstatus, t0
    csrr    t1, mstatus
    sw      t1, 28(s0)              /* [7] mstatus readback of 0x80 */

    li      t0, 0x1000              /* mstatus MPP=M (3<<11=0x1800) | 0x80 */
    li      t0, 0x1880
    csrw    mstatus, t0
    csrr    t1, mstatus
    sw      t1, 32(s0)              /* [8] mstatus readback of 0x1880 */
    li      t0, 0x11223344
    sw      t0, 36(s0)
    li      t1, 0
loop:
    addi    t1, t1, 1
    sw      t1, 40(s0)
    j       loop
    .size _start, .-_start
