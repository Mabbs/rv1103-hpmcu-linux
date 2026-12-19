/*
 * Stage 1 (runs from SRAM 0xFF6C0000):
 * copy the embedded DDR payload to 0x03900000, fence, and jump there.
 * The payload then executes from reserved DDR and writes its result mailbox.
 */
    .section .text.start, "ax", @progbits
    .globl _start
    .type _start, @function
_start:
    la      s0, payload_start
    la      s1, payload_end
    li      s2, 0x03900000
copy_loop:
    bgeu    s0, s1, copy_done
    lw      t0, 0(s0)
    sw      t0, 0(s2)
    addi    s0, s0, 4
    addi    s2, s2, 4
    j       copy_loop
copy_done:
    fence   iorw, iorw
    fence.i
    li      t0, 0x03900000
    jr      t0
    .size _start, .-_start

    .balign 4
payload_start:
    .incbin "hpmcu/exp/build/ddr_probe.bin"
    .balign 4
payload_end:
