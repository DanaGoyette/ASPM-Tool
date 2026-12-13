# ASPM-Tool
`aspm-tool.py` is a python script that can read and modify PCI ASPM settings using `lspci` and `setpci`.

The tool can set ASPM settings. It can list devices, their current settings, and what settings they claim to support. You can set with `auto`, and it will configure all devices.
You can also specify PCI devices by their address and mode to force a particular configuration if needed.

#### Warning
This tool uses setpci to perform writes to PCI device configuration registers based on parsing of lspci output.
After adjusting ASPM using setpci, a suspend/resume cycle might reset the ASPM controls.

Where possible, it's better to control ASPM using [sysfs attributes](https://github.com/torvalds/linux/commit/72ea91afbfb08619696ccde610ee4d0d29cf4a1d).
Those attributes don't seem to show up on every device, especially if FADT denies ASPM and `pcie_aspm=force` is not set.
Some devices or drivers even ignore writes to those attributes.

Some devices claim ASPM support, but then fall over when you try to use it.
For example, Intel Thunderbolt controllers claim to support L0s and L1,
but send tons of AER errors if you enable L0s. L1 seems to be okay though.

The `ASPM_AUTO_OVERRIDES` table in `aspm-tool.py` provides entries to disable problematic modes on such devices.

#### Requirements
Uses only built-in python modules, but does require at least python3.7 and `pciutils` to be installed, namely `lspci` and `setpci`. It is standalone, so doesn't need `aspm.py` or any other files to run.

#### Usage
```
./aspm-tool.py --help
usage: aspm-tool.py [-h] [-d DEVICE] [-s {auto,disable,L0s,L1,L0s_AND_L1}] [-v]

View and set PCI device's ASPM settings.

Will print out all device details by default.

options:
	-h, --help      show this help message and exit
	-d DEVICE, --device DEVICE
                  Specify device address. Can be just the endpoint or root/endpoint.
                  Eg '00:02.0' or '00:08.1/04:00.5'
	-s {auto,disable,L0s,L1,L0s_AND_L1}, --set {auto,disable,L0s,L1,L0s_AND_L1}
                  Set ASPM mode, auto will set according to device's reported capability.
                  Combine with -d to specify a particular device to apply the setting to.
	-v, --verbose   Verbose output when setting.

examples:
	List all devices:
	aspm-tool.py

	Set all devices according to their claimed capability:
	aspm-tool.py -s auto

	Disable ASPM on device with address 00:08.1:
	aspm-tool.py -d 00:08.1 -s disable
```

#### PCI tree
`pcitree.py` prints the PCI hierarchy from `lspci` output.

This requires pciutils to be installed, specifically for `lspci`.
* Linux: use your package manager
* Windows: you can use winget, but the package is broken, see [workaround](#pciutils-on-windows)
* macOS: you can use homebrew, but `lspci` and the script need to be run as root.
  - Note: some devices have been seen to crash `lspci -PP` when connected.

Increasing levels of verbosity (`-v` / `-vv`) add more information, depending on platform.

With no verbosity (no `-v`):
* macOS: always requires root
* All: print the PCI tree only

With `-v`:
* Linux: show the kernel driver in use, IOMMU group, and firmware node name.
* macOS: no changes, same output as without `-v`; always requires root
* Windows: show driver filename without path

Use `-vv`:
* Linux:  Show link speed/width and ASPM capability + state; requires root
* macOS:  Show link speed/width and ASPM capability + state; always requires root
* Windows: show full path of driver, e.g. within DriverStore/FileRepository; does not need admin
* All: Show "prog-if" text, such as USB controller or PCI bridge subtypes

```
./pcitree.py
./pcitree.py -v
./pcitree.py -vv
```

Use `--upstream` to show a device and its parents, or `--downstream` to show a
device and its children. The selected device address may omit the PCI domain;
if that address occurs in multiple domains, specify the domain explicitly.

Filtered output is shown with the line-drawing originating from the top
device, rather than from the domain.

```
./pcitree.py --upstream 01:00.0
./pcitree.py --downstream 0000:00:01.0
```

# pciutils on Windows

The pciutils package installed through WinGet has a path-resolution issue.
When `lspci.exe` is launched through the symlink in WinGet's Links directory, 
it fails to resolve its actual installation directory and cannot locate its
supporting files such as `libpci3.dll` and `pci.ids`.

Workaround:

1. Delete the lspci.exe symlink from `%LOCALAPPDATA%\Microsoft\WinGet\Links`.
2. Locate the actual installation directory under `%LOCALAPPDATA%\Microsoft\WinGet\Packages`,
   e.g. `pciutils.pciutils_Microsoft.Winget.Source_*` where `*` represents the package family name.
3. Add that directory to your user's PATH environment variable.

This allows lspci.exe to run directly rather than through the problematic symlink.

# ASPM

`aspm-tool.py` was based on z8's [`aspm.py`](https://github.com/0x666690/ASPM).

`ASPMEnabler` is an EFI executable that patches the FADT ACPI table, based on S0ixEnabler by James Swineson.

For more information please see this blog post: [https://z8.re/blog/aspm](https://z8.re/blog/aspm)
