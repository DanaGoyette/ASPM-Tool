#!/usr/bin/env python3

import shlex
import signal
import subprocess
import argparse
import re
import logging
from enum import Enum, IntEnum
from dataclasses import dataclass
import traceback

from typing import Optional

class ASPM(Enum):
	ASPM_DISABLED = 0b00
	L0s = 0b01
	L1 = 0b10
	L0s_AND_L1 = 0b11


# Devices that should not use every ASPM mode claimed by the LnkCap register.
# Keys are "vendor_id:device_id"; values specify which modes auto may enable.
# Overrides can only disable a mode, they can't make 'auto' enable a mode
# the device does not claim to support.
# The name is descriptive only and is not used in code.
ASPM_AUTO_OVERRIDES = {
	"10ec:8126": {
		"name": "Realtek Semiconductor Co., Ltd. RTL8126 5GbE Controller",
		"l0s": False,
		"l1": True,
	},
	"1344:51b1": {
		"name": "Micron Technology Inc 9300 PRO NVMe SSD",
		"l0s": False,
		"l1": True,
	},
	"1344:51c3": {
		"name": "Micron Technology Inc 7450 PRO NVMe SSD",
		"l0s": False,
		"l1": True,
	},
	"1d6a:14c0": {
		"name": "Aquantia AQC113C NBase-T/IEEE 802.3an Ethernet Controller",
		"l0s": False,
		"l1": True,
	},
	"8086:0b26": {
		"name": "Intel Thunderbolt 4 Bridge (Goshen Ridge 2020)",
		"l0s": False,
		"l1": True,
	},
	"8086:1136": {
		"name": "Intel Thunderbolt 4 Bridge (Maple Ridge 4C 2020)",
		"l0s": False,
		"l1": True,
	},
	"8086:1137": {
		"name": "Intel Thunderbolt 4 NHI (Maple Ridge 4C 2020)",
		"l0s": False,
		"l1": True,
	},
	"8086:1138": {
		"name": "Intel Thunderbolt 4 USB Controller (Maple Ridge 4C 2020)",
		"l0s": False,
		"l1": True,
	},
	"8086:1577": {
		"name": "Intel DSL6540 Thunderbolt 3 NHI (Alpine Ridge 4C 2015)",
		"l0s": False,
		"l1": True,
	},
	"8086:1578": {
		"name": "Intel DSL6540 Thunderbolt 3 Bridge (Alpine Ridge 4C 2015)",
		"l0s": False,
		"l1": True,
	},
	"8086:15b6": {
		"name": "Intel DSL6540 USB 3.1 Controller (Alpine Ridge)",
		"l0s": False,
		"l1": True,
	},
}


HEX = r"[0-9a-fA-F]"

# PCI Configuration Space: capabilities pointer in the Type 0/1 header.
PCI_CAPABILITIES_POINTER = 0x34

PCI_EXPRESS_LINK_CONTROL_OFFSET = 0x10
ASPM_CONTROL_MASK = 0b11

# PCI-compatible capability IDs (PCI Configuration Space list).
class PCICapabilityID(IntEnum):
	NULL = 0x00
	POWER_MANAGEMENT = 0x01
	AGP = 0x02
	VPD = 0x03
	SLOT_IDENTIFICATION = 0x04
	MSI = 0x05
	COMPACTPCI_HOT_SWAP = 0x06
	PCI_X = 0x07
	HYPERTRANSPORT = 0x08
	VENDOR_SPECIFIC = 0x09
	DEBUG_PORT = 0x0A
	COMPACTPCI_CRC = 0x0B
	PCI_HOT_PLUG = 0x0C
	BRIDGE_SUBSYSTEM_VENDOR_ID = 0x0D
	AGP_8X = 0x0E
	SECURE_DEVICE = 0x0F
	PCI_EXPRESS = 0x10
	MSI_X = 0x11
	SATA = 0x12
	ADVANCED_FEATURES = 0x13
	ENHANCED_ALLOCATION = 0x14
	FLATTENING_PORTAL_BRIDGE = 0x15

	@property
	def display_name(self):
		return {
			PCICapabilityID.NULL: "Null / end of list",
			PCICapabilityID.POWER_MANAGEMENT: "Power Management",
			PCICapabilityID.AGP: "Accelerated Graphics Port (AGP)",
			PCICapabilityID.VPD: "Vital Product Data (VPD)",
			PCICapabilityID.SLOT_IDENTIFICATION: "Slot Identification",
			PCICapabilityID.MSI: "Message Signaled Interrupts (MSI)",
			PCICapabilityID.COMPACTPCI_HOT_SWAP: "CompactPCI Hot-Swap",
			PCICapabilityID.PCI_X: "PCI-X",
			PCICapabilityID.HYPERTRANSPORT: "HyperTransport",
			PCICapabilityID.VENDOR_SPECIFIC: "Vendor-Specific",
			PCICapabilityID.DEBUG_PORT: "Debug Port",
			PCICapabilityID.COMPACTPCI_CRC: "CompactPCI Central Resource Control",
			PCICapabilityID.PCI_HOT_PLUG: "PCI Hot-Plug",
			PCICapabilityID.BRIDGE_SUBSYSTEM_VENDOR_ID: "Bridge Subsystem Vendor ID",
			PCICapabilityID.AGP_8X: "AGP 8x",
			PCICapabilityID.SECURE_DEVICE: "Secure Device",
			PCICapabilityID.PCI_EXPRESS: "PCI Express",
			PCICapabilityID.MSI_X: "Message Signaled Interrupts-X (MSI-X)",
			PCICapabilityID.SATA: "Serial ATA Data/Index Configuration",
			PCICapabilityID.ADVANCED_FEATURES: "Advanced Features",
			PCICapabilityID.ENHANCED_ALLOCATION: "Enhanced Allocation",
			PCICapabilityID.FLATTENING_PORTAL_BRIDGE: "Flattening Portal Bridge",
		}[self]


SIGINFO = getattr(signal, 'SIGINFO', None)  # seems to be only on BSD and macOS, not Linux
if SIGINFO:
	def siginfo_handler(signum, frame):
		traceback.print_stack(frame)

	signal.signal(SIGINFO, siginfo_handler)

@dataclass(frozen=True)
class Device:
    domain: str
    address: str
    path: str
    name: str

    class_name: str = ""
    class_id: str = ""
    vendor_name: str = ""
    vendor_id: str = ""
    device_name: str = ""
    device_id: str = ""
    has_lnkcap: bool = False
    cap: ASPM = ASPM.ASPM_DISABLED
    mode: ASPM = ASPM.ASPM_DISABLED

    @property
    def full_address(self):
        return f"{self.domain}:{self.address}"

    @property
    def logger(self):
        return logging.getLogger(self.full_address)

    def __post_init__(self):
        for field_name in ("class_id", "vendor_id", "device_id"):
            value = getattr(self, field_name)
            if value != value.lower():
                raise ValueError(f"{field_name} must be lowercase")

logging.basicConfig(format='%(asctime)s - %(name)s [%(funcName)s] %(message)s',
					datefmt='%d/%m/%Y %H:%M:%S')
app_logger = logging.getLogger("aspm-tool.py")

def parse_pci_address(addr):
	addr = addr.strip()
	if '/' in addr:
		parts = [p for p in addr.split('/') if p]
		if not parts:
			return '0000', addr
		root = parts[0]
		leaf = parts[-1]
		if re.fullmatch(rf"{HEX}{{4,}}:{HEX}{{2}}:{HEX}{{2}}\.{HEX}", root):
			domain, _ = root.split(':', 1)
			return domain.lower(), leaf
		return '0000', leaf
	else:
		if re.fullmatch(rf"{HEX}{{4,}}:{HEX}{{2}}:{HEX}{{2}}\.{HEX}", addr):
			domain, rest = addr.split(':', 1)
			return domain.lower(), rest
		if re.fullmatch(rf"{HEX}{{2}}:{HEX}{{2}}\.{HEX}", addr):
			return '0000', addr
		return '0000', addr


help_desc = '''View and set PCI device's ASPM settings.

Will print out all device details by default.'''
help_examples = '''examples:
  List all devices:
  %(prog)s

  Set all devices according to their claimed capability, filtered by ASPM_AUTO_OVERRIDES:
  %(prog)s -s auto

  Disable ASPM on device with address 00:08.1:
  %(prog)s -d 00:08.1 -s disable

'''

def read_dev_regs(device: Device):
	logger = device.logger
	all_bytes = bytearray()
	cmd = ["lspci", "-s", device.full_address, "-xxx"]
	logger.debug(shlex.join(cmd))
	p = subprocess.Popen(cmd, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
	(stdout, stderr) = p.communicate()
	if stderr:
		logger.error(stderr)

	row_pattern = re.compile(r"^([0-9a-fA-F]{2}):((?:\s+[0-9a-fA-F]{2}){1,16})\s*$")
	for line in stdout.splitlines():
		match = row_pattern.match(line.strip())
		if not match:
			continue
		row_offset = int(match.group(1), 16)
		row_bytes = bytes.fromhex(match.group(2))
		if len(all_bytes) < row_offset:
			all_bytes.extend(b"\0" * (row_offset - len(all_bytes)))
		end = row_offset + len(row_bytes)
		if len(all_bytes) < end:
			all_bytes.extend(b"\0" * (end - len(all_bytes)))
		all_bytes[row_offset:end] = row_bytes

	if len(all_bytes) < 256:
		logger.error(f"Expected 256 bytes, only got {len(all_bytes)} bytes!")
		logger.error("Are you running this as root?")
		exit()
	return all_bytes


def capability_name(capability_id):
	try:
		return PCICapabilityID(capability_id).display_name
	except ValueError:
		return f"Unknown (0x{capability_id:02x})"


def format_aspm(byte):
	aspm_control = int(byte) & ASPM_CONTROL_MASK
	mode = ASPM(aspm_control)
	return (
		f"{mode.name} "
		f"(0x{aspm_control:02x}=0b{aspm_control:02b})"
	)


def find_link_ctl(device: Device, bytes, pos):
	capability_pointer = bytes[pos]
	logger = device.logger
	logger.debug(
		f"Start at [0x{capability_pointer:02x}] (from capabilities pointer 0x{pos:02x})"
	)
	link_control_pos = None

	while capability_pointer:
		capability_id = bytes[capability_pointer]
		next_pointer = bytes[capability_pointer + 1]
		logger.debug(
			f"Capability [0x{capability_pointer:02x}]: 0x{capability_id:02x} = {capability_name(capability_id)}"
		)
		if capability_id == PCICapabilityID.PCI_EXPRESS:
			link_control_pos = capability_pointer + PCI_EXPRESS_LINK_CONTROL_OFFSET
			logger.debug(
				f"LnkCtl register found: [0x{capability_pointer:02x}] + 0x{PCI_EXPRESS_LINK_CONTROL_OFFSET:02x} = [0x{link_control_pos:02x}]"
			)
			link_control_bits = bytes[link_control_pos]
			aspm_bits = int(bytes[link_control_pos]) & ASPM_CONTROL_MASK
			logger.debug(
				f"LnkCtl register value: 0x{link_control_bits}, ASPM bits: 0b{aspm_bits:02b}"
			)
			return link_control_pos

		capability_pointer = next_pointer

	raise RuntimeError("No PCI Express capability found")


def patch_byte(device: Device, position, value):
	logger = device.logger

	cmd = ["setpci", "-s", device.full_address, f"{hex(position)}.B={hex(value)}"]
	logger.debug(shlex.join(cmd))
	p = subprocess.Popen(cmd, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
	stdout, stderr = p.communicate()
	if p.returncode:
		message = stderr.strip() if stderr else stdout.strip()
		logger.warning(
            f"Warning: setpci failed for {device.full_address}: {message or 'unknown error'}")
		return False
	return True


def auto_aspm_mode(device: Device) -> ASPM:
	device_key = f"{device.vendor_id}:{device.device_id}"
	policy = ASPM_AUTO_OVERRIDES.get(device_key)
	if policy is None:
		return device.cap

	l0s_allowed = policy.get("l0s", True)
	l1_allowed = policy.get("l1", True)
	allowed = ASPM.ASPM_DISABLED.value
	if l0s_allowed:
		allowed |= ASPM.L0s.value
	if l1_allowed:
		allowed |= ASPM.L1.value
	return ASPM(device.cap.value & allowed)


def patch_device(device: Device, mode: ASPM):
	logger = device.logger
	if not device.has_lnkcap:
		return  # should already have been logged

	endpoint_bytes = read_dev_regs(device)
	link_control_pos = find_link_ctl(device, endpoint_bytes, PCI_CAPABILITIES_POINTER)

	link_control_value = endpoint_bytes[link_control_pos]
	aspm_value = link_control_value & ASPM_CONTROL_MASK


	if aspm_value == mode.value:
		logger.info(f"ASPM setting is already {format_aspm(link_control_value)}")

	else:
		logger.info(f"ASPM setting is currently {format_aspm(link_control_value)}")
		logger.info(f"Changing ASPM setting to {mode.name}...")
		patched_byte = int(endpoint_bytes[link_control_pos])
		patched_byte = patched_byte >> 2
		patched_byte = patched_byte << 2
		patched_byte = patched_byte | mode.value

		if not patch_byte(device, link_control_pos, patched_byte):
			return
		new_bytes = read_dev_regs(device)
		actual = int(new_bytes[link_control_pos]) & ASPM_CONTROL_MASK
		logger.info(
			f"ASPM setting after update: {format_aspm(new_bytes[link_control_pos])}"
		)
		if actual != mode.value:
			logger.warning(
				f"Warning: ASPM setting did not stick: expected {mode.name}, got {format_aspm(new_bytes[link_control_pos])}"
			)


def string_to_aspm(input):
	if "L0s L1" in input:
		return ASPM.L0s_AND_L1
	if "L0s" in input:
		return ASPM.L0s
	if "L1" in input:
		return ASPM.L1
	return ASPM.ASPM_DISABLED


def parse_capability(output_text: str) -> tuple[bool, ASPM, ASPM]:
	lnkcap_match = re.search(r'^\s*LnkCap:\s*(.*)$', output_text, re.MULTILINE)
	if lnkcap_match is None:
		return False, ASPM.ASPM_DISABLED, ASPM.ASPM_DISABLED

	cap_match = re.search(r'\bASPM\s+([^,;]+)', lnkcap_match.group(1), re.IGNORECASE)
	lnkctl_match = re.search(r'^\s*LnkCtl:\s*(.*)$', output_text, re.MULTILINE)
	state_match = None
	if lnkctl_match is not None:
		state_match = re.search(r'\bASPM\s+([^;]+)', lnkctl_match.group(1), re.IGNORECASE)

	cap = ASPM.ASPM_DISABLED
	mode = ASPM.ASPM_DISABLED
	if cap_match is not None:
		cap = string_to_aspm(cap_match.group(1))
	if state_match is not None:
		mode = string_to_aspm(state_match.group(1))

	return True, cap, mode


def split_lspci_blocks(output: str):
	blocks = []
	current_header = None
	current_lines = []
	for line in output.splitlines():
		if line and not line[0].isspace():
			if current_header is not None:
				blocks.append((current_header, "\n".join(current_lines)))
			current_header = line
			current_lines = [line]
		elif current_header is not None:
			current_lines.append(line)
	if current_header is not None:
		blocks.append((current_header, "\n".join(current_lines)))
	return blocks


def parse_lspci_quoted_identifier(value) -> tuple[str, str]:
	"""
	Parse lspci machine identifiers (each thing in quotes) from -nnmm or -nm output.
	The caller must not pass in the quotes.
	Example: "Intel Corporation [8086]" -> ("Intel Corporation", "8086")
	Example: "Xeon E7 v2/Xeon E5 v2/Core i7 DMI2 [0e00]" -> ("Xeon E7 v2/Xeon E5 v2/Core i7 DMI2", "0e00")
	"""
	value = value.strip()
	match = re.fullmatch(r'(?s)(.*?)\s*\[([0-9a-fA-F]+)\]\s*', value)
	if match:
		return match.group(1).strip(), match.group(2).lower()
	if re.fullmatch(rf"{HEX}+", value):
		return "", value.lower()
	return value, ""


def create_device_from_lspci(
	machine_friendly_line: str,
	verbose_block: str = "",
	path_override: Optional[str] = None,
) -> Optional[Device]:
	"""
	Create a Device by combining a line from lspci -Dnnmm and the block from lspci -DPPnnvv.
	0000:00:00.0 "Host bridge [0600]" "Intel Corporation [8086]" "Xeon E7 v2/Xeon E5 v2/Core i7 DMI2 [0e00]" -r04 -p00 "Intel Corporation [8086]" "Device [7270]"
	        Subsystem: Intel Corporation Device [8086:3021]
			...
	"""
	try:
		fields = shlex.split(machine_friendly_line)
	except ValueError:
		return None
	if len(fields) < 4:
		return None

	machine_path = fields[0]
	# -mm ignores -PP and with -D prints DDDD:bb:dd.f addresses.
	# Accept slash paths too so the parser is robust for callers that
	# combine machine output with -PP or pass saved output.
	(domain, bdf) = parse_pci_address(machine_path)
	if re.fullmatch(rf"({HEX}{{4,}}):({HEX}{{2}}):({HEX}{{2}})\.({HEX})", bdf):
		domain, bdf = bdf.split(':', 1)
	elif re.fullmatch(rf"{HEX}{{4,}}:{HEX}{{2}}:{HEX}{{2}}\.({HEX})", bdf):
		domain, bdf = bdf.split(':', 1)
	device_path = f"{domain}:{bdf}"
	class_text, class_id = parse_lspci_quoted_identifier(fields[1])
	vendor_text, vendor_id = parse_lspci_quoted_identifier(fields[2])
	device_text, device_id = parse_lspci_quoted_identifier(fields[3])
	has_lnkcap, cap, mode = parse_capability(verbose_block)

	return Device(
		domain=domain,
		address=bdf,
		path=path_override if path_override is not None else device_path,
		name=f"{vendor_text} {device_text}".strip(),
		class_name=class_text,
		class_id=class_id.lower(),
		vendor_name=vendor_text,
		vendor_id=vendor_id.lower(),
		device_name=device_text,
		device_id=device_id.lower(),
		has_lnkcap=has_lnkcap,
		cap=cap,
		mode=mode,
	)


def machine_friendly_line_address(line: str) -> Optional[str]:
	fields = line.split(maxsplit=1)
	if not fields:
		return None
	domain, bdf = parse_pci_address(fields[0])
	if re.fullmatch(rf"{HEX}{{4,}}:{HEX}{{2}}:{HEX}{{2}}\.{HEX}", bdf):
		domain, bdf = bdf.split(':', 1)
	return f"{domain.lower()}:{bdf.lower()}"


def verbose_blocks_by_address(output):
	blocks = {}
	for header, block in split_lspci_blocks(output):
		path = header.split(None, 1)[0]
		path_domain = None
		leaf = path
		if '/' in path:
			parts = [part for part in path.split('/') if part]
			if not parts:
				continue
			root = parts[0]
			root_match = re.fullmatch(rf"({HEX}{{4,}}):({HEX}{{2}}):({HEX}{{2}})\.({HEX})", root)
			if root_match:
				path_domain = root_match.group(1).lower()
			leaf = parts[-1]

		match = re.fullmatch(rf"(?:({HEX}{{4,}}):)?({HEX}{{2}}):({HEX}{{2}})\.({HEX})", leaf)
		if match:
			domain = (match.group(1) or path_domain or "0000").lower()
			address = f"{domain}:{match.group(2).lower()}:{match.group(3).lower()}.{match.group(4).lower()}"
			blocks[address] = block
	return blocks


def identify_devices():
	machine_lines: dict[str, str] = {}

	cmd = ["lspci", "-Dnnmm"]
	app_logger.debug(shlex.join(cmd))
	p = subprocess.Popen(cmd, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
	machine_friendly_output, errs = p.communicate()
	if errs:
		app_logger.warning(errs)

	for line in machine_friendly_output.splitlines():
		pci_addr = machine_friendly_line_address(line)
		if pci_addr is not None:
			machine_lines[pci_addr] = line

	cmd = ["lspci", "-DPPnnvv"]
	app_logger.debug(shlex.join(cmd))
	p = subprocess.Popen(cmd, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
	verbose_output, errs = p.communicate()
	if errs:
		app_logger.warning(errs)

	devices = {}
	verbose_blocks = verbose_blocks_by_address(verbose_output)
	for pci_addr, verbose_block in verbose_blocks.items():
		machine_line = machine_lines.get(pci_addr)
		if machine_line is None:
			continue
		header = verbose_block.split("\n", 1)[0]
		path = header.split(None, 1)[0]
		device = create_device_from_lspci(
			machine_line,
			verbose_block,
			path,
		)
		if device is not None:
			devices[pci_addr] = device
	return devices


def identify_device(address: str) -> Optional[Device]:
	(domain, bdf) = parse_pci_address(address)
	if re.fullmatch(rf"{HEX}{{4,}}:{HEX}{{2}}:{HEX}{{2}}\.{HEX}", bdf):
		domain, bdf = bdf.split(':', 1)
	selector = f"{domain}:{bdf}"

	cmd = ["lspci", "-Dnnmm", "-s", selector]
	app_logger.debug(shlex.join(cmd))
	p = subprocess.Popen(cmd, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
	machine_output, errs = p.communicate()
	if errs:
		app_logger.warning(errs)

	cmd = ["lspci", "-DPPnnvv", "-s", selector]
	app_logger.debug(shlex.join(cmd))
	p = subprocess.Popen(cmd, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
	verbose_output, errs = p.communicate()
	if errs:
		app_logger.warning(errs)

	pci_addr = f"{domain.lower()}:{bdf.lower()}"
	verbose_blocks = verbose_blocks_by_address(verbose_output)
	verbose_block = verbose_blocks.get(pci_addr)

	if verbose_block is not None:
		return create_device_from_lspci(
			machine_output.strip(),
			verbose_block,
		)
	return None


def main():
	parser = argparse.ArgumentParser(
		description=help_desc,
		epilog=help_examples,
		formatter_class=argparse.RawTextHelpFormatter)
	parser.add_argument(
		"-d",
		"--device",
		help="Specify device address. Can be just the endpoint or root/endpoint. Eg '00:02.0' or '00:08.1/04:00.5'")
	parser.add_argument(
		"-s",
		"--set",
		type=str.lower,
		choices=('auto', 'disable', 'l0s', 'l1', 'l0s_and_l1'),
		help="Set ASPM mode, auto will set according to device's reported capability. Combine with -d to specify a particular device to apply the setting to.")
	parser.add_argument(
		"-v",
		"--verbose",
		action="store_true",
		help="Verbose output when setting.")
	args = parser.parse_args()

	logging.getLogger().setLevel(logging.DEBUG if args.verbose else logging.INFO)

	if args.device:
		selected_device = identify_device(args.device)
		if selected_device:
			dev_list = [selected_device]
		else:
			print(f"No device found with address: {args.device}")
			exit()
	else:
		# Get the details of all devices on the system only when listing or setting all.
		devices_by_address = identify_devices()
		dev_list = list(devices_by_address.values())

	# Command to set the ASPM bits
	if args.set:
		for device in dev_list:
			modes = {
				'auto': auto_aspm_mode(device),
				'disable': ASPM.ASPM_DISABLED,
				'l0s': ASPM.L0s,
				'l1': ASPM.L1,
				'l0s_and_l1': ASPM.L0s_AND_L1,
			}
			if device.has_lnkcap:
				device.logger.info(f'Checking: [{device.vendor_id}:{device.device_id}] {device.name}')
			else:
				device.logger.info(f'Skipping: [{device.vendor_id}:{device.device_id}] {device.name} -- no LnkCap')
				continue
			patch_device(device, modes[args.set])
	else:
		# Just print
		for device in dev_list:
			print(f"{device.full_address} [{device.vendor_id}:{device.device_id}] {device.name}")
			print(f"\tPath: {device.path}")
			if (device.has_lnkcap):
				print(f"\tCapable: {device.cap.name}")
				print(f"\tCurrent: {device.mode.name}")
			else:
				print(f"\tCapable: No")
			print("")


if __name__ == "__main__":
	main()
