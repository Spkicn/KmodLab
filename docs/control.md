# USB control requests and state machines

Use vendor requests on endpoint zero (EP0) to test register access, initialization and polling. A model can combine control and bulk transfers in one session. The [Linux driver](../examples/control/labctrl.c) and [controller model](../examples/control/device.toml) use a synthetic protocol.

## Run the controller

From PowerShell in the repository root, run the following commands. On Linux use `python3 -m kmodlab` in place of `.\kmodlab.cmd`. See [USB model setup](models.md) for cache details.

```powershell
.\kmodlab.cmd setup --model
.\kmodlab.cmd model examples/control/device.toml
.\kmodlab.cmd test examples/control/kmodlab.toml --model examples/control/device.toml --offline --replug --usb-trace
```

The driver starts with an early status request. The model stalls it, and the next SETUP request reads the default register. The driver writes and reads back two different values. A zero-length command starts the controller. Two identical polls receive busy and ready replies. The final bulk IN returns the last value written over EP0.

| Driver action | State change | Transfers per connection |
| --- | --- | ---: |
| Early status, then read defaults | cold -> idle -> ready | 2 |
| Write and read configuration twice | ready -> written -> ready, repeated | 4 |
| Start, poll busy, poll ready | ready -> starting -> active -> streaming | 3 |
| Verify bulk readback | streaming -> running | 1 |

Expect two sessions, 18 control requests, two bulk reads and two successful bindings. Add `--break-at labctrl_probe` after `setup --gdb` to debug one kernel. For a matrix use `--all-cached` without the breakpoint. VS Code includes **KmodLab: Test USB controller states**.

To reproduce a deliberate setup mismatch, use the following command.

```powershell
.\kmodlab.cmd test examples/control/kmodlab.toml --model examples/control/mismatch.toml --offline
```

Expect exit code 1. At cycle 1, step 2 the scenario expects `wIndex=0x0021` and the driver sends `wIndex=0x0020`. Open `report.html` for the failure and the last matched transfer.

## Create a driver and model

```powershell
.\kmodlab.cmd init ..\demo-control --template control
.\kmodlab.cmd test ..\demo-control\kmodlab.toml --model ..\demo-control\device.toml
```

Keep the device ID aligned with the driver's ID table. Use `endpoints = []` for a control-only interface. EP0 is implicit. The following standalone model describes a two-byte register that a driver can write and read. The full example driver expects the longer scenario above.

```toml
[device]
name = "Configuration register"
id = "f055:0006"
endpoints = []

[registers]
config = "00 00"

[machine]
initial = "idle"
final = "verified"

[[rule]]
state = "idle"
control = { type = 0x40, request = 0x10, index = 0x20 }
register = "config"
next = "written"

[[rule]]
state = "written"
control = { type = 0xc0, request = 0x11, index = 0x20 }
length = 8
register = "config"
next = "verified"
```

## Select a request

Use either `control` or a declared bulk `endpoint` on each `[[rule]]` or ordered `[[step]]`. The following fields belong inside `control`.

| Field | USB field | Matching |
| --- | --- | --- |
| `type` | bmRequestType | Vendor OUT uses `0x40`, `0x41` or `0x42` for device, interface or endpoint. IN uses `0xc0`, `0xc1` or `0xc2`. |
| `request` | bRequest | Required integer from 0 to 255. |
| `value` | wValue | Integer from 0 to 65535. Defaults to zero. |
| `index` | wIndex | Integer from 0 to 65535. Defaults to zero. |

Place optional `length` alongside `control` to require an exact wLength. The same option checks the bulk request size. OUT always requires an exact byte count. IN permits a larger buffer and returns a short reply. Keep control transfers within the limits of the driver and QEMU.

Standard enumeration and halt clearing never consume a rule. Unsupported class requests stall. Models with no control entries retain the default vendor stall. Once a control entry is present, unexpected vendor requests fail the test with their setup fields.

## Choose an action

- `data = "01 02"` checks an exact OUT or supplies a fixed IN. Use `data = ""` for a zero-length command.
- `register = "config"` stores an OUT data stage or returns the last stored bytes on IN. Initial hex bytes set the fixed width. Use up to 64 named registers of 1 to 256 bytes each. Values are opaque bytes in wire order. Control and bulk transfers share a register bank. A rejected write leaves the register and state unchanged.
- `stall = true` stalls the request. Omit `data` for IN and include the expected bytes for OUT. A stall can transition to a new state. The next SETUP starts a fresh control transfer. A stalled bulk endpoint still requires halt clearing or reset. Register actions cannot combine with fixed data or stalls.

## Specify the completion condition

For exact order and counts use `[[step]]` as in the [bulk guide](models.md). For branching or polling use `[machine]` with `initial`, `final` and 1 to 256 `[[rule]]` entries. Each rule requires `state`. Omit `next` to remain in that state. State names and register names follow the same case-sensitive ASCII naming rules as labels.

The current state and the four setup fields (or bulk endpoint) select one rule. Length and payload checks follow selection. Duplicate selectors, unreachable states and states with no path to the final state fail validation. A session must match at least one transfer and end in the final state within 256 transfers. A branch can bypass optional actions. Use distinct states for mandatory actions. A nonmatching request fails immediately.

Replug checks the previous session before restoring the initial state and register defaults. A USB bus reset clears endpoint halts and configuration while retaining the scenario position, state and registers. The model does not execute scripts or simulate elapsed time, firmware or radio behavior.

## Read the evidence

`protocol.json` records each matched setup tuple, requested and transferred sizes, register names and state transitions. `diagnostics.json` includes a control request count and the current and expected states. Check the final test result for driver binding and kernel failures. The reports exclude data-stage payloads and register contents. Setup fields such as wValue and wIndex can themselves contain sensitive information. Review them before sharing.
