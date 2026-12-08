# Mini Monitor

Mini Monitor 是一个 Ubuntu GNOME 顶栏扩展。它每两秒刷新一次，右上角依次显示 **CPU 占用率、内存、CPU 温度、GPU 占用率、GPU 温度**。内存栏的 `68% · 860 MiB` 表示物理内存使用率为 68%、共享内存用量为 860 MiB。点击指标可以查看物理内存的已用量和总量、共享内存用量，以及每张显卡的读数。

## 安装

在 Ubuntu GNOME 桌面的终端里，进入本仓库的本地目录并运行：

```bash
bash install.sh
```

安装只作用于当前用户，无需 `sudo`。注销并重新登录一次即可显示。升级时重新运行安装脚本。

安装脚本适配 GNOME Shell 42–50，包括 Ubuntu 22.04、24.04 和 26.04 的默认桌面。Ubuntu 22.04 已完成桌面实测。可用 `gnome-shell --version` 查看当前版本。

## 指标说明

| 指标 | 读数来源 |
| --- | --- |
| CPU 占用率 | `/proc/stat` 中两次采样之间的全机 CPU 计数 |
| 物理内存使用率 | `(MemTotal - MemAvailable) / MemTotal`，可回收缓存计入可用内存 |
| 共享内存用量 | `/proc/meminfo` 的 `Shmem`，包含 tmpfs 和进程共享内存的用量 |
| CPU 温度 | 优先读取 CPU 封装温度，再尝试 CPU 专用传感器 |
| NVIDIA GPU | 使用驱动提供的 `nvidia-smi` |
| AMD GPU | 使用 `amdgpu` 暴露的 GPU 忙碌率和温度传感器 |
| Intel GPU | 在 `intel_gpu_top` 可用且当前用户有权读取性能计数器时，显示最忙引擎的占用率。温度取决于驱动是否提供显卡传感器。 |

显卡读数取决于驱动、传感器和系统权限，无法读取时显示 `—`。双显卡机器优先在顶栏显示有读数的 NVIDIA 显卡，再尝试其他显卡。下拉菜单列出检测到的全部 NVIDIA、AMD 和 Intel 显卡。

如需 Intel GPU 占用率，可安装 Ubuntu 软件包 `intel-gpu-tools`。扩展使用当前登录用户的权限读取计数器。

在终端检查采集结果：

```bash
python3 extension/sample.py --once
```

## 卸载

```bash
bash install.sh --uninstall
```
