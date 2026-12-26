# Debug kernels and regression testing

Use the regular Ubuntu SDK to test a driver against packaged kernels. For memory and locking diagnostics, build a separate Linux 7.0 guest. Both options run in QEMU on the same x86_64 machine. In Ubuntu, replace `.\kmodlab.cmd` with `python3 -m kmodlab`.

## Run five scenarios

From the repository root, prepare the SDK and virtual USB support once. Run the [example suite](../examples/regression.toml) offline on all cached kernels.

```powershell
.\kmodlab.cmd setup --model
.\kmodlab.cmd suite examples/regression.toml --all-cached
```

These cases cover link activation, endpoint recovery, register access, Ethernet packet loss and repeated asynchronous cancellation. Each case and kernel pair gets its own fresh guest. The VS Code task **KmodLab: Run the regression suite** runs the second command.

## Build a debug guest

Allow several GiB of additional free space on the Linux filesystem. The first debug build used about 3.5 GiB of persistent storage in testing. Each new name needs its own source and object tree. Use fewer compiler jobs on memory-constrained hosts. The default is eight jobs and the supported range is 1 to 64. QEMU uses two virtual CPUs and 1536 MiB of memory for a custom kernel.

```powershell
.\kmodlab.cmd kernel-build -j 4
.\kmodlab.cmd kernels
```

Use the exact release printed by `kernel-build` in place of the sample release below. A build leaves the current default unchanged. KmodLab never installs the guest as a host or WSL kernel.

```powershell
.\kmodlab.cmd test examples/async/kmodlab.toml --model examples/async/timeout.toml -k 7.0.14-kml-debug --offline --cycles 2 --usb-trace --kmemleak
.\kmodlab.cmd suite examples/regression.toml -k 7.0.14-kml-debug --offline
```

The builder uses Ubuntu 26.04 APT indexes, `linux-source-7.0.0` and private build dependencies. The development headers for libc use the Ubuntu base version `2.43-2ubuntu2`. Downloads are checked against APT SHA-512 digests. Follow the [host setup instructions](../README.md#ubuntu) and ensure `tar` is available. Only build trusted projects and use trusted local caches. Kbuild and project helpers execute on the Linux host.

Under `/var/tmp/kmodlab-<uid>/`, inspect `kernel-tools-v1/packages.txt` for the package list and `builds/debug/build.log` for compiler output. The cached release in `kernels/` links to its prepared Kbuild tree under `builds/`. Keep both directories together. Run `kernel-build --offline` to reuse a completed build or build from cached sources and tools. The source package stays fixed while the tools cache is present. Offline mode disables KmodLab downloads. It does not restrict project code.

### Adjust a profile

The [base fragment](../kmodlab/debug.config) requests generic KASAN, kmemleak, lock dependency checking and DWARF4. The builder uses `allnoconfig` to keep the guest small. Drivers may require extra subsystems. Save the following example as `extra.config`.

```text
CONFIG_NR_CPUS=2
CONFIG_USB_MON=y
```

```powershell
.\kmodlab.cmd kernel-build --name two-cpus --config extra.config -j 4 --offline
```

Names start with a lowercase letter, contain lowercase letters, digits or hyphens, and have at most 20 characters. Use a new name when changing a completed configuration. Repeat the fragment when reusing its name. Each option may appear once in the fragment. Values may be `y`, `m`, `n`, a nonnegative decimal integer or a hexadecimal integer with a `0x` prefix. The form `# CONFIG_OPTION is not set` also requests `n`. KmodLab reserves local version settings and checks requested values against the resolved `tree/.config`. Kconfig dependencies can prevent a setting from taking effect.

## Interpret a debug run

- **KASAN** instruments memory accesses. **Lockdep** tracks locking relationships. Check the kernel settings in `status.json` against the initialization messages observed in `diagnostics.json`. A missing message leaves initialization unconfirmed.
- **kmemleak** can initialize without running a scan. With `--kmemleak`, the guest clears existing reports before loading modules, waits six seconds after the checks, requests a scan and reads debugfs. A missing capability, failed scan, missing completion marker or suspected leak fails the test. Allow extra guest time in `[test]`. Select only capable kernels when requesting scans across a suite.
- A clean scan means the detector reported no suspected leaks at that point. Reachable objects, timing and detector limitations can hide leaks. Other guest components can also produce findings. Only the async fixture explicitly unloads its driver in each cycle.
- For recognized guest faults, inspect `incident.json`, the serial log and the [source mapping guide](debugging.md#read-or-regenerate-a-report). An incident includes a bounded console excerpt and can contain raw addresses or device identifiers. Review it before sharing.

## Define a suite

Save this example alongside `examples/regression.toml`. Paths in a suite are relative to the suite file. Each project's own paths retain their [normal resolution rules](usage.md).

```toml
[[case]]
name = "link"
config = "vnet/kmodlab.toml"

[[case]]
name = "retry"
config = "async/kmodlab.toml"
model = "async/timeout.toml"
cycles = 2
usb_trace = true
```

Supply 1 to 32 cases with unique names. Start with a lowercase letter and use up to 48 lowercase letters, digits, underscores or hyphens. Avoid Windows reserved device names. Each case requires `name` and `config`. Optional fields are `model`, `usb_trace`, `replug` and `cycles`. Tracing requires a model. Use `cycles` only with an async model. Suites support virtual scenarios only. Select kernels with repeated `-k RELEASE`, use `--all-cached` for an offline matrix, or omit both to follow each project configuration.

The runner validates the suite before starting, continues after individual test failures and returns a nonzero exit code for a failed suite. Open `runs/suite-*/report.html` to follow links to each case. Keep the directory tree intact. The summary in `suite.json` records the requested count, status and individual results.

## Compare two saved runs

Replace the sample directories with the paths printed by two completed runs.

```powershell
.\kmodlab.cmd compare runs/suite-BEFORE runs/suite-AFTER
.\kmodlab.cmd analyze runs/suite-AFTER
```

Comparison reads saved summaries for suites, kernel matrices or individual tests and builds. It matches case name (when present), module, action and exact kernel release. Keep case names stable. A new kernel appears as an added target. Removing the previous one produces a missing target. Each matched pair is marked `regressed`, `fixed` or `unchanged` based on pass/fail status. Changed module parameters, verified firmware, model digests and module digests appear separately. Build paths and debug data can change binary digests.

The current directory of results receives `comparison.json` and `comparison.html`. Repeating a comparison replaces those two files. The original `report.html` is preserved. Any current failure or missing target causes a nonzero exit code, including a failure present in both runs. Interrupted results are rejected. Use `analyze` to regenerate the suite and child reports from their saved evidence without rebooting a guest.
