> **Repository note:** this is the original Chinese development/measurement report from the bring-up workspace. Its `artifacts/...` and `hpmcu/exp/logs/...` links refer to that workspace's build outputs and logs, which are intentionally not committed to the Linux source repository. All source code is present under `hpmcu/exp/`, `hpmcu/dts/`, `hpmcu/config/` and the kernel tree itself; see `hpmcu/README.md` for the repository map and build instructions.

# HPMCU 原生 RISC-V Linux（RV1103 / Luckfox Pico Plus）

> 最新更新：2026-12-20 01:09（Asia/Shanghai）  
> **最新结果：HPMCU Linux 已做成常驻服务，板端命令为 `hpmcu-linux start|stop|status|enter|restart|logs`。`start` 启动 16 MB HPMCU Linux 后立即返回，系统在 HPMCU 上独立常驻；`enter` 只把当前终端接到 `/dev/ttyHPM0` 的真实 tty。输入 `exit`（或 Ctrl-D）只结束当前 hush 会话，PID1 保持在、自动重生新 hush，HPMCU 继续运行；再次 `enter` 会得到全新 shell（实测第一次 hush PID22 → exit 后 status 仍 running/tick 3228 → 第二次 enter 新 hush PID29、PID1 未变、`ps` 可见 → status tick 4881）。只有 `hpmcu-linux stop`（或 ARM 重启）才复位 HPMCU 并恢复 SRAM 快照。**  
> 16 MB 布局（ARM boot v5 + HPMCU 内核/DTB/trampoline/shim 重定位到 `0x03000000`）保持不变；当前最终内核 #22 `Image` SHA-256 `31881c6c…ebcb`。板子当前 IP **`192.168.66.189`**，最终状态为 **HPMCU running/resident**、ARM `tainted=0`、`MemTotal 42784 kB`。下面第 0 节记录 16 MB 迁移与常驻服务，第 0A 节起为历史阶段记录。

---

## 0. 最新进展：16 MB 预留与 HPMCU 内核重定位（2026-12-20 00:59）

### 0.1 最终实测结果

**ARM 侧 16 MB 预留已生效**（重启后的板端查询）：

```text
$ head -1 /proc/iomem
00000000-02ffffff : System RAM
$ grep MemTotal /proc/meminfo
MemTotal:          42784 kB
$ ls /proc/device-tree/reserved-memory
hpmcu_ram@3000000
$ od -An -tx1 /proc/device-tree/reserved-memory/hpmcu_ram@3000000/reg
 03 00 00 00 01 00 00 00        # big-endian cells: base 0x03000000, size 0x01000000
```

ARM 的 `MemTotal` 从 8 MB 预留时的 `50912 kB` 降到 `42784 kB`（少 8128 kB≈8 MiB）；`CmaTotal` 仍为 `4 kB`，TF/SDMMC 不受影响，ARM `tainted=0`。

**HPMCU Linux 从 16 MB 新区域原生启动**（[logs/console-hush16-final.log](logs/console-hush16-final.log)）：

```text
[    0.000000] Linux version 6.1.14-hpmcu ... #21 Sun Dec 20 00:56:31 CST 2026
[    0.000000]   Normal   [mem 0x0000000003000000-0x0000000003ffffff]
[    0.000000] Memory: 13312K/16384K available (1496K kernel code, 280K rwdata, 170K rodata, 787K init, 146K bss, 3072K reserved, 0K cma-reserved)
[   10.672664] hpmcucon: ttyHPM0 registered (tty_port + flip buffers, RX poll 10ms, SRAM rings 0xff6f4000/0xff6f5000)
[   11.066854] Run /init as init process
[   12.731725] HPMCU-BOOT: minimal BusyBox init, devtmpfs mounted
```

**真实 TTY 上外部 BusyBox applet 已可用**（完整原始会话 [logs/session-hush16-final.log](logs/session-hush16-final.log)、去 CR 可读版 [logs/session-hush16-final.txt](logs/session-hush16-final.txt)）：

```text
~ # ls /
bin      etc      linuxrc  root     sys      usr
dev      init     proc     sbin     tmp      var
~ # echo ls_rc=$?
ls_rc=0
~ # ls /bin | head -8
arch
base32
busybox
cat
chgrp
chmod
chown
cp
~ # id
uid=0 gid=0
~ # uname -a
Linux hpmcu 6.1.14-hpmcu #21 Sun Dec 20 00:56:31 CST 2026 riscv32 GNU/Linux
~ # cat /proc/meminfo | head -4
MemTotal:          14096 kB
MemFree:            9020 kB
MemAvailable:       8424 kB
Buffers:               0 kB
~ # free
              total        used        free      shared  buff/cache   available
Mem:          14096        2844        9728           0        1524        9124
~ # ps
  PID USER       VSZ STAT COMMAND
    1 0          704 S    {init} /bin/busybox sh /init
...
   22 0          724 S    /bin/busybox hush
   31 0          704 R    ps
~ # echo STILL_ALIVE=$$
STILL_ALIVE=22
~ # exit
[hush exited rc=0]
```

- `ls` 正常列出目录（带颜色转义），`ls_rc=0`；`ls /bin | head -8` 管道同时派生两个 BusyBox 进程也成功。
- `id`、`uname -a`、`cat`、`head`、`free`、`ps`、`df` 都来自外部 BusyBox applet，不再是 “Segmentation fault”/OOM。
- `ps` 同时可见 PID1 的 BusyBox init 脚本、PID22 hush、PID31 ps；`free` 显示 HPMCU 总内存 14096 kB（`MemTotal` 已把内核占用扣除），空闲约 9.7 MB。16 MB 下父/子 BusyBox、内核和 ramfs 都能容纳。
- 说明：`--cmd` 自动化日志里偶有下一行输入回显先于上一个管道输出（脚本按空闲间隔排空、未等提示符）；真实交互 raw 模式不受影响，命令和返回码本身均正确。

### 0.1.1 常驻服务 `hpmcu-linux`（2026-12-20 01:09，最终 Image #22）

**安装位置**：`/opt/hpmcu-linux/{hpmcu_service.py,hpmcu_hush.py,hpmcu_linux_run.py,hpmcu_ctl.py}`；`hpmcu-linux` 包装脚本安装为 `/usr/bin/hpmcu-linux` 与 `/usr/local/bin/hpmcu-linux`（非交互 SSH 的默认 PATH 是 `/usr/sbin:/usr/bin:/sbin:/bin`，所以 `/usr/bin` 的链接是必要的）。板端直接运行 `hpmcu-linux` 即可。

```text
用法: hpmcu-linux <command>
  start     启动 16 MB HPMCU Linux，加载后立即脱离终端、常驻后台
  enter     将当前终端接到 /dev/ttyHPM0 的真实 tty（别名 console / attach）
  status    显示 running/stopped、reset/boot 寄存器、guest timer ticks/运行时间
  logs      查看启动时捕获的内核 console 日志 /opt/hpmcu-linux/boot.log
  stop      只由 ARM 主动停止：复位 HPMCU 并恢复 SRAM 快照
  restart   stop + start
```

**常驻模型**：

- HPMCU Linux 是真正独立运行的协处理器系统，不依赖 ARM 侧保留一个守护进程。`start` 运行 runner 约 17 s：写 Image/DTB、加载 trampoline+shim、释放复位、保存启动 console 到 `/opt/hpmcu-linux/boot.log`，然后 runner 退出。**之后没有任何 ARM 进程需要活着**；HPMCU 的 PID1、内核线程、hush 都继续跑。状态以 HPMCU reset/boot 寄存器和 SRAM tick 计数器为准。
- guest `/init` 改成 getty 风格循环：挂 devtmpfs/proc/sysfs、`/bin/busybox --install -s`、`hostname hpmcu`，然后
  ```sh
  while true; do
      /bin/busybox hush </dev/ttyHPM0 >/dev/ttyHPM0 2>&1
      hush_rc=$?
      /bin/busybox echo "<6>HPMCU-BOOT: tty session ended (hush rc=$hush_rc); PID1 resident, respawning shell" > /dev/kmsg
      /bin/busybox echo "[hush exited rc=$hush_rc; HPMCU Linux stays resident]" >/dev/ttyHPM0
      /bin/busybox sleep 1
  done
  ```
  PID1 从不退出，所以 hush 的 `exit` 不会触发 “Attempted to kill init”/内核 panic；它只是会话结束哨兵，PID1 1 秒后为下一次 `enter` 准备好新的 hush/prompt。运行中的 `ps` 实测：PID1 `{init} /bin/busybox sh /init` 始终存在，hush 进程号每次新会话变化。
- ARM 侧 `hpmcu_hush.py` 的 `enter`（`--attach-only --keep`）只是临时字节桥：raw 本地终端 ↔ SRAM 输入/输出 ring。它绝不调用 stop/reset；检测到 `[hush exited rc=0; HPMCU Linux stays resident]` 即关闭桥接并返回 ARM shell。若新会话提示符在脱离后由 PID1 重新打印，它留在 TX ring 中供下次 `enter` 读取；桥接在 logout 后不再抢读新 prompt，并有兜底：若 attach 时初始输出没有提示符则发一个空行让 hush 重印。
- 正常交互：`exit` / `Ctrl-D` → hush 退出 → 哨兵 → bridge detach → ARM shell；HPMCU 不重启。本地 `Ctrl-]` 也向 guest 发 `exit` 并立即 detach。若 SSH/终端非正常断开而没有 exit，hush 会保持阻塞等待 tty 输入，HPMCU 仍在；下次 `enter` 可直接继续该会话（或输入 exit 重新登录）。
- `stop` 调用 `hpmcu_ctl.py stop`：assert reset（寄存器读回 `0x1e`）、恢复加载前保存的 SRAM 快照；之后 `status` 返回退出码 3，`enter` 拒绝并提示先 `start`（退出码1），直到再次 `start`。`start` 对已运行实例是幂等的（提示 already running）；`restart` 串行 stop+start。ARM 重启会复位 HPMCU，开机后需重新 `hpmcu-linux start`；目前未把它加入 OpenRC 自动启动（未要求）。

**实测生命周期记录**（原始输出都在 `logs/resident-*.log/.txt`）：

```text
$ hpmcu-linux start
hpmcu-linux: starting resident HPMCU Linux (16 MB, boot wait 17s)...
  == captured 3272 console bytes -> /opt/hpmcu-linux/boot.log ==
  [   10.684159] hpmcucon: ttyHPM0 registered (tty_port + flip buffers, RX poll 10ms, SRAM rings 0xff6f4000/0xff6f5000)
  [   11.079456] Run /init as init process
  [   12.760644] HPMCU-BOOT: minimal BusyBox init, devtmpfs mounted
hpmcu-linux: started in 18.9s; resident and detached from this terminal.
  HPMCU out of reset, boot address 0xff6c0000, timer ticks=1591
  enter with: hpmcu-linux enter   (exit in hush only logs out)
  stop with:  hpmcu-linux stop
$ hpmcu-linux status
hpmcu-linux: running (resident)
  HPMCU reset register: 0x00000000 (out of reset)
  boot address:         0xff6c0000
  timer ticks:          1800  (HZ=100; guest uptime about 18.0 s)
  console:              /dev/ttyHPM0 via 'hpmcu-linux enter'
```

第一次 `enter`（管道喂命令，相当于非交互终端）：

```text
~ # echo FIRST_SESSION_SHELL_PID=$$
FIRST_SESSION_SHELL_PID=22
~ # ls / | head -6
bin dev etc init linuxrc proc          （命令本身正常）
~ # id
uid=0 gid=0
~ # exit
[hush exited rc=0; HPMCU Linux stays resident]
```

`exit` 返回 ARM 后立刻查状态——**系统没关，tick 继续增长**：

```text
hpmcu-linux: running (resident)
  HPMCU reset register: 0x00000000 (out of reset)
  timer ticks:          3228  (HZ=100; guest uptime about 32.3 s)
```

第二次 `enter` 得到全新的 shell，而 PID1 还是同一个：

```text
~ # echo SECOND_SESSION_SHELL_PID=$$
SECOND_SESSION_SHELL_PID=29
~ # ps
  PID USER       VSZ STAT COMMAND
    1 0          720 S    {init} /bin/busybox sh /init
...
   29 0          724 S    /bin/busybox hush
   30 0          704 R    ps
~ # free
              total        used        free      shared  buff/cache   available
Mem:          14096        2860        9684           0        1552        9092
~ # exit
[hush exited rc=0; HPMCU Linux stays resident]
# status: running, tick 4881, guest uptime about 48.8 s
```

在 ARM 上用 `pty.openpty()` 模拟**真正的 raw 交互终端**再次验证 `hpmcu-linux enter`（[logs/resident-pty-raw-session.txt](logs/resident-pty-raw-session.txt)）：`echo RAW_PTY_SESSION_PID=$$`、`test -t 0` 输出 `RAW_PTY_IS_A_TTY`、`ls / | head -4` 成功、`exit` 后 bridge 退出码0并打印 `[hush exited rc=0; HPMCU Linux stays resident]`；随后 status 仍 `running (resident)`、tick 3560。这次重启后首会话 hush 是 PID22（新 boot）。

停止/再启动完整周期也实测：

```text
$ hpmcu-linux stop
hpmcu-linux: stopping resident HPMCU Linux...
  HPMCU reset asserted: 0x0000001e; cache_status=0x00000009
  GPIO3_DR_H=0x00000000; original state restored
hpmcu-linux: stopped (HPMCU held in reset, SRAM state restored)   # rc=0
$ hpmcu-linux status
hpmcu-linux: stopped (HPMCU reset register 0x0000001e)            # rc=3
$ hpmcu-linux enter
hpmcu-linux: not running; use 'hpmcu-linux start' first           # rc=1
$ hpmcu-linux start
... started in 18.9s; resident and detached from this terminal.
  HPMCU out of reset, boot address 0xff6c0000, timer ticks=1590
$ hpmcu-linux status
hpmcu-linux: running (resident) ... timer ticks: 1631 ...
```

**最终状态（01:09）**：板端 `hpmcu-linux status` 为 `running (resident)`，reset register0、boot addr0xff6c0000、tick 持续增长（最后一次查询 7891，约79 s）；ARM `tainted=0`、`MemTotal 42784 kB`、System RAM 到 `0x02ffffff`。你直接 SSH 到 `192.168.66.189` 运行 `hpmcu-linux enter` 即可使用；`exit` 只退出该终端，HPMCU 保持运行；不用时 `hpmcu-linux stop`。

**最终 Image #22**：`31881c6c16c553a4904727b65c2573441ddaa13326cd7024553afe2bfb64ebcb`（2,804,052 B，`#22 Sun Dec 20 01:05:30 CST 2026`）；仅 initramfs 的 `/init` 改成重生循环，内核代码/基址/DTB/trampoline/shim 与 #21 相同。最终 `hpmcu_hush.py` SHA `200fc4dc…a456d6`，`hpmcu_service.py` SHA `989a8a81…a3a5d3`，包装器 `hpmcu-linux` SHA `85204c89…17368c`。启动 console 日志 `logs/console-resident-final.log`，完整会话日志 `logs/resident-start.log`、`resident-session1.txt`、`resident-session2.txt`、`resident-pty-raw-session.txt`、`resident-stop-status.log`、`resident-start-again.log`，校验见 `logs/SHA256SUMS.16m`。

### 0.2 具体改了什么

| 层 | 8 MB | 16 MB（最终） | 文件/说明 |
|---|---|---|---|
| ARM boot DTB（TF） | reserved-memory `hpmcu_ram@3800000` reg `<0x03800000 0x00800000>` | `hpmcu_ram@3000000` reg `<0x03000000 0x01000000>` | `artifacts/tf/boot-patched-v5.dts/.dtb/.img`；其余节点逐项不变，仅 reserved-memory 改动 |
| ARM boot FIT/resource 校验 | v4 哈希 | v5 重新计算 | FIT fdt SHA-256=`7afdc63b590adb31a8037b02f51d7788a3793f33a7dff6d272ddb8d515778565`；resource SHA-256=`d35b34c78aa17a81a39481648af2c1d26ce797368cc8c483e3a734efe9d6f3b2`；resource 内 `rk-kernel.dtb` SHA-1=`6496eade0ed82c0a9fcae5f613f1968b2c1e4f36`（均按整块 0x87c4 槽位计算，含零填充） |
| 内核链接/物理基址 | `PAGE_OFFSET=PHYS_RAM_BASE=0x03800000` | **`0x03000000`** | 修改 `arch/riscv/Kconfig` 的 `!MMU` 默认值以及 `.config` 的 `CONFIG_PAGE_OFFSET`、`CONFIG_PHYS_RAM_BASE`，重新编译全部对象；生成的 `vmlinux.lds` AT 偏移自动变成 `-0x03000000` |
| 内核符号 | `_start=0x03800000` | **`_start=0x03000000`**，`pmp_done=0x03000100`、`_stext=0x03001000`、`_hpmcu_fwd_stub=0x03001c48`、`handle_exception=0x03001c58`、`_end=0x032d1828` | `out/busybox-hush-16m/System.map` |
| HPMCU DTB | `memory@3800000` reg `<0x03800000 0x00800000>` | `memory@3000000` reg `<0x03000000 0x01000000>`；timebase、clint、UART disabled 等不变 | `artifacts/linux-port/out/hpmcu16.dts/.dtb` |
| SRAM trampoline | `jr 0x03800000` | **`jr 0x03000000`**；SP 仍 `0x03FE0000`、DTB 仍 `0x03FF0000`（都在 16 MB 顶部范围内，DTB 占顶 64 KB，初始栈在其下） | `hpmcu/exp/linux_boot16.S`、`linux_boot16.bin`（512 B，SHA `fbda2375…`） |
| RV32A trap shim 转发指针 | `0x03801c48` | **`0x03001c48`** | `FWD_STUB=0x03001c48 hpmcu/exp/shim/build.sh --no-tests`；`shim.bin` SHA `851a2048…`，4260 B |
| 组合 SRAM 固件 | `78e81494…`（基线）/`f7b01024…`（8 MB TTY） | **`eb43f2379f04e2b7a1ed745583b042f4cc06e7f8b13df3a575ee9554300b3dbe`** | trampoline padded 0x1000 + shim，8,356 B；`out/busybox-hush-16m/firmware-linux_boot.bin` |
| ARM 运行器 | `KERNEL_BASE=0x03800000` | **`KERNEL_BASE=0x03000000`** | `hpmcu_linux_run.py`（板端已更新，SHA `173ccd19…`）；`hpmcu_hush.py` 更新了等待时间/detach 语义/说明（SHA `200fc4dc…`），协议不变；新增 `hpmcu_service.py`（`989a8a81…`）提供常驻服务命令 |
| initramfs | 含备份脚本、只有少量 applet 链接 | 干净最小根：只 `/bin/busybox`、`/init`、基本目录；`/init` 挂伪文件系统后运行 **`/bin/busybox --install -s`** 安装全部已编译 applet 的 symlink，再在 `/dev/ttyHPM0` 启动 hush | `hpmcu/exp/rootfs-hush-min/`、`make-hush-initramfs.sh`、`initramfs-hush16.cpio`（688,128 B，SHA `b28c3044…`）；`/init` 为 hush 重生循环；BusyBox 二进制仍为原始 SHA `4a2fb8b4…` |
| 最终 Image | 8 MB TTY #19 `13756752…` | **#22 `31881c6c16c553a4904727b65c2573441ddaa13326cd7024553afe2bfb64ebcb`**，2,804,052 B（#21 `e48dfbd1…` 是扩内存后首次验证版；#22 只更新 initramfs 为常驻重生 `/init`） | `out/busybox-hush-16m/Image`；与板端 sha256 一致 |

**v5 boot 的生成与刷写**：以 v4 镜像为底，只替换 FIT copy A 与 resource copy B 两处 DTB 槽位并重算上述三组摘要；与 v4 相比仅 92 字节不同，全部落在 FIT 头、block0 的 DTB、resource SHA-1/DTB，内核 zImage/logo/rootfs/UBOOT 未动。刷写只涉及 `/dev/mtd3` 的第 0、21 个 128 KB 块；读回整段 4 MB 与 `boot-patched-v5.img` SHA-256 **`e63cc7c236e167f321c52d756c794afcfcdd2fa13d2b4945b39c08fe1be2dc53`** **完全一致**后才重启。完整生成配方在 `out/busybox-hush-16m/16m-relocation.patch`。

> 刷写踩坑记录：板端 `flash_erase <mtd> <start> <count>` 的 `start` 是**字节偏移**，不是擦除块编号。最初传 `21` 实际落进第 0 块，导致第 21 块未擦先写（ECC uncorrectable）且重试时擦掉了 block0；改为 `flash_erase /dev/mtd3 0x2a0000 1` 后重写两块，读回哈希即完全匹配。此类操作必须先读回校验再重启。

### 0.3 当前板端状态与复现（新 IP `.189`）

重启后 DHCP 分配新地址：**`root@192.168.66.189`**（root 登录密码见板端配置；每次重启 IP 可能再变）。当前验证完成状态：ARM `tainted=0`、System RAM `00000000-02ffffff`、`MemTotal=42784 kB`；HPMCU held in reset（`reset=0x1e`、`boot addr=0`）。板端 `/opt/hpmcu-linux/` 已同步最终文件，并保留 `backup-8m/`：

```text
Image                    31881c6c16c553a4904727b65c2573441ddaa13326cd7024553afe2bfb64ebcb  2,804,052 B  (#22, resident)
hpmcu.dtb                c97e86934af361b4ca69178713b29ce8a0dc27b2ce7eaf4a192a23d5aaf08582  1,171 B     (16 MB memory node)
firmware/linux_boot.bin  eb43f2379f04e2b7a1ed745583b042f4cc06e7f8b13df3a575ee9554300b3dbe  8,356 B     (jr 0x03000000 + shim ptr 0x03001c48)
hpmcu_linux_run.py       173ccd19c1bf32014a41f4a9061c0eb31c58f53e531a723c1c18ef7fc9e548d4
hpmcu_hush.py            200fc4dc3be782b7bc6b64a399ad3e7856313baf094226438978995692a456d6
hpmcu_service.py         989a8a811bdcde7ee4bba7db4bb526ed1c5a73ec4b737c73e6c20229b0a3a5d3
hpmcu-linux (wrapper)    85204c898f0bad8d1f80a098300c50ed62ad460b2766e47034097b741617368c
```

复现命令（把 IP 换成实际值；交互模式同前，只是内存更大）：

```sh
export SSHPASS='<board-root-password>'  # set to the board's root password
SSHo=(-o StrictHostKeyChecking=no -o UserKnownHostsFile=/tmp/dsh_known_hosts_189 -o ConnectTimeout=10)
# 交互：hush 自带 ~ # 提示；可直接运行 ls /、id、uname -a、free、ps、cat 等外部 applet
sshpass -e ssh "${SSHo[@]}" root@192.168.66.189 \
  'cd /opt/hpmcu-linux && python3 -u hpmcu_hush.py --boot-wait 17'
# 自动化：
sshpass -e ssh "${SSHo[@]}" root@192.168.66.189 \
  "cd /opt/hpmcu-linux && python3 -u hpmcu_hush.py --boot-wait 17 --cmd 'ls /' --cmd 'id' --cmd 'uname -a' --cmd 'free'"
```

注意固件必须成套使用：**最终 16 MB 套件 = Image `31881c6c…` + hpmcu.dtb `c97e8693…` + firmware `eb43f237…` + runner `173ccd19…` + service `989a8a81…`**（#21 `e48dfbd1…` 仅可作为无重生循环的前一版）。旧的 8 MB Image/shim 不能配新 trampoline；`out/busybox-hush/` 与板端 `backup-8m/` 是 8 MB 阶段历史。若回退，需要同时恢复 ARM boot v4（`out/busybox-hush-16m/boot-patched-v4.img`）以及 8 MB 三件套并重启。

### 0.4 最终 16 MB 产物

主目录 **`artifacts/linux-port/out/busybox-hush-16m/`**：

- `Image`（#22 `31881c6c…`）、`vmlinux`（`31914142…`）、`System.map`（`7582c923…`）、`config`（`8fcbee6c…`）
- `hpmcu16.dts/.dtb`（`c97e8693…`）、`linux_boot16.S/.bin/.elf`、`shim.bin`（`851a2048…`）、`firmware-linux_boot.bin`（`eb43f237…`）、`hpmcucon.c`、`entry.S.hush`、`trap_entry.S.hush`
- `initramfs-hush16.cpio`、`init`、`busybox.original`、`make-hush-initramfs.sh`
- `hpmcu_hush.py`、`hpmcu_service.py`、`hpmcu-linux`、`hpmcu_linux_run.py`、`hpmcu_ctl.py`（板端取回）
- `boot-patched-v5.dts/.dtb/.img`、`boot-patched-v4.img/.dtb`（回退用）
- 旧 #21 首启/外部 applet 验证记录 `session-hush16-final.*`（`logs/`）；最终常驻日志 `resident-*.log/.txt`、`console.log`（=resident 启动日志）、`logs/` 子目录；`firstboot-runner.log`
- `16m-relocation.patch`

工作副本：`hpmcu/exp/build/16m/`、`hpmcu/exp/rootfs-hush-min/`、`hpmcu/exp/linux_boot16.S`、`hpmcu/exp/16m-relocation.patch`、日志 `hpmcu/exp/logs/{session-hush16-final.log,session-hush16-final.txt,console-hush16-final.log,runner-hush16-firstboot.log,SHA256SUMS.16m}`。TF boot 文件同步在 `artifacts/tf/boot-patched-v5.*`；构建日志 `artifacts/linux-port/logs/build21-16m.log`（全量重编）、`build22-16m-final.log`（换最终 initramfs 重链）。

---

## 0A. 8 MB 阶段：真实 TTY + BusyBox hush（2026-12-20）

### 0A.1 实测：`/dev/ttyHPM0` 上的 hush 会话

板子当前运行最终 TTY 镜像（`Image` SHA-256 `137567528e06216001853152330ac1a4612ff681c09df5447962d09cafc11d5b`，2,804,052 B，banner `#19 Sun Dec 20 00:33:54 CST 2026`；入口+shim 固件 SHA-256 `f7b01024489c21938dd9f2e6298d6220235bcab508669cd65e69deea1f6db2f1`）。启动日志（[logs/console-tty-hush.log](logs/console-tty-hush.log)）：

```text
[    0.000000] Linux version 6.1.14-hpmcu ... #19 Sun Dec 20 00:33:54 CST 2026
[    0.000000] Memory: 5188K/8192K available (1496K kernel code, 276K rwdata, 170K rodata, 791K init, 146K bss, 3004K reserved, 0K cma-reserved)
[   10.850089] hpmcucon: ttyHPM0 registered (tty_port + flip buffers, RX poll 10ms, SRAM rings 0xff6f4000/0xff6f5000)
[   11.244782] Run /init as init process
[   12.907157] HPMCU-BOOT: minimal BusyBox init, devtmpfs mounted
[   15.448542] HPMCU-BOOT: /dev/ttyHPM0 present, launching hush on real tty
```

ARM 侧一条命令启动并交互：

```sh
cd /opt/hpmcu-linux
python3 -u hpmcu_hush.py --boot-wait 17
```

实际会话（[logs/session-tty-hush.log](logs/session-tty-hush.log)，原始字节为 CRLF，这里去掉 `\r` 显示）：

```text
~ # echo HELLO_FROM_TTY_HUSH
HELLO_FROM_TTY_HUSH
~ # echo pid=$$ shell=$0
pid=21 shell=hush
~ # test -t 0 && echo stdin_is_a_tty
stdin_is_a_tty
~ # pwd
/
~ # cd /tmp
/tmp # pwd
/tmp
/tmp # export FOO=bar42
/tmp # echo FOO=$FOO sum=$((6*7))
FOO=bar42 sum=42
/tmp # exit
[hush exited rc=0]
```

- 提示符 `~ #`、`/tmp #` 是 **hush 自己在 stdin 为 tty 时打印的**，不是 ARM 桥接脚本伪造。
- 输入行 `echo ...` 是 tty 的 ECHO 回显；输出 `HELLO_FROM_TTY_HUSH` 等是 hush 的 stdout。
- `test -t 0 && echo stdin_is_a_tty` 输出 `stdin_is_a_tty`：`isatty(0)` 为真。
- `[hush exited rc=0]` 是 hush 退出后 `/init` 重新写 tty 发的哨兵，桥接脚本据此自动收尾并复位 HPMCU。

行编辑也用标准 tty 行规程验证：通过输入 ring 原样送入 `echo ABC\x7fD\n`（DEL 退格），tty 回显 `echo ABC^H^[[JD`，hush 实际执行的是 `echo ABD`，输出 `ABD`（[logs/tty-line-editing.log](logs/tty-line-editing.log)）：

```text
~ # echo ABC^H^[[JD
ABD
~ # echo LINE_EDIT_OK
LINE_EDIT_OK
~ # exit
[hush exited rc=0]
```

`^H^[[J` 是 n_tty 的 ECHOE/ECHOKE 擦除回显，真实终端上会表现为退格擦掉字符；最终结果是 `ABD`。说明 canonical 输入行编辑、ECHO、ERASE 等 termios 语义由内核 tty 层正常工作，而不是 hush/桥接脚本自己模拟。

### 0A.2 TTY 驱动实现（`drivers/tty/hpmcucon.c`）

HPMCU 没接物理串口、运行时 8250 probe 也会挂起，所以把上一轮的临时字符设备升级为标准 tty 驱动：

- **设备**：`tty_alloc_driver(1, TTY_DRIVER_RESET_TERMIOS | TTY_DRIVER_REAL_RAW)`，`driver_name="hpmcu_tty"`、`name="ttyHPM"`、type `TTY_DRIVER_TYPE_SERIAL`；`tty_port_link_device()` + `tty_register_driver()` 后 devtmpfs 出现 **`/dev/ttyHPM0`**（major 动态分配）。`init_termios = tty_std_termios`，所以默认是正常控制台 termios：ICANON、ECHO、ICRNL、OPOST/ONLCR、ISIG 等，hush 的提示符和行编辑因此自动工作。
- **tty_port + tty_operations**：`open/close/hangup` 分别调 `tty_port_open/close/hangup`；`tty_port_ops.activate` 启动 RX 轮询 timer，`shutdown` 里 `del_timer_sync()` 停掉。`write/write_room/chars_in_buffer/flush_buffer/set_termios` 实现标准 tty 输出接口（termios 由 n_tty/tty core 实现，本驱动不需要配置 UART 帧格式）。
- **硬件抽象仍是两块 SRAM ring**（各 2048 B）：
  - TX `0xFF6F4000`：HPMCU 写、ARM 读。`tty->ops->write()` 把 tty 层交下来的字节写进 ring 并推进 head；`write_room()` 返回剩余槽位；`chars_in_buffer()` 返回待取字节数。ARM 桥每读走一批就推进 tail 释放空间。RX 轮询 timer 每次顺带 `tty_wakeup(tty)`，通知 tty/n_tty 在 TX ring 有空间后继续写（大输出不会卡死）。
  - RX `0xFF6F5000`：ARM 写、HPMCU 读。`timer_list` 以 `jiffies+1`（HZ=100，即每 10 ms）自续轮询，tty 打开期间每次取最多 64 字节进栈缓冲，再 `tty_insert_flip_string()` → `tty_flip_buffer_push()` 交给标准 tty flip buffer / n_tty 行规程。读数据后才发布已消费的 tail；若 ARM 生产者溢出会重新同步到最近 2048 B。
  - 数据格式：`{ u32 head; u32 tail; u8 data[2048]; }`，head/tail 为自由递增 32 位计数器，槽位 `index & 2047`。
- **中断/流控**：无硬件中断，RX 是 10 ms 轮询（所以按键最多约 10 ms 延迟）；无 RTS/CTS、无 DMA、无 8250 寄存器。这是给无物理串口的 bring-up 环境提供的 in-memory tty。若要更实时可把轮询换 hrtimer 或由 ARM→HPMCU mailbox 中断驱动。
- **`/init`**：挂 devtmpfs/proc/sysfs、设 hostname 后直接

  ```sh
  /bin/busybox echo '<6>HPMCU-BOOT: /dev/ttyHPM0 present, launching hush on real tty' > /dev/kmsg
  /bin/busybox hush </dev/ttyHPM0 >/dev/ttyHPM0 2>&1
  hush_rc=$?
  /bin/busybox echo "<6>HPMCU-BOOT: hush exited rc=$hush_rc" > /dev/kmsg
  /bin/busybox echo "[hush exited rc=$hush_rc]" >/dev/ttyHPM0
  ```

  这相当于参考仓库里 `cttyhack sh </dev/hvc0 >/dev/hvc0 2>&1` 的效果；本机 BusyBox 没编 `cttyhack`，hush 也不是通过 `setsid/TIOCSCTTY` 设成控制终端/前台进程组的会话首进程。因此 **tty 行规程、提示符、回显、行编辑、`isatty`/termios 已验证；完整的作业控制（Ctrl-Z、前后台进程组、`tcsetpgrp`）没有验证**。另外 M-mode-only 的 HPMCU 上，tty 发出的 SIGINT/SIGTSTP 等能否正确送到 `n_tty` 记录的前台进程组也未经压力测试，需要正式的会话/控制终端设置后再声称完整 POSIX job control。
- **ARM 桥 (`hpmcu_hush.py`)**：只搬字节。交互 TTY 模式用 `termios`/`tty.setraw()` 把本地终端设成 raw，逐键转发到 RX ring，同时把 TX ring 输出原样写到 stdout；可处理退格、方向键等转义序列。支持 `--cmd` 非交互执行和管道输入；输入 `exit` 或本地 `Ctrl-]` 结束，收到哨兵后自动 `hpmcu_ctl.py stop`。调试/自动化不需要本地 raw 时，`--cmd` 直接发整行，同样经过 guest tty 行规程。
- 上一轮 #16 的 `hpmcucon` 临时字符设备（无 termios、hush 无自带提示符、桥接脚本伪造 `hpmcu-hush> ` 提示）已被本版 tty 驱动取代；旧版源码/产物保留在 `out/busybox-hush/pre-tty-char-console/` 和 `logs/…-hush-interactive*`、`logs/…-hush-poc*` 作为演进记录。

### 0A.3 为什么还是原版 BusyBox：内存账与 M-mode 更正

- 原 `/bin/busybox`（684,648 B bFLT，未改一字节）本身能在 8 MB 内加载。上一轮 OOM 是因为原 1.41 MB initramfs 把所有测试文件解压进 ramfs 造成碎片化；本轮只保留 BusyBox、少量 applet 链接、`/init` 和测试文件，归档约 675 KB，内核 `Image` 2.80 MB，启动后 `Memory: 5188K/8192K available`，BusyBox 的 712,704 B order-8 连续分配成功。
- **硬件探针更正**：`mstatus.MPP` 硬连为 M（写 `0x80`/`0x1880` 都读回 `0x1880`），HPMCU 无法进入 U 模式；上一轮“U-mode 小程序”实际也是 M 模式。`mtvec` 低 6 位被清零（写 `0x12345678` 读回 `0x12345640`），`mscratch/mepc/mtval` 全宽可读写，`mcycle` 是递增计数器，`mhpmcounter3` 不可写。
- **为使 BusyBox syscall 工作而做的内核/shim 修复**（沿用上一轮已完成部分）：
  1. shim 入口不再经 `mtvec` 往返 KS（会截断低 6 位），改为把完整 KS 暂存在全宽 `mtval` 并从 `mtvec` 取固定基址；完整恢复 `mscratch`。代价：转发给 Linux 的普通 fault 不保留硬件原始 `mtval`（记 0；模拟 A misaligned 分支自行填），syscall/中断不受影响。旧 Unicorn 测试中断言 forward 原始 mtval 的用例不适用于新版入口；见 `shim/README.md` 顶部更正。
  2. 内核 `entry.S` 用 `mscratch` 原有约定识别用户/内核来源，把软件保存的 `PT_STATUS.MPP` 清零让用户 trap 走用户返回路径；把用户来源的 `mcause=11`（M-mode ecall）规范化为 `EXC_SYSCALL(8)` 交给原有 syscall 分派。内核自身 trap 仍是 MPP=M / 原 cause。
- **依然存在的内存限制**：父 BusyBox 常驻约 720 KB 后，剩余约 2.3 MB 被碎成最大 512 KB 块；hush 派生第二个 BusyBox 进程（外部 applet）仍失败：

  ```text
  [   19.557021] nommu: Allocation of length 712704 from process 27 (busybox) failed
  [   19.864896] binfmt_flat: Unable to allocate RAM for process text/data, errno -12
  Normal free:2344kB ... Normal: ... 1*512kB (U) 0*1024kB ... = 2344kB
  ```

  证据见 [logs/console-hush-poc.log](logs/console-hush-poc.log)（那是 #14 字符控制台阶段执行显式 hush 脚本时跑外部 `id`/`uname` 的记录；tty 版内存占用相同，限制不变）。所以现在能交互使用 hush 的**内建命令**（echo/printf/export/cd/pwd/read/算术/流程控制等），但 `ls`、`cat`、`mount` 等需要外部进程的 applet 还不能用。
- **本轮仍未新编译更小的 BusyBox**。要完整 shell 的后续路径：A) 预留扩到16 MB并重新链接/改 DTB/重启；B) 用 RV32 noMMU bFLT 工具链编译总分配≤512 KB 的极简 BusyBox；C) rootfs 放 SD/TF 按需读。详见上一轮分析，尚未执行。

### 0.3.1 为什么 `ls` 报 `Segmentation fault`（exit 139），而不是干净的 Out of memory

2026-12-20 00:42 在最终 TTY 镜像上重现：交互执行 `ls` 得到 `Segmentation fault`，`echo $?` 为 **139**（128+SIGSEGV=11）；随后 `pwd`/`echo` 仍正常，hush 没死。同一时刻 HPMCU SRAM 内核日志 ring（[logs/ls-repro-kernel-ring.log](logs/ls-repro-kernel-ring.log)）明确记录了 OOM 路径：

```text
[   16.488593] ls: page allocation failure: order:8, mode:0xcc0(GFP_KERNEL), nodemask=(null)
[   16.513877] CPU: 0 PID: 22 Comm: ls Not tainted 6.1.14-hpmcu #19
...
[   16.874480] Normal free:3000kB ... unevictable:720kB ...
[   16.947678] Normal: 0*4kB 1*8kB (U) 1*16kB (U) 3*32kB (U) 5*64kB (U) 4*128kB (U) 4*256kB (U) 2*512kB (U) 0*1024kB 0*2048kB 0*4096kB = 3000kB
...
[   17.057013] nommu: Allocation of length 712704 from process 22 (ls) failed
[   17.352948] binfmt_flat: Unable to allocate RAM for process text/data, errno -12
```

- **根因确实是内存不足，但准确说是“没有 1 MB 连续物理块（order-8）”**：`/bin/ls` 是指向 BusyBox 的 symlink，执行它要 fork/exec 一个新的 BusyBox FLAT 进程，需要再分配约 712,704 B；空闲总量虽有 3000 kB，但最大连续块只有 512 kB（其中约 720 kB 是父 BusyBox 的 unevictable 内存）。`alloc_pages_exact()` 的 order-8 请求失败，返回 `-ENOMEM`。
- **为何显示 SIGSEGV**：`fs/binfmt_flat.c` 的 `load_flat_file()` 在真正分配 text/data **之前**先调用 `begin_new_exec()`，它把 `bprm->point_of_no_return=true` 并执行 `exec_mmap()` 释放旧地址空间。之后分配失败返回 `-ENOMEM`；`fs/exec.c` 的 `bprm_execve()` 在出错收尾时规定，一旦过了不可返回点就必须让进程以 SIGSEGV 终止（`force_fatal_sig(SIGSEGV)`），不能回到旧用户态。父 shell hush 看到子进程被信号 11 杀死，就打印 `Segmentation fault`，`$?=139`。
- 所以这不是 `ls` 代码越界、不是 TTY 驱动或 shim/trap 的错误，也不是内核随机崩溃；换任何外部 BusyBox applet（`id`、`uname`、`cat`…）都会走同一路径。要让它可用，只有扩大连续内存（如 16 MB 预留）或让新进程的 FLAT 分配降到 ≤512 KB（重编极小 BusyBox），或把可执行文件放外部存储按需映射。

### 0A.4 复现与当前状态（历史：当时 IP .100 / 8 MB）

板端 `/opt/hpmcu-linux/` 当前状态：

```text
Image                    137567528e06216001853152330ac1a4612ff681c09df5447962d09cafc11d5b  2,804,052 B
firmware/linux_boot.bin  f7b01024489c21938dd9f2e6298d6220235bcab508669cd65e69deea1f6db2f1  8,356 B（新 shim+M-mode 内核版本）
hpmcu_hush.py            b1e2bebea347ed1381751d87d2c5ba392d249811ba9ac45fbea8ebc9a64ec69b
```

ARM 上（每次重启后 IP 可能变；当前 `.100`）：

```sh
export SSHPASS='<board-root-password>'  # set to the board's root password
SSHo=(-o StrictHostKeyChecking=no -o UserKnownHostsFile=/tmp/dsh_known_hosts_100 -o ConnectTimeout=10)
# 交互式（本地终端 raw，hush 自己出 ~ # 提示）：
sshpass -e ssh "${SSHo[@]}" root@192.168.66.100 \
  'cd /opt/hpmcu-linux && python3 -u hpmcu_hush.py --boot-wait 17'
# 非交互脚本化（命令经真实 tty，有回显/行编辑/提示符）：
sshpass -e ssh "${SSHo[@]}" root@192.168.66.100 \
  "cd /opt/hpmcu-linux && python3 -u hpmcu_hush.py --boot-wait 17 --cmd 'echo hi' --cmd 'test -t 0 && echo TTY' --cmd 'pwd'"
```

交互模式可试 `echo hello`、`test -t 0 && echo TTY`、`printf 'ABC\bD\n'`（退格在终端里实时擦除）、`cd /tmp`、`pwd`、`export`；`exit` 或 `Ctrl-]` 结束并自动复位 HPMCU。当前验证结束状态：HPMCU held in reset（`reset=0x1e`、`boot addr=0`），ARM `tainted=0`、`MemTotal=50912 kB`、`CmaTotal=4 kB`。旧字符控制台 `hpmcu_hush.py` 版本不兼容新 tty 镜像（会读不到输出），板端已更新为新版。

### 0A.5 8 MB 阶段文件

- **最终 TTY 构建**：`artifacts/linux-port/out/busybox-hush/`：`Image`（`13756752…` #19）、`vmlinux`（`d6df098c…`）、`System.map`（`9a8e5f45…`）、`hpmcucon.c`（TTY 驱动）、`hush-mmode-tty.patch`、`entry.S.hush`、`trap_entry.S.hush`、`shim.bin`、`firmware-linux_boot.bin`、`initramfs-tty-hush.cpio`、`init`、`hpmcu_hush.py`（raw bridge）、`session.log`（含 CRLF 原始会话）、`console.log`。旧字符版放在 `pre-tty-char-console/`。
- **工作副本**：`hpmcu/exp/build/tty-hush/`（同上最终件 + `line-editing.log`）。
- **日志**：`logs/session-tty-hush.log`、`logs/console-tty-hush.log`、`logs/tty-line-editing.log`；历史：`logs/session-hush-interactive.log`、`logs/console-hush-interactive.log`、`logs/console-hush-poc.log`、`logs/runner-hush-poc.log`。
- **校验**：`logs/SHA256SUMS.tty-hush`；`logs/SHA256SUMS.hush-interactive` 为旧字符版。
- **源码**：`artifacts/linux-port/src/linux-6.1.14/`：`drivers/tty/hpmcucon.c`（最终 TTY 驱动，`drivers/tty/Makefile` 的 `obj-y += hpmcucon.o`）、`arch/riscv/kernel/entry.S`；`hpmcu/exp/shim/src/trap_entry.S`；`hpmcu/exp/hpmcu_hush.py`；增量补丁 [hush-mmode-tty.patch](hush-mmode-tty.patch)。
- **第一轮基线仍保留**：`artifacts/linux-port/out/Image`（`002a1a26…`，极小 `USER\nOK\n` 程序）和 `out/hpmcu-linux-sli.bin`（旧 shim `78e81494…`）。注意固件配对：**旧内核用旧 shim，新 TTY 内核用新 shim `f7b01024…`**，不要混用。回到基线只需把这两份拷回板端 `Image` 与 `firmware/linux_boot.bin`。

---

## 1. 第一轮基线：8 MB 原生启动 + 极小 FLAT 程序（2026-12-19 23:45）

> 说明：以下第一节至第六节保留第一轮记录。其中“U-mode/用户态程序”的措辞请按第 0.3 节更正为“内核加载的 M-mode userspace FLAT 程序”；“不是 BusyBox 交互系统/没有 shell”描述的是基线镜像，最新交互 hush 见第 0 节。

板子当前：`root@192.168.66.100`（每次重启 DHCP 可能变），ARM 仍是原 Alpine Linux，`MemTotal=50912 kB`、`CmaTotal=4 kB`、NPU 未加载、HPMCU 已复位；TF 启用 + 预留 8 MB 的 boot v4 生效中。ARM 侧 `tainted=0`。

---

### 第一轮结果一眼看懂

成功那次启动的内核日志镜像（[logs/console-success.log](logs/console-success.log) 节选）：

```text
[    0.000000] Linux version 6.1.14-hpmcu (mayx@MayxdeiMac.local) (riscv-none-elf-gcc (xPack GNU RISC-V Embedded GCC x86_64) 15.2.0, GNU ld ... 2.45) #9 Sat Dec 19 23:42:47 CST 2026
[    0.000000] Machine model: Luckfox Pico Plus HPMCU RV1106 noMMU Linux
[    0.000000] Forcing kernel command line to: rw earlycon=uart8250,mmio32,0xff4c0000 console=ttyS0,115200n8
[    0.000000] earlycon: uart8250 at MMIO32 0xff4c0000 (options '')
[    0.000000] printk: bootconsole [uart8250] enabled
[    0.000000] Zone ranges:
[    0.000000]   Normal   [mem 0x0000000003800000-0x0000000003ffffff]
[    0.000000] Memory: 4484K/8192K available (1495K kernel code, 280K rwdata, 170K rodata, 1492K init, 145K bss, 3708K reserved, 0K cma-reserved)
[    0.000000] riscv-intc: 32 local interrupts mapped
[    0.000000] clint: clint@ff1e0000: timer running at 1000000 Hz
[    0.000000] clocksource: clint_clocksource: mask: 0xffffffffffffffff max_cycles: 0x1d854df40, max_idle_ns: 3526361616960 ns
[    0.000187] sched_clock: 64 bits at 1000kHz, resolution 1000ns, wraps every 2199023255500ns
[    0.065948] Console: colour dummy device 80x25
[    0.082050] Calibrating delay loop (skipped), value calculated using timer frequency.. 2.00 BogoMIPS (lpj=10000)
...
[    1.618472] clocksource: Switched to clocksource clint_clocksource
[    3.850548] workingset: timestamp_bits=30 max_order=11 bucket_order=0
[   15.265855] Serial: 8250/16550 driver, 1 ports, IRQ sharing disabled
[   15.494489] Warning: unable to open an initial console.
[   15.926499] Freeing unused kernel image (initmem) memory: 1492K
[   15.942545] This architecture does not have kernel memory protection.
[   15.960399] Run /init as init process
```

同一轮 ARM runner 在强制复位 HPMCU 前读到：

```text
timer tick counter=3092, clockevent_start_marker=0x48440000, extra=0x0/0x0
initcall log count=113, last addresses: ... 039872c4 039876e0
user-mode marker @0xFF6F2800: hex=555345520a4f4b0a ascii=b'USER\nOK\n'
HPMCU reset reg=0x0 cache_status=0x8 tainted=0
```

- `timer tick counter=3092`：HZ=100，约 30.9 秒内持续收到 SCR1 timer 中断；`extra=0/0` 指没有遗留报警标记。
- `Run /init as init process`：内核已经完成 console/timekeeping/scheduler/initcalls/initramfs 挂载，尝试执行 `/init`。
- **`USER\nOK\n`**：这不是内核日志，而是 PID 1 用户态程序直接写 HPMCU SRAM `0xFF6F2800` 的 marker。runner 读到 ASCII `USER\nOK\n`，证明 RISC-V 用户态 FLAT 程序确实在 HPMCU 上加载并执行了；随后它死循环到 runner 复位，期间没有 Oops/panic。
- 完整 runner 记录：[logs/runner-success.log](logs/runner-success.log)；原版 BusyBox 因 8 MB 内存不足失败的记录：[logs/runner-busybox-oom.log](logs/runner-busybox-oom.log)。

---

## 2. 8 MB 阶段 DDR 预留（历史；最终已扩为 16 MB，见第 0 节）

在 TF v3 补丁基础上给两份 DTB 增加了：

```dts
reserved-memory {
    #address-cells = <1>;
    #size-cells = <1>;
    ranges;
    hpmcu_ram@3800000 {
        reg = <0x03800000 0x00800000>;   /* 64 MB DDR 的最高 8 MB */
        no-map;
    };
};
```

`artifacts/tf/boot-patched-v4.img`（SHA-256 `a4a403a48f58f77c5bfa213f97358d4a4d2c01ef242963df1230be653670ff9f`）写入 boot 并读回校验一致。实测：

```text
/proc/iomem: 00000000-037fffff : System RAM
/proc/meminfo: MemTotal 50912 kB, CmaTotal 4 kB
/proc/device-tree/reserved-memory/hpmcu_ram@3800000/reg = 0x03800000 0x00800000
/sys/class/mmc_host/mmc1 仍存在（TF 不受影响）
```

**内存布局（HPMCU Linux 视角）**

| 物理地址 | 用途 |
|---|---|
| `0x03800000..0x03801xxx` | 内核 head/早期文本（`_start=0x03800000`, `_stext=0x03801000`, `pmp_done=0x03800100`） |
| `0x03801c48` | `_hpmcu_fwd_stub` |
| `0x03801c58` | `handle_exception` |
| … | 内核 text/data/bss；`_end≈0x03b81748`（最终 initramfs 版本） |
| `0x03FF0000..0x03FF047B` | DTB（1147 B 原始，最终 noserial 版 1171 B，加载到同一地址，留有 64 KB 页） |
| `0x03FFF000` 附近 | trampoline 的初始栈顶 `0x03FE0000` 以下/以上；Linux 很快切自己的栈 |
| `0x03800000..0x03ffffff` | 全部 8 MB 只属于 HPMCU；ARM 的 allocator 不碰 |

`/dev/mem` 普通写实测对 HPMCU **立即可见**（早期用 SRAM 探针验证过 ARM 写入 `0x03800020` 等值），所以 ARM runner 可以直接把 Image/DTB 写进预留 DDR；之前直接设 boot_addr 失败的真正原因未完全定位，后来统一采用稳定的 SRAM trampoline 方案。

---

## 3. 启动链与固件

```
上电后由 ARM U-Boot 正常启动 Alpine（HPMCU 保持复位）
        │
ARM root 运行 /opt/hpmcu-linux/hpmcu_linux_run.py
        ├─ 把 Image 写入 0x03800000、DTB 写入 0x03FF0000（/dev/mem）
        ├─ 清零 SRAM 调试/日志区
        └─ hpmcu_ctl.py load firmware/linux_boot.bin（8356 B -> SRAM 0xFF6C0000）
                 │
HPMCU: 0xFF6C0000 linux_boot（120 B 代码 + padding；early_trap 在 0xFF6C0100）
       ├─ 启动 SCR1 timer：CTRL=1, DIV=296, MTIME=0, MTIMECMP=0xffffffffffffffff
       ├─ mtvec = early_trap（256B 对齐；记录任何早期异常到 SRAM 0xFF6F2100）
       ├─ a0=0（hartid）, a1=0x03FF0000（DTB）, sp=0x03FE0000
       └─ jr 0x03800000
                 │
Linux 6.1.14-hpmcu（非标准 RV32IMA 内核，无 MMU）
       ├─ head.S: reset_regs / PMP probe（pmp_done 对齐到 0x03800100）/ clear BSS
       ├─ setup_vm（nommu: dtb_early_va=0x03FF0000）
       ├─ setup_trap_vector: mtvec = 0xFF6C1000（SRAM 中的 A 扩展 trap shim）
       ├─ start_kernel … 全部 initcalls；SCR1 timer tick 正常；8250 等驱动
       ├─ console 仅 earlycon uart8250@0xFF4C0000，输出镜像到 SRAM ring
       └─ /init（34 KB bFLT）运行于用户态，写 SRAM marker，循环
                 │
ARM runner 轮询 SRAM ring/里程碑/用户 marker；到时 hpmcu_ctl.py stop 复位并恢复 SRAM
```

### 3.1 SRAM 布局（0xFF6C0000..0xFF700000，256 KB）

| 地址 | 内容 |
|---|---|
| `0xFF6C0000` | trampoline `_start`（timer/mtvec/a0/a1/jr） |
| `0xFF6C0100` | `early_trap`（256B 对齐的临时异常记录器） |
| `0xFF6C1000..0xFF6C20A4` | RV32A trap shim `shim.bin`（4260 B），`_hpmcu_trap_entry` 精确在 `0xFF6C1000` |
| `0xFF6C1800` | shim 交接槽：原始 `t0` |
| `0xFF6C1804` | forward stub 指针 = `0x03801c48` |
| `0xFF6C1810..` | shim 私有 2 KiB handler 栈、trap frame |
| `0xFF6F0000` | debug ring head（u32） |
| `0xFF6F0004..0xFF6F1003` | 4 KiB console 镜像 ring |
| `0xFF6F2000..0xFF6F20FC` | 启动阶段 breadcrumbs（`0x48440000+idx`） |
| `0xFF6F2100..0xFF6F210C` | early trap 记录 `[mcause,mepc,mtval,mstatus]`（成功启动时为 0） |
| `0xFF6F2180` | timer IRQ 计数 |
| `0xFF6F2184` | clockevent starting 标记 |
| `0xFF6F2200` | initcall 日志：count，后接各 `do_one_initcall(fn)` 地址 |
| `0xFF6F2800..` | 用户态程序写入的 marker：`USER\nOK\n` |

固件镜像：`artifacts/linux-port/out/hpmcu-linux-sli.bin`（8356 B，SHA-256 `78e81494…`）= `linux_boot.bin` padded 到 `0x1000` + `shim.bin`（SHA-256 `003d2314…`）。

### 3.2 RV32A trap shim（因为 HPMCU 没有 A 扩展）

- 编译工具 xPack GCC 15.2，`-march=rv32im_zicsr`，静态检查无 `lr/sc/amo` 指令。
- 处理所有 RV32A：`lr.w/sc.w` 与 9 种 AMO，单 hart reservation；非法/其他异常转发给 Linux。
- 内核只改两处：`setup_trap_vector` 把 `la a0, handle_exception` 改成 `li a0, 0xFF6C1000`；`entry.S` 在 `handle_exception` 前加 `_hpmcu_fwd_stub`：
  ```asm
  ENTRY(_hpmcu_fwd_stub)
      li  t0, 0xFF6C1800
      lw  t0, 0(t0)
      j   handle_exception
  END(_hpmcu_fwd_stub)
  ```
- 来源/测试：`hpmcu/exp/shim/`。x86_64 C 单元/差分测试 134,484 checks PASS；用 Unicorn 动态跑真实 `shim.bin` 1084 checks PASS（含所有 AMO、LR/SC、rd=x0、t0/t1/clobber、kernel/user mstatus、forward 32 GPR+CSR bit-exact）。主机测试见 [shim/README.md](shim/README.md)。
- **注意**：主机验证不等同于完整用户态压力测试。实测我们的极小用户程序循环期间 timer tick 持续、无 Oops；但 shim 用 `mtvec` 暂存 `mscratch`，若 SCR1 对 mtvec 低位有 WARL 截断，理论上可能影响非零 `mscratch`（用户态 trap）恢复。目前硬件短跑未见问题，正式用户态移植应消除该假设。

---

## 4. 内核重编：关键修改

源码 `artifacts/linux-port/src/linux-6.1.14`；主机 macOS x86_64，工具 xPack GCC 15.2.0 + GNU make 4.4.1（自建于 `artifacts/linux-build/host-tools/bin`）+ HOSTCC=Apple clang。

```sh
W=$PWD
export PATH="$W/artifacts/linux-build/host-tools/bin:$W/third_party/xpack/xpack-riscv-none-elf-gcc-15.2.0-1/bin:$PATH"
make -j4 ARCH=riscv CROSS_COMPILE=riscv-none-elf- HOSTCC=clang \
     HOSTCFLAGS="-I$W/artifacts/linux-port/host-compat/include" Image
```

最终镜像：`artifacts/linux-port/out/Image`，3,524,948 B，SHA-256 **`002a1a26ce5fa68a42e34babb1da6509a547b3550543baf930dd93b930365668`**（与同树 `out/vmlinux`、`out/System.map` 对应；已上传到板端并 sha256 逐字节核对一致，两次干净启动均成功；banner `#9 Sat Dec 19 23:42:47`）。

| 类别 | 修改 | 原因 |
|---|---|---|
| RV32 nommu | 应用 cnlohr/buildroot 针对 Linux 6.1.14 的 `0001-Experimental-RISC-V-32-bit-No-MMU-support.patch`（`arch/riscv/Kconfig`、`uapi/asm/unistd.h`） | 上游 `ARCH_RV32I` 默认 `select MMU`，否则 olddefconfig 会强制 MMU/SBI/RISCV_TIMER |
| 地址 | `CONFIG_PAGE_OFFSET=0x03800000`（Kconfig 的 `!MMU` 默认也改成该值，否则 olddefconfig 会重置回 0x80000000）；`CONFIG_PHYS_RAM_BASE_FIXED=y`, `CONFIG_PHYS_RAM_BASE=0x03800000` | `vmlinux.lds.S` 的 `LOAD_OFFSET=KERNEL_LINK_ADDR=PAGE_OFFSET`；必须按物理基址链接，否则 Image 在 0x80000000、HPMCU 取不到 |
| 基本配置 | RV32I + M（编译器 `-march=rv32ima_zicsr_zifencei_zicbom_zihintpause`），无 C/FPU、SMP=n、MODULES=n、NOMMU、M-mode、HZ=100、PERIODIC tick、无 DEBUG_INFO；继承 cnlohr custom_kernel_config，内建 initramfs、无外部 root | 小体积、无 SBI/PLIC/MMU |
| 定时器 | `drivers/clocksource/timer-clint.c`：`CLINT_TIMER_CMP_OFF=0x10`、`CLINT_TIMER_VAL_OFF=0x8`；`clint_send_ipi/clint_clear_ipi` 改为空操作 | SCR1 timer 在 `0xFF1E0000`，不是标准 CLINT；`base+0` 是 TIMER_CTRL，原 `clint_clear_ipi` 会关掉定时器 |
| DTB | `memory@3800000 reg=<0 0x03800000 0 0x00800000>`；`timebase-frequency=<1000000>`；`clint@ff1e0000` 兼容 CLINT；`riscv,isa="rv32imc"` / `mmu-type="riscv,none"`；串口 `uart@ff4c0000` 最终 `status="disabled"` | 只描述 HPMCU 的 8 MB 和真实外设；最终 no-serial-probe 版为 `out/hpmcu.dts` / `out/hpmcu.dtb`（保留串口 enabled 的版本为 `out/hpmcu-serial-enabled.dts`） |
| 控制台 | 仅 earlycon：内核内建 cmdline `rw earlycon=uart8250,mmio32,0xff4c0000 console=ttyS0,115200n8`；`8250_early.c` 镜像到 SRAM ring；`8250_port.c` 的普通 console write 也镜像（后续备用）；不强制 earlycon 波特率（显式 `,115200n8` 会把 UART2 重编程成 1.5 Mbaud，破坏 ARM 的 115200） | 物理串口没接到我们，SRAM ring 作为可远程读取的日志通道；早期 8250 参数兼容 ARM 共享 UART2 |
| 对齐坑 | `head.S` 的 `pmp_done` 从 `.align 2` 改为 `.balign 256`；trampoline `early_trap` 也 256B 对齐 | 实测 mtvec 指向未对齐的 `0x038000a4` 时，PMP CSR trap 没落到 pmp_done（疑似低 8 位被 WARL 截断），内核在 0x03800000 起循环；对齐到 0x03800100 后通过。shim 入口 `0xFF6C1000` 天然 256B 对齐 |
| 用户态 init | 使用 `initramfs-userhello.cpio`：在原 cnlohr initramfs 基础上只把 `/init` 换成已有 34,388 B 的 `root/hello_linux` bFLT，并把入口 0x44 处指令 patch 成写 SRAM 0xFF6F2800 的 36 字节 RV32I 死循环（源码 `user_hello.S`，无任何 syscall/依赖） | 8 MB 下 BusyBox 的 712704 B 分配失败；34 KB 的 flat 程序能映射运行，直接写 SRAM 证明用户态执行 |
| 调试辅助（最终 PoC 仍包含） | `init/main.c`：`HPMCU_TRACE(idx)` 写 SRAM 里程碑；`do_one_initcall` 记录尝试的 fn 地址到 0xFF6F2200；`timer-clint.c` tick 计数/clockevent 标记；`head.S` 早期 breadcrumbs | 无物理 JTAG/串口下的定位手段。不是每个都必要；保留供复现/继续开发，生产移植可删 |

主机适配（只影响构建，不影响目标代码）：`host-compat/include/elf.h`（macOS 无 elf.h，取 glibc 头，经 `HOSTCFLAGS` 注入）；`scripts/mod/file2alias.c` 在包含 modpost 头后 `#ifdef __APPLE__ #define uuid_t linux_uuid_t` 规避 Darwin SDK 的 `uuid_t` 冲突。详见 `artifacts/linux-port/patch/`。

**调试路径（供参考）**：最初无输出 → 在 `head.S` 加 breadcrumbs 发现只到 `_start_kernel` 入口 → 细分里程碑发现 reset_regs/PMP 后不前进 → 256B 对齐 pmp_done 后全部走到 start_kernel → 加 start_kernel/rest_init/kernel_init 里程碑和 initcall 日志，发现卡在 `of_platform_serial_driver_init`（运行时 8250 probe 在 `console [ttyS0] enabled` 后不再返回）→ DTB 设 uart disabled、仅保留 earlycon → 启动到 `Run /init`，暴露出 BusyBox 的 order-8 712704 B 分配失败 → 改 initramfs 为 34 KB 用户程序 → 成功。

---

## 5. 限制与后续工作

1. **不是完整 BusyBox/Linux 发行版。** 8 MB 下原 initramfs `/init`（BusyBox 684,648 B bFLT）在 `binfmt_flat` 需要一次 order-8（约 1 MB 连续）分配，日志 `nommu: Allocation of length 712704 from process 1 (init) failed`、`binfmt_flat: Unable to allocate RAM for process text/data, errno -12`，随后 `No working init found` panic。最终 PoC 因此换成自制的极小用户程序。要跑 BusyBox，建议把预留区扩到 **16 MB 或更多**并重新链接内核（当前内核/基址为 8 MB 设计；扩到低地址需重编/重刷 DTB，本轮未做），或进一步缩减用户态/内核调试代码。
2. **没有交互串口。** 最终 DTB `uart@ff4c0000` 为 `disabled`，只靠 earlycon 输出并镜像到 SRAM；8250 运行时 probe 为何挂起（共享 UART2 与 ARM ttyFIQ、DMA/clock/irq=0 等）尚未根治，故没有 `/dev/ttyS0`、没有 shell 输入输出；`Unable to open an initial console` 是预期。恢复真实 ttyS0/交互 shell 是下一步。
3. **用户态只有最小 FLAT 循环程序。** 无 libc、无文件系统写入、无网络/存储/摄像头/NPU；这不是实用系统，只是“Linux 内核 + 用户态确实在 HPMCU 原生执行”的最小证明。
4. **Cache 仍在复位 bypass 状态。** 全程 uncached，能跑但慢（到 init 约 15.6 s；30 秒 tick≈3090）。未启用 SCR1 16 KB Cache（`0xFF640000` 初始化、写回 flush/一致性尚未做）；启用后可望大幅加速，但还要处理与 ARM 共享数据一致性及 shim 代码在 SRAM 的访问属性。
5. **由 ARM 托管启动。** ARM Alpine 正常运行并用 `/dev/mem` 加载/复位 HPMCU；HPMCU 不是上电主核，ARM 重启后 HPMCU 不保留运行状态。它不是独立替代 Alpine 的系统。
6. **调试代码在内核里。** 含 SRAM 写和日志，属 bring-up 镜像；对外设/内存的访问按 bare-metal 假定，不适合直接当产品内核。
7. **用户态 trap/shim 稳定性需更多测试。** 见 3.2 的 mtvec/mscratch 注记；短时间极小用户循环未暴露问题，但正式跑 BusyBox/多进程前应修正 shim 不依赖 mtvec 低位暂存，并做长时间压力测试。
8. **交付镜像的完整性**：`out/Image`、`out/vmlinux`、`out/System.map` 均来自同一干净构建（Image SHA-256 `002a1a26…365668`），并已在板端用 `sha256sum` 核对运行。调试中曾出现一次大文件传输到板端后有 13 字节损坏（位于启动不执行的 `online_store`/`device_move`，那次仍能启动但二进制非法）；该副本已弃用，最终全部用校验一致的干净镜像重跑并重新采集日志。

---

## 6. 交付物与复现

### 6.1 文件

- 最终内核：`artifacts/linux-port/out/Image`（SHA-256 `002a1a26…365668`）
- 主机 vmlinux/符号/配置：`artifacts/linux-port/out/{vmlinux,System.map,.config}`
- 最终 DTB/DTS（无运行时串口 probe）：`artifacts/linux-port/out/{hpmcu.dtb,hpmcu.dts}`；仅启用 earlycon 所需 cmdline 内建在内核
- 组合固件：`artifacts/linux-port/out/hpmcu-linux-sli.bin`（trampoline+shim，SHA-256 `78e81494…`）、`hpmcu-a-shim.bin`
- initramfs：`out/initramfs-userhello.cpio`（最终，SHA-256 `abf822dd…`）；原 cnlohr initramfs 保留在 `hpmcu/exp/build/initramfs-original.cpio`、`artifacts/linux-port/initramfs-original-cnlohr.cpio`；原 `root/hello_linux` 在 `/tmp/hello_original.bflt`（临时）及 `hpmcu/exp/build/initramfs-original.cpio` 中可提取
- 源码/补丁：`artifacts/linux-port/src/linux-6.1.14`（最终树）、`artifacts/linux-port/patch/`、`research-hpmcu-linux*.md`、`hpmcu/exp/shim/`、`hpmcu/exp/linux_boot.S`、`user_hello.S`、`hpmcu-noserial.dts`
- 日志与校验：`hpmcu/exp/logs/`（console/runner/SHA256SUMS）
- 早期 8 MB 原生 DDR 探针：`hpmcu/exp/{ddr_sram_probe.S,ddr_probe.S,ddr_stage1.S}`、`artifacts/tf/boot-patched-v4.img`

板端持久化：`/opt/hpmcu-linux/`（最终 `Image`、`hpmcu.dtb`、`hpmcu-noserial.dtb`、`hpmcu-serial-enabled.dtb`、`hpmcu_ctl.py`、`hpmcu_linux_run.py`、`firmware/linux_boot.bin`）；`/opt/hpmcu-test/` 为早期探针；`/opt/tf/tools/bin` 保留 flash 工具。

### 6.2 复现（历史：8 MB 基线 `.100`）

```sh
export SSHPASS='<board-root-password>'  # set to the board's root password
SSHo=(-o StrictHostKeyChecking=no -o UserKnownHostsFile=/tmp/dsh_known_hosts_100 -o ConnectTimeout=10)
sshpass -e ssh "${SSHo[@]}" root@192.168.66.100 \
  'cd /opt/hpmcu-linux && python3 -u hpmcu_linux_run.py --seconds 32'
```

runner 会：先 `stop` 清理旧状态 → 写 Image/DTB 到 DDR → 清零 SRAM 调试区 → `hpmcu_ctl.py load firmware/linux_boot.bin` → 轮询 ring 实时打印内核日志 → 打印 breadcrumbs/early_trap/tick/initcall/用户 marker → `stop` 复位 HPMCU 并恢复 SRAM 原始快照。期望看到 `Run /init as init process`、`timer tick counter≈3000`、`user-mode marker ... b'USER\nOK\n'`。**不要用默认的普通 Linux 启动方式期待 HPMCU 自动启动**：它只在 ARM 侧 runner 加载并释放复位后运行。

若只验证 8 MB 预留：`head -3 /proc/iomem` 应到 `037fffff`，`grep MemTotal /proc/meminfo` 为 `50912 kB`。若需撤回实验：可把 `artifacts/tf/boot-patched-v3.img`（仅 TF）或板端 `/opt/tf/orig-boot.img` 写回 boot，但当前无需回退。

### 6.3 本轮没有做的事

没有把 BusyBox shell 跑起来、没有修复真实 ttyS0、没有启用 Cache、没有把预留扩到 16 MB、没有把内核更新到更新版本或做长期稳定性验证。最小目标——**重编内核并在 HPMCU 上原生启动到用户态示例**——已经完成。
