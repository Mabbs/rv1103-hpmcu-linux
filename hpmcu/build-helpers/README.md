# Build/verification helper scripts from the bring-up workspace

These three scripts are the original helper code used while developing the
port.  They are preserved for completeness and reference; they expect the
original workspace layout (`artifacts/linux-port/{src,out,patch,host-compat}`,
xPack toolchain under `third_party/xpack`, `dtc` under `artifacts/tf/dtc-src`):

- `make-patch.sh` — regenerates the kernel diff against a pristine 6.1.14
  tarball.  In this repository the same change set is simply the diff of the
  port commit against its upstream v6.1.14 parent.
- `verify.py` — checks ELF/Image/initramfs/timer/shim integration and the
  kernel config of the original build artifacts.
- `shim_symbols.py` — emits shim/kernel interface notes from System.map and
  the vmlinux disassembly.

They are not required to build or run the port; see `hpmcu/README.md` for
the self-contained build instructions.
