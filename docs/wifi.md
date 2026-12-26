# Isolated Wi-Fi lab

Use `wifi` to test the Linux wireless stack with two simulated radios inside a disposable QEMU guest. One radio runs an open access point and the other connects to it. A separate network namespace for the station forces test traffic through the simulated wireless link. QEMU exposes no host network adapter.

This scenario uses the selected kernel's `mac80211_hwsim` driver. It runs without a project file, a physical device, an external access point or a password. It cannot verify a vendor module, radio firmware, WPA authentication, Internet access or hardware throughput. Use [module tests](usage.md) and [USB checks](usb.md) separately for your driver.

## Run on Windows

From the KmodLab root in PowerShell, prepare once and then repeat offline.

```powershell
.\kmodlab.cmd setup --wifi
.\kmodlab.cmd wifi --offline
```

On Ubuntu replace `.\kmodlab.cmd` with `python3 -m kmodlab`. The VS Code task **KmodLab: Run the isolated Wi-Fi lab** runs `wifi` and can prepare missing tools on first use.

The command uses the default guest kernel unless you pass `-k`. Select installed Ubuntu generic releases from `kernels`. Repeat `-k` to compare results in one matrix.

```powershell
.\kmodlab.cmd wifi --offline -k 7.0.0-34-generic -k 7.0.0-48-generic
```

The guest needs `CONFIG_MAC80211_HWSIM=m`, `CONFIG_NET_NS=y`, `CONFIG_INET=y`, `CONFIG_PACKET=y` and the corresponding kernel modules. The default custom debug profile lacks the simulated radios. Choose an Ubuntu generic guest if setup identifies a missing option. Setup uses the [private SDK](usage.md) and verifies Ubuntu packages against APT SHA-512 hashes. It includes `iw`, `hostapd` and their guest libraries, including the Ubuntu 26.04 base libc and OpenSSL runtime. The host's installed packages stay unchanged. If APT cannot find hostapd, check the Ubuntu universe component and refresh package indexes.

## Read the result

Open `report.html` under the printed results directory. Each guest records `wifi.json`, `status.json` and the full `serial.log`. With multiple kernels, follow each link from the matrix report.

| Guest checkpoint | Evidence |
| --- | --- |
| `KML_WIFI_ISOLATED` | Both interfaces belong to the simulated driver. The AP and station see separate network devices. |
| `KML_WIFI_AP` | hostapd enabled the guest AP on channel 1. |
| `KML_WIFI_SCAN` | The station found the expected AP address and SSID on 2412 MHz. |
| `KML_WIFI_ASSOCIATED` | The station's link reports the same BSSID and SSID. |
| `KML_WIFI_DHCP` | The station accepted 192.0.2.2 from the guest server at 192.0.2.1 and configured its interface. |
| `KML_WIFI_PING` | The route uses wlan1. Three interface-bound echo requests with 1472-byte payloads all received replies. The host checks sequence numbers 0, 1 and 2. |
| `KML_WIFI_DISCONNECTED` | The station confirmed it was disconnected. |

## Measure a verified TCP download

Add `--throughput` for a 1 MiB transfer from the simulated access point. Add `--min-mbps N` to enforce a minimum. See [measurement details and the short-download failure](station.md#optional-tcp-download). Testing a physical driver requires a separate [USB station test](station.md).

## Reproduce a DHCP failure

```powershell
.\kmodlab.cmd wifi --offline --fault no-dhcp
```

Expect a **nonzero exit**. The guest omits the DHCP server, completes association and reports `KML_FAIL wifi-dhcp`. The report should stop at association with zero echo replies. A failure during setup or association does not validate this case. Use `compare BEFORE AFTER` on the two run directories to see the fault change and the regression. Repeat the normal command to restore the passing scenario in a fresh guest.
