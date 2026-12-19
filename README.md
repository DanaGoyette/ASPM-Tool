# PCI Tools

A collection of Python utilities for inspecting PCI/PCIe devices, displaying
PCI topology, and examining or modifying PCIe Active State Power Management
(ASPM) settings.

The utilities are standalone and can be used independently:

- **pcitree.py**: Displays PCI device hierarchy and additional diagnostic
  information, with support for Linux, Windows, macOS, and FreeBSD.
- **aspm-tool.py**: Inspects and modifies PCIe ASPM settings using `lspci` and `setpci`.
- **l1ss-tool.py** (Experimental): Inspects and modifies L1 PM Substates.

## PCITree
`pcitree.py` prints the PCI hierarchy from `lspci` output.

This requires pciutils to be installed, specifically for `lspci`.
* Linux: use your package manager
* Windows: you can use winget, but the package is broken, see [workaround](#pciutils-on-windows)
* macOS: you can use homebrew, but `lspci` and the script need to be run as root regardless of verbosity level
  - Note: some devices have been seen to crash `lspci -PP` when connected.

Increasing levels of verbosity (`-v` / `-vv` / `-vvv`) add more information, depending on platform.

With no verbosity (no `-v`): `./pcitree.py`
* All: Prints the PCI tree only

With `-v` (requires root for link info): `./pcitree.py -v`
* Linux: Shows link speed/width and kernel driver in use
* macOS: Shows link speed/width
* FreeBSD: Shows link speed/width
* Windows: Shows driver filename without path,
  e.g. `nvlddmkm.sys`

With `-vv` (requires root for ASPM info): `./pcitree.py -vv`
* Non-Windows: Shows PCI programming interface (prog-if) numbers and names on the device name line;
  for example, USB controllers may show `(prog-if 30 [XHCI])` or `(prog-if 40 [USB4 Host Interface])`
* Linux:  Adds ASPM capability and state, IOMMU group, and firmware info (Devicetree path or abbreviated ACPI path)
* macOS:  Adds ASPM capability and state
* FreeBSD: Adds ASPM capability and state
* Windows: Adds the full driver path,
  e.g. `C:\WINDOWS\System32\DriverStore\FileRepository\nv_dispi.inf_amd64_<hash>\nvlddmkm.sys`

With `-vvv`:
* Linux: Show the full ACPI path (`\_SB_.PCI0.…`) instead of just the last two dotted pieces
* All other platforms: no change over `-vv`

Use `--upstream` to show a device and its parents, or `--downstream` to show a
device and its children. The selected device address may omit the PCI domain;
if that address occurs in multiple domains, specify the domain explicitly.

Filtered output retains the line-drawing from the PCI domain, including the
branch marker on the selected top-level device. If the selected subtree omits
its ancestors, an ellipsis marks the cut and the branch flows from it. The
omitted ancestor count is included. When other root-level devices are omitted,
they are shown as a sibling branch:

```
[0000]
├──… (1 other device omitted)
└─┬00:1b.0 PCI bridge
  └──02:00.0 PCI bridge
```

```
./pcitree.py --upstream 01:00.0
./pcitree.py --downstream 0000:00:01.0
```

## ASPM-Tool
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

## L1SS-Tool (Experimental)
`l1ss-tool.py` inspects PCIe L1 PM Substates and can set a named policy for a
single device. It follows the PCIe extended-capability linked list to find the
L1SS registers; register writes are limited to that discovered capability.
Writes and restores are dry runs unless `--force` is supplied.

To inspect all devices:
```
./l1ss-tool.py
```

To inspect a single device:
```
./l1ss-tool.py -d 0000:01:00.0
```

To modify the registers on a device:
```
./l1ss-tool.py -d 0000:01:00.0 --trial --level l1.1
./l1ss-tool.py -d 0000:01:00.0 --write --level l1.1
./l1ss-tool.py -d 0000:01:00.0 --restore l1ss-backup-....orig --force
```

### Warning
This tool is experimental and has received less hardware testing than the other tools.

Same warnings as ASPM-Tool, but in addition, some PCI devices can actually
fall off the bus completely when L1SS settings are changed.

For this reason, the tool does not have an option to automatically enable
every mode a device claims to support, nor an option to act on more than
one device in a single invocation.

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

# Requirements
Uses only built-in python modules, but does require at least python3.7 and `pciutils` to be installed, namely `lspci` and `setpci`. It is standalone, so doesn't need `aspm.py` or any other files to run.

## Attribution

This repository was originally forked from https://github.com/Bootlessjam/ASPM-Tool.

`aspm-tool.py` was originally based on
[z8's aspm.py](https://github.com/0x666690/ASPM)
and has since been substantially modified and extended.

`pcitree.py` was developed separately as a PCI topology and diagnostic utility.

## Development

GitHub Copilot was used extensively in developing `pcitree.py` and in
modifying and extending `aspm-tool.py`.

These changes involved iterative testing, debugging, and refinement on
real hardware across multiple operating systems.

This statement applies only to my contributions, not to the original
upstream projects.
