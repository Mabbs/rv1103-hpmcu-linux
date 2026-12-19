# Minimal resident BusyBox root filesystem for HPMCU Linux

`init` is the complete root filesystem script: it mounts devtmpfs/proc/sysfs,
runs `busybox --install -s`, and loops BusyBox `hush` on `/dev/ttyHPM0`.
Exiting hush ends only that terminal session; PID1 stays and respawns a fresh
shell.  The kernel stops/reset only via `hpmcu-linux stop` or ARM reboot.

The original third-party BusyBox bFLT binary (from the cnlohr Buildroot
image) is intentionally **not redistributed** in this repository.  To build
the initramfs, copy that binary to:

    hpmcu/exp/rootfs-hush-min/bin/busybox   (mode 0755, 684648 bytes)
    SHA-256 4a2fb8b46fc38ee8ba25e891ee40b9981050ea175cdb68c4b8e4768c137328e4

Directory layout expected by `make-hush-initramfs.sh`:

    rootfs-hush-min/
      init
      bin/busybox          # third-party bFLT, not in git
      bin/ sbin/ usr/bin/ usr/sbin/ dev/ proc/ sys/ tmp/ etc/ root/ var/

then from `hpmcu/exp`:

    sh make-hush-initramfs.sh rootfs-hush-min/initramfs.cpio

On the board the earlier 16 MB test image used `initramfs-hush16.cpio`
(688,128 bytes, SHA-256
`b28c304417febff18c93aaab21ef0697d337e5ac6ff131f9d9850fbacdfd0580`).
