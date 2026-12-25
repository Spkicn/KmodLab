# Changelog

## 0.3.0

- Inspect Windows and Linux USB devices with `usb` or `usb --json`.
- Exercise guest USB enumeration, driver binding, disconnect, and reconnect with an emulated tablet and a new sample driver.
- Pass one explicitly selected USB device to a single guest. On Windows, temporarily attach a shared device to WSL with usbipd-win and detach it after the run.
- Stream guest output with `--live`, retain the raw serial log, and record successful USB events in the JSON report.
- Add a VS Code hotplug task and a virtual USB check to the manual CI workflow. Existing projects and SDKs continue to work.

## 0.2.0

### Kernel management

- List cached kernels with `kernels`. Add `--available` to see releases in the local Ubuntu package indexes.
- Prepare multiple releases with `setup -k RELEASE`, and choose a verified default with `use RELEASE`.
- Reuse the v0.1 SDK, compiler, and QEMU. Each extra release adds only the image, modules, and two header packages.
- Use `--offline` to prevent SDK downloads. The supported target family is Ubuntu 7.0 generic on x86_64.

### Driver projects and tests

- Generate a minimal module, virtual Ethernet driver, or USB registration example with `init`.
- Run multiple builds or guest tests using repeated `-k` arguments, `--all-cached`, or a TOML release list.
- Inspect per-kernel logs and a combined `matrix.json` report. Failed targets leave the rest of the matrix runnable.
- Run the sample on all cached kernels from VS Code. The manual CI workflow also tests generated projects.

### Compatibility

Existing manifests, default commands, and single-target result paths continue to work. The Windows launcher now resolves relative project paths from the caller's directory. The USB example uses an empty device ID table and tests registration only.

## 0.1.0

- Introduced a WSL2 launcher, an isolated Ubuntu SDK, and disposable QEMU guests.
- Added the virtual Ethernet example, dependency ordering, sysfs assertions, link-state checks, and per-run logs.
