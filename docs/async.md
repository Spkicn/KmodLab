# Asynchronous USB lifecycle tests

Use this mode to test concurrent USB request blocks (URBs), completion callbacks, a driver timeout and disconnect with a pending read. Each cycle ends with a module unload. All traffic stays in a QEMU guest and the private USB model. The [example driver](../examples/async/labasync.c) implements the audit interface described below.

## Run the example

In PowerShell at the repository root, prepare the [USB model backend](models.md) once. On Linux replace `.\kmodlab.cmd` with `python3 -m kmodlab`.

```powershell
.\kmodlab.cmd setup --model
.\kmodlab.cmd model examples/async/timeout.toml
.\kmodlab.cmd test examples/async/kmodlab.toml --model examples/async/device.toml --offline
.\kmodlab.cmd test examples/async/kmodlab.toml --model examples/async/timeout.toml --cycles 5 --usb-trace --offline
```

The VS Code task **KmodLab: Stress asynchronous USB** runs the timeout scenario five times. To test every cached kernel add `--all-cached`. To stop in the completion callback on one kernel, run `setup --gdb` and add `--break-at labasync_complete` to a single cycle. KmodLab rejects multi-cycle debugging because reloading changes module addresses.

Run the negative case separately. Expect exit code 1 and `Async data mismatch on 0x84`. The fourth reply has an incorrect final byte. USB transport success alone cannot verify that the driver accepted the data.

```powershell
.\kmodlab.cmd test examples/async/kmodlab.toml --model examples/async/mismatch.toml --offline
```

## How the test works

1. The sample submits two writes and two reads using `usb_submit_urb` before waiting for completions. The model holds every request until the full batch arrives. The report records the observed peak number of outstanding USB requests.
2. The model sends replies in reverse arrival order. It correlates requests by usbredir ID, so the driver can submit the endpoints in any order. The host checks OUT bytes and the sample checks IN bytes. The order of guest callbacks can differ from the order of replies.
3. In [timeout.toml](../examples/async/timeout.toml), the model withholds the first read on `0x84`. The sample waits 500 ms for that slot, kills the URB, checks the cancellation status and retries once. The model requires a cancellation for the original ID before accepting the retry. The guest timeout covers the whole run and remains independent of this driver timeout.
4. The driver submits another read on `0x82`. The host waits for the guest to signal readiness and for that read to be pending, then disconnects the model. The disconnect handler synchronously drains the URBs before freeing their buffers.
5. The guest reads the driver counters, unloads the module and checks both `/proc/modules` and `/sys/module`. Later cycles reload the target in the same guest, reconnect the device and start a fresh batch. Dependencies remain loaded.

Each cycle ends with a disconnected device, including the last cycle. `--cycles N` accepts 1 through 32 and defaults to 1. For async models `--replug` requests two cycles. Use only one of these options. For long runs, increase `test.timeout` in the project configuration as needed. Configured sysfs paths are checked while bound in every cycle. The separate `test.interface` link check cannot run after teardown.

## Write a model

```powershell
.\kmodlab.cmd init ..\demo-async --template async
.\kmodlab.cmd test ..\demo-async\kmodlab.toml --model ..\demo-async\timeout.toml --cycles 3
```

Start from [device.toml](../examples/async/device.toml). Add the following table before the first `[[step]]` in place of its existing `[async]` table to enable the driver timeout.

```toml
[async]
timeout_endpoint = 0x84
disconnect_endpoint = 0x82
```

Define 2 to 16 fixed bulk steps with distinct declared endpoint addresses. Each step uses the [bulk data format](models.md#write-a-linear-scenario) and may specify an exact requested `length`. The steps describe one concurrent batch. Both endpoint selectors must refer to IN steps. Omit `timeout_endpoint` to disable the timeout. KmodLab adds the retry when needed and a final pending read automatically. Control steps, stalls, registers, state machines and Ethernet scenarios use separate model modes.

## Driver contract

A compatible driver exposes a read-only module parameter named `audit`. It returns `pending` during setup, `armed` once the final IN is submitted and six space-separated decimal counts after disconnect cleanup. Use one modeled interface per load. The sample reuses the same URBs for retry and the final read.

| Field in order | Normal | Timeout | Meaning |
| --- | ---: | ---: | --- |
| allocated | 4 | 4 | One URB per batch step |
| released | 4 | 4 | Driver references released after draining |
| submitted | 5 | 6 | Accepted submissions including the final read |
| callbacks | 5 | 6 | Completions including cancellations |
| cancelled | 1 | 2 | Disconnect cancellation plus any timeout cancellation |
| retries | 0 | 1 | Resubmissions after timeout |

For other batch widths, allocations and releases equal the width. Submissions and callbacks equal the width plus one final read and any retry. Missing audits, incorrect counters, failed unloads, unexpected requests and missing disconnects fail the run.

## Interpret results

Open `report.html` for per-cycle counts and reply order. `async.json` combines the host observations with the driver audit. `sessions[].cancelled` counts observed timeout cancellations and `sessions[].disconnected` counts pending reads retired at disconnect. `sessions[].driver.cancelled` includes both. `protocol.json` records transfer metadata and omits payloads. `status.json` and `diagnostics.json` include the audit. Run `analyze DIR` to regenerate reports. The optional guest usbmon trace records up to 8192 metadata events and reports truncation if more arrive.

The audit checks driver-reported URB references, callback balance, outstanding modeled requests and module removal. These measurements cannot establish the absence of all kernel memory leaks. KmodLab also recognizes kernel warnings, selected sanitizer findings and kmemleak reports in the serial log when the running kernel produces them. Use a [debug guest](quality.md) for KASAN and explicit kmemleak scans. The model tests distinct bulk endpoints and a deterministic cancellation path. It does not emulate hardware timing or benchmark throughput.
