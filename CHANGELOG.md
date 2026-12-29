# Changelog

## 0.15.0 beta

- Extend [linear USB models](docs/models.md#write-a-linear-scenario) with `device.max_transfers` up to 2048 (default 256), bulk IN `delay_ms`, cancellation-gated `timeout` steps and `[idle_in]` requests held pending without synthetic empty completions. A timeout is confirmed only by a matching guest cancellation, and retries require explicit steps. The [timed example](examples/timed/) and [model guide](docs/models.md#interpret-the-evidence) describe the configuration and scheduling evidence.
- Record up to 8192 metadata-only usbmon events with `--usb-trace`, with framed counts and separate limit, truncation and incomplete-output states. Legacy records remain readable. HTML limits only the protocol display to 2048 rows; `protocol.json` retains the full transcript.

## 0.14.0 beta

- Test WPA2-Personal with CCMP on simulated radios or a USB station. Generate a fresh lab key or request the dedicated test passphrase through a hidden terminal prompt.
- Prepare a USB station image without taking a device, starting a guest or requesting credentials. Report preparation separately from physical tests.
- Measure sequential TCP download and upload, require a peer receipt and compare both rates. Set separate minimum rates and reproduce a rejected upload with a simulated fault.

## 0.13.0 beta

- Add opt-in [USB Wi-Fi station tests](docs/station.md) with driver ownership checks and a local open-network profile. Share the scan, association, DHCP, echo and disconnect steps with the simulated lab.
- Verify a 1 MiB TCP download with SHA-256, report elapsed time and rate, enforce an optional minimum and compare matched measurements.
- Include a one-shot lab peer, a simulated short-transfer failure and a VS Code task. Hardware checks remain outside CI.

## 0.12.0 beta

- Run an isolated [Wi-Fi lab](docs/wifi.md) in QEMU with two simulated radios, a guest access point and a separate station namespace.
- Verify scanning, association, DHCP, the selected interface, three large ICMP replies and disconnect. Disable the DHCP server to reproduce a failure after association.
- Cache guest tools for offline runs, select multiple kernels, review wireless checkpoints in HTML and JSON and compare fault settings across runs.

## 0.11.0 beta

- Configure target parameters in TOML or override them per run. Check declared names and verify guest sysfs values at every load. Compare requested settings across runs.
- Defer hardware attachment until guest initialization succeeds. Wait for QEMU hotplug before starting guest enumeration for physical devices and tablets.
- Verify Windows detachment, preserve the original failure when cleanup also fails and record recovery checkpoints in JSON and HTML. Leave ambiguous attachments untouched.
- Exercise successful hotplug and deliberate probe rejection with the virtual tablet.

### Firmware and USB preflight (0.10 development cycle)

- Pin local firmware by name and SHA-256. Verify the files on the host and in the guest, show evidence in reports and compare verified file sets. Exercise the kernel firmware loader with a synthetic fixture.
- Check a physical USB target with `usb --check` before sharing or attachment. Block passthrough for active network adapters and show Windows USB filter warnings during preflight.
- Optionally require a guest device node or sysfs path at each USB binding, including replug.

## 0.9.0

- Build and cache private Linux 7.0 guests with matching Kbuild trees, KASAN, kmemleak and Lockdep. Support named configurations and offline reuse.
- Request a guest leak scan with `--kmemleak`. Report configured checks, observed initialization and scan results separately. Save guest fault context and source locations in `incident.json`.
- Run virtual scenarios across multiple kernels with `suite`. Include five example cases, linked offline reports, a VS Code task and manual CI coverage.
- Compare saved tests, builds, matrices and suites. Flag regressions, missing targets and digest changes in HTML and JSON.

## 0.8.0

- Submit concurrent bulk requests across distinct endpoints, reverse the order of replies and match cancellation by transfer ID.
- Exercise driver timeouts, retries, disconnect with a pending read and verified module unloads. Use `--cycles N` for up to 32 async sessions per guest.
- Compare driver-reported URB allocations, releases, submissions and callbacks. Record per-cycle evidence in `async.json` and HTML. Recognize additional kernel diagnostics when available.
- Add an `async` project template, three virtual device scenarios, a driver guide, a VS Code task and manual CI checks.

## 0.7.0

- Test virtual USB Ethernet with the `usbnet` project template, a Linux network driver and an independent in-guest frame checker.
- Check MAC, MTU, carrier, link state, interface removal and per-session counters. Verify outgoing bulk data and received Ethernet frames byte by byte.
- Model dropped replies, undersized frames and payload corruption in TOML. Preserve counter evidence on payload failures.
- Add `ethernet.json`, an offline report table, a VS Code task and manual CI checks.

## 0.6.0

- Model vendor control requests alongside bulk transfers. Match setup fields and optional request lengths, including zero-length commands, short reads and EP0 stalls.
- Store and retrieve register bytes across control and bulk requests. Define state machines with branching, polling and a required final state. Replug restores register defaults and initial state.
- Include control setup metadata, register names and state transitions in offline reports. Keep data-stage bytes out of the transcript.
- Add a `control` driver template, a working controller example, a deliberate address mismatch, an English guide, a VS Code task and manual CI coverage. Existing ordered models remain supported.

## 0.5.0

- Describe a high-speed virtual USB device and ordered bulk requests in TOML. Validate with `model FILE`, cache dependencies with `setup --model` and run with `test --model FILE`.
- Check exact OUT bytes, return short IN replies, inject stalls and track endpoint recovery across reconnects. Model tests require driver binding and support kernel matrices, GDB and usbmon.
- Save a metadata-only transcript in `protocol.json` and display matched steps, cleared stalls and failure offsets in offline reports.
- Add the `protocol` template, a Linux driver, three scenarios, a VS Code recovery task and manual CI checks.

## 0.4.0

- Stop once at a driver callback with `test --break-at FUNCTION`, or attach interactively through `test --wait-gdb` and `gdb`.
- Prepare a private GDB installation with `setup --gdb`. Added a Linux and WSL VS Code launch profile and debug tasks.
- Generate offline HTML and JSON diagnostics for completed and failed runs. Map module stack frames to source lines using the matching module digest, ELF symbols, and DWARF.
- Export up to 256 guest usbmon events as metadata-only CSV and an expandable report table with `test --usb-trace`.
- Regenerate reports with `analyze DIR` without rebuilding or booting a guest.
- Detect Linux warnings that include the source location before the CPU identifier. These could previously pass unnoticed.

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
