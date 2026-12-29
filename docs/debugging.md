# Debugging and diagnostics

KmodLab can stop inside a loaded out-of-tree module, map kernel stack frames to source, and summarize USB transfers. The examples use a disposable QEMU guest and require no physical hardware.

## Capture a breakpoint

Run these commands in PowerShell from the repository root. For Ubuntu, replace `.\kmodlab.cmd` with `python3 -m kmodlab`.

```powershell
.\kmodlab.cmd setup --gdb
.\kmodlab.cmd test --break-at lab_open --offline
```

The first command prepares the SDK and a private copy of GDB. As with the SDK, downloads use the local APT indexes and SHA-512 verification. The first debug run can prepare GDB automatically when online. No system debugger installation is required.

KmodLab boots one kernel, loads the module, and reads the live section addresses from sysfs. The guest waits while GDB connects over a private Unix socket and registers the relocated symbols. GDB arms a hardware breakpoint on the first instruction of the selected function. After a hit it prints the source location and up to six stack frames, detaches, and lets the guest finish its checks. Look for `KML_BREAK lab_open` and a final `PASS`.

Use one named C function defined by the target module. The function must run **after** module initialization. For example, use `lab_open` for the virtual Ethernet driver or `labusb_probe` for the tablet. An invalid function, a missed breakpoint, or a guest timeout fails the run. If your project defines a kernel matrix, select one kernel with `-k RELEASE`.

The debugger uses the module's own DWARF information. Optimized code may have unavailable local variables or multiple instructions on one source line. KmodLab does not download a matching full-kernel `vmlinux`. Frames outside the module may appear as `??`. No GDB TCP listener is opened.

## Inspect the guest interactively

From the first terminal, start the test and wait for the message `GDB ready`.

```powershell
.\kmodlab.cmd test --wait-gdb
```

From a second terminal in the same workspace, distribution, and Linux account, attach to the guest.

```powershell
.\kmodlab.cmd gdb
```

At the GDB prompt, try the following commands. The interface callback runs after `continue`. Detach to let the guest finish.

```text
break lab_open
continue
info args
bt 6
detach
quit
```

The default guest timeout is 90 seconds, including the time spent waiting or stopped. For a longer session, set `timeout = 600` in the configuration's `[test]` table. One interactive session can be active per Linux user and SDK cache. Automated and interactive debugging are mutually exclusive. The automatic `gdb.log` and hit count apply to `--break-at` only.

## Use VS Code

1. Open the KmodLab repository root in VS Code on Linux, or open it through the WSL extension. Install Microsoft's C/C++ extension (`ms-vscode.cpptools`) on the Linux side.
2. Run the task **KmodLab: Wait for GDB**. Wait until the terminal prints `GDB ready`.
3. In **Run and Debug**, choose **KmodLab: Attach to waiting guest (Linux / WSL)**. Press **F5**. The initial stop can be inside kernel code with no matching source.
4. Set a breakpoint in `examples/vnet/labnet.c` inside `lab_open` and continue. Inspect the stack and arguments, then detach or continue until the guest exits.

The [launch configuration](../.vscode/launch.json) uses the [GDB/MI launcher](../.vscode/kmodlab-gdb). The extension requires a program path, so the profile supplies `/usr/bin/true` as a placeholder. The custom GDB startup script connects to the guest and loads module symbols. If a ZIP extractor dropped Linux executable permissions, run `chmod +x .vscode/kmodlab-gdb`. For terminal-only use, the task **KmodLab: Break on lab_open** runs the automated test without a debug extension.

## Record USB transfer metadata

Run the disposable tablet with tracing, binding checks, and no network access:

```powershell
.\kmodlab.cmd test examples/usb/kmodlab.toml --usb-tablet --require-bound --usb-trace --offline
```

Use `python3 -m kmodlab` in place of `.\kmodlab.cmd` on Ubuntu. Expect `PASS`, matching `KML_TRACE_BEGIN` and `KML_TRACE_END` counts, and `8192` as the limit in both lines. The count is the number observed in that run, not the limit.

The flag needs a USB target. This command exits 1 with `--usb-trace requires --model, --usb-tablet or --usb VID:PID.`

```powershell
.\kmodlab.cmd test examples/usb/kmodlab.toml --usb-trace
```

The guest loads `usbmon` before hotplug and records up to 8192 valid metadata events per run from all guest USB buses, including root hubs. That budget leaves headroom for enumeration before repeated transfer pairs; 2048 complete submission/completion pairs fit within it. The guest exports only the timestamp, event type, pipe, status, and transfer length. It does not export packet contents or raw request pointers. Root hub activity, in-flight requests, and the capture limit can make submission and completion counts differ.

Reaching 8192 records is a limit event, not truncation. Truncation is recorded only if an additional valid event arrives after the cap; later events are omitted. A single framed serial output lets the host verify that every captured record arrived. `diagnostics.json` reports `usb_records` (received rows), `usb_trace_limit`, `usb_limit_reached`, `usb_truncated`, `usb_incomplete`, and the observed totals in `usb_captured` and `usb_dropped`. Missing, duplicated, out-of-order or mismatched frame lines, malformed trace markers or records, and records outside the frame mark output as incomplete instead of truncated. Legacy serial logs without frames remain readable; crossing the old 256-record mark alone is not evidence of truncation.

| CSV field | Interpretation |
| --- | --- |
| `time_us` | Timestamp in microseconds from the guest's usbmon text stream. |
| `event` | `S` submission, `C` completion, or `E` submission error. |
| `pipe` | Transfer type and direction followed by bus, device, and endpoint. |
| `status` | Status from usbmon. A lowercase `s` identifies a control setup packet. A pending submission may have negative status. |
| `length` | Requested or completed byte count, depending on the event. |

USB tracing requires a [virtual model](models.md), `--usb-tablet` or explicit [physical USB selection](usb.md). A hard crash before the capture is flushed can leave no transfer records. Raw kernel and debugger logs may still include device identifiers, addresses, and local paths. Inspect artifacts before sharing.

## Read or regenerate a report

Open `report.html` in the results directory. The report works offline. Expand the transfer table to inspect individual events. A multi-kernel run includes an index linking to each kernel's report. Keep the directory structure intact when moving that index.

| File | Contents |
| --- | --- |
| `status.json` | Authoritative run status, kernel, last stage, and module digest when available. |
| `diagnostics.json` | Checkpoints, warning or failure lines, source locations, trace counts, and capture flags. |
| `incident.json` | Recognized guest faults, module frames and a bounded serial excerpt that may include addresses. |
| `gdb.log` | Automatic breakpoint transcript, when requested. |
| `async.json` | Per-cycle driver counters, outstanding requests and module unload evidence for [async USB](async.md). |
| `ethernet.json` | Expected and measured NIC counters, fault positions and interface lifecycle for Ethernet models. |
| `protocol.json` | Matched control and bulk requests, state transitions and endpoint recovery events for model tests. |
| `usb-trace.csv` | Captured USB metadata when records are available. No CSV is written when the run has no records. |
| `serial.log` | Guest console output and kernel messages. |

To repeat analysis on a completed local run without booting QEMU, substitute a real directory name in the command below.

```powershell
.\kmodlab.cmd analyze .\runs\labnet-EXAMPLE
```

The analyzer recognizes kernel panics, BUG, Oops, WARNING, guest failure markers and selected sanitizer, kmemleak and locking diagnostics. The [debug guest guide](quality.md) explains how to enable these checks. For frames such as `callback+0x8/0x20 [demo]`, it checks the saved module's SHA-256, identifies the function's ELF section, and resolves the offset using `objdump` and `addr2line`. Only frames explicitly attributed to the tested module are mapped. Ambiguous symbols, out-of-range offsets, missing debug data, or an unmatched module remain unresolved. A stack location is evidence for investigation and does not establish the root cause.

Reanalysis rebuilds derived files and preserves the original run status. A report for an older run can therefore display a warning that an earlier version missed. Re-run the test to apply the current pass/fail rules.

The USB transfers section shows every received trace row and labels the same limit, truncation, and incomplete-output states as `diagnostics.json`. Protocol replay keeps all matched transfers in `protocol.json`, but the HTML table displays at most the first 2048 rows and states the displayed and total counts when the view is limited.
