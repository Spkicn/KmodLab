# USB Wi-Fi station tests

Use an idle USB adapter, a driver project and a dedicated open or WPA2-Personal test AP that you control. This opt-in workflow sends real traffic. It can interrupt Windows use of the adapter and can leave hardware needing a power cycle. Keep an independent connection and follow your driver's recovery procedure. Use the [isolated lab](wifi.md) for a hardware-free rehearsal.

## Choose a test network

Use an isolated private /24 with DHCP and a peer that answers ICMP on that subnet. Disable client isolation for the test. Avoid production networks, reused passwords and sensitive data. An open AP has no authentication. Matching an SSID and BSSID helps select the intended test AP but cannot authenticate it.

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

## Prepare a WPA2 station image without attaching hardware

Set `security = "wpa2"` for WPA2-Personal with CCMP. Keep the passphrase out of the TOML. Use a dedicated test network, trusted driver and interactive terminal. WPA3, enterprise authentication and TKIP are outside this test.

```powershell
.\kmodlab.cmd setup --wpa2 --usb
.\kmodlab.cmd test ..\driver\kmodlab.toml --usb 1234:abcd --require-bound --wifi-profile examples/wifi/station.toml --prepare-only --bidirectional --offline
```

Use the actual driver path and USB ID, plus `--firmware-dir DIR` for pinned files. The [sample profile](../examples/wifi/station.toml) contains synthetic values for preparation. The runner builds and packages an image with a temporary key, checks the USB backend, then discards the image. `PASS prepare` does not verify device presence, association or a password. [Check device sharing separately](usb.md).

To run the physical test, use the profile and command in the next section with your own lab settings. For WPA2 the launcher asks for 8–63 printable ASCII characters with echo disabled. It stops if hidden input is unavailable. KmodLab derives the PSK in memory, uses a private temporary directory on Linux tmpfs for the image, and discards it after the run. Treat this PSK like the password. The guest and any loaded driver can access it. A forced exit may leave a temporary image until cleanup or Linux shutdown. Avoid debug dumps and private data in shared reports. Use a temporary test credential.

## Run a driver test

Follow the [USB preparation guide](usb.md) first. Replace the sample IDs and paths below. The first two commands prepare the tools and check the host. The last command takes the already shared device and attempts association. Supply [`--firmware-dir DIR`](firmware.md) if your project declares firmware.

```powershell
.\kmodlab.cmd setup --wifi --usb
.\kmodlab.cmd usb --check 1234:abcd --windows-bus 1-3 --json
.\kmodlab.cmd test ..\driver\kmodlab.toml --usb 1234:abcd --windows-bus 1-3 --require-bound --wifi-profile station.local.toml --offline
```

On Linux use `python3 -m kmodlab` and omit `--windows-bus`. For a custom kernel with cfg80211 but no simulated radios, prepare the Wi-Fi tools using a generic kernel, then pass `-k RELEASE` to the physical test. Choose a single kernel. Omit `test.interface` and `--replug`. Allow enough time for host operations, probe, a scan, association and DHCP in `test.timeout`, for example 180 seconds.

The guest checks the USB driver binding, waits for any `test.usb_ready` path, and identifies exactly one managed wireless interface under the selected USB device owned by the module. It checks the specified BSS record, connects to the pinned AP and verifies the link. Open mode rejects protected networks. WPA2 mode requires an RSN network, a completed WPA2-PSK connection and CCMP in both cipher fields. The station must obtain a lease and receive three 1472-byte ping replies. The guest then disconnects and brings down the interface. Review USB cleanup after every run.

The local profile is copied into the temporary guest image. Structured wireless results omit its identifiers. Driver and kernel messages may include addresses, device identifiers or SSIDs. Review raw logs, incidents and reports before sharing. Never publish a local profile.

## Verify both directions

On a separate trusted lab peer run `python3 examples/wifi/peer.py 192.168.88.2 --bidirectional` with the peer's own address. Allow TCP ports 39113 and 39114 only from your test network. The upload must come from the same address as the download. The receiver compares the fixed public payload and acknowledges success only if all 1 MiB match.

Append `--bidirectional` to the physical driver command. Use `--min-mbps N` for download and `--min-upload-mbps N` for upload. Both directions include connection setup. The upload timing also includes the peer's verification and receipt. These are sequential measurements. Start a new peer for each run.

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

Read `wifi.json` or `report.html`. The rate uses verified payload bits divided by guest elapsed time with 10 ms resolution. It includes TCP connection setup, process and emulator overhead. A single short run is sensitive to host load. Repeat measurements under consistent conditions. Use `compare BEFORE AFTER` to show the percentage change between matched runs with the same backend and security mode. The comparison cannot identify changes in private network settings. Use the same AP, peer, adapter and placement. A virtual result does not predict physical throughput.
