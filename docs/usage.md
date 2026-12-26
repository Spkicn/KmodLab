# Configuration and troubleshooting

## Debug and inspect results

Use the [debugging guide](debugging.md) to stop inside a driver callback, collect USB transfer metadata, or regenerate an offline report from a completed run. Breakpoint sessions require one target kernel.

## Select kernels

Run `python3 -m kmodlab kernels --available` on Ubuntu or `.\kmodlab.cmd kernels --available` in PowerShell. The asterisk marks the default kernel. A `cached` entry has a local release record. An `indexed` entry has matching image, header, and module package names in the local APT indexes. A mirror may stop serving an older build before you refresh those indexes.

KmodLab selects kernels in the following order.

1. Repeated `-k RELEASE` arguments replace the configuration's release list. Alternatively, `--all-cached` selects every locally cached release, newest first, and disables SDK downloads.
2. Without a CLI selection, KmodLab uses the project's `[kernel]` table when present.
3. Otherwise, it uses the default selected by `use RELEASE` or the first kernel in the SDK. A fresh installation follows Ubuntu's `linux-headers-generic` package unless you specify an exact release.

For example, add this table to a project configuration to test the same module against two kernel builds.

```toml
[kernel]
releases = ["7.0.0-34-generic", "7.0.0-48-generic"]
```

Supply at least one full Ubuntu 7.0 generic or [locally built guest](quality.md) release. The runner skips repeated names and preserves the order of the first occurrence. These commands prepare both releases, switch the default, and override it for a single offline build.

```powershell
.\kmodlab.cmd setup -k 7.0.0-34-generic -k 7.0.0-48-generic
.\kmodlab.cmd use 7.0.0-48-generic
.\kmodlab.cmd build --offline -k 7.0.0-34-generic
```

Only `use` changes an existing default. It verifies the cached kernel before saving the selection. This choice applies to KmodLab runs by the same Linux user in this distribution. It never replaces the WSL kernel. The `--offline` flag disables SDK downloads. Project Makefiles still run on the host and can access the network.

## Inspect matrix results

A single release retains the original `runs/<module>-<id>/status.json` layout. With two or more distinct releases, the runner creates one directory per release.

```text
runs/demo_net-<id>/
  matrix.json
  7.0.0-34-generic/
    status.json
    build.log
    modinfo.txt
    demo_net.ko
    serial.log
  7.0.0-48-generic/
    ...
```

The summary records the action, module name, requested releases, overall status, and an ordered list of per-kernel results. Each result includes the last stage reached. For example, a cache miss in offline mode fails during `setup`, while a missing sysfs entry fails during `boot`. The runner updates the summary after each target. A failed target does not stop later builds. A user interrupt stops the run.

## Choose a USB test

Use [async USB](async.md) for concurrent requests, timeout recovery and repeated module unloading. Use [USB Ethernet](ethernet.md) to check frame contents and network counters. Use [control requests and state machines](control.md) for register access and status polling. Use [USB models](models.md) for deterministic bulk transfers, short replies and stall recovery. See [USB testing and recovery](usb.md) for virtual hotplug, Windows sharing, physical passthrough, and live serial logs. Hardware access is opt-in on the command line. Use one explicit kernel for a physical device if the project defines a matrix.

## Configure a module

KmodLab reads TOML and rejects unknown keys, so a misspelled setting cannot silently skip a check. The [virtual Ethernet example](../examples/vnet/kmodlab.toml) shows how to test an interface without hardware.

| Field | Default | Meaning |
| --- | --- | --- |
| `kernel.releases` | User default | Optional nonempty list of exact kernel releases for both build and test. |
| `module.name` | Required | Output filename without `.ko`. KmodLab converts hyphens to underscores when checking the loaded module name. |
| `module.source` | Configuration file's directory | Source directory containing `Kbuild` or `Makefile`. Relative paths start at the configuration file's directory. Absolute Linux paths and Windows drive paths under WSL also work. |
| `test.alias_prefix` | Empty string | Require at least one alias from `modinfo` to start with this literal string. Wildcards have no special meaning. This check also runs during `build`. |
| `test.sysfs` | Empty list | Check that every listed path under `/sys/` exists after loading the module and before bringing up an interface. |
| `test.interface` | Empty string | Bring this interface up and down with `ip link`. Read its flags after each operation to verify `IFF_UP`. |
| `test.usb_ready` | Empty string | Require a path under `/dev/` or `/sys/` at each USB binding. With a USB device, use `--require-bound`. |
| `[parameters]` | Absent | Provide [target module parameters](#verify-module-parameters) to check at load time. |
| `[firmware]` | Absent | Map quoted guest filenames to SHA-256 digests. Supply the directory with [`test --firmware-dir DIR`](firmware.md). |
| `test.timeout` | 90 | QEMU timeout in seconds, from 1 to 600. Downloads and compilation happen before the timer starts. |

To keep a local configuration outside the driver repository, save it as `demo.local.toml` in the KmodLab root. Git ignores this filename. Use single quotes in TOML to preserve backslashes in Windows paths.

```toml
[module]
name = "my_usb"
source = 'D:\src\my-usb\driver'

[test]
alias_prefix = "usb:v1234p5678"
sysfs = ["/sys/bus/usb/drivers/my_usb"]
```

Replace the example names and device ID with values from your driver. The registered USB driver name may differ from the module name. A driver can register with the USB subsystem even when no matching device is attached. In that case the kernel does not call the driver's `probe` function for the device, so a wireless interface may never appear. Only enable checks that can succeed with the hardware available in the guest.

## Verify module parameters

Use the names reported by `modinfo`. Only the module under test receives these arguments. The [USB example](../examples/usb/kmodlab.toml) has one boolean setting.

```toml
[parameters]
reject_probe = false
```

Run both commands from the KmodLab directory. The first checks binding and replug with the configured default. The second deliberately makes the driver reject the tablet. Expect `KML_PARAM_OK reject_probe=Y` followed by `KML_FAIL USB binding labusb`.

```powershell
.\kmodlab.cmd test examples/usb/kmodlab.toml --usb-tablet --require-bound --replug
.\kmodlab.cmd test examples/usb/kmodlab.toml --usb-tablet --require-bound --param reject_probe=Y
```

- Repeat `--param NAME=VALUE` for distinct overrides. Each override takes precedence over the table. A suite uses its cases' project tables. A matrix applies the same settings on every kernel.
- Use TOML booleans (converted to `Y` and `N`), integers or simple strings. For the CLI, supply the exact value sysfs prints, including case. Use decimal integers without leading zeros and `Y` or `N` for booleans. For arrays use a comma-separated string if the driver reads it back in that form.
- Names use letters, digits and underscores, with a nonnumeric first character. Values accept ASCII letters, digits and `_.,:+/-`. Limits are 32 entries, 55 characters per name, 128 per value and 2048 bytes total including delimiters.
- A build checks declared names. Each guest load, including an async reload, checks `/sys/module/<module>/parameters/<name>` before accepting the module. Hidden, write-only or normalized values that differ from the request fail verification. Drivers can still change runtime state later.
- Use public test values only. Command lines, serial logs and reports can expose them. `status.json` records the requested values and `compare` highlights changed settings independently of test outcomes.

## How a test runs

1. **Prepare the SDK.** KmodLab caches tools under `/var/tmp/kmodlab-<uid>/`. The SDK files `kernel.release` and `packages.txt` record the selected kernel and package checksums. Existing v0.1 SDKs work without migration. The first kernel lives alongside the shared tools. Additional kernels live under `kernels/<release>/` with separate release and package records.
2. **Build the module.** KmodLab copies the driver directory into a temporary workspace and runs `make -C <headers> M=<source-copy> modules`. Kbuild must place the target `.ko` directly in that copy. Keep the source directory small and self-contained. References and symlinks to files outside the directory may break after copying.
3. **Resolve dependencies.** KmodLab follows the hard dependencies reported by `modinfo -F depends` and collects matching `.ko` or `.ko.zst` files from the selected kernel. It loads each dependency once, before the modules that need it. Each run supports one out-of-tree target. Additional out-of-tree dependencies and soft dependencies are outside the current scope. With `--firmware-dir`, the host verifies local files before setup and includes the verified bytes in the temporary guest image.
4. **Run the guest.** The [guest init script](../kmodlab/init.sh) uses BusyBox to mount procfs and sysfs, load each module, and run the configured checks. When you request a USB device, the host attaches it after module loading and the guest checks it before the usual sysfs and network checks. The host verifies the kernel release and marker order, then scans the complete serial log for guest failures, panics, oopses, bugs, and kernel warnings.
5. **Review the results.** The guest powers off and KmodLab releases the temporary build directory. Each run keeps its own artifacts under `runs/`. Remove old run directories when you no longer need them. Review logs for local paths and personal information before sharing them.

## Troubleshooting

### WSL cannot find the distribution

Run `wsl -l -v` in PowerShell. Set `$env:KMODLAB_DISTRO` to the registered name of your Ubuntu 26.04 distribution. The Windows launcher currently expects a name without spaces.

### Package download or verification failed

Check connectivity from Ubuntu and refresh the indexes with `sudo apt-get update`. KmodLab tries the official Ubuntu archive first, then the University of Science and Technology of China mirror. It checks each download against the digest from the local APT index.

To try a newer kernel, run `kernels --available`, then `setup -k RELEASE`. Run `use RELEASE` if you want to make it the default. No system kernel upgrade is required.

### The log mentions unsigned modules or skipped BTF generation

The guest kernel accepts unsigned external modules and marks itself as tainted. The headers package may lack the `vmlinux` file needed for BTF generation. These tests do not verify Secure Boot or BTF debugging support.

### Kbuild did not produce the expected module

Inspect `build.log`. For example, `obj-m := labnet.o` should produce `labnet.ko`, and the configuration should contain `name = "labnet"`. Check that your Makefile supports the external Kbuild invocation described above.

### The module loaded but the test failed

Check `error` and `stage` in `status.json`, then inspect the end of `serial.log`. A crash during shutdown still fails the test, even after `KML_CHECKS_DONE`. If the guest is progressing slowly under software emulation, increase `test.timeout` and repeat the run.
