# Contributing to KmodLab

Use English for documentation, code comments, command output, error messages, tests, editor tasks, and CI labels. Write pull request descriptions and commit messages in English so contributors can follow the discussion and project history.

The framework lives in [kmodlab/](kmodlab/) and sample drivers live in [examples/](examples/). Keep device-specific checks in project configurations or examples. Describe what each new check verifies and how it reports a failure.

## Report a problem

Use the bug report form for reproducible failures. Include the exact command, host distribution and guest kernel release. If the problem occurs with a private driver, try to reproduce it with one of the [virtual examples](docs/examples.md). A short, redacted excerpt from `status.json` or the relevant log is usually enough. Review HTML reports and incident excerpts for local paths, addresses, serial numbers and proprietary information before posting.

For a feature request, describe the driver behavior you need to test and how you would tell whether the check passed.

## Run the checks

Run the following commands from the repository root on Linux or in WSL2. The unit tests use the Python 3.11+ standard library and run without QEMU.

```bash
python3 -m unittest discover -s tests -v
sh -n kmodlab/init.sh
sh -n kmodlab/wifi.sh
```

To exercise the full build and guest lifecycle, use the [supported Ubuntu environment](README.md#run-the-example).

```bash
python3 -m kmodlab test
```

For runner or guest changes, verify a failure case as well. Copy `examples/vnet/kmodlab.toml` to `examples/vnet/failure.local.toml`. Replace the `sysfs` value with `["/sys/class/net/missing0"]` and run the copy.

```bash
python3 -m kmodlab test examples/vnet/failure.local.toml
```

Expect a nonzero exit code. In the new run directory, check that `status.json` records `failed` at the `boot` stage and names the missing path. Git ignores files ending in `.local.toml`.

For [firmware changes](docs/firmware.md), run `python3 -m kmodlab test examples/firmware/kmodlab.toml --firmware-dir examples/firmware/files`. Check the kernel loader message in `serial.log` and verify that changing the fixture in a temporary copy fails at stage `firmware`.

For [Wi-Fi lab](docs/wifi.md) changes, run `python3 -m kmodlab setup --wifi`, then `python3 -m kmodlab wifi --offline`. Repeat with `--fault no-dhcp`. Check for a nonzero exit, successful association and `KML_FAIL wifi-dhcp`.

For [station changes](docs/station.md), run `sh -n kmodlab/station.sh` and `python3 -m kmodlab wifi --offline --throughput`. Repeat with `--fault short-download` and verify the expected length failure. Clearly distinguish simulated tests from hardware results.

For WPA2 changes run `python3 -m kmodlab setup --wpa2` and `python3 -m kmodlab wifi --offline --wpa2 --bidirectional`. Confirm WPA2, both transfer markers and disconnect. Repeat with `--fault bad-upload` and expect a failed receipt.

For USB or guest-supervision changes, run the virtual fixture as well.

```bash
python3 -m kmodlab test examples/usb/kmodlab.toml --usb-tablet --replug --require-bound
```

For [module parameter changes](docs/usage.md#verify-module-parameters), repeat the tablet test with `--param reject_probe=Y`. Verify that the guest reads back `Y` and reports the binding failure.

For [USB model](docs/models.md) changes, run the recovery scenario with `--replug` and confirm both stalls were cleared. Run `mismatch.toml` and check the error identifies cycle 1, step 3 and byte 1. Use only synthetic test data.

For [controller](docs/control.md) changes, test the generated `control` project with `--replug --usb-trace`. Check for 18 control requests, two bulk reads and final state `running`. The deliberate mismatch must fail at `wIndex` on step 2.

For [USB Ethernet](docs/ethernet.md) changes, exercise clean traffic, expected drops across replug and the negative payload check. Confirm that `corrupt.toml` fails even when packet counters match.

For [asynchronous USB](docs/async.md) changes, check the timeout scenario over multiple cycles. Confirm each session reaches four pending requests, one retry, a disconnect with a pending read and a verified module unload. Exercise the incorrect reply as a negative test.

For [suite and kernel changes](docs/quality.md), run `python3 -m kmodlab suite examples/regression.toml --all-cached` after `setup --model`. Compare two completed runs and confirm a deliberately failed current result returns a nonzero exit code. Test debug profile changes on a new name with a matching `test -k RELEASE --kmemleak` run.

Keep hardware tests opt-in. Do not add physical device identifiers or Windows bus IDs to CI. See [USB testing and recovery](docs/usb.md) for the distinction between enumeration and driver binding.

For debugger changes, run `python3 -m kmodlab test --break-at lab_open` and check the source location in `diagnostics.json`. For trace changes, add `--usb-trace` to the virtual USB command above. Confirm the HTML report opens offline, the CSV contains only metadata, and the default test still runs without GDB.

## Submit a change

Fork the repository, create a focused branch from `main` and open a pull request against `main`. Check your Git author email before committing if you prefer to keep it private.

- Explain what changed and why. Include the target kernel release, commands to reproduce the result, and observed output.
- Keep generated modules, caches, vendor firmware, private configurations, and raw logs out of the repository. Remove local paths and personal information from excerpts you share.
- Confirm that you can contribute the code under [GPL-2.0-only](LICENSE).

[GitHub Actions](.github/workflows/ci.yml) runs the unit tests and shell syntax check on pushes and pull requests. A manual workflow run also exercises the sample and all seven project templates in QEMU. When changing kernel selection or packaging, test at least two cached releases with `python3 -m kmodlab test --all-cached` and inspect the combined `matrix.json` report.
