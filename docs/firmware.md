# Local firmware in a QEMU guest

Use this workflow when a Linux module calls `request_firmware()`. Supply your own files from a trusted source and keep vendor files outside Git and `module.source`. The build copies that source directory and executes its Makefile on the host. Only run trusted builds and modules.

## Verify the firmware loader without hardware

From the repository root in PowerShell, run the [synthetic example](../examples/firmware/kmodlab.toml).

```powershell
.\kmodlab.cmd test examples/firmware/kmodlab.toml --firmware-dir examples/firmware/files
```

On Linux, replace `.\kmodlab.cmd` with `python3 -m kmodlab`. The guest verifies a small text file, then [labfw](../examples/firmware/driver/labfw.c) requests it from the kernel and compares every byte. Look for `KML_FIRMWARE_OK kmodlab/message.txt`, `verified firmware via request_firmware` and `KML_LOADED labfw` in `serial.log`.

For a negative test, copy the `files` directory to a temporary location, edit the copy of `kmodlab/message.txt` and point `--firmware-dir` at the copied directory. The command should fail at stage `firmware` before building, attaching USB or starting QEMU.

## Pin the files your driver expects

Add a table to the [project configuration](usage.md). Each quoted key is the exact path relative to `/lib/firmware/` in the guest and to the directory passed on the command line. Each value is a trusted SHA-256 digest in hexadecimal. This example matches the bundled fixture.

```toml
[firmware]
"kmodlab/message.txt" = "8d762cd2f2c91950a2908745d8c32604382e60bf0f75c3fce4e6269faa6a5f8a"
```

- Use `Get-FileHash -Algorithm SHA256` or `sha256sum` to check the bytes against a trusted reference. A hash alone cannot establish who produced the file.
- List 1 to 64 nonempty regular files, up to 64 MiB in total. Names may contain up to 255 ASCII characters across at most 16 path components. Use letters, digits, underscores, hyphens, plus signs and non-leading dots. The SDK reserves top-level `regulatory.db*` names.
- Pass `--firmware-dir DIR` to `test`. Relative directories start at the caller's working directory. The selected directory and file components within it must not be symlinks. Unlisted files are ignored. KmodLab takes a verified snapshot per kernel and packages those bytes in the temporary initramfs.
- Without the flag, tests skip injection. A module that needs firmware at load time can then fail to load. A physical USB test with a firmware table requires the flag. Ordinary `build` and `suite` runs do not inject files.

## Interpret the evidence

The host verifies the snapshot before setup for each target. The guest independently checks SHA-256 before loading modules. The runner requires the guest markers in order. `status.json` records the names, sizes and hashes after host verification. `report.html` shows the guest checks and `compare` flags changes in the verified set. KmodLab does not save the input directory or firmware payload as a run artifact. Review driver logs before sharing them. An abrupt host shutdown can leave temporary files behind.

Only a driver-specific check can establish whether the module requested the file or a device accepted it. For a [USB test](usb.md), choose a node the driver creates during probe and set `usb_ready` in the existing `[test]` table.

```toml
[test]
usb_ready = "/dev/my_device"
```

With USB selected, specify `--require-bound` (automatic for models). The guest waits up to 15 additional seconds per binding for the path to exist while the target module owns the interface. It emits `KML_USB_READY_PATH /dev/my_device` on each successful check, including after replug. Paths under `/sys/` also work. Choose a device-specific path because a pre-existing node can satisfy the check. Without USB, this check stays inactive. Use a separate functional test for communication and data transfer.
