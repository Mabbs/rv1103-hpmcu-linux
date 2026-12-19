#!/usr/bin/env python3
"""ARM-side test: put DDR timer probe at 0x03800000, release HPMCU via linux_boot bg."""
import mmap, os, struct, subprocess, sys, time
fd=os.open("/dev/mem",os.O_RDWR|os.O_SYNC)
def mm(addr,n): return mmap.mmap(fd,n,mmap.MAP_SHARED,mmap.PROT_READ|mmap.PROT_WRITE,offset=addr)
fw=open(sys.argv[1],"rb").read()
m=mm(0x03800000,0x1000); m[0:len(fw)]=fw; m.close()
# clear SRAM mailbox / debug ring so stale values are not mistaken
m=mm(0xFF6E0000,0x1000); m[:]=b"\0"*0x1000; m.close()
m=mm(0xFF6F0000,0x2000); m[:]=b"\0"*0x2000; m.close()
r=subprocess.run([sys.executable,"-u",os.path.join(os.path.dirname(__file__),"hpmcu_ctl.py"),"load",os.path.join(os.path.dirname(__file__),"firmware","linux_boot.bin")],text=True)
time.sleep(0.25)
m=mm(0xFF6E0000,0x1000); d=bytes(m[:32]); m.close()
print("SRAM mailbox:", " ".join("%08x"%v for v in struct.unpack("<8I",d)))
v=struct.unpack("<8I",d)
if v[0]==0x484D4355 and v[1]==0x54494D52:
    print("payload ran from DDR; mtime start=%d end=%d delta=%d high=%d marker=%08x heartbeat=%d"%(v[4],v[5],v[5]-v[4],v[6],v[7],v[2]))
print("raw bytes:",d.hex())
os.close(fd)
