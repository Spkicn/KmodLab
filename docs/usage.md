# 配置、测试边界和排错

## 配置字段

使用 TOML。未知选项会报错，避免因拼写错误跳过测试。参考 [examples/vnet/kmodlab.toml](../examples/vnet/kmodlab.toml)。

| 字段 | 默认值 | 说明 |
| --- | --- | --- |
| `module.name` | 必填 | Kbuild 生成的文件名，不含 .ko。内核名称里的短横线会转换为下划线 |
| `module.source` | 配置所在目录 | 驱动源码目录。相对路径按配置文件解析，也接受 Linux 路径和 WSL 下的 Windows 盘符绝对路径 |
| `test.alias_prefix` | 空 | 编译后要求至少一个 modinfo alias 以此文本开头，不展开通配符 |
| `test.sysfs` | 空数组 | 模块加载后必须存在的 /sys/ 路径列表，在启用接口前检查 |
| `test.interface` | 空 | 非空时以 ip link 启用并停用指定接口，两次读取 flags 检查 IFF_UP |
| `test.timeout` | 90 | QEMU 运行上限，1–600 秒。下载、编译时间另计 |

可以将配置保存在框架目录中，例如 `demo.local.toml`。此类配置已由 Git 忽略。Windows 路径建议使用 TOML 单引号字符串。

```toml
[module]
name = "my_usb"
source = 'D:\src\my-usb\driver'

[test]
alias_prefix = "usb:v1234p5678"
sysfs = ["/sys/bus/usb/drivers/my_usb"]
```

以上名称和 ID 仅作示例。USB 驱动的注册名可能与模块名不同。没有设备时不会触发实体设备的 probe 回调，一般也不会产生无线接口。只为存在对应行为的驱动声明检查。

## 一次测试的执行过程

1. 在 `/var/tmp/kmodlab-<uid>/` 下复用独立 SDK，源码复制到一次性工作目录。SDK 的 `kernel.release` 和 `packages.txt` 记录版本及软件包摘要。首次解析版本后保留该版本，直至更换缓存。
2. 通过 `make -C <内核头文件目录> M=<复制后的源码目录> modules` 构建。模块需直接生成在该目录。仅复制驱动目录，外部相对路径和跨目录符号链接可能失效。请勿把整个用户目录作为源码目录。
3. 根据 modinfo depends 递归收集 Ubuntu 内核包中的压缩模块，去重后按依赖顺序装载。当前每次支持一个目标模块，暂不处理额外的树外依赖、软依赖、模块参数或厂商固件。
4. [客体入口](../kmodlab/init.sh) 在 BusyBox 环境中执行检查。宿主验证启动的内核版本、模块加载顺序、sysfs 结果及可选接口状态，扫描 panic、Oops、BUG 和内核告警，再记录结果。
5. 每轮结束都会关闭客体并释放临时构建目录。请自行管理 runs 下保留的历史日志和模块。共享日志前检查本机目录等个人信息。

## 常见问题

- **找不到发行版**。查询 `wsl -l -v`，指定正确的 `KMODLAB_DISTRO`。Windows 启动脚本适用于不含空格的发行版名称。
- **下载或校验失败**。检查 WSL 网络，刷新 APT 索引。下载先使用 Ubuntu 官方仓库，再尝试中国科学技术大学镜像，两者都按本机 APT 索引校验。若希望更新内核，可在没有运行任务时将 doctor 输出的 SDK 目录改名备份，再执行 setup。
- **签名提示或跳过 BTF**。测试内核允许未签名的外部模块，日志会有 taint 消息。头文件包未包含调试版 vmlinux，可能跳过 BTF，当前测试不覆盖 Secure Boot 或 BTF 调试。
- **找不到目标文件**。查看 build.log，确认 obj-m 和 module.name 一致，且 Makefile 支持标准外部 Kbuild 调用。
- **模块已加载但失败**。先查看 status.json 的 error 和 serial.log 末尾。即使打印 KML_CHECKS_DONE，后续崩溃仍会判定失败。软件模拟速度较慢时可适当增加 timeout。
