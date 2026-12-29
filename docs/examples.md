# Driver examples

Run these commands from the repository root in PowerShell after [checking the host](../README.md#run-the-example). On Ubuntu replace `.\kmodlab.cmd` with `python3 -m kmodlab`. The following tests use virtual devices.

## Debug a driver callback

```powershell
.\kmodlab.cmd setup --gdb
.\kmodlab.cmd test --break-at lab_open --offline
```

KmodLab loads the module in QEMU, maps its live sections, and stops once when the guest activates the Ethernet interface. GDB records the source location and a short backtrace, then detaches. A missed breakpoint fails the test.

Open `report.html` in the run directory for the result, source locations, and guest checkpoints. Reports work offline. See the [debugging guide](debugging.md) for interactive GDB, the VS Code launch configuration, USB transfer traces, and analysis of saved runs.

## Stress asynchronous USB transfers

The [async driver](../examples/async/) submits four concurrent requests, handles a timed-out read and disconnects with another read in flight. Each cycle checks the driver's URB counts, unloads the module and verifies its removal.

```powershell
.\kmodlab.cmd test examples/async/kmodlab.toml --model examples/async/timeout.toml --cycles 5 --usb-trace
```

Open `report.html` for peak concurrency, reply order and cleanup counts. The [async guide](async.md) explains the driver audit interface, negative test and scope of resource checks.

## Send and receive Ethernet frames over virtual USB

The [USB Ethernet driver](../examples/usbnet/) registers `kml0` inside the guest. A separate checker verifies frame contents through the Linux network stack. KmodLab checks the USB exchanges, interface lifecycle and packet counters.

```powershell
.\kmodlab.cmd test examples/usbnet/kmodlab.toml --model examples/usbnet/device.toml
.\kmodlab.cmd test examples/usbnet/kmodlab.toml --model examples/usbnet/loss.toml --replug --usb-trace
```

The second command injects a lost reply and a short frame on each connection. Expect five frames sent, three received and two dropped per session. See the [Ethernet guide](ethernet.md) for MAC and MTU checks, deliberate payload corruption and the offline report.

## Test a stateful USB controller

The [controller example](../examples/control/) uses real Linux `usb_control_msg` calls to write a virtual register, read it back, start the controller and poll its status. The driver verifies the final register value over a bulk endpoint.

```powershell
.\kmodlab.cmd model examples/control/device.toml
.\kmodlab.cmd test examples/control/kmodlab.toml --model examples/control/device.toml --replug --usb-trace
```

The offline report shows each request and state transition. See the [control and state machine guide](control.md) to define vendor requests, model retries and diagnose incorrect register addresses.

## Test a USB protocol without hardware

The [protocol example](../examples/protocol/) pairs a Linux driver with a virtual USB device. Edit a TOML file to specify what the driver should send and how the device should respond.

```powershell
.\kmodlab.cmd model examples/protocol/device.toml
.\kmodlab.cmd test examples/protocol/kmodlab.toml --model examples/protocol/device.toml
.\kmodlab.cmd test examples/protocol/kmodlab.toml --model examples/protocol/recovery.toml --replug --usb-trace
```

The recovery test stalls a read and checks that the driver clears the halt and retries after each connection. Open `report.html` to inspect all ten transfers. The [model guide](models.md) covers the file format, offline setup and a deliberately wrong request that should fail at a specific byte.

## Test USB hotplug without hardware

Run the [USB example](../examples/usb/) with a simulated tablet. KmodLab loads the test module, attaches the tablet, checks that the module owns an interface, then removes the tablet and repeats the binding check after reconnecting it.

```powershell
.\kmodlab.cmd test examples/usb/kmodlab.toml --usb-tablet --require-bound --replug --usb-trace --live
```

The final report includes the ordered USB events. The optional `--usb-trace` flag captures up to 8192 metadata-only transfer records in `usb-trace.csv` and an expandable HTML table, excluding packet payloads, and reports truncation if more events arrive. Use `--live` on any test to follow the kernel serial log. VS Code also includes a **KmodLab: Test virtual USB hotplug** task.

For a physical device, first run `.\kmodlab.cmd usb` to inspect Windows and Linux visibility. Follow the [USB passthrough guide](usb.md) before attaching hardware. Only explicit command-line options can select a physical device.
