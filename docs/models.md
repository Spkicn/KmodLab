# Model a USB bulk device

For concurrent bulk transfers and cancellation, see [asynchronous USB](async.md). For Ethernet frames, MAC and MTU checks, see [USB Ethernet](ethernet.md). For vendor requests, dynamic register values and branching scenarios, see [control requests and state machines](control.md). Both modes use the same backend.

A model describes a virtual USB device and the ordered bulk transfers a Linux driver should perform. The [example driver](../examples/protocol/labproto.c) uses a synthetic protocol and ID.

## Run the example

From the repository root in PowerShell, validate the file, cache the backend once and boot the guest. On Linux, replace `.\kmodlab.cmd` with `python3 -m kmodlab`.

```powershell
.\kmodlab.cmd model examples/protocol/device.toml
.\kmodlab.cmd setup --model
.\kmodlab.cmd test examples/protocol/kmodlab.toml --model examples/protocol/device.toml --offline
```

`model FILE` checks the TOML without building anything. `setup --model` adds Ubuntu's `libusbredirparser1t64` to the private cache and checks QEMU's `usb-redir` device. A test without `--offline` can do that automatically. The backend uses a private Unix socket. It requires no TCP listener, Windows service, usbipd-win or physical device.

The guest loads the module before hotplug. Linux enumerates the device, matches the USB ID and calls `probe`. The example writes `HELLO` and reads `READY`. It then asks for status and validates the four-byte reply. Each read requests 64 bytes, so both responses exercise short reads. Check for `KML_USB_BOUND` and the final `PASS`.

## Exercise recovery and a deliberate failure

```powershell
.\kmodlab.cmd test examples/protocol/kmodlab.toml --model examples/protocol/recovery.toml --replug --usb-trace --offline
.\kmodlab.cmd test examples/protocol/kmodlab.toml --model examples/protocol/mismatch.toml --offline
```

- [Recovery](../examples/protocol/recovery.toml) stalls the first IN. Linux reports `-EPIPE`. The driver clears the halt and retries once. Replug runs the five transfers again with fresh endpoint state. Expect ten matched transfers and two `STALL / CLEARED` rows.
- [Mismatch](../examples/protocol/mismatch.toml) expects `10 02` where the driver sends `10 01`. Expect exit code 1 and `Cycle 1, step 3: Request status: OUT mismatch at byte 1`. Cycles and steps start at 1. Byte offsets start at 0.
- To test rejection by the driver, copy [device.toml](../examples/protocol/device.toml) and change the final reply from `90 01 00 2a` to `90 01 00 2b`. All transfers should match the model. The driver rejects the reply with `-EBADMSG` and the binding check fails. Look for `Protocol exchange failed` in `serial.log`.

Use `--all-cached` for a kernel matrix after setup. On a single kernel, add `--break-at labproto_probe` after `setup --gdb` to record a [GDB backtrace](debugging.md). In VS Code run **KmodLab: Test USB protocol recovery** for the recovery case.

## Create your own project

```powershell
.\kmodlab.cmd init ..\demo-protocol --template protocol
.\kmodlab.cmd test ..\demo-protocol\kmodlab.toml --model ..\demo-protocol\device.toml
```

The template includes the driver and all three scenarios. Specify `--model FILE` explicitly on each test. Paths are relative to the caller. Without a device selection the driver only registers. Model tests require the module to own the interface. Combining a model with `--usb`, `--usb-tablet` or `--windows-bus` is an error.

## Write a scenario

This two-step file expects a driver that performs only one exchange. The bundled driver performs two exchanges and needs the full [four-step file](../examples/protocol/device.toml).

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
| `step.endpoint` | One declared address. The high bit selects the direction. |
| `step.data` | Hex bytes with optional whitespace between pairs. OUT must match exactly. IN returns these bytes and fails if the requested buffer is too small. An empty string represents zero bytes. |
| `step.stall` | Optional boolean. A stalled OUT still checks the expected bytes. Omit `data` for a stalled IN. A retry needs its own step. |

Supply 1 to 256 steps per session, up to 65,535 bytes per step and up to 1 MiB per UTF-8 file. Unknown fields fail validation. Each step matches one bulk request seen by the backend. Wrong endpoints, extra requests and incomplete sequences fail the test. Replug starts the sequence again. A bus reset clears endpoint halts without rewinding the sequence.

## Interpret the evidence

Open `report.html` for the results. `protocol.json` records the model name, SHA-256 digest of the file, USB ID, session count, matched transfers, endpoint clears and replay errors. `status.json` includes the transcript alongside the overall result. `diagnostics.json` summarizes counts. Check the final status and serial log even if every transfer matched.

The transcript omits payloads. Labels, device IDs and kernel messages can still contain sensitive information. Inspect artifacts before sharing. `--usb-trace` adds guest usbmon metadata. Those records contain no payload bytes and cannot reconstruct a scenario. Author the expected bytes manually.

## Scope

The backend presents a high-speed USB 2.0 device with one configuration, one vendor-specific interface and 512-byte bulk endpoints. It handles standard enumeration, endpoint status and halt clearing. Models can opt into [vendor control requests](control.md). Interrupt and isochronous endpoints, timing simulation, capture import and firmware or radio behavior are outside this version's scope. Test physical hardware separately using the [USB guide](usb.md).
