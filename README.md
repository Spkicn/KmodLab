# KmodLab

Build an out-of-tree Linux kernel module on Windows with WSL2, then load it in a disposable QEMU guest. Each test boots a fresh kernel and saves the build output and serial log.

The [sample Ethernet driver](examples/vnet/) creates a virtual interface called `lab0`. KmodLab checks that the interface exists, brings it up, and brings it back down. You can run the example on one computer without a physical adapter, vendor firmware, or a remote server.

**Version 0.1.0** | Ubuntu 26.04 x86_64 | Linux 7.0 generic | [GPL-2.0-only](LICENSE)

## Run the example

You need Ubuntu 26.04 on x86_64, either under WSL2 or on a Linux host. Allow at least 1.5 GiB of free space during setup. The cached tools take about 600 MiB. QEMU uses software emulation with two virtual CPUs and 768 MiB of guest memory, so nested virtualization is optional.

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
| `doctor` | Checks the host, required tools, and any existing SDK. |
| `setup` | Prepares or verifies the cached compiler, target kernel, and QEMU. |
| `build [config]` | Builds the module in a temporary directory and checks its name, kernel release, and optional device alias. |
| `test [config]` | Builds the module, resolves dependencies, boots QEMU, and verifies the guest checks. |

Both `build` and `test` default to [the sample configuration](examples/vnet/kmodlab.toml). Run any command with `--help` for its usage.

Each build or test writes to a separate `runs/<module>-<id>/` directory. Start with `status.json` to see the result, last stage, module digest, and any error. Depending on how far the run progressed, the directory also contains `build.log`, `modinfo.txt`, the compiled `.ko`, and `serial.log`. Git ignores these files.

## What the test covers

The guest loads the module into its own kernel. It has no access to host disks, network interfaces, or USB devices through the QEMU configuration. **Build only trusted source code.** Kbuild, Makefiles, and build helpers run on the host before the guest starts. Use an unprivileged account when possible.

The sample drops outgoing frames. It tests the interface lifecycle only. Physical device probing, firmware behavior, radio performance, and throughput require separate hardware tests. This version does not provide USB passthrough, device-specific emulation, or a kernel version matrix.

## Contributing

Read the [contribution guide](CONTRIBUTING.md) for local tests and pull request guidance. KmodLab is licensed under [GNU GPL version 2 only](LICENSE). The repository contains no Ubuntu package archives or vendor firmware.
