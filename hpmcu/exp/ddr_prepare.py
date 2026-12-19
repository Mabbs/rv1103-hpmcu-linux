#!/usr/bin/env python3
"""Clear DDR probe mailbox, inject input word, optionally write payload via ARM."""
import mmap, os, struct
MB=0x03800000; FAR=0x03FFF800; INPUT=0x11223344
fd=os.open("/dev/mem",os.O_RDWR|os.O_SYNC)
def wr(addr,data):
 base=addr&~4095; off=addr-base
 m=mmap.mmap(fd,len(data)+off,mmap.MAP_SHARED,mmap.PROT_READ|mmap.PROT_WRITE,offset=base)
 m[off:off+len(data)]=data
 m.close()
wr(MB,b"\0"*64)
wr(MB+0x10,struct.pack("<I",INPUT))
wr(FAR,b"\0"*4)
# leave 0x03900000 alone: stage1 is supposed to copy code there itself
print("cleared mailbox, input=%#x, far zeroed"%INPUT)
os.close(fd)
