/*
 * HPMCU Linux boot trampoline (runs from on-chip SRAM 0xFF6C0000).
 * - starts the SCR1 machine timer at 1 MHz with a far-future compare
 * - passes a0 = hartid 0, a1 = physical DTB pointer
 * - jumps to the kernel Image linked at 0x03000000 (start of the 16 MB reserved DDR window 0x03000000..0x03ffffff)
 * Cache remains in reset/bypass state. No stack is relied upon by Linux head.S,
 * but sp is pointed at a free area below the DTB for safety.
 */
    .equ TIMER_BASE, 0xFF1E0000
    .equ KERNEL_BASE, 0x03000000
    .equ DTB_ADDR,    0x03FF0000
    .section .text.start, "ax", @progbits
    .globl _start
    .type _start, @function
_start:
    li      sp, 0x03FE0000
    li      t0, TIMER_BASE
    sw      zero, 0x00(t0)          /* CTRL: stop, internal clock */
    li      t1, 296
    sw      t1, 0x04(t0)            /* DIV=296 -> 297 MHz / 297 = 1 MHz */
    sw      zero, 0x08(t0)          /* MTIME low = 0 */
    sw      zero, 0x0C(t0)          /* MTIME high = 0 */
    li      t1, -1
    sw      t1, 0x10(t0)            /* MTIMECMP low = 0xffffffff */
    sw      t1, 0x14(t0)            /* MTIMECMP high = 0xffffffff */
    li      t1, 1
    sw      t1, 0x00(t0)            /* CTRL: enable */
    fence   iorw, iorw
    la      t0, early_trap
    csrw    mtvec, t0
    li      a0, 0                   /* hartid */
    li      a1, DTB_ADDR            /* physical DTB pointer */
    li      t0, KERNEL_BASE
    jr      t0
    .size _start, .-_start

    .balign 256
    .globl early_trap
early_trap:
    li      t0, 0xFF6F2100          /* early-trap record: cause, epc, tval, status */
    csrr    t1, mcause
    sw      t1, 0(t0)
    csrr    t1, mepc
    sw      t1, 4(t0)
    csrr    t1, mtval
    sw      t1, 8(t0)
    csrr    t1, mstatus
    sw      t1, 12(t0)
1:
    wfi
    j       1b
