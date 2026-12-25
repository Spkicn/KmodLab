# KmodLab

在 Windows 上编写 Linux 树外驱动，用 WSL2 编译，再在一次性 QEMU 虚拟机里加载和测试。内置示例会创建一张虚拟以太网卡 `lab0`，检查接口注册、启用和停用。运行示例无需实体网卡、远程服务器或厂商固件。

**当前版本 0.1.0** · Ubuntu 26.04 x86_64 · Linux 7.0 generic · GPL-2.0-only

## 快速开始

在 Windows 上安装 WSL2 和 Ubuntu 26.04。打开项目根目录的 PowerShell，运行以下命令。

```powershell
.\kmodlab.cmd doctor
.\kmodlab.cmd test
```

默认 WSL 发行版名称为 `Ubuntu`。若 `wsl -l -v` 显示为 `Ubuntu-26.04`，先设置 `$env:KMODLAB_DISTRO = "Ubuntu-26.04"`。在 Ubuntu 环境内可直接从仓库根目录运行 `python3 -m kmodlab test`。用 VS Code 打开项目文件夹，按 **Ctrl+Shift+B** 可运行示例。

首次测试从 Ubuntu 包索引选取配套内核、头文件和模块，校验软件包的 SHA-512，再将工具解包到独立缓存。预留至少 1.5 GiB 临时空间，完成后缓存约 600 MiB。后续测试可以离线运行。QEMU 使用 TCG 软件模拟、2 个虚拟 CPU 和 768 MiB 内存，不需要嵌套虚拟化。

如果 Ubuntu 基础环境缺少命令、软件包索引或共享库，请在 Ubuntu 内补齐依赖。框架本身不调用 sudo 或安装系统软件包。

```bash
sudo apt-get update
sudo apt-get install -y python3 curl ca-certificates binutils kmod bc perl \
  libelf1t64 libgnutls30t64 libglib2.0-0t64 libseccomp2 libudev1
```

## 四个命令

| 命令 | 作用 |
| --- | --- |
| `doctor` | 检查发行版、工具和已有 SDK |
| `setup` | 提前准备或验证缓存，首次 build 和 test 也会调用 |
| `build [配置文件]` | 复制源码到临时目录，使用 Kbuild 编译，核对名称、内核版本和可选设备别名 |
| `test [配置文件]` | 编译后解析模块依赖，打包 initramfs，启动虚拟机并检查串口日志 |

示例输出如下。内核补丁版本随首次准备工具链时的 APT 索引而定。

```text
KML_KERNEL 7.0.0-48-generic
KML_LOADED labnet
KML_EXISTS /sys/class/net/lab0
KML_LINK_CYCLE lab0
KML_CHECKS_DONE
PASS test labnet 7.0.0-48-generic
```

宿主会等到 QEMU 退出后再判断结果。若检查完成后发生内核崩溃、超时或串口日志缺少预期标记，命令仍会返回非零退出码。

## 接入自己的驱动

直接参考 [虚拟网卡示例](examples/vnet/)。在包含 Kbuild 或 Makefile 的驱动目录放入 `kmodlab.toml`，将 `name` 改为 Kbuild 生成的模块文件名，去掉 `.ko`。

```toml
[module]
name = "my_driver"

[test]
timeout = 90
```

```powershell
.\kmodlab.cmd test "D:\src\my-driver\kmodlab.toml"
```

没有硬件时，可以先只验证模块能否加载，再根据驱动行为添加 sysfs 和接口检查。详见[配置、测试边界和排错](docs/usage.md)。

## 结果与安全边界

每轮结果写入独立的 `runs/<模块名>-<随机标识>/`。查看 `status.json` 获取阶段、结果、模块摘要及失败原因。产物按实际进度包含 `build.log`、`modinfo.txt`、`.ko` 和 `serial.log`。这些文件默认不进入 Git，可按需清理。

模块仅在虚拟机中加载。客体不连接宿主磁盘、网络或 USB 设备。编译会在 WSL 或 Linux 主机执行 Kbuild、Makefile 和配套构建程序，请只使用可信项目，并尽量使用非 root 用户。编译出的模块与目标内核绑定，无需在 WSL 内核中安装或加载。

当前范围包括编译、加载和简单功能检查。示例会丢弃出站帧，不验证网络连通性。真实芯片的探测、固件、射频和性能需要独立硬件测试。USB 直通、硬件仿真、内核版本矩阵尚未实现。

## 参与开发

请阅读 [贡献指南](CONTRIBUTING.md)。本项目采用 [GNU GPL v2 only](LICENSE)，不随仓库分发 Ubuntu 软件包或厂商固件。
