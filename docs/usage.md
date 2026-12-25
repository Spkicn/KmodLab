# Configuration and troubleshooting

## Configure a module

KmodLab reads TOML and rejects unknown keys, so a misspelled setting cannot silently skip a check. The [virtual Ethernet example](../examples/vnet/kmodlab.toml) shows how to test an interface without hardware.

| Field | Default | Meaning |
| --- | --- | --- |
| `module.name` | Required | Output filename without `.ko`. KmodLab converts hyphens to underscores when checking the loaded module name. |
| `module.source` | Configuration file's directory | Source directory containing `Kbuild` or `Makefile`. Relative paths start at the configuration file's directory. Absolute Linux paths and Windows drive paths under WSL also work. |
| `test.alias_prefix` | Empty string | Require at least one alias from `modinfo` to start with this literal string. Wildcards have no special meaning. This check also runs during `build`. |
| `test.sysfs` | Empty list | Check that every listed path under `/sys/` exists after loading the module and before bringing up an interface. |
| `test.interface` | Empty string | Bring this interface up and down with `ip link`. Read its flags after each operation to verify `IFF_UP`. |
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

## How a test runs

1. **Prepare the SDK.** KmodLab caches tools under `/var/tmp/kmodlab-<uid>/`. The SDK files `kernel.release` and `packages.txt` record the selected kernel and package checksums. Repeated runs reuse that kernel until you replace the cache.
2. **Build the module.** KmodLab copies the driver directory into a temporary workspace and runs `make -C <headers> M=<source-copy> modules`. Kbuild must place the target `.ko` directly in that copy. Keep the source directory small and self-contained. References and symlinks to files outside the directory may break after copying.
3. **Resolve dependencies.** KmodLab follows the hard dependencies reported by `modinfo -F depends` and collects compressed modules from the Ubuntu kernel package. It loads each dependency once, before the modules that need it. Each run supports one out-of-tree target. Additional out-of-tree dependencies, soft dependencies, module parameters, and vendor firmware are outside the current scope.
4. **Run the guest.** The [guest init script](../kmodlab/init.sh) uses BusyBox to mount procfs and sysfs, load each module, and run the configured checks. The host verifies the kernel release and marker order, then scans the complete serial log for guest failures, panics, oopses, bugs, and kernel warnings.
5. **Review the results.** The guest powers off and KmodLab releases the temporary build directory. Each run keeps its own artifacts under `runs/`. Remove old run directories when you no longer need them. Review logs for local paths and personal information before sharing them.

## Troubleshooting

### WSL cannot find the distribution

Run `wsl -l -v` in PowerShell. Set `$env:KMODLAB_DISTRO` to the registered name of your Ubuntu 26.04 distribution. The Windows launcher currently expects a name without spaces.

### Package download or verification failed

Check connectivity from Ubuntu and refresh the indexes with `sudo apt-get update`. KmodLab tries the official Ubuntu archive first, then the University of Science and Technology of China mirror. It checks each download against the digest from the local APT index.

To select a newer kernel, wait until all runs finish. Run `doctor`, rename the SDK directory it reports to keep a backup, and run `setup` again.

### The log mentions unsigned modules or skipped BTF generation

The guest kernel accepts unsigned external modules and marks itself as tainted. The headers package may lack the `vmlinux` file needed for BTF generation. These tests do not verify Secure Boot or BTF debugging support.

### Kbuild did not produce the expected module

Inspect `build.log`. For example, `obj-m := labnet.o` should produce `labnet.ko`, and the configuration should contain `name = "labnet"`. Check that your Makefile supports the external Kbuild invocation described above.

### The module loaded but the test failed

Check `error` and `stage` in `status.json`, then inspect the end of `serial.log`. A crash during shutdown still fails the test, even after `KML_CHECKS_DONE`. If the guest is progressing slowly under software emulation, increase `test.timeout` and repeat the run.
