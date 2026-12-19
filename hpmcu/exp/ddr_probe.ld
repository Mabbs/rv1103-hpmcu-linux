OUTPUT_ARCH(riscv)
ENTRY(_start)
MEMORY { HPMCU_DDR (rwx) : ORIGIN = 0x03900000, LENGTH = 0x00600000 }
SECTIONS
{
  .text : { KEEP(*(.text.start)) *(.text .text.*) *(.rodata .rodata.*) *(.srodata .srodata.*) } > HPMCU_DDR
  .data : { *(.data .data.*) *(.sdata .sdata.*) } > HPMCU_DDR
  /DISCARD/ : { *(.comment) *(.riscv.attributes) *(.eh_frame*) *(.note*) }
}
