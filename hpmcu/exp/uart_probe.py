#!/usr/bin/env python3
"""Read UART2 (0xFF4C0000) registers on ARM via /dev/mem; optional loopback test."""
import mmap, os, struct, sys, time
fd=os.open("/dev/mem",os.O_RDWR|os.O_SYNC)
m=mmap.mmap(fd,4096,mmap.MAP_SHARED,mmap.PROT_READ|mmap.PROT_WRITE,offset=0xFF4C0000)
def r(o): return struct.unpack_from("<I",m,o)[0]
def w(o,v): struct.pack_into("<I",m,o,v)
print("RBR/THR/DLL=%02x IER/DLH=%02x IIR/FCR=%02x LCR=%02x MCR=%02x LSR=%02x MSR=%02x SCR=%02x USR=%02x"%tuple(r(o)&0xff for o in (0,4,8,0xc,0x10,0x14,0x18,0x1c,0x7c)))
if "--loopback-test" in sys.argv:
    oldmcr=r(0x10); oldier=r(4)
    try:
        w(0x10,oldmcr|0x10) # MCR loopback
        time.sleep(.05)
        w(0,0x55); time.sleep(.05)
        print("after loopback write 0x55: LSR=%02x RBR=%02x MCR=%02x"%(r(0x14)&0xff,r(0)&0xff,r(0x10)&0xff))
    finally:
        w(0x10,oldmcr); time.sleep(.02)
        print("restored MCR=%02x"%r(0x10))
os.close(fd)
