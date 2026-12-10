#!/usr/bin/env python3

import shlex
import signal
import subprocess
import argparse
import re
import logging as log
from enum import Enum, IntEnum
from dataclasses import dataclass
import traceback

from typing import Optional

APP_LOGGER_NAME = "aspm-tool"
app_log = log.getLogger(APP_LOGGER_NAME)


class PrefixFormatter(log.Formatter):
	def format(self, record):
		if record.name == APP_LOGGER_NAME or record.name == "root":
			return f"{record.getMessage()}"
		return f"{record.name}: {record.getMessage()}"


class ASPM(Enum):
	ASPM_DISABLED = 0b00
	L0s = 0b01
	L1 = 0b10
	L0s_AND_L1 = 0b11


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

@dataclass
class Device:
	domain: str
	addr: str
	path: str
	name: str
	class_name: str = ""
	class_id: str = ""
	vendor_name: str = ""
	vendor_id: str = ""
	device_name: str = ""
	device_id: str = ""
	cap: ASPM = ASPM.ASPM_DISABLED
	mode: ASPM = ASPM.ASPM_DISABLED
	supports_aspm: bool = False

	@property
	def pci_addr(self):
		return f"{self.domain}:{self.addr}"

	@property
	def logger(self):
		return log.getLogger(self.pci_addr)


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


help_des = '''View and set PCI device's ASPM settings.

Will print out all device details by default.'''
help_ex = '''examples:
  List all devices:
  %(prog)s

  Set all devices according to their claimed capability:
  %(prog)s -s auto

  Disable ASPM on device with address 00:08.1:
  %(prog)s -d 00:08.1 -s disable

'''


def popen(cmd, **kwargs):
	app_log.debug("+ %s", shlex.join(cmd))
	return subprocess.Popen(cmd, text=True, **kwargs)


def get_device_name(device: Device):
	cmd = ["lspci", "-s", device.pci_addr]
	p = popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
	(stdout, stderr) = p.communicate()
	if stderr:
		app_log.error(stderr)
	return stdout.splitlines()[0]


def read_all_bytes(device: Device):
	all_bytes = bytearray()
	cmd = ["lspci", "-s", device.pci_addr, "-xxx"]
	p = popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
	(stdout, stderr) = p.communicate()
	if stderr:
		app_log.error(stderr)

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
		print(f"Expected 256 bytes, only got {len(all_bytes)} bytes!")
		print("Are you running this as root?")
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
		f"(hex 0x{aspm_control:02x}, binary 0b{aspm_control:02b})"
	)


def find_link_control_byte(device: Device, bytes, pos):
	capability_pointer = bytes[pos]
	device.logger.debug(
		f"Start at [0x{capability_pointer:02x}] (from capabilities pointer 0x{pos:02x})"
	)
	link_control_pos = None

	while capability_pointer:
		capability_id = bytes[capability_pointer]
		next_pointer = bytes[capability_pointer + 1]
		device.logger.debug(
			f"Capability [0x{capability_pointer:02x}]: 0x{capability_id:02x} = {capability_name(capability_id)}"
		)
		if capability_id == PCICapabilityID.PCI_EXPRESS:
			link_control_pos = capability_pointer + PCI_EXPRESS_LINK_CONTROL_OFFSET
			device.logger.debug(
				f"LnkCtl register found: [0x{capability_pointer:02x}] + 0x{PCI_EXPRESS_LINK_CONTROL_OFFSET:02x} = [0x{link_control_pos:02x}]"
			)
			link_control_bits = bytes[link_control_pos]
			aspm_bits = int(bytes[link_control_pos]) & ASPM_CONTROL_MASK
			device.logger.debug(
				f"LnkCtl register value: 0x{link_control_bits}, ASPM bits: 0b{aspm_bits:02b}"
			)
			return link_control_pos

		capability_pointer = next_pointer

	raise RuntimeError("No PCI Express capability found")


def patch_byte(device: Device, position, value):
	cmd = ["setpci", "-s", device.pci_addr,
		f"{hex(position)}.B={hex(value)}"]
	p = popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
	stdout, stderr = p.communicate()
	if p.returncode:
		message = stderr.strip() if stderr else stdout.strip()
		device.logger.warning(f"  Warning: setpci failed for {device.pci_addr}: {message or 'unknown error'}")
		return False
	return True


def patch_device(device: Device, mode: ASPM):
	endpoint_bytes = read_all_bytes(device)
	link_control_pos = find_link_control_byte(device, endpoint_bytes, PCI_CAPABILITIES_POINTER)

	link_control_value = endpoint_bytes[link_control_pos]
	aspm_value = link_control_value & ASPM_CONTROL_MASK

	if aspm_value == mode.value:
		device.logger.info(f"Device is already set to {format_aspm(link_control_value)}")

	else:
		device.logger.info(f"Device is currently set to {format_aspm(link_control_value)}")
		device.logger.info(f"Changing ASPM setting to {mode.name}...")
		patched_byte = int(endpoint_bytes[link_control_pos])
		patched_byte = patched_byte >> 2
		patched_byte = patched_byte << 2
		patched_byte = patched_byte | mode.value

		if not patch_byte(device, link_control_pos, patched_byte):
			return
		new_bytes = read_all_bytes(device)
		actual = int(new_bytes[link_control_pos]) & ASPM_CONTROL_MASK
		device.logger.info(
			f"ASPM setting after update: {format_aspm(new_bytes[link_control_pos])}"
		)
		if actual != mode.value:
			device.logger.warning(
				f"Warning: ASPM setting did not stick: expected {mode.name}, got {format_aspm(new_bytes[link_control_pos])}"
			)


def set_device(device: Device, mode: ASPM):
	if not device.supports_aspm:
		device.logger.info(f"Device has no ASPM capability; skipping.")
		return
	patch_device(device, mode)


def string_to_aspm(input):
	if "L0s L1" in input:
		return ASPM.L0s_AND_L1
	if "L0s" in input:
		return ASPM.L0s
	if "L1" in input:
		return ASPM.L1
	return ASPM.ASPM_DISABLED


def parse_capability(device: Device, output_text: str) -> Device:
	device.supports_aspm = "LnkCap:" in output_text
	if not device.supports_aspm:
		device.cap = ASPM.ASPM_DISABLED
		device.mode = ASPM.ASPM_DISABLED
		return device
	cap_pattern = r', ASPM.*?,'
	cap_match = re.search(cap_pattern, output_text)
	state_pattern = r'LnkCtl:\s*ASPM.*?;'
	state_match = re.search(state_pattern, output_text)
	if state_match:
		device.mode = string_to_aspm(state_match.group())
	if cap_match:
		device.cap = string_to_aspm(cap_match.group())
	return device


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


def parse_lspci_machine_friendly_line(line) -> Optional[Device]:
	"""
	Parse a line from lspci -DPPnnmm output into a Device object.
	0000:00:00.0 "Host bridge [0600]" "Intel Corporation [8086]" "Xeon E7 v2/Xeon E5 v2/Core i7 DMI2 [0e00]" -r04 -p00 "Intel Corporation [8086]" "Device [7270]"
	"""
	try:
		fields = shlex.split(line)
	except ValueError:
		return None
	if len(fields) < 4:
		return None

	path = fields[0]
	# -mm ignores -PP and with -D prints DDDD:bb:dd.f addresses.
	# Accept slash paths too so the parser is robust for callers that
	# combine machine output with -PP or pass saved output.
	(domain, addr) = parse_pci_address(path)
	if re.fullmatch(rf"({HEX}{{4,}}):({HEX}{{2}}):({HEX}{{2}})\.({HEX})", addr):
		domain, addr = addr.split(':', 1)
	elif re.fullmatch(rf"{HEX}{{4,}}:{HEX}{{2}}:{HEX}{{2}}\.({HEX})", addr):
		domain, addr = addr.split(':', 1)
	path = f"{domain}:{addr}"
	class_text, class_id = parse_lspci_quoted_identifier(fields[1])
	vendor_text, vendor_id = parse_lspci_quoted_identifier(fields[2])
	device_text, device_id = parse_lspci_quoted_identifier(fields[3])

	return Device(
		domain=domain,
		addr=addr,
		path=path,
		name=f"{vendor_text} {device_text}".strip(),
		class_name=class_text,
		class_id=class_id,
		vendor_name=vendor_text,
		vendor_id=vendor_id,
		device_name=device_text,
		device_id=device_id,
	)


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
	machine_devices: dict[str, Device] = {}

	p = popen(["lspci", "-Dnnmm"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
	machine_friendly_output, errs = p.communicate()
	if errs:
		app_log.debug(errs)

	for line in machine_friendly_output.splitlines():
		device = parse_lspci_machine_friendly_line(line)
		if device is not None:
			machine_devices[device.pci_addr] = device

	p = popen(["lspci", "-DPPnnvv"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
	verbose_output, errs = p.communicate()
	if errs:
		app_log.debug(errs)

	devices = {}
	verbose_blocks = verbose_blocks_by_address(verbose_output)
	for pci_addr, verbose_block in verbose_blocks.items():
		device = machine_devices.get(pci_addr)
		if device is None:
			continue
		header = verbose_block.split("\n", 1)[0]
		device.path = header.split(None, 1)[0]
		devices[pci_addr] = parse_capability(device, verbose_block)
	return devices


def identify_device(address: str) -> Optional[Device]:
	(domain, addr) = parse_pci_address(address)
	if re.fullmatch(rf"{HEX}{{4,}}:{HEX}{{2}}:{HEX}{{2}}\.{HEX}", addr):
		domain, addr = addr.split(':', 1)
	selector = f"{domain}:{addr}"

	p = popen(["lspci", "-Dnnmm", "-s", selector], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
	machine_output, errs = p.communicate()
	if errs:
		app_log.debug(errs)

	p = popen(["lspci", "-DPPnnvv", "-s", selector], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
	verbose_output, errs = p.communicate()
	if errs:
		app_log.debug(errs)

	pci_addr = f"{domain.lower()}:{addr.lower()}"
	device = parse_lspci_machine_friendly_line(machine_output.strip())
	verbose_blocks = verbose_blocks_by_address(verbose_output)
	verbose_block = verbose_blocks.get(pci_addr)

	if device is not None and verbose_block is not None:
		return parse_capability(device, verbose_block)
	return None


def main():
	parser = argparse.ArgumentParser(
		description=help_des,
		epilog=help_ex,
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
	
	handler = log.StreamHandler()
	handler.setFormatter(PrefixFormatter())
	root_log = log.getLogger()
	root_log.handlers.clear()
	root_log.addHandler(handler)
	root_log.setLevel(log.DEBUG if args.verbose else log.INFO)
	
	if args.device:
		selected_device = identify_device(args.device)
		if selected_device:
			dev_list = [selected_device]
		else:
			app_log.error(f"No device found with address: {args.device}")
			exit()
	else:
		# Get the details of all devices on the system only when listing or setting all.
		devices_by_address = identify_devices()
		dev_list = list(devices_by_address.values())
	
	# Command to set the ASPM bits
	if args.set:
		for device in dev_list:
			if not device.supports_aspm:
				app_log.error(f"Skipping non-ASPM device: {device.domain}:{device.addr}: ({device.device_name})")
				continue
			app_log.info(f"Checking {device.domain}:{device.addr} ({device.device_name})")
			if args.set.lower() == 'auto':
				set_device(device, device.cap)
			if args.set.lower() == 'disable':
				set_device(device, ASPM.ASPM_DISABLED)
			if args.set.lower() == 'l0s':
				set_device(device, ASPM.L0s)
			if args.set.lower() == 'l1':
				set_device(device, ASPM.L1)
			if args.set.lower() == 'l0s_and_l1':
				set_device(device, ASPM.L0s_AND_L1)
	else:
		# Just print
		for device in dev_list:
			print(f"{device.domain}:{device.addr} {device.name}")
			print(f"\tPath: {device.path}")
			if (device.supports_aspm):
				print(f"\tCapable: {device.cap.name}")
				print(f"\tCurrent: {device.mode.name}")
			else:
				print(f"\tCapable: No")
			print("")


if __name__ == "__main__":
	main()
