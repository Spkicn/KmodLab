# USB testing and recovery

Use [USB Ethernet](ethernet.md) to verify network traffic in the guest. Use a QEMU tablet for hotplug checks, a [virtual USB model](models.md) for scripted bulk transfers or [stateful control requests](control.md), or explicit passthrough for one physical device. The virtual options work without hardware or usbipd-win.

## Virtual hotplug

From PowerShell in the repository root, run the following command.

```powershell
.\kmodlab.cmd test examples/usb/kmodlab.toml --usb-tablet --require-bound --replug --live
```

On Linux, replace `.\kmodlab.cmd` with `python3 -m kmodlab`. You can add `--all-cached` to run the virtual test on every cached kernel. No usbipd-win installation or physical USB device is needed.

The [sample module](../examples/usb/labusb.c) matches the QEMU tablet's USB ID. It logs probe and disconnect callbacks and claims the test interface. It does not implement an input device. The guest loads the module first, then requests hotplug over the serial channel. KmodLab uses a private QEMU Machine Protocol socket to add and remove the device on an xHCI controller.

A successful hotplug test reports these events in order.

```text
KML_USB_READY
KML_USB_PRESENT 0627:0001
KML_USB_BOUND
KML_USB_REMOVE
KML_USB_ABSENT
KML_USB_PRESENT 0627:0001
KML_USB_BOUND
```

`KML_USB_PRESENT` confirms the guest saw the requested vendor and product IDs. With `--require-bound`, KmodLab also follows the interface's driver symlink in sysfs and checks that it points to the module under test. The generated `usb` template has an empty ID table and tests registration only. Use the bundled example for a binding test.

## Physical devices on Windows

**Choose an idle test device.** While attached to WSL, the device is unavailable to Windows and visible to all WSL2 distributions. The guest can send commands to the device. Avoid the adapter carrying your connection, mounted storage, keyboards, and other devices you rely on. KmodLab checks the bus ID, VID:PID and network adapter state. Check routes, mounted volumes and other device users yourself.

### 1. Prepare the host

Install [usbipd-win](https://github.com/dorssel/usbipd-win) if needed. The installer creates a Windows service and firewall rule. Review [Microsoft's WSL USB guide](https://learn.microsoft.com/windows/wsl/connect-usb) for host requirements. KmodLab was tested with usbipd-win 5.3.0 and WSL2.

```powershell
winget install --exact --id dorssel.usbipd-win
.\kmodlab.cmd setup --usb
.\kmodlab.cmd usb
```

The setup command verifies the QEMU USB backend and downloads libusb into the private SDK cache if missing. Run it once before using physical passthrough offline. The inventory command is read-only. Add `--json` for machine-readable output. It omits device serial numbers and persistent sharing IDs. Windows inventory requires WSL interop.

### Check the target without attaching it

Use values from `usb`. This command returns a nonzero exit code for blockers such as an unshared or already attached device, an ID mismatch, another matching Linux device or an active matching Windows adapter.

```powershell
.\kmodlab.cmd usb --check 1234:abcd --windows-bus 1-3 --json
```

The check only reads host state. A local device normally reports `ready: false` before sharing. Filter warnings from `usbipd list` are advisory and can apply to the whole host. A successful check cannot guarantee that an attachment will succeed. Before attaching, KmodLab uses `Get-NetAdapter -IncludeHidden` to reject any operationally up adapter with the requested VID:PID. Failure to query Windows blocks attachment. On Linux it checks the selected device for interfaces with `IFF_UP` before handing it to QEMU, including on reconnect.

### 2. Share the selected device

Use the **Windows** bus ID from the inventory. Replace the example values `1-3` and `1234:abcd` below with the bus ID and VID:PID of your own test device. Check that both refer to the same row. In an elevated PowerShell window, run the following command if the row says `local`.

```powershell
usbipd bind --busid 1-3
```

Sharing persists across tests. KmodLab never binds, force-binds, or unbinds Windows devices itself. Skip this step for a device that is already shared.

### 3. Run one guest

For a first enumeration test, generate a registration-only module in a new directory. Run these commands in your normal PowerShell window.

```powershell
.\kmodlab.cmd init ..\usb-smoke --template usb
.\kmodlab.cmd test ..\usb-smoke\kmodlab.toml --usb 1234:abcd --windows-bus 1-3 --offline
```

The runner waits for the guest to verify firmware, load modules and check [parameter readback](usage.md#verify-module-parameters) before requesting the Windows device. It checks that the requested Windows bus matches the ID, rejects an existing attachment, and waits for a unique writable Linux USB node. QEMU receives that device after the guest loads the test module. After QEMU stops, KmodLab requests detachment for a confirmed Windows attachment and checks the result. Review the inventory afterwards.

### Interpret Windows cleanup results

The run report and `usb.lifecycle` in `status.json` show the last confirmed steps. Only one detach command is attempted. The runner polls the resulting state and checks the bus, VID:PID and sharing identity. Do not let other clients take over the same shared device during a run.

| Last step | Meaning and action |
| --- | --- |
| `detach-verified` or `already-detached` | usbipd shows no current attachment for the original share. Check that the Windows driver reclaimed the device. |
| `attach-unconfirmed` | The attach command failed or was interrupted. Review `usbipd list`. KmodLab cannot establish ownership and leaves the attachment alone. |
| `cleanup-unconfirmed` | Cleanup failed, the device changed or the host could not confirm the result. Review `usbipd list` and confirm the owner before any manual recovery. |
| `existing-linux-device` or `qemu-added` without a Windows attach request | An existing Linux device or WSL attachment stays under its original management. |

A forced process exit can leave a partial log. Confirm ownership and follow the recovery instructions below before retrying. The guest enumeration timer starts after initial QEMU hotplug for tablets and physical devices. The overall timeout includes Windows host operations. Allow extra time for slow Windows queries.

For an actual driver, replace the TOML path with your project's configuration and add `--require-bound` to check its USB interface binding. If your project declares [local firmware](firmware.md), supply `--firmware-dir DIR`. Set `test.usb_ready` to wait for a driver-specific node after binding. Use a single kernel, for example `-k 7.0.0-48-generic`. Physical tests reject `--all-cached` and multi-kernel selections.

### 4. Stop sharing when finished

If you created the share, use elevated PowerShell to remove it after your test.

```powershell
usbipd list
usbipd unbind --busid 1-3
usbipd list
```

Do not unbind an existing share you intend to keep. Check that the expected Windows driver has reclaimed the device.

## Native Linux or a device already attached to WSL

Run `python3 -m kmodlab usb` and confirm a unique match with read/write access to its device node. Omit `--windows-bus` for a device already visible to Linux.

```bash
python3 -m kmodlab setup --usb
python3 -m kmodlab usb --check 1234:abcd
python3 -m kmodlab test /path/to/kmodlab.toml --usb 1234:abcd
```

KmodLab leaves an existing WSL attachment in place. To release a device you attached manually, use `usbipd detach --busid 1-3` with its actual Windows bus ID.

## Test an open or WPA2 Wi-Fi network

For a managed USB wireless interface, follow the [station guide](station.md). Provide an explicit local profile to exercise a selected test AP, DHCP, ping and optional TCP download.

## Transfer metadata

Add `--usb-trace` to a USB test to collect up to 8192 metadata-only guest usbmon events without payloads. See the [trace fields and limitations](debugging.md#record-usb-transfer-metadata). The capture includes root hubs and reports truncation if more events arrive. Use `--require-bound` to test driver ownership independently of transfer activity.

## Reconnection, reports, and limits

- [Async models](async.md) always unplug during a pending read, audit URBs and unload the target. Use `--cycles N` for 1 to 32 cycles or `--replug` for two.
- For other USB tests, `--replug` performs one guest-side unplug and reconnect. With a model the backend disconnects, waits for guest removal and starts a new scenario session. With physical passthrough the runner waits for QEMU's deletion event and for sysfs to show that the device disappeared. It then looks for the same VID:PID on the same Linux port and adds the device again. This does not cut USB power, follow a change of product ID, or automatically recover a lost Windows connection.
- `--live` displays kernel output while the guest runs. Each run keeps the raw `serial.log`. It can contain physical device serial numbers. Redact identifiers before sharing logs. The successful run's `status.json` contains a compact USB event list and the requested checks.
- Allow enough time in `test.timeout` for boot, enumeration, and optional replug. The guest waits up to about 15 seconds for enumeration, 15 seconds for binding, and 10 seconds for removal. The overall guest timeout still applies.
- If a run exits unexpectedly, check `usbipd list`. If your device is still attached, use `usbipd detach --busid 1-3` with the correct bus ID. Confirm the device identity before acting. A forcibly terminated process or a WSL shutdown can prevent automatic cleanup.
- A Windows filter warning alone does not establish that normal sharing will fail. KmodLab does not force driver replacement. If the hardware stops responding, end the test and follow the device manufacturer's recovery instructions.
