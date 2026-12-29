# <img src="docs/assets/mark.svg" width="36" height="36" alt=""> KmodLab

[![Version 0.15.0 beta](docs/assets/version.svg)](CHANGELOG.md)
[![License GPL-2.0-only](docs/assets/license.svg)](LICENSE)

Build and debug Linux kernel modules on Windows with WSL2 or on Ubuntu. KmodLab compiles your driver against a selected kernel, boots that kernel in a disposable QEMU guest and saves the results locally.

You can exercise USB callbacks, send Ethernet frames and reproduce a disconnect during a pending read on one computer. The bundled examples need no physical adapter or remote server.

[Quick start](#run-the-example) | [Bring your driver](#test-your-own-driver) | [Wi-Fi lab](docs/wifi.md) | [USB examples](docs/examples.md) | [Debugging](docs/debugging.md) | [Regression tests](docs/quality.md)

## Run the example

Use **Ubuntu 26.04 on x86_64**, either in WSL2 or on a Linux host. Allow at least 1.5 GiB of free space and Internet access for the first setup. QEMU uses software emulation, so nested virtualization is optional.

**Build only trusted projects.** Kbuild, Makefiles and build helpers run on the host. Use an unprivileged Linux account when possible.

### Windows with WSL2

Extract the source ZIP or clone the repository. Open PowerShell in the folder containing `kmodlab.cmd`. The launcher uses the WSL distribution named `Ubuntu` by default.

```powershell
.\kmodlab.cmd doctor
.\kmodlab.cmd test
```

If `wsl -l -v` lists your distribution as `Ubuntu-26.04`, run `$env:KMODLAB_DISTRO = "Ubuntu-26.04"` before those commands. You can also open the repository in VS Code and press **Ctrl+Shift+B** to test the sample driver.

### Ubuntu

From the repository root, run the same commands through Python.

```bash
python3 -m kmodlab doctor
python3 -m kmodlab test
```

If Ubuntu is missing tools, package indexes, or shared libraries, run these commands inside Ubuntu.

```bash
sudo apt-get update
sudo apt-get install -y python3 curl ca-certificates binutils kmod bc perl \
  libelf1t64 libgnutls30t64 libglib2.0-0t64 libseccomp2 libudev1
```

KmodLab itself runs without `sudo`. On the first build or test, it selects a matching kernel, headers, and modules from Ubuntu's package indexes. It verifies package downloads against their SHA-512 digests and extracts them into a private SDK cache. Once setup finishes, you can repeat the test offline.

### Check the result

The [sample Ethernet driver](examples/vnet/) creates a virtual interface named `lab0`. The guest checks that the interface exists, brings it up and takes it down. Open `report.html` in the printed results directory to inspect the guest checkpoints.

A successful run ends with output like this. The kernel release depends on the Ubuntu package indexes available during setup.

```text
KML_KERNEL 7.0.0-48-generic
KML_LOADED labnet
KML_EXISTS /sys/class/net/lab0
KML_LINK_CYCLE lab0
KML_CHECKS_DONE
PASS test labnet 7.0.0-48-generic
```

Use the final `PASS` line and exit code to determine the result. KmodLab waits for QEMU to exit and checks the entire serial log. A kernel panic after `KML_CHECKS_DONE`, a timeout, or a missing marker still fails the test.

## How it works

![KmodLab on Ubuntu builds a module, boots a QEMU guest and collects build and serial logs for local reports.](docs/assets/architecture.svg)

The first SDK takes about 600 MiB. Each extra generic kernel needs about 360 MiB. Generic guests use two virtual CPUs and 768 MiB of RAM. Each guest boots from an initramfs and powers off after the test. Your WSL or host kernel stays unchanged.

## Timed and long linear USB models

Linear [USB models](docs/models.md#write-a-linear-scenario) can set `device.max_transfers` up to 2048 (default 256). Add `delay_ms` to delay a bulk IN completion, or `timeout = true` to withhold a bulk IN until a matching guest cancellation arrives; any retry must be a separate explicit step. `[idle_in]` accepts matching bulk IN reads after the required sequence and leaves them pending without sending empty data. See the [timed example](examples/timed/) and [scheduling evidence](docs/models.md#interpret-the-evidence).

`--usb-trace` records up to 8192 metadata-only guest usbmon events per run. Diagnostics distinguish the capture limit, actual truncation and incomplete output; see [USB transfer metadata](docs/debugging.md#record-usb-transfer-metadata).

## Run a regression suite

```powershell
.\kmodlab.cmd setup --model
.\kmodlab.cmd suite examples/regression.toml --all-cached
```

The [five virtual scenarios](examples/regression.toml) run on every cached kernel. Open the suite's `report.html` to inspect each result. Use `compare BEFORE AFTER` with two saved result directories to identify regressions and missing targets.

For memory and locking checks, run `.\kmodlab.cmd kernel-build -j 4` and use the printed release with `test -k RELEASE --kmemleak`. The optional build needs several GiB of disk space. See [debug kernels and regression testing](docs/quality.md) for KASAN, Lockdep, leak scans and custom profiles.

The following run exercised five virtual scenarios on two Ubuntu kernels and one custom debug kernel. Each result in the offline report links to the corresponding guest run.

![Regression report with all 15 case and kernel pairs passing](docs/assets/suite.png)

## Investigate a failure

A kernel warning can fail a test even if the module loads. In this demonstration a test module deliberately triggered a warning. KmodLab matched the saved module digest and mapped the stack frame to `demo_warn.c`, line 7.

![Warning with a serial log reference and a matching module source location](docs/assets/warning.png)

See [debugging and diagnostics](docs/debugging.md) for GDB breakpoints, USB transfer traces and analysis of saved runs.

## Try a virtual device

| Task | Example |
| --- | --- |
| Verify probe and disconnect callbacks | [Hotplug a USB tablet](docs/examples.md#test-usb-hotplug-without-hardware) |
| Check bulk requests and endpoint recovery | [Replay a USB protocol](docs/examples.md#test-a-usb-protocol-without-hardware) |
| Read and write device registers | [Model a USB controller](docs/examples.md#test-a-stateful-usb-controller) |
| Check Ethernet payloads and dropped frames | [Send and receive frames](docs/examples.md#send-and-receive-ethernet-frames-over-virtual-usb) |
| Exercise retries and cancellation | [Stress async transfers](docs/examples.md#stress-asynchronous-usb-transfers) |

[Physical USB passthrough](docs/usb.md) is optional. It gives the guest control of the selected device until the session ends.

## Start a driver project

From the repository root, create a project in a **new** directory. The Windows launcher resolves relative paths from the directory where you invoke it.

```powershell
.\kmodlab.cmd init ..\demo-net --template vnet
.\kmodlab.cmd test ..\demo-net\kmodlab.toml
```

| Template | Guest check |
| --- | --- |
| `minimal` (default) | Load a small kernel module and confirm it appears in `/proc/modules`. |
| `vnet` | Register a virtual Ethernet device and exercise its link state. |
| `async` | Check concurrent URBs and disconnect cleanup with `--model PATH/timeout.toml --cycles 5`. |
| `usbnet` | Exchange Ethernet frames on a synthetic USB NIC with `--model PATH/device.toml`. |
| `control` | Write virtual registers and check device states with `--model PATH/device.toml`. |
| `protocol` | Exercise a synthetic USB bulk protocol with `--model PATH/device.toml`. Includes recovery and mismatch scenarios. |
| `usb` | Register a USB driver with an empty ID table and verify its sysfs entry. No hardware is attached. |

Each project includes C source, a Kbuild file, a TOML configuration, and Git ignore rules. `init` refuses to overwrite existing directories. The module name defaults to the directory name with hyphens replaced by underscores. Use `--name demo_net` to specify a different C identifier.

## Run a kernel matrix

List available releases, then choose exact names from the output. These examples use two Ubuntu 7.0 kernel builds.

```powershell
.\kmodlab.cmd kernels --available
.\kmodlab.cmd setup -k 7.0.0-34-generic -k 7.0.0-48-generic
.\kmodlab.cmd test --all-cached
```

To compare specific releases, repeat `-k` on `build` or `test`. Use `--offline` to forbid SDK downloads. You can also [pin a matrix in TOML](docs/usage.md#select-kernels). The runner tests each kernel separately, keeps going after a failed target, and exits with a nonzero status if any target fails.

## Test your own driver

Place a file named `kmodlab.toml` beside your driver's `Kbuild` or `Makefile`. For a build that produces `my_driver.ko`, use the following configuration.

```toml
[module]
name = "my_driver"

[test]
timeout = 90
```

Pass the configuration file to the launcher.

```powershell
.\kmodlab.cmd test "D:\src\my-driver\kmodlab.toml"
```

This checks that the module builds and loads. Add sysfs or interface checks if the driver exposes those resources without physical hardware. See the [configuration and troubleshooting guide](docs/usage.md) for details.

## Run a Wi-Fi lab without hardware

```powershell
.\kmodlab.cmd setup --wifi
.\kmodlab.cmd wifi --offline
```

Two simulated radios in separate guest network namespaces exercise scanning, association, DHCP, three large pings and disconnect. Read the [Wi-Fi lab guide](docs/wifi.md) for kernel requirements and a deliberate DHCP failure. This tests the guest wireless stack independently of your driver.

## Test WPA2 and both transfer directions

```powershell
.\kmodlab.cmd setup --wpa2
.\kmodlab.cmd wifi --offline --wpa2 --bidirectional
```

The [simulated lab](docs/wifi.md) generates a disposable key and verifies WPA2-Personal with CCMP. It downloads 1 MiB, uploads 1 MiB and waits for the peer to verify the upload. Set independent minimum rates with `--min-mbps` and `--min-upload-mbps`.

## Check a USB Wi-Fi driver

Use [a local station profile](docs/station.md) with an idle test adapter and a dedicated open or WPA2-Personal AP. The guest verifies interface ownership, scanning, association, DHCP, large pings and disconnect. Station tests require explicit USB selection and `--require-bound`. Add `--prepare-only` to check image preparation without booting, prompting for a password or attaching the adapter.

Try an integrity-checked TCP download first in the isolated lab. No adapter or external server is needed.

```powershell
.\kmodlab.cmd wifi --throughput
```

A local [one-shot peer](examples/wifi/peer.py) supports the same download on a physical test network. Use `--min-mbps` for a minimum rate and `compare` to review percentage changes.

## Verify module settings

Set [module parameters](docs/usage.md#verify-module-parameters) in TOML or override them per test. The guest checks the actual values in sysfs before USB hotplug. Try the emulated tablet with the following command.

```powershell
.\kmodlab.cmd test examples/usb/kmodlab.toml --usb-tablet --require-bound --param reject_probe=N
```

## Check local firmware and USB readiness

Run the [firmware loader example](docs/firmware.md) without hardware. The guest verifies a synthetic file and a real module reads it through `request_firmware()`.

```powershell
.\kmodlab.cmd test examples/firmware/kmodlab.toml --firmware-dir examples/firmware/files
```

For physical devices, use the [read-only USB check](docs/usb.md#physical-devices-on-windows) before passthrough. A project can also require a guest device node after each binding.

## Commands

| Command | What it does |
| --- | --- |
| `wifi [-k RELEASE] [--offline] [--wpa2] [--bidirectional] [--fault MODE]` | Tests an isolated access point and station with mac80211_hwsim. |
| `kernel-build [--name NAME] [--config FILE] [-j JOBS]` | Builds a private Linux 7.0 guest and matching Kbuild tree. |
| `suite FILE [--all-cached] [--kmemleak]` | Tests virtual scenarios across selected kernels. |
| `compare BEFORE AFTER` | Compares saved results and writes a report under AFTER. |
| `model FILE` | Validates a virtual USB scenario without starting QEMU. |
| `usb --check VID:PID [--windows-bus BUSID] [--json]` | Checks device selection and network use without attaching the device. |
| `usb [--json]` | Lists Windows devices through usbipd-win and Linux devices through sysfs. |
| `gdb` | Attaches to a test started with `--wait-gdb`. |
| `analyze DIR` | Rebuilds diagnostic files and reports for a completed run, matrix or suite. |
| `doctor` | Checks the host, required tools, and default kernel. |
| `init DIR [--template TYPE]` | Creates a project without modifying existing directories. |
| `kernels [--available]` | Lists cached releases, the default, and optionally the releases in local APT indexes. |
| `use RELEASE` | Sets the default guest kernel for the current Linux user. |
| `setup [--wifi] [--wpa2] [--model] [--usb] [--gdb]` | Prepares the SDK and optional Wi-Fi, virtual USB, physical USB or GDB dependencies. |
| `build [config]` | Builds the module in a temporary directory and checks its name, kernel release, and optional device alias. |
| `test [config] [--wifi-profile FILE] [--param NAME=VALUE] [--firmware-dir DIR] [--kmemleak]` | Builds the module, resolves dependencies, boots QEMU, and verifies the guest checks. |

Both `build` and `test` default to [the sample configuration](examples/vnet/kmodlab.toml). Run any command with `--help` for its usage.

Each build or test writes to a separate `runs/<module>-<id>/` directory. Start with `status.json` to see the result, last stage, module digest, and any error. Depending on how far the run progressed, the directory also contains `build.log`, `modinfo.txt`, the compiled `.ko`, and `serial.log`. For a multi-kernel run, each release has a subdirectory and the top-level `matrix.json` summarizes all targets. Git ignores these files.

## What the test covers

The guest loads the module into its own kernel. By default QEMU exposes no host disks, network interfaces or physical USB devices.

The default `vnet` sample drops outgoing frames. The `usbnet` sample tests a synthetic layer-2 protocol. The virtual USB test checks driver callbacks with a QEMU tablet. Physical USB enumeration alone does not demonstrate firmware loading, network connectivity, or throughput. This version supports Ubuntu 7.0 generic and locally built Linux 7.0 guests on x86_64. Cross-series kernels and vendor-specific hardware emulation remain outside its scope.

## Contributing

See the [changelog](CHANGELOG.md) for release notes. Read the [contribution guide](CONTRIBUTING.md) for local tests and pull request guidance. KmodLab is licensed under [GNU GPL version 2 only](LICENSE). The repository contains no Ubuntu package archives or vendor firmware.
