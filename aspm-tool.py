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


def get_device_name(device):
	cmd = ["lspci", "-s", device.pci_addr]#, "-nn"]
	p = popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
	(stdout, stderr) = p.communicate()
	if stderr:
		app_log.error(stderr)
	return stdout.splitlines()[0]


def read_all_bytes(device):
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


def find_link_control_byte(device, bytes, pos):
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


def patch_byte(device, position, value):
	cmd = ["setpci", "-s", device.pci_addr,
		f"{hex(position)}.B={hex(value)}"]
	p = popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
	stdout, stderr = p.communicate()
	if p.returncode:
		message = stderr.strip() if stderr else stdout.strip()
		device.logger.warning(f"  Warning: setpci failed for {device.pci_addr}: {message or 'unknown error'}")
		return False
	return True


def patch_device(device, mode):
	endpoint_bytes = read_all_bytes(device)
	link_control_pos = find_link_control_byte(device, endpoint_bytes, PCI_CAPABILITIES_POINTER)

	device.logger.info(f"Device is currently set to {format_aspm(endpoint_bytes[link_control_pos])}")

	if int(endpoint_bytes[link_control_pos]) & ASPM_CONTROL_MASK != mode.value:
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


def set_device(device, mode):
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


def parse_capability(device, output_text):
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


def split_lspci_blocks(output):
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


def identify_devices():
	dev_list = []
	p = popen(["lspci", "-DPPnnvv"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
	
	output, errs = p.communicate()
	for header, block in split_lspci_blocks(output):
		parts = header.split(' ', 1)
		if len(parts) != 2:
			continue
		path, description = parts
		(domain, addr) = parse_pci_address(path)
		device = Device(domain=domain, addr=addr, path=path, name=description)
		dev_list.append(parse_capability(device, block))
	return dev_list


def identify_device(address):
	(domain, addr) = parse_pci_address(address)
	if re.fullmatch(rf"{HEX}{{4,}}:{HEX}{{2}}:{HEX}{{2}}\.{HEX}", addr):
		domain, addr = addr.split(':', 1)
	selector = f"{domain}:{addr}"
	p = popen([
			"lspci",
			"-DPPnnvv",
			"-s",
			selector
		], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
	output, errs = p.communicate()
	for header, block in split_lspci_blocks(output):
		parts = header.split(' ', 1)
		if len(parts) != 2:
			continue
		path, description = parts
		device_domain, device_addr = parse_pci_address(path)
		if re.fullmatch(rf"{HEX}{{4,}}:{HEX}{{2}}:{HEX}{{2}}\.{HEX}", device_addr):
			device_domain, device_addr = device_addr.split(':', 1)
		if device_domain.lower() != domain.lower() or device_addr.lower() != addr.lower():
			continue
		device = Device(
			domain=device_domain,
			addr=device_addr,
			path=path,
			name=description)
		return parse_capability(device, block)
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
		dev_list = identify_devices()
	
	# Command to set the ASPM bits
	if args.set:
		for device in dev_list:
			if not device.supports_aspm:
				if args.device:
					app_log.error(f"No ASPM capability, skipping: {device.name}")
					exit()
				continue
			app_log.info(f"Checking {device.name}")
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
