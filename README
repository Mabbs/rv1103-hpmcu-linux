# RV1103 HPMCU 原生 RISC-V Linux 移植项目

本项目让**重新编译的 Linux 6.1.14 内核原生运行在 RV1103（Luckfox Pico Plus）的 HPMCU 协处理器上**，并自带启动固件、RV32A 原子指令陷入模拟器、真实 TTY 驱动、最小 BusyBox 用户态以及常驻服务管理工具。

它和 mini-rv32ima / pico-rv32ima 那类“在 RP2040 上模拟一颗 RISC-V CPU 来跑 Linux”不同：**这里的 Linux 指令由芯片上真实存在的 HPMCU 硬件核直接执行**。ARM Cortex-A7 侧原有的 Alpine Linux 继续正常运行；ARM 只负责把内核和 DTB 放进预留 DDR、通过 SRAM 加载引导代码并释放 HPMCU 复位，以及提供一个到 HPMCU 串口的远程终端桥。

本仓库是 Linux 内核源码树。`master` 从上游 stable **Linux v6.1.14**（`7d54cb2c26dad1264ecca85992bfe8984df4b7b5`）开始，移植代码作为其上的提交；原先 fork 的 v7.4-rc7 历史已回滚。普通 Linux 内核的通用构建与文档仍适用，但本项目只针对 RV1103 HPMCU 这一特殊平台做了裁剪和适配，不是一份可直接用于常规 RISC-V 开发板的通用内核。

## 为什么需要这个项目

RV1103 的 HPMCU 是一颗 Syntacore SCR1 风格的 **RV32IMC、无 MMU、仅 M 模式、无 A 扩展、无 FPU** 的辅助核，通常只跑裸机/RTOS 固件。要让标准 Linux 在这颗核上原生启动，需要同时解决：

- 内核本身不是为 32 位无 MMU RISC-V 设计的：需要启用实验性 no-MMU 支持，并把内核链接/加载基址改到 HPMCU 能访问的预留 DDR 区域；
- HPMCU 的定时器不是标准 CLINT，而是 SCR1 私有寄存器；中断、调度和时钟都需要重新适配；
- 硬件缺少 RV32A 原子扩展，而 Linux/用户态二进制的原子操作会触发非法指令异常；
- 硬件只有 M 模式：`mstatus.MPP` 硬连为 M，用户态程序实际上也在 M 模式执行，`ecall` 产生 `mcause=11`，需要内核与陷入模拟器配合处理；
- 没有物理串口线和可用的运行时 8250 设备，控制台输出、TTY 和交互终端需要另建通道；
- 只有有限的预留内存（最初 8 MB，后扩大到 16 MB），而 BusyBox 的 FLAT 程序每次加载需要近 1 MB 连续物理块。

本项目把这些问题逐项解决，并保留了可复现的源码、补丁、配置和实机验证记录。

## 当前已实现并经实机验证的能力

- **原生启动**：自编 Linux 6.1.14-hpmcu 从预留的 **16 MB DDR（`0x03000000..0x03ffffff`）** 启动，进入 `Run /init as init process`。启动日志示例：

  ```text
  Linux version 6.1.14-hpmcu ... #22 ... riscv-none-elf-gcc 15.2.0
  Normal   [mem 0x0000000003000000-0x0000000003ffffff]
  Memory: 13312K/16384K available ... 3072K reserved
  hpmcucon: ttyHPM0 registered (tty_port + flip buffers, RX poll 10ms, SRAM rings 0xff6f4000/0xff6f5000)
  Run /init as init process
  ```

- **SCR1 定时器与中断**：`timer-clint` 适配到 `0xFF1E0000`，HPMCU 的 1 MHz 定时器中断、tick、时钟源切换和调度器均正常；约 30 秒运行时 tick 计数持续增长。
- **RV32A 陷入模拟器**：位于 SRAM `0xFF6C1000` 的 M-mode shim 模拟 `lr.w/sc.w` 和全部 AMO.W，其余异常转发回 Linux 的 `handle_exception`。C/Python 测试与真实硬件运行均通过。
- **M-mode-only 用户态**：内核 `entry.S` 与 shim 修正后，BusyBox 的 `ecall` 系统调用、定时器中断、`fork/exec`、管道都能正常往返。
- **真实 TTY**：内核驱动 `drivers/tty/hpmcucon.c` 注册标准 `/dev/ttyHPM0`（`tty_port` + flip buffers + n_tty 行规程）。hush 自带提示符 `~ #`，输入回显、退格行编辑、`isatty(0)`、termios、外部命令均正常。底层传输不是 UART，而是两块 SRAM 环形缓冲区 + ARM 侧轮询桥接。
- **BusyBox / hush 用户态**：原有 684,648 字节的 BusyBox bFLT 二进制（未重编）在 16 MB 预留区内可直接运行；`ls`、`id`、`uname`、`cat`、`head`、`free`、`ps`、`df`、管道等外部 applet 均实测成功。
- **常驻服务与可重入终端**：ARM 侧命令 `hpmcu-linux start/enter/status/logs/stop/restart`：
  - `start` 启动后立即脱离终端，HPMCU Linux 独立常驻，不依赖 ARM 守护进程存活；
  - `enter` 把当前终端接到 `/dev/ttyHPM0`；
  - 在 shell 里输入 `exit`（或 Ctrl-D）**只退出该终端会话**，guest 的 PID1 不退出并自动为新会话准备一个新的 hush；系统继续运行；
  - 只有 `hpmcu-linux stop` 才复位 HPMCU 并恢复 SRAM 快照。
- **保留的历史基线**：更早还验证过 8 MB 预留、极小 FLAT 程序写 SRAM marker、以及串口日志镜像到 SRAM；这些在 `hpmcu/exp/` 和开发报告中有记录。

## 硬件与当前限制

这是一个**能实际启动、能交互、能常驻的 bring-up 原型**，不是产品级/通用发行版：

- HPMCU 只有 M 模式，无法提供标准 U-mode 隔离；用户态与内核共享 M 模式权限，不能当作安全边界。
- 无 MMU：没有虚拟内存、按需分页、内存保护；Flat 二进制和进程内存需要连续物理块，16 MB 对当前单一 BusyBox 会话够用，但同时跑更多/更大的用户态程序仍可能受连续内存限制。
- SCR1 Cache 仍处于复位 bypass（uncached）状态；没有启用 Cache 写回与 ARM/HPMCU 一致性。
- `/dev/ttyHPM0` 是 SRAM 轮询桥接的真实 tty，不是物理 8250 `ttyS0`；RX 每 10 ms 轮询一次，无硬件流控/DMA，也没有完整验证控制终端、前后台进程组和 Ctrl-Z 等 POSIX 作业控制。
- 内核仍带有 bring-up 调试埋点（SRAM breadcrumbs、initcall 地址日志、timer tick 计数、8250 日志镜像、trap shim 等）。
- 必须由 ARM 侧提供加载/终端/服务管理；它不是能脱离 ARM 独立上电启动的系统。当前没有随 ARM 开机自动拉起 guest（需手动 `hpmcu-linux start`）。
- 板端运行时二进制（`Image`、DTB、固件、initramfs 和 BusyBox）没有提交到本仓库；仓库只保存源码、配置、补丁和少量文本证据，构建方法见下。

## 仓库结构

内核树中与移植直接相关的修改：

```text
arch/riscv/Kconfig                       RV32 no-MMU 支持、PAGE_OFFSET=0x03000000
arch/riscv/include/uapi/asm/unistd.h     no-MMU 用户 ABI 调整
arch/riscv/kernel/head.S                 trap vector、pmp_done 对齐、breadcrumbs
arch/riscv/kernel/entry.S                M-mode userspace/syscall、_hpmcu_fwd_stub
drivers/clocksource/timer-clint.c        SCR1 timer 适配与调试计数
drivers/tty/serial/8250/8250_{early,port}.c  内核 console 镜像到 SRAM
drivers/tty/hpmcucon.c                   新增真实 tty 驱动 ttyHPM0
drivers/tty/Makefile                     编入 hpmcucon.o
init/main.c                              initcall 地址日志与启动标记
scripts/mod/file2alias.c                 macOS/clang 宿主构建 uuid_t 冲突修复
```

项目自有代码与文档集中在 **`hpmcu/`**：

```text
hpmcu/
├── README.md                 项目技术说明（结构、内核改动、构建步骤、运行方式）
├── docs/DEVELOPMENT.md       完整中文开发与实测报告
├── docs/evidence/            最终实机终端/服务/启动日志摘录
├── exp/                      SRAM trampoline、RV32A shim、探针、桥接与服务工具
│   ├── linux_boot16.S        16 MB 内核引导 trampoline（跳转 0x03000000）
│   ├── shim/                 RV32A 陷入模拟器 C/汇编源码、测试和内核接口补丁
│   ├── rootfs-hush-min/init  getty 风格 PID1 循环 + BusyBox hush
│   ├── hpmcu_ctl.py          SRAM 加载/释放/停止/快照
│   ├── hpmcu_linux_run.py    Image/DTB 写入与启动日志采集
│   ├── hpmcu_hush.py         本地 raw tty ↔ SRAM 环桥接，退出只 detach
│   ├── hpmcu_service.py      常驻服务命令实现
│   └── make-hush-initramfs.sh 最小 initramfs 重打包脚本
├── dts/                      最终 16 MB HPMCU DTS、ARM boot v5 DTS
├── config/                   最终内核 .config、cnlohr 起始配置
├── build/host-compat/        macOS 构建用 elf.h
├── build-helpers/            原开发工作区的校验/补丁辅助脚本
└── tf/make-boot-v5.py        ARM boot FIT/resource 哈希补丁脚本
```

更详细的组件说明、各文件职责和构建命令见 [`hpmcu/README.md`](hpmcu/README.md)；完整的问题定位、内存布局、硬件寄存器探测、每一轮实机日志与限制分析见 [`hpmcu/docs/DEVELOPMENT.md`](hpmcu/docs/DEVELOPMENT.md)。

## 构建与运行概要

完整步骤见 `hpmcu/README.md`。核心是在 Linux x86_64/macOS 宿主机上用 xPack GNU RISC-V Embedded GCC 15.2.0（`riscv-none-elf-`）、GNU make 4.4.1 和 `HOSTCC=clang` 构建：

```sh
make -j4 ARCH=riscv CROSS_COMPILE=riscv-none-elf- HOSTCC=clang \
  HOSTCFLAGS="-I$PWD/hpmcu/build/host-compat/include" Image
```

使用 `hpmcu/config/linux-6.1.14-hpmcu.config` 作为配置基础，把 `CONFIG_INITRAMFS_SOURCE` 指向按 `hpmcu/exp/make-hush-initramfs.sh` 打包的 initramfs。ARM boot 需要额外的 16 MB `no-map` 设备树补丁（`hpmcu/dts/boot-patched-v5.dts`），板端 ARM 使用 `/opt/hpmcu-linux/` 下的加载工具和 `hpmcu-linux` 命令管理 guest：

```sh
hpmcu-linux start      # 启动 16 MB HPMCU Linux，脱离终端常驻
hpmcu-linux enter      # 进入真实 tty 上的 BusyBox hush；exit 只退出终端
hpmcu-linux status     # 查看 reset/boot 寄存器和 guest tick
hpmcu-linux logs       # 查看启动 console 日志
hpmcu-linux stop       # 停止并复位 HPMCU，恢复 SRAM 快照
```

## 上游来源、致谢与许可

- 内核基础：Linux **v6.1.14**（GPL-2.0，许可证见 `COPYING` 与 `LICENSES/`；原 Linux 内核文档仍在 `Documentation/`）。
- RV32 无 MMU 基础工作来自 **cnlohr/buildroot-tiny-rv32ima** 的实验性补丁；原始参考补丁保留在 `hpmcu/exp/kernel-ref/`，用于驱动的 uClibc BusyBox bFLT 来自其 Buildroot 镜像（本仓库不重新分发该二进制）。
- HPMCU 特有的 trap shim（独立测试部分为 MIT）、tty 驱动、trampoline、桥接/服务脚本、配置与文档由本项目维护；与内核链接的代码遵循 GPL-2.0，具体见各源码头注释。
- 本项目是面向 RV1103 HPMCU 的实验性移植，不声称支持其他 SoC；上游 Linux 的通用构建和文档仍可按原方式使用，但请以本 README 和 `hpmcu/README.md` 了解本仓库的真实用途。
