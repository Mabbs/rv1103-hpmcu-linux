#!/usr/bin/env python3
"""Write DDR pattern via ARM /dev/mem, optionally flush ARM D-cache, report."""
import ctypes, mmap, os, struct, sys
flush = "--flush" in sys.argv
fd=os.open("/dev/mem",os.O_RDWR|os.O_SYNC)
m0=mmap.mmap(fd,4096,mmap.MAP_SHARED,mmap.PROT_READ|mmap.PROT_WRITE,offset=0x03800000)
m1=mmap.mmap(fd,4096,mmap.MAP_SHARED,mmap.PROT_READ|mmap.PROT_WRITE,offset=0x03900000)
vals=[(0x03800000,0xCCCCCCCC),(0x03800020,0xAAAAAAAA),(0x03800040,0xBBBBBBBB),(0x03900000,0xDDDDDDDD)]
struct.pack_into("<I",m0,0,0xCCCCCCCC); struct.pack_into("<I",m0,0x20,0xAAAAAAAA); struct.pack_into("<I",m0,0x40,0xBBBBBBBB); struct.pack_into("<I",m1,0,0xDDDDDDDD)
print("ARM wrote", [(hex(a),hex(v)) for a,v in vals], "flush" if flush else "no-flush")
if flush:
    libc=ctypes.CDLL(None,use_errno=True); libc.syscall.restype=ctypes.c_long
    for m in (m0,m1):
        addr=ctypes.addressof(ctypes.c_char.from_buffer(m))
        r=libc.syscall(0x0f0002, ctypes.c_ulong(addr), ctypes.c_ulong(addr+4096), ctypes.c_ulong(0))
        print("cacheflush(%#x..%#x) -> %s errno=%d"%(addr,addr+4096,r,ctypes.get_errno()))
print("ARM readback:",hex(struct.unpack_from("<I",m0,0x20)[0]),hex(struct.unpack_from("<I",m0,0x40)[0]),hex(struct.unpack_from("<I",m1,0)[0]))
# keep mappings open until process exit; exit implicitly unmaps
