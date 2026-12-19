/* Probe mcycle/mhpmcounter scratch CSRs. */
    .section .text.start, "ax", @progbits
    .globl _start
    .type _start, @function
_start:
    li      s0, 0xFF6E0000
    li      t0, 0x484D4355
    sw      t0, 0(s0)
    li      t0, 0x12345678
    csrw    mcycle, t0
    csrr    t1, mcycle
    sw      t1, 4(s0)
    li      t0, 0xCAFEBABE
    csrw    mcycle, t0
    csrr    t1, mcycle
    sw      t1, 8(s0)
    li      t0, 0x11223344
    csrw    mhpmcounter3, t0
    csrr    t1, mhpmcounter3
    sw      t1, 12(s0)
    li      t1, 0
loop:
    addi    t1, t1, 1
    sw      t1, 16(s0)
    j       loop
    .size _start, .-_start
