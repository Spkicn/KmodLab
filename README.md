# KmodLab

Build an out-of-tree Linux kernel module on Windows with WSL2, then load it in a disposable QEMU guest. Each test boots a fresh kernel and saves the build output and serial log.

The [sample Ethernet driver](examples/vnet/) creates a virtual interface called `lab0`. KmodLab checks that the interface exists, brings it up, and brings it back down. You can run the example on one computer without a physical adapter, vendor firmware, or a remote server.

**Version 0.9.0** | Ubuntu 26.04 x86_64 | Linux 7.0 generic and custom guests | [GPL-2.0-only](LICENSE)

## Run the example

You need Ubuntu 26.04 on x86_64, either under WSL2 or on a Linux host. Allow at least 1.5 GiB of free space during setup. The first SDK takes about 600 MiB. Each additional generic kernel uses about 360 MiB and shares the compiler and QEMU. QEMU uses software emulation with two virtual CPUs and 768 MiB of guest memory for generic kernels, so nested virtualization is optional.

### Windows with WSL2

Open PowerShell in the repository root. The launcher uses the WSL distribution named `Ubuntu` by default.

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

## Run a regression suite

```powershell
.\kmodlab.cmd setup --model
.\kmodlab.cmd suite examples/regression.toml --all-cached
```

The [five virtual scenarios](examples/regression.toml) run on every cached kernel. Open the suite's `report.html` to inspect each result. Use `compare BEFORE AFTER` with two saved result directories to identify regressions and missing targets.

For memory and locking checks, run `.\kmodlab.cmd kernel-build -j 4` and use the printed release with `test -k RELEASE --kmemleak`. The optional build needs several GiB of disk space. See [debug kernels and regression testing](docs/quality.md) for KASAN, Lockdep, leak scans and custom profiles.

## Debug a driver callback

```powershell
.\kmodlab.cmd setup --gdb
.\kmodlab.cmd test --break-at lab_open --offline
```

KmodLab loads the module in QEMU, maps its live sections, and stops once when the guest activates the Ethernet interface. GDB records the source location and a short backtrace, then detaches. A missed breakpoint fails the test.

Open `report.html` in the run directory for the result, source locations, and guest checkpoints. Reports work offline. See the [debugging guide](docs/debugging.md) for interactive GDB, the VS Code launch configuration, USB transfer traces, and analysis of saved runs.

## Stress asynchronous USB transfers

The [async driver](examples/async/) submits four concurrent requests, handles a timed-out read and disconnects with another read in flight. Each cycle checks the driver's URB counts, unloads the module and verifies its removal.

```powershell
.\kmodlab.cmd test examples/async/kmodlab.toml --model examples/async/timeout.toml --cycles 5 --usb-trace
```

Open `report.html` for peak concurrency, reply order and cleanup counts. The [async guide](docs/async.md) explains the driver audit interface, negative test and scope of resource checks.

## Send and receive Ethernet frames over virtual USB

The [USB Ethernet driver](examples/usbnet/) registers `kml0` inside the guest. A separate checker verifies frame contents through the Linux network stack. KmodLab checks the USB exchanges, interface lifecycle and packet counters.

```powershell
.\kmodlab.cmd test examples/usbnet/kmodlab.toml --model examples/usbnet/device.toml
.\kmodlab.cmd test examples/usbnet/kmodlab.toml --model examples/usbnet/loss.toml --replug --usb-trace
```

The second command injects a lost reply and a short frame on each connection. Expect five frames sent, three received and two dropped per session. See the [Ethernet guide](docs/ethernet.md) for MAC and MTU checks, deliberate payload corruption and the offline report.

## Test a stateful USB controller

The [controller example](examples/control/) uses real Linux `usb_control_msg` calls to write a virtual register, read it back, start the controller and poll its status. The driver verifies the final register value over a bulk endpoint.

```powershell
.\kmodlab.cmd model examples/control/device.toml
.\kmodlab.cmd test examples/control/kmodlab.toml --model examples/control/device.toml --replug --usb-trace
```

The offline report shows each request and state transition. See the [control and state machine guide](docs/control.md) to define vendor requests, model retries and diagnose incorrect register addresses.

## Test a USB protocol without hardware

The [protocol example](examples/protocol/) pairs a Linux driver with a virtual USB device. Edit a TOML file to specify what the driver should send and how the device should respond.

```powershell
.\kmodlab.cmd model examples/protocol/device.toml
.\kmodlab.cmd test examples/protocol/kmodlab.toml --model examples/protocol/device.toml
.\kmodlab.cmd test examples/protocol/kmodlab.toml --model examples/protocol/recovery.toml --replug --usb-trace
```

The recovery test stalls a read and checks that the driver clears the halt and retries after each connection. Open `report.html` to inspect all ten transfers. The [model guide](docs/models.md) covers the file format, offline setup and a deliberately wrong request that should fail at a specific byte.

## Test USB hotplug without hardware

Run the [USB example](examples/usb/) with a simulated tablet. KmodLab loads the test module, attaches the tablet, checks that the module owns an interface, then removes the tablet and repeats the binding check after reconnecting it.

```powershell
.\kmodlab.cmd test examples/usb/kmodlab.toml --usb-tablet --require-bound --replug --usb-trace --live
```

The final report includes the ordered USB events. The optional `--usb-trace` flag captures up to 256 transfer records in `usb-trace.csv` and an expandable HTML table, excluding packet payloads. Use `--live` on any test to follow the kernel serial log. VS Code also includes a **KmodLab: Test virtual USB hotplug** task.

For a physical device, first run `.\kmodlab.cmd usb` to inspect Windows and Linux visibility. Follow the [USB passthrough guide](docs/usb.md) before attaching hardware. Only explicit command-line options can select a physical device.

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

## Commands

| Command | What it does |
| --- | --- |
| `kernel-build [--name NAME] [--config FILE] [-j JOBS]` | Builds a private Linux 7.0 guest and matching Kbuild tree. |
| `suite FILE [--all-cached] [--kmemleak]` | Tests virtual scenarios across selected kernels. |
| `compare BEFORE AFTER` | Compares saved results and writes a report under AFTER. |
| `model FILE` | Validates a virtual USB scenario without starting QEMU. |
| `usb [--json]` | Lists Windows devices through usbipd-win and Linux devices through sysfs. |
| `gdb` | Attaches to a test started with `--wait-gdb`. |
| `analyze DIR` | Rebuilds diagnostic files and reports for a completed run, matrix or suite. |
| `doctor` | Checks the host, required tools, and default kernel. |
| `init DIR [--template TYPE]` | Creates a project without modifying existing directories. |
| `kernels [--available]` | Lists cached releases, the default, and optionally the releases in local APT indexes. |
| `use RELEASE` | Sets the default guest kernel for the current Linux user. |
| `setup [--model] [--usb] [--gdb]` | Prepares the SDK and optional virtual USB, physical USB or GDB dependencies. |
| `build [config]` | Builds the module in a temporary directory and checks its name, kernel release, and optional device alias. |
| `test [config] [--kmemleak]` | Builds the module, resolves dependencies, boots QEMU, and verifies the guest checks. |

Both `build` and `test` default to [the sample configuration](examples/vnet/kmodlab.toml). Run any command with `--help` for its usage.

Each build or test writes to a separate `runs/<module>-<id>/` directory. Start with `status.json` to see the result, last stage, module digest, and any error. Depending on how far the run progressed, the directory also contains `build.log`, `modinfo.txt`, the compiled `.ko`, and `serial.log`. For a multi-kernel run, each release has a subdirectory and the top-level `matrix.json` summarizes all targets. Git ignores these files.

## What the test covers

The guest loads the module into its own kernel. By default QEMU exposes no host disks, network interfaces, or USB devices. Physical passthrough gives the guest control of the selected USB device until the session ends. **Build only trusted source code.** Kbuild, Makefiles, and build helpers run on the host before the guest starts. Use an unprivileged account when possible.

The default `vnet` sample drops outgoing frames. The `usbnet` sample tests a synthetic layer-2 protocol. The virtual USB test checks driver callbacks with a QEMU tablet. Physical USB enumeration alone does not demonstrate firmware loading, network connectivity, or throughput. This version supports Ubuntu 7.0 generic and locally built Linux 7.0 guests on x86_64. Cross-series kernels and vendor-specific hardware emulation remain outside its scope.

## Contributing

See the [changelog](CHANGELOG.md) for release notes. Read the [contribution guide](CONTRIBUTING.md) for local tests and pull request guidance. KmodLab is licensed under [GNU GPL version 2 only](LICENSE). The repository contains no Ubuntu package archives or vendor firmware.
