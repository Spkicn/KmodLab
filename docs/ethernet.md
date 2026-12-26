# USB Ethernet tests

Test a Linux USB network driver in an isolated QEMU guest. The [sample driver](../examples/usbnet/labeth.c) registers `kml0` and transfers one complete Ethernet frame per bulk transaction. A separate [guest checker](../kmodlab/kmlcheck.c) sends frames through the Linux network stack and verifies replies. No physical NIC, TAP device, USB sharing service or external network is required.

## Run the examples

From the repository root in PowerShell, prepare the [USB model backend](models.md) once. On Linux, replace `.\kmodlab.cmd` with `python3 -m kmodlab`.

```powershell
.\kmodlab.cmd setup --model
.\kmodlab.cmd model examples/usbnet/device.toml
.\kmodlab.cmd test examples/usbnet/kmodlab.toml --model examples/usbnet/device.toml --offline
.\kmodlab.cmd test examples/usbnet/kmodlab.toml --model examples/usbnet/loss.toml --replug --usb-trace --offline
```

| Scenario | Expected outcome per session |
| --- | --- |
| [device.toml](../examples/usbnet/device.toml) | Pass. Five frames sent and five verified, 640 bytes each way. |
| [loss.toml](../examples/usbnet/loss.toml) | Pass. Five sent, three delivered, two dropped, one receive error. TX totals 640 bytes and RX totals 384 bytes. |
| [corrupt.toml](../examples/usbnet/corrupt.toml) | Fail. The last byte of frame 5 differs even though both packet and byte counts match. |

Run the negative case separately. Expect exit code 1 and `Ethernet frame 5 mismatch at byte 127`. Frames start at 1. Byte offsets start at 0 and include the Ethernet header.

```powershell
.\kmodlab.cmd test examples/usbnet/kmodlab.toml --model examples/usbnet/corrupt.toml --offline
```

Use `--all-cached` to repeat a scenario on every cached kernel. On a single kernel, use `--break-at labeth_xmit` after `setup --gdb`. The VS Code task **KmodLab: Test USB Ethernet** exercises the loss and reconnect scenario.

## Create a project

```powershell
.\kmodlab.cmd init ..\demo-nic --template usbnet
.\kmodlab.cmd test ..\demo-nic\kmodlab.toml --model ..\demo-nic\device.toml
```

The template includes C source, Kbuild, a project configuration and three models. Set `test.interface` in the project to the name registered by the driver. The checker uses the reserved module name `kmlcheck`. Always pass `--model` to select a virtual NIC.

## Define the model

```toml
[device]
name = "USB Ethernet loss and runt"
id = "f055:0007"
endpoints = [0x01, 0x82]

[ethernet]
mac = "02:00:00:00:00:01"
mtu = 1400
frame_size = 128
frames = 5
drop = [2]
runt = [4]
```

Use exactly one bulk OUT and one bulk IN address. The model generates two ordered USB requests per frame. Use `[ethernet]` on its own with `[device]`. Combining it with steps, registers or a state machine fails validation.

| Field | Meaning |
| --- | --- |
| `mac` | Expected nonzero unicast address of the driver. The synthetic peer uses `02:00:00:00:00:02`. |
| `mtu` | Set and read back an MTU between 68 and 1500 bytes. |
| `frame_size` | From 60 to MTU + 14 bytes, including the Ethernet header and excluding the frame check sequence. |
| `frames` | From 1 to 64 exchanges per connection. |
| `drop` | Optional frame numbers. A zero-length USB IN completion signals a lost reply. The driver increments RX dropped. |
| `runt` | Optional frame numbers. A 10-byte reply is shorter than the Ethernet header. The driver increments both RX dropped and RX errors. |
| `corrupt` | Optional frame numbers. Flip the last payload bit. The guest expects the original bytes and fails at the first damaged reply. |

Fault lists must use unique, non-overlapping frame numbers. The sample uses a fixed MAC and endpoint pair. When adapting the model to a different driver, update the driver's USB ID and endpoints consistently.

## What the test verifies

1. Linux binds the USB interface to the module. The guest checks the NIC's driver ownership and MAC, disables guest IPv6 autoconfiguration on this NIC, sets the MTU, brings the interface up and checks carrier and `IFF_UP`.
2. The guest checker calls `dev_queue_xmit` with experimental EtherType `0x88b5`. Each payload byte is the frame number plus its zero-based payload offset, modulo 256. The host checks every outgoing byte.
3. The peer swaps the addresses, returns the payload and applies configured faults. The driver submits received frames through `netif_rx`. An interface-specific packet handler checks addresses, length and payload. Each exchange has a three-second guest wait for delivery or an expected drop.
4. The guest unloads the checker, brings the interface down, verifies `IFF_UP` cleared and reads eight sysfs counters. The host compares the counters with the expected totals. With `--replug` the guest verifies the original interface disappeared and repeats all checks on the new connection.

## Review results

Open `report.html` for expected and observed counters, the protocol transcript and any guest failure. `ethernet.json` contains configuration, fault positions and per-session measurements. The same data appears in `status.json`, `diagnostics.json` and per-kernel matrix entries. A missing counter row indicates that the run stopped before collection. `counters_match` covers only the counters. Check the overall status for payload failures. Use `analyze DIR` to regenerate the reports.

This synthetic layer-2 protocol assumes a freshly registered interface, no background traffic, serialized OUT/IN pairs and zero initial counters. It does not implement CDC Ethernet, IP connectivity, asynchronous receive queues, performance benchmarking, firmware or radio behavior. The USB transcript omits payloads. Reports include the configured MAC address.
