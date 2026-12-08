#!/usr/bin/env python3
"""Print a compact PCI hierarchy from ``lspci -DPPnnvv`` output."""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from collections import defaultdict
from dataclasses import dataclass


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
    r"^Kernel driver in use:\s*([A-Za-z0-9_.+-]+)\s*$"
)
DRIVER_NAMES_TO_IGNORE = {"pcieport"}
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
    has_bus_info: bool = False

    @property
    def address(self) -> str:
        return self.path[-1]


@dataclass
class _PendingDevice:
    domain: str
    path: tuple[str, ...]
    description: str
    details: list[str]


def _format_link(speed_width: re.Match[str] | None) -> str | None:
    if speed_width is None:
        return None
    speed, width = speed_width.groups()
    normalized_speed = f"{float(speed):g}"
    generation = GENERATION_BY_SPEED.get(normalized_speed)
    if generation is None:
        return f"{speed}GT/s x{width}"
    return f"Gen{generation} x{width}"


def _link_details(lines: list[str]) -> tuple[str | None, str | None]:
    capability = None
    status = None
    supported_aspm: set[str] = set()
    enabled_aspm: set[str] = set()

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("LnkCap:"):
            capability = _format_link(SPEED_WIDTH_RE.search(stripped))
            match = ASPM_RE.search(stripped)
            if match and match.group(1) != "Disabled":
                supported_aspm.update(re.findall(r"L0s|L1", match.group(1)))
        elif stripped.startswith("LnkSta:"):
            status = _format_link(SPEED_WIDTH_RE.search(stripped))
        elif stripped.startswith("LnkCtl:"):
            match = ASPM_RE.search(stripped)
            if match and match.group(1) != "Disabled":
                enabled_aspm.update(re.findall(r"L0s|L1", match.group(1)))

    if not supported_aspm:
        supported_aspm = enabled_aspm.copy()

    if status and capability and status != capability:
        link = f"{status} < Cap: {capability}"
    elif status:
        link = status
    elif capability:
        link = f"Cap: {capability}"
    else:
        link = None

    aspm = None
    if supported_aspm:
        states = []
        for state in ("L0s", "L1"):
            if state in supported_aspm:
                suffix = "+" if state in enabled_aspm else "-"
                states.append(f"{state}{suffix}")
        if states:
            aspm = ", ".join(states)
    return (
        f"Link: {link}" if link else None,
        f"ASPM: {aspm}" if aspm else None,
    )


def _clean_description(description: str) -> str:
    return re.sub(r"\s+\(prog-if [^)]*\)$", "", description)


def parse_lspci_output(output: str, include_link_info: bool) -> list[Device]:
    devices = []
    current: _PendingDevice | None = None

    def finish_device() -> None:
        if current is None:
            return
        link = aspm = None
        if include_link_info:
            link, aspm = _link_details(current.details)
        iommu_group = next(
            (
                match.group(1)
                for line in current.details
                if (match := IOMMU_GROUP_RE.search(line))
            ),
            None,
        )
        has_bus_info = next(
            (
                True
                for line in current.details
                if line.strip().startswith("Bus: primary=")
            ),
            False,
        )
        driver = next(
            (
                match.group(1)
                for line in current.details
                if (match := KERNEL_DRIVER_RE.fullmatch(line.strip()))
                and match.group(1) not in DRIVER_NAMES_TO_IGNORE
            ),
            None,
        )
        devices.append(
            Device(
                domain=current.domain,
                path=current.path,
                description=current.description,
                link=link,
                aspm=aspm,
                iommu_group=iommu_group,
                driver=driver,
                has_bus_info=has_bus_info,
            )
        )

    for line in output.splitlines():
        if not line.strip():
            continue
        if line[0].isspace():
            if current is not None:
                current.details.append(line)
            continue

        finish_device()
        fields = line.split(None, 1)
        if len(fields) != 2:
            current = None
            continue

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
            current = None
            continue
        current = _PendingDevice(
            domain=domain.lower(),
            path=tuple(addresses),
            description=_clean_description(fields[1]),
            details=[],
        )

    finish_device()
    return devices


def render_tree(
    devices: list[Device],
    verbosity: int = 0,
    omit_root_line_drawing: bool = False,
) -> str:
    domains: dict[str, list[Device]] = defaultdict(list)
    for device in devices:
        domains[device.domain].append(device)

    output = []
    for domain in sorted(domains, key=lambda value: int(value, 16)):
        if output:
            output.append("")
        output.append(f"[{domain}]")

        by_path = {device.path: device for device in domains[domain]}
        children: dict[tuple[str, ...] | None, list[Device]] = defaultdict(list)
        for device in domains[domain]:
            parent = device.path[:-1]
            children[parent if parent in by_path else None].append(device)

        def append_branch(
            parent: tuple[str, ...] | None,
            prefix: str,
            omit_line_drawing: bool = False,
        ) -> None:
            siblings = sorted(children[parent], key=lambda device: device.address)
            for index, device in enumerate(siblings):
                last = index == len(siblings) - 1
                child_prefix = prefix + (" " if last else "│")
                has_children = bool(children[device.path])
                if omit_line_drawing:
                    output.append(f"{device.address} {device.description}")
                    detail_prefix = "   "
                    child_prefix = ""
                else:
                    branch = "└" if last else "├"
                    output.append(
                        f"{prefix}{branch}"
                        f"{'┬' if has_children or device.has_bus_info else '─'}"
                        f"{device.address} {device.description}"
                    )
                    detail_prefix = (
                        prefix
                        + ("│" if not last else " ")
                        + ("│" if has_children else " ")
                        + "   "
                    )
                if device.driver is not None:
                    output.append(f"{detail_prefix}Driver: {device.driver}")
                if verbosity >= 1 and device.iommu_group is not None:
                    output.append(
                        f"{detail_prefix}IOMMU group: {device.iommu_group}"
                    )
                if verbosity >= 2:
                    for detail in (device.link, device.aspm):
                        if detail:
                            output.append(f"{detail_prefix}{detail}")
                append_branch(device.path, child_prefix)

        append_branch(None, "", omit_line_drawing=omit_root_line_drawing)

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

    devices = parse_lspci_output(
        result.stdout, include_link_info=args.verbose >= 2
    )
    if not devices:
        print("pcitree.py: lspci returned no PCI devices", file=sys.stderr)
        return 1

    address = args.upstream or args.downstream
    if address is not None:
        try:
            devices = select_tree(
                devices, address, upstream=args.upstream is not None
            )
        except ValueError as error:
            print(f"pcitree.py: {error}", file=sys.stderr)
            return 1

    print(
        render_tree(
            devices,
            verbosity=args.verbose,
            omit_root_line_drawing=address is not None,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())