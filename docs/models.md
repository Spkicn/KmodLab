# Model a USB bulk device

Linear models can delay selected bulk IN completions, withhold a bulk IN until the guest cancels it and leave matching bulk IN requests pending after the required sequence. They can also raise the per-session transfer limit for long transfer sequences. For concurrent batches and cancellation, see [asynchronous USB](async.md). For Ethernet frames, MAC and MTU checks, see [USB Ethernet](ethernet.md). For vendor requests, dynamic register values and branching scenarios, see [control requests and state machines](control.md). All modes use the same backend.

A linear model describes a virtual USB device and the ordered bulk or vendor-control transfers a Linux driver should perform. The [example driver](../examples/protocol/labproto.c) uses a synthetic protocol and ID. The [timed example](../examples/timed/) adds delayed and cancelled reads and two idle pending reads.

## Run the examples

From the repository root in PowerShell, validate the file, cache the backend once and boot the guest. On Linux, replace `.\kmodlab.cmd` with `python3 -m kmodlab`.

```powershell
.\kmodlab.cmd model examples/protocol/device.toml
.\kmodlab.cmd setup --model
.\kmodlab.cmd test examples/protocol/kmodlab.toml --model examples/protocol/device.toml --offline
```

`model FILE` checks the TOML without building anything. `setup --model` adds Ubuntu's `libusbredirparser1t64` to the private cache and checks QEMU's `usb-redir` device. A test without `--offline` can do that automatically. The backend uses a private Unix socket. It requires no TCP listener, Windows service, usbipd-win or physical device.

The guest loads the module before hotplug. Linux enumerates the device, matches the USB ID and calls `probe`. The example writes `HELLO` and reads `READY`. It then asks for status and validates the four-byte reply. Each read requests 64 bytes, so both responses exercise short reads. Check for `KML_USB_BOUND` and the final `PASS`.

Run the timed example, including a replug that repeats every scheduled read in a fresh session:

```powershell
.\kmodlab.cmd model examples/timed/timed.toml
.\kmodlab.cmd test examples/timed/kmodlab.toml --model examples/timed/timed.toml --replug --offline
```

[timed.toml](../examples/timed/timed.toml) writes `OPEN`, delays the `READY` reply by 150 ms, withholds the next reply until its URB is killed, accepts the `AGAIN` retry as a new explicit step and holds two 64-byte idle reads per session. Expect two `KML_USB_BOUND` markers, exit code 0 and `scheduling.delayed.completed`, `scheduling.timeouts.confirmed` and `scheduling.idle_in.observed` populated in `protocol.json`. The backend never completes an idle read and never invents a timeout when QEMU does not forward the cancellation.

### Exercise recovery and deliberate failures

```powershell
.\kmodlab.cmd test examples/protocol/kmodlab.toml --model examples/protocol/recovery.toml --replug --usb-trace --offline
.\kmodlab.cmd test examples/protocol/kmodlab.toml --model examples/protocol/mismatch.toml --offline
```

- [Recovery](../examples/protocol/recovery.toml) stalls the first IN. Linux reports `-EPIPE`. The driver clears the halt and retries once. Replug runs the five transfers again with fresh endpoint state. Expect ten matched transfers and two `STALL / CLEARED` rows.
- [Mismatch](../examples/protocol/mismatch.toml) expects `10 02` where the driver sends `10 01`. Expect exit code 1 and `Cycle 1, step 3: Request status: OUT mismatch at byte 1`. Cycles and steps start at 1. Byte offsets start at 0.
- To test rejection by the driver, copy [device.toml](../examples/protocol/device.toml) and change the final reply from `90 01 00 2a` to `90 01 00 2b`. All transfers should match the model. The driver rejects the reply with `-EBADMSG` and the binding check fails. Look for `Protocol exchange failed` in `serial.log`.
- To see timeout evidence rejected, copy [timed.toml](../examples/timed/timed.toml), remove the `timeout = true` step or point it at an endpoint the driver never cancels. Expect a cycle error naming the withheld step and `timeout cancellation not observed`; a wall-clock wait alone never sets `timeout_cancelled`.
- To see idle validation fail, remove the driver's idle reads while keeping `[idle_in]`. Expect exit code 1 and `missing idle IN request on endpoint 0x82`; completing the four required steps alone is not enough.

Use `--all-cached` for a kernel matrix after setup. On a single kernel, add `--break-at labproto_probe` after `setup --gdb` to record a [GDB backtrace](debugging.md). In VS Code run **KmodLab: Test USB protocol recovery** for the recovery case.

## Create your own project

```powershell
.\kmodlab.cmd init ..\demo-protocol --template protocol
.\kmodlab.cmd test ..\demo-protocol\kmodlab.toml --model ..\demo-protocol\device.toml
```

The template includes the driver and all three scenarios. Specify `--model FILE` explicitly on each test. Paths are relative to the caller. Without a device selection the driver only registers. Model tests require the module to own the interface. Combining a model with `--usb`, `--usb-tablet` or `--windows-bus` is an error.

## Write a linear scenario

This two-step file expects a driver that performs only one exchange. The bundled protocol driver performs two exchanges and needs the full [four-step file](../examples/protocol/device.toml).

```toml
[device]
name = "Handshake"
id = "f055:0005"
endpoints = [0x01, 0x82]

[[step]]
label = "Hello"
endpoint = 0x01
data = "48 45 4c 4c 4f"

[[step]]
label = "Ready"
endpoint = 0x82
data = "52 45 41 44 59"
```

| Field | Meaning |
| --- | --- |
| `device.name` and optional `step.label` | 1 to 63 ASCII characters. Start with a letter or digit. Spaces, dots, underscores and hyphens are also allowed after the first character. |
| `device.id` | Four hex digits each for the vendor and product ID. Match the driver's ID table. |
| `device.endpoints` | Unique addresses. OUT uses `0x01..0x0f` and IN uses `0x81..0x8f`. Endpoint zero handles enumeration. |
| `device.max_transfers` | Optional linear-only session limit. Integer `1..2048`, default `256`. Must cover the required steps and leave room for idle reads. |
| `step.endpoint` | One declared address. The high bit selects the direction. |
| `step.data` | Hex bytes with optional whitespace between pairs. OUT must match exactly. IN returns these bytes and fails if the requested buffer is too small. An empty string represents zero bytes. |
| `step.stall` | Optional boolean. A stalled OUT still checks the expected bytes. Omit `data` for a stalled IN. A retry needs its own step. |
| `step.delay_ms` | Optional integer `1..30000`. Delays a non-stalled bulk IN completion by at least this many milliseconds of host monotonic time. |
| `step.timeout` | Optional boolean. `true` withholds a non-stalled bulk IN until a matching usbredir `CANCEL` arrives. Not allowed together with `delay_ms`. |

Supply 1 to `device.max_transfers` steps per session, up to 65,535 bytes per step and up to 8 MiB per UTF-8 file. The reader and `parse()` both stop above 8 MiB, so oversized files fail without loading the rest. `device.max_transfers` defaults to 256 and accepts at most 2048, applies only to linear `[[step]]` models, and must leave at least one transfer of budget for `[idle_in]`. State machines keep their 256-rule limit and 256-transfer session limit; async batches keep 2 to 16 fixed bulk steps; Ethernet scenarios keep 1 to 64 frames. Each step matches one bulk request seen by the backend. Wrong endpoints, extra requests and incomplete sequences fail the test. Replug starts the sequence again with fresh pending state and counters. A bus reset clears endpoint halts without rewinding the sequence, and fails while a delayed, timed or idle request is pending.

### Delay a bulk IN completion

```toml
[device]
name = "Delayed reply"
id = "f055:0005"
endpoints = [0x01, 0x82]

[[step]]
endpoint = 0x01
data = "01"

[[step]]
label = "Delayed status"
endpoint = 0x82
data = "aa bb"
delay_ms = 250
```

`delay_ms` applies only to a linear, non-stalled bulk IN step; OUT steps, vendor-control steps, stalls and machine, async or Ethernet models reject it. The backend records the request on arrival, keeps the event `pending` with zero bytes, arms a monotonic deadline and sends the unchanged IN reply when the deadline passes. The guest supervision loop includes the next deadline in its `selector` wait and calls the backend timer service; the event loop is never blocked and the host never sleeps to simulate the delay. The completed event records `delay_ms` and measured `elapsed_ms`. Delayed responses may overlap; the backend releases them in monotonic deadline order. An early `CANCEL` for that request removes the timer, marks the event `cancelled` and makes a later completion attempt fail; a cancelled required delay is not a successful step.

### Withhold a reply until cancellation

```toml
[[step]]
label = "Withheld data"
endpoint = 0x82
data = "11 22"
timeout = true

[[step]]
label = "Retry data"
endpoint = 0x82
data = "11 22"
```

`timeout = true` accepts only a linear non-stalled bulk IN. It may be combined with `register` and an exact request `length`, but not with `delay_ms`. The backend leaves the event `pending`, sends no reply and records the request ID; it sets `result` to `timeout_cancelled` only when a usbredir `CANCEL` with that exact ID arrives. A cancellation for another ID, a second cancellation for the same resolved ID, a reset while the request is pending or completion before cancellation fails the cycle. `timeout` is a boolean; `timeout = false` is an ordinary immediate step. A retry is never synthesized: add the next `[[step]]` explicitly, and a pending timeout rejects the next required request until its matching cancellation arrives. Request IDs only need to be unique among pending usbredir packets; after a scheduled request has completed or been cancelled, a later explicit step may reuse its ID. An unknown CANCEL, or a duplicate CANCEL for an ID that is no longer pending, still fails. A normal transfer with an unexpected endpoint cannot satisfy the retry. A timeout step is considered satisfied by its observed cancellation; an uncancelled pending timeout leaves the cycle failed even if the guest exits.

### Hold idle bulk IN requests

```toml
[device]
name = "Idle reads"
id = "f055:0005"
endpoints = [0x01, 0x82]
max_transfers = 16

[idle_in]
endpoint = 0x82
length = 64
max_pending = 2

[[step]]
endpoint = 0x01
data = "01"

[[step]]
endpoint = 0x82
data = "02"
```

`[idle_in]` is an independent top-level table available only to linear `[[step]]` models. `endpoint` is required; it must be declared in `device.endpoints` and be a bulk IN address. `length` defaults to `2048` and must be an integer `1..65535`; `max_pending` defaults to `32` and must be an integer `1..2048`. `device.max_transfers` must be strictly greater than the required step count so at least one idle transfer fits, including the default limit of 256. All fields are validated strictly and unknown fields fail.

Idle requests are accepted only after every required step has succeeded, on the exact declared endpoint and with a request length equal to `idle_in.length`. Each matching request is recorded as `pending` with `idle_in: true`, zero bytes and no reply; empty or short completions are never sent, and the idle request does not advance the required-step index or count as completed. A request with another endpoint, another length, a payload on the IN pipe or an OUT direction fails instead of being held. The number of concurrently pending idle requests cannot exceed `max_pending`, and every accepted transfer, including idle requests, counts against `device.max_transfers`.

At least one matching idle request must be observed in each cycle before `complete()` succeeds. A matching `CANCEL` resolves its request as `idle_cancelled`; an unknown or duplicate cancellation fails. Pending idle requests may remain at normal termination, or when the USB device is removed; removal and the start of a new cycle clear them as `idle_disconnected`, so they never satisfy a later cycle. A removed backend ignores late cancellations. Replug requires fresh idle requests in the next cycle. `scheduling.idle_in.pending` reports requests still held at the end of the run; `observed`, `cancelled`, `disconnected`, `pending` and `peak_pending` are run-wide counts, and `peak_pending` is the maximum concurrent idle count in any cycle.

## Interpret the evidence

Open `report.html` for the results. Ordinary models keep the same `protocol.json` shape: model name, SHA-256 digest of the file, USB ID, session count, matched transfers, endpoint clears and replay errors. `status.json` includes that transcript alongside the overall result and `diagnostics.json` summarizes counts. Check the final status and serial log even if every transfer matched.

Models that use `[idle_in]`, `delay_ms`, `timeout = true` or a non-default `max_transfers` add a `scheduling` object to `protocol.json` and `status.json`:

```json
"scheduling": {
  "clock": "monotonic",
  "max_transfers": 16,
  "accepted": 8,
  "pending": 0,
  "delayed": {"completed": 2, "cancelled": 0, "pending": 0},
  "timeouts": {"confirmed": 2, "pending": 0},
  "idle_in": {
    "endpoint": "0x82", "length": 64, "max_pending": 32,
    "observed": 4, "completed": 0,
    "cancelled": 4, "disconnected": 0, "pending": 0,
    "peak_pending": 2
  }
}
```

`accepted` counts recorded transfers across all cycles; `pending` is the number still held. Per-event results distinguish `ok`, `stall`, `pending`, `timeout_cancelled` (a matching cancel resolved a timed step), `cancelled` (an early cancel of a delayed step), `idle_cancelled` and `idle_disconnected`. Timed and idle events may include `request_id`; delayed events include `delay_ms` on arrival and `elapsed_ms` when completed; idle events include `idle_in: true`. A timed event retains `timeout: true` with `bytes: 0` until its cancellation. These fields are verifiable evidence from the host scheduler and the received usbredir frames, not payload copies.

The transcript omits payloads. Labels, device IDs and kernel messages can still contain sensitive information. Inspect artifacts before sharing. `--usb-trace` adds guest usbmon metadata. Those records contain no payload bytes and cannot reconstruct a scenario. Author the expected bytes manually.

## Scope and limitations

The backend presents a high-speed USB 2.0 device with one configuration, one vendor-specific interface and 512-byte bulk endpoints. It handles standard enumeration, endpoint status and halt clearing. Models can opt into [vendor control requests](control.md). Interrupt and isochronous endpoints, capture import and firmware or radio behavior are outside this version's scope.

`delay_ms` schedules the backend's reply from request arrival using monotonic time and `selector` wakeups; it does not model USB wire latency, host scheduling or throughput. Guest elapsed time can therefore exceed the requested delay. `timeout = true` is confirmed only by the matching usbredir `CANCEL`; the protocol does not say why the guest cancelled, and QEMU must forward that cancellation for the step to pass. If the guest never cancels, the run fails with a pending timeout and no `timeout_cancelled` result is fabricated. Async batches, state machines and Ethernet scenarios keep their existing behavior and reject timing fields and `[idle_in]`. Test physical hardware separately using the [USB guide](usb.md).
