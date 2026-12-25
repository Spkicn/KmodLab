# 贡献指南

框架代码在 `kmodlab/`，独立示例在 `examples/`。请将特定硬件的断言保留在配置和示例中，保持通用运行器与具体设备解耦。新增功能应说明测试边界与失败行为。

在仓库根目录的 Linux 环境执行以下检查。单元测试使用 Python 3.11 以上版本的标准库，不需要启动虚拟机。

```bash
python3 -m unittest discover -s tests -v
sh -n kmodlab/init.sh
python3 -m kmodlab test
```

提交变更时，请附目标内核版本、可复现命令和实际结果。运行器或客体变更还应验证失败路径，例如在配置副本的 test.sysfs 中添加不存在的路径，确认退出码非零且 status.json 记录正确的失败阶段。

GitHub Actions 在推送和拉取请求时执行单元测试，手动触发时另跑 QEMU 集成测试。请勿提交编译产物、软件包缓存、厂商固件、私有配置或原始现场日志。提交代码前确认可按 GPL-2.0-only 授权。
