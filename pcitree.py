#!/usr/bin/env python3
"""Print a compact PCI hierarchy from ``lspci -DPPnnvv`` output."""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Callable

geteuid:  Callable[[], int] | None = getattr(os, "geteuid", None)
platform_name: str = getattr(sys, "platform")

PROG_IF_VERBOSITY = 2 # Non-Windows only
PROG_IF_INVALID_PLATFORMS = ['win32'] # pciutils on Windows uses emulated config space that returns prog-if 0

DRIVER_NAME_VERBOSITY = 1 # Windows or Linux
DRIVER_PATH_VERBOSITY = 2 # Windows only

LINK_VERBOSITY = 1 # Non-Windows only
ASPM_VERBOSITY = 2 # Non-Windows only
IOMMU_VERBOSITY = 2 # Linux only
FIRMWARE_NODE_VERBOSITY = 2 # Linux only
FULL_ACPI_PATH_VERBOSITY = 3 # Linux only

ADDRESS_RE = re.compile(
    r"^(?:(?P<domain>[0-9a-fA-F]{4}):)?"
    r"(?P<bus>[0-9a-fA-F]{2}):(?P<device>[0-9a-fA-F]{2})\."
    r"(?P<function>[0-9a-fA-F])$"
)
SPEED_WIDTH_RE = re.compile(
    r"\bSpeed\s+([\d.]+)\s*GT/s(?:\s+\([^)]*\))?,\s*Width\s+x(\d+)"
)
ASPM_RE = re.compile(r"\bASPM\s+(Disabled|(?:L0s|L1)(?:\s+(?:L0s|L1))*)")
IOMMU_GROUP_RE = re.compile(r"\bIOMMU group:\s*(\d+)\b")
KERNEL_DRIVER_RE = re.compile(
    r"^Kernel driver in use:\s*(.+)$"
)
WINDOWS_DRIVER_RE = re.compile(
    r"^Driver in use:\s*([A-Za-z]:\\.+)$",
    re.IGNORECASE,
)
DRIVER_NAMES_TO_IGNORE = {"pcieport", "pci.sys"}
GENERATION_BY_SPEED = {
    "2.5": 1,
    "5": 2,
    "8": 3,
    "16": 4,
    "32": 5,
    "64": 6,
    "128": 7,
}


@dataclass(frozen=True)
class Device:
    domain: str
    path: tuple[str, ...]
    description: str
    link: str | None = None
    aspm: str | None = None
    iommu_group: str | None = None
    driver: str | None = None
    driver_path: str | None = None
    has_bus_info: bool = False

    @property
    def address(self) -> str:
        return self.path[-1]


def _format_link(speed_width: re.Match[str] | None) -> str | None:
    if speed_width is None:
        return None
    speed, width = speed_width.groups()
    normalized_speed = f"{float(speed):g}"
    generation = GENERATION_BY_SPEED.get(normalized_speed)
    if generation is None:
        return f"{speed}GT/s x{width}"
    return f"Gen{generation} x{width}"


def _clean_description(description: str) -> str:
    return re.sub(r"\s+\(prog-if [^)]*\)$", "", description)


def read_sysfs_file(device: Device, *path_parts: str) -> str | None:
    if not sys.platform.startswith("linux"): # use the real platform, not the mockable helper
            return None
    full_path = PurePosixPath(
        "/sys/bus/pci/devices",
        f"{device.domain}:{device.address}",
        *path_parts
    )
    try:
        with open(full_path.as_posix()) as f:
            value = f.read().strip()
    except OSError:
        return None
    return value or None

def read_firmware_node(device: Device) -> str | None:
    if not platform_name.startswith("linux"):
        return None
    return read_sysfs_file(device, "firmware_node", "path")

def read_sysfs_link(device: Device, *path_parts: str) -> PurePosixPath | None:
    if not sys.platform.startswith("linux"): # use the real platform, not the mockable helper
        return None

    full_path = Path(
        "/sys/bus/pci/devices",
        f"{device.domain}:{device.address}",
        *path_parts
    )

    try:
        if not full_path.is_symlink():
            return None
        resolved = full_path.resolve(strict=True)
        return PurePosixPath("/", *resolved.parts)
    except OSError:
        return None

def read_of_node(device: Device) -> str | None:
    if not platform_name.startswith("linux"):
        return None

    of_node = read_sysfs_link(device, "of_node")
    if of_node is None:
        return None

    try:
        dt_base = PurePosixPath("/sys/firmware/devicetree/base")
        relative_node = of_node.relative_to(dt_base)
        return f"/{relative_node.as_posix()}"
    except (OSError, ValueError):
        return None

def _iter_device_blocks(output: str) -> Iterator[tuple[str, list[str]]]:
    """Yield headlines with their body lines, ending blocks at blank lines.

    A new headline also ends the current block when there is no blank
    separator. Indented lines before a headline are ignored.
    """
    current_headline = None
    current_body_lines = []
    for line in output.splitlines():
        if line.strip():
            if line[0].isspace():
                # indented -> device body line
                if current_headline is not None:
                    current_body_lines.append(line)
            else:
                # headline -> new device block
                if current_headline is not None:
                    yield current_headline, current_body_lines
                current_headline = line
                current_body_lines = []
        else:
            # empty line -> end of device block
            if current_headline is not None:
                yield current_headline, current_body_lines
                current_headline = None
                current_body_lines = []

    if current_headline is not None:
        yield current_headline, current_body_lines


def _parse_device(
    headline: str, body_lines: list[str], verbosity: int
) -> Device | None:
    fields = headline.split(None, 1)
    if len(fields) != 2:
        return None

    components = fields[0].split("/")
    addresses = []
    domain = None
    for index, component in enumerate(components):
        match = ADDRESS_RE.fullmatch(component)
        if match is None:
            domain = None
            break
        component_domain = match.group("domain")
        if index == 0:
            domain = component_domain
        elif component_domain and (
            domain is None or component_domain.lower() != domain.lower()
        ):
            domain = None
            break
        addresses.append(
            f"{match.group('bus')}:{match.group('device')}."
            f"{match.group('function')}".lower()
        )

    if domain is None or not addresses:
        return None

    capability = None
    status = None
    supported_aspm: set[str] = set()
    enabled_aspm: set[str] = set()
    iommu_group = None
    driver = None
    driver_path = None
    has_bus_info = False

    for line in body_lines:
        stripped = line.strip()
        if stripped.startswith("LnkCap:"):
            capability = _format_link(SPEED_WIDTH_RE.search(stripped))
            match = ASPM_RE.search(stripped)
            if match and match.group(1) != "Disabled":
                supported_aspm.update(
                    re.findall(r"L0s|L1", match.group(1))
                )
        elif stripped.startswith("LnkSta:"):
            status = _format_link(SPEED_WIDTH_RE.search(stripped))
        elif stripped.startswith("LnkCtl:"):
            match = ASPM_RE.search(stripped)
            if match and match.group(1) != "Disabled":
                enabled_aspm.update(
                    re.findall(r"L0s|L1", match.group(1))
                )

        if iommu_group is None:
            match = IOMMU_GROUP_RE.search(line)
            if match:
                iommu_group = match.group(1)
        if not has_bus_info and stripped.startswith("Bus: primary="):
            has_bus_info = True
        if driver is None:
            linux_match = KERNEL_DRIVER_RE.fullmatch(stripped)
            if linux_match and linux_match.group(1) not in DRIVER_NAMES_TO_IGNORE:
                    driver = linux_match.group(1)
            windows_match = WINDOWS_DRIVER_RE.fullmatch(stripped)
            if windows_match:
                path = windows_match.group(1)
                name = PureWindowsPath(path).name
                if name not in DRIVER_NAMES_TO_IGNORE:
                    driver_path = path
                    driver = name

    if not supported_aspm:
        # Normally LnkCap and LnkCtl appear together. Fall back to
        # enabled states if only LnkCtl was present in the input.
        supported_aspm = enabled_aspm.copy()

    if status and capability and status != capability:
        link = f"{status} < Cap: {capability}"
    elif status:
        link = status
    elif capability:
        link = f"Cap: {capability}"
    else:
        link = None

    if verbosity >= PROG_IF_VERBOSITY and platform_name not in PROG_IF_INVALID_PLATFORMS:
        description = fields[1]
    else:
        description = _clean_description(fields[1])

    aspm = None
    if supported_aspm:
        states = []
        for state in ("L0s", "L1"):
            if state in supported_aspm:
                suffix = "+" if state in enabled_aspm else "-"
                states.append(f"{state}{suffix}")
        if states:
            aspm = ", ".join(states)

    return Device(
        domain=domain.lower(),
        path=tuple(addresses),
        description=description,
        link=f"Link: {link}" if link else None,
        aspm=f"ASPM: {aspm}" if aspm else None,
        iommu_group=iommu_group,
        driver=driver,
        driver_path=driver_path,
        has_bus_info=has_bus_info,
    )


def parse_lspci_output(output: str, verbosity: int) -> list[Device]:
    devices = []
    for headline, body_lines in _iter_device_blocks(output):
        device = _parse_device(headline, body_lines, verbosity)
        if device is not None:
            devices.append(device)
    return devices


def render_tree(
    devices: list[Device],
    verbosity: int = 0,
    omitted_root_siblings: int = 0,
) -> str:
    devices_by_domain: dict[int, list[Device]] = defaultdict(list)
    for device in devices:
        devices_by_domain[int(device.domain, 16)].append(device)

    output = []
    for domain_id in sorted(devices_by_domain):
        domain_devices = devices_by_domain[domain_id]
        if output:
            output.append("")
        output.append(f"[{domain_id:04x}]")
        if omitted_root_siblings:
            noun = "device" if omitted_root_siblings == 1 else "devices"
            output.append(
                f"├──… ({omitted_root_siblings} other {noun} omitted)"
            )

        by_path = {device.path: device for device in domain_devices}
        children: dict[tuple[str, ...] | None, list[Device]] = defaultdict(list)
        for device in domain_devices:
            parent = device.path[:-1]
            children[parent if parent in by_path else None].append(device)

        omitted_ancestor_count = max(
            (len(device.path) - 1 for device in children[None]),
            default=0,
        )
        if omitted_ancestor_count:
            noun = "ancestor" if omitted_ancestor_count == 1 else "ancestors"
            output.append(f"… ({omitted_ancestor_count} {noun} omitted)")

        def append_branch(
            parent: tuple[str, ...] | None,
            prefix: str,
        ) -> None:
            siblings = sorted(children[parent], key=lambda device: device.address)
            for index, device in enumerate(siblings):
                last = index == len(siblings) - 1
                child_prefix = prefix + (" " if last else "│") + " "
                has_children = bool(children[device.path])
                branch = "└" if last else "├"
                output.append(
                    f"{prefix}{branch}"
                    "─"
                    f"{'┬' if has_children or device.has_bus_info else '─'}"
                    f"{device.address} {device.description}"
                )
                detail_prefix = (
                    prefix
                    + ("│" if not last else " ")
                    + " "
                    + ("│" if has_children else " ")
                    + "   "
                )

                if device.driver is not None:
                    if verbosity >= DRIVER_NAME_VERBOSITY:
                        output.append(f"{detail_prefix}Driver: {device.driver}")
                    if verbosity >= DRIVER_PATH_VERBOSITY and device.driver_path is not None:
                        output.append(f"{detail_prefix}Driver Path: {device.driver_path}")

                if verbosity >= LINK_VERBOSITY:
                    if device.link:
                        output.append(f"{detail_prefix}{device.link}")

                if verbosity >= ASPM_VERBOSITY:
                    if device.aspm:
                        output.append(f"{detail_prefix}{device.aspm}")

                if verbosity >= IOMMU_VERBOSITY and device.iommu_group is not None:
                    output.append(f"{detail_prefix}IOMMU group: {device.iommu_group}")

                if verbosity >= FIRMWARE_NODE_VERBOSITY:
                    fw_node = read_firmware_node(device)
                    if fw_node is not None:
                        if fw_node.startswith("\\_"):
                            fw_label = "ACPI"
                            if verbosity >= FULL_ACPI_PATH_VERBOSITY:
                                output.append(f"{detail_prefix}{fw_label}: {fw_node}")
                            else:
                                node_pieces = fw_node.split(".")
                                if node_pieces and node_pieces[0] == '\\_SB_':
                                    node_pieces.pop(0)
                                while len(node_pieces) > 2:
                                    node_pieces.pop(0)
                                fw_node_abbrev = '.'.join(node_pieces)
                                output.append(f"{detail_prefix}{fw_label}: {fw_node_abbrev}")
                        else:
                            fw_label = "Firmware node"
                            fw_node_abbrev = fw_node
                            output.append(f"{detail_prefix}{fw_label}: {fw_node}")

                    of_node = read_of_node(device)
                    if of_node is not None:
                        output.append(f'{detail_prefix}Devicetree: {of_node}')

                append_branch(device.path, child_prefix)

                if parent is None and not last:
                    # If this or the next top-level device might have subordinate buses or devices,
                    # add an extra line for visual separation.
                    next_device = siblings[index + 1]
                    next_has_children = bool(children[next_device.path])
                    if (
                        has_children
                        or next_has_children
                        or device.has_bus_info
                        or next_device.has_bus_info
                    ):
                        output.append("│")

        append_branch(None, "")

    return "\n".join(output)


def _parse_device_address(value: str) -> tuple[str | None, str]:
    match = ADDRESS_RE.fullmatch(value)
    if match is None:
        raise argparse.ArgumentTypeError(
            "expected a PCI address in DDDD:bb:dd.f or bb:dd.f format"
        )
    domain = match.group("domain")
    address = (
        f"{match.group('bus')}:{match.group('device')}."
        f"{match.group('function')}"
    ).lower()
    return domain.lower() if domain else None, address


def select_tree(
    devices: list[Device],
    address: tuple[str | None, str],
    upstream: bool,
) -> list[Device]:
    domain, bdf = address
    matches = [
        device
        for device in devices
        if device.address == bdf and (domain is None or device.domain == domain)
    ]
    if not matches:
        formatted_address = f"{domain}:{bdf}" if domain else bdf
        raise ValueError(f"no PCI device found at {formatted_address}")
    if domain is None and len({device.domain for device in matches}) > 1:
        raise ValueError(
            f"{bdf} matches multiple domains; specify the domain explicitly"
        )

    target = matches[0]
    if upstream:
        return [
            device
            for device in devices
            if device.domain == target.domain
            and target.path[: len(device.path)] == device.path
        ]
    return [
        device
        for device in devices
        if device.domain == target.domain
        and device.path[: len(target.path)] == target.path
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Print a compact PCI hierarchy."
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="count",
        default=0,
        help="show more device details (repeat for link and ASPM details)",
    )
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument(
        "--upstream",
        type=_parse_device_address,
        metavar="DDDD:bb:dd.f",
        help="show this device and its parents (domain is optional)",
    )
    selection.add_argument(
        "--downstream",
        type=_parse_device_address,
        metavar="DDDD:bb:dd.f",
        help="show this device and its children (domain is optional)",
    )
    args = parser.parse_args(argv)

    if geteuid is not None and geteuid() != 0:
        if platform_name == "darwin":
            print(
                "pcitree.py: Error: Elevated privileges are required for PCI access on macOS",
                file=sys.stderr,
            )
            return 1
        elif args.verbose >= LINK_VERBOSITY:
            print(
                "pcitree.py: Warning: Link and ASPM information may be unavailable without elevated privileges",
                file=sys.stderr,
            )
    try:
        result = subprocess.run(
            ["lspci", "-DPPnnvv"],
            check=True,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError:
        print("pcitree.py: lspci was not found", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as error:
        message = error.stderr.strip() or f"exited with status {error.returncode}"
        print(f"pcitree.py: lspci failed: {message}", file=sys.stderr)
        return 1

    all_devices = parse_lspci_output(result.stdout, verbosity=args.verbose)
    if not all_devices:
        print("pcitree.py: lspci returned no PCI devices", file=sys.stderr)
        return 1

    devices = all_devices
    omitted_root_siblings = 0
    address = args.upstream or args.downstream
    if address is not None:
        try:
            devices = select_tree(
                all_devices, address, upstream=args.upstream is not None
            )
        except ValueError as error:
            print(f"pcitree.py: {error}", file=sys.stderr)
            return 1
        selected_root_paths = {
            (device.domain, device.path)
            for device in devices
            if len(device.path) == 1
        }
        if selected_root_paths:
            selected_domains = {domain for domain, _ in selected_root_paths}
            omitted_root_siblings = sum(
                len(device.path) == 1
                and device.domain in selected_domains
                and (device.domain, device.path) not in selected_root_paths
                for device in all_devices
            )

    print(
        render_tree(
            devices,
            verbosity=args.verbose,
            omitted_root_siblings=omitted_root_siblings,
        )
    )
    return 0


if __name__ == "__main__":
    stdout_reconfigure = getattr(sys.stdout, 'reconfigure')
    if stdout_reconfigure:
        try:
            stdout_reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, LookupError, ValueError):
            pass
    raise SystemExit(main())