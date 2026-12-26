# USB Wi-Fi station tests

Use an idle USB adapter, a driver project and a dedicated open test AP that you control. This opt-in workflow sends real traffic. It can interrupt Windows use of the adapter and can leave hardware needing a power cycle. Keep an independent connection and follow your driver's recovery procedure. Use the [isolated lab](wifi.md) for a hardware-free rehearsal.

## Choose a test network

Use an isolated private /24 with DHCP and a peer that answers ICMP on that subnet. Disable client isolation for the test. Avoid production networks, passwords and sensitive data. An open AP has no authentication. Matching an SSID and BSSID helps select the intended test AP but cannot authenticate it.

Create `station.local.toml` in the KmodLab root. Git ignores this suffix. Replace every example value with your own lab settings. Do not add secrets or credentials. The project file cannot enable station tests on its own.

```toml
security = "open"
ssid = "KmodLab Test"
bssid = "02:00:00:00:00:01"
frequency = 2412
peer = "192.168.88.2"
```

- Use 1 to 32 ASCII letters, digits, spaces, periods, underscores or hyphens. Start with a letter, digit or underscore. Trailing spaces are unsupported.
- Supply the exact AP radio address and center frequency in MHz. The profile accepts channels 1–13, 36–48 and 149–165 in 20 MHz steps on 5 GHz. Local regulatory rules and driver support still apply.
- Use a directly connected RFC 1918 IPv4 peer. The guest checks the /24 lease, route, source and wireless interface. It installs no default route or DNS configuration.

## Run a driver test

Follow the [USB preparation guide](usb.md) first. Replace the sample IDs and paths below. The first two commands prepare the tools and check the host. The last command takes the already shared device and attempts association. Supply [`--firmware-dir DIR`](firmware.md) if your project declares firmware.

```powershell
.\kmodlab.cmd setup --wifi --usb
.\kmodlab.cmd usb --check 1234:abcd --windows-bus 1-3 --json
.\kmodlab.cmd test ..\driver\kmodlab.toml --usb 1234:abcd --windows-bus 1-3 --require-bound --wifi-profile station.local.toml --offline
```

On Linux use `python3 -m kmodlab` and omit `--windows-bus`. For a custom kernel with cfg80211 but no simulated radios, prepare the Wi-Fi tools using a generic kernel, then pass `-k RELEASE` to the physical test. Choose a single kernel. Omit `test.interface` and `--replug`. Allow enough time for host operations, probe, a scan, association and DHCP in `test.timeout`, for example 180 seconds.

The guest checks the USB driver binding, waits for any `test.usb_ready` path, and identifies exactly one managed wireless interface under the selected USB device owned by the module. It checks the specified BSS record, rejects advertised privacy or WPA/RSN, connects to the pinned AP and verifies the link. The station must obtain a lease and receive three 1472-byte ping replies. The guest then disconnects and brings down the interface. Review USB cleanup after every run.

The local profile is copied into the temporary guest image. Structured wireless results omit its identifiers. Driver and kernel messages may include addresses, device identifiers or SSIDs. Review raw logs, incidents and reports before sharing. Never publish a local profile.

## Optional TCP download

On your **separate test peer**, run the [one-shot sender](../examples/wifi/peer.py) with its own lab address. It waits up to 120 seconds and serves a fixed, public 1 MiB payload to one client on TCP port 39113. Restrict access to the isolated lab. It requires Python 3 and has no third-party dependencies.

```bash
python3 examples/wifi/peer.py 192.168.88.2
```

Append `--throughput` to the driver command. Add `--min-mbps 5` to require at least 5 decimal Mbit/s. Start a fresh sender for each run. The guest checks the selected link and route before and after the transfer, rejects other active interfaces, and verifies the exact length and SHA-256 before reporting a rate. A failed threshold returns a nonzero exit and preserves the measurement.

The simulated lab includes its own sender. No setup on another computer is needed for the following commands.

```powershell
.\kmodlab.cmd wifi --offline --throughput
.\kmodlab.cmd wifi --offline --throughput --fault short-download
```

The second command should exit nonzero with `KML_FAIL wifi-length 1048575`. A short transfer must not produce a download rate.

Read `wifi.json` or `report.html`. The rate uses verified payload bits divided by guest elapsed time with 10 ms resolution. It includes TCP connection setup, process and emulator overhead. A single short run is sensitive to host load. Repeat measurements under consistent conditions. Use `compare BEFORE AFTER` to show the percentage change between matched runs with the same backend. The comparison cannot identify changes in private network settings. Use the same AP, peer, adapter and placement. A virtual result does not predict physical throughput.
