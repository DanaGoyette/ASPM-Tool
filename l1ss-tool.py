#!/usr/bin/env python3
"""Simple L1 PM Substates inspector/writer for a single PCI device.

Usage:
  l1ss-tool.py -d 00:01.0
  l1ss-tool.py -d 00:01.0 --write --level l1.1 --force
  l1ss-tool.py -d 00:01.0 --restore l1ss-backup-....orig --force

The L1SS register offset is discovered by walking the PCIe extended-capability
list. Writes are limited to supported L1SS control bits and require --force.
The original control register value is backed up before writing.
"""
import argparse
import subprocess
import re
import os
import sys
import time

from collections import OrderedDict

sys_platform = getattr(sys, 'platform')

PCI_EXT_CAP_START = 0x100
PCI_EXT_CAP_ID_L1SS = 0x001E
PCI_CONFIG_SPACE_SIZE = 0x1000

POLICIES = {
    "off":  0x00,
    "l1.1": 0x0A,  # PCI-PM + ASPM L1.1
    "l1.2": 0x0F,  # everything
}

CAP_AND_CTL_COMMON_NAMES = OrderedDict([
    ('aspm_l1_1', 'ASPM L1.1'),
    ('aspm_l1_2', 'ASPM L1.2'),
    ('pci_pm_l1_1', 'PCI-PM L1.1'),
    ('pci_pm_l1_2', 'PCI-PM L1.2'),
])

CAP_AND_CTL_STATE_DESCS = {
    (None, None): None,
    (None, False): 'Disabled',
    (None, True): 'Enabled',
    (False, False): None, # don't bother mentioning unsupported substates...
    (False, True): 'Forced enabled (unsupported)', # ... unless it's set very weirdly
    (True, False): 'Disabled',
    (True, True): 'Enabled'
}

def parse_pci_address(addr):
    addr = addr.strip()
    # support domain:bus:dev.func or bus:dev.func
    if re.fullmatch(r"[0-9a-fA-F]{4}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-9a-fA-F]", addr):
        domain, rest = addr.split(':', 1)
        return domain.lower(), rest
    if re.fullmatch(r"[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-9a-fA-F]", addr):
        return '0000', addr
    return '0000', addr


def run_lspci_vv(dev):
    # Return decoded textual info only (-vv)
    p = subprocess.Popen(["lspci", "-D", "-vv", "-s", dev], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    out, _ = p.communicate()
    return out.decode()


def run_lspci_raw(dev):
    # Return raw hex dump only (-xxxx)
    p = subprocess.Popen(["lspci", "-s", dev, "-xxxx"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    out, _ = p.communicate()
    return out.decode()

def parse_lspci_raw_to_bytes(raw_txt):
    """Parse an lspci hex dump into a bytearray indexed by config offset."""
    config = bytearray()

    for line in raw_txt.splitlines():
        match = re.match(
            r"^\s*([0-9a-fA-F]{1,3}):\s*((?:[0-9a-fA-F]{2}(?:\s+|$))+)\s*$",
            line,
        )
        if not match:
            continue

        offset = int(match.group(1), 16)
        data = bytes.fromhex(match.group(2))

        if offset != len(config):
            raise ValueError(
                f"Unexpected PCI config offset 0x{offset:x}, "
                f"expected 0x{len(config):x}"
            )

        config.extend(data)

    return config if config else None

def find_l1ss_offset_from_raw(raw_txt: str):
    """Find L1SS by walking the PCI Express extended capability list."""
    config = parse_lspci_raw_to_bytes(raw_txt)
    if config is None:
        raise ValueError("No PCI config data found")
    if len(config) < 256:
        raise ValueError("Incomplete PCI config dump")
    if len(config) < PCI_EXT_CAP_START + 4:
        raise ValueError("No extended PCI config data")

    offset = PCI_EXT_CAP_START
    visited = set()

    while offset:  # 0 marks the end of the extended capability list.
        if (
            offset < PCI_EXT_CAP_START
            or offset > PCI_CONFIG_SPACE_SIZE - 4
            or offset % 4  # not a multiple of 4
        ):
            raise ValueError(f"Invalid extended capability pointer: 0x{offset:x}")
        if offset in visited:
            raise ValueError(f"Extended capability list loops at 0x{offset:x}")
        if offset + 4 > len(config):
            raise ValueError(
                f"Capability offset 0x{offset:x} is past the end of the config dump (0x{len(config)} bytes)"
            )
        visited.add(offset)

        header = int.from_bytes(config[offset:offset + 4], "little")
        if header & 0xFFFF == PCI_EXT_CAP_ID_L1SS:
            return offset

        # Bits 31:20 of the capability header point to the next 4-byte-aligned header;
        offset = (header >> 20) & 0xFFF

    return None


def read_regs_from_raw(raw_txt, base):
    """Return a dictionary from reg name to int value from raw dump for given capability base."""
    ba = parse_lspci_raw_to_bytes(raw_txt)
    if not ba:
        return None
    cap_off = base + 0x04
    ctl1_off = base + 0x08
    ctl2_off = base + 0x0c
    if len(ba) < ctl2_off + 4:
        return None
    cap = int.from_bytes(ba[cap_off:cap_off+4], 'little')
    ctl1 = int.from_bytes(ba[ctl1_off:ctl1_off+4], 'little')
    ctl2 = int.from_bytes(ba[ctl2_off:ctl2_off+4], 'little')
    return {'L1SUBCAP': cap, 'L1SUBCTL1': ctl1, 'L1SUBCTL2': ctl2}



def setpci_read(dev, offset, size='L'):
    # size: B W L
    out = subprocess.check_output(["setpci", "-s", dev, f"{hex(offset)}.{size}"]).decode().strip()
    if out.startswith('0x'):
        out = out[2:]
    return int(out, 16)


def setpci_write(dev, offset, size, value):
    subprocess.check_call(["setpci", "-s", dev, f"{hex(offset)}.{size}={hex(value)}"])

def parse_l1subcap(reg_val):
    return {
        'raw': reg_val,
        'pci_pm_l1_2': bool(reg_val & (1 << 0)),
        'pci_pm_l1_1': bool(reg_val & (1 << 1)),
        'aspm_l1_2': bool(reg_val & (1 << 2)),
        'aspm_l1_1': bool(reg_val & (1 << 3)),
        'l1_pm_substates': bool(reg_val & (1 << 4)),
    }


def parse_l1subctl1(reg_val):
    return {
        'raw': reg_val,
        'pci_pm_l1_2': bool(reg_val & (1 << 0)),
        'pci_pm_l1_1': bool(reg_val & (1 << 1)),
        'aspm_l1_2': bool(reg_val & (1 << 2)),
        'aspm_l1_1': bool(reg_val & (1 << 3)),
    }

def parse_l1subctl2(reg_val):
    return {
        "raw": reg_val,
        # T_POWER_ON_VALUE is in bits 7:3; bits 2:0 hold the scale and reserved bit.
        "t_power_on_value": (reg_val >> 3) & 0x1f,
        # T_POWER_ON_SCALE is in bits 1:0.
        "t_power_on_scale": reg_val & 0x3,
    }

def decode_t_power_on(value, scale):
    scale_us = { 0: 2, 1: 10, 2: 100 }
    if scale not in scale_us:
        return None
    return value * scale_us[scale]

def pretty_print_l1subcap(cap_val, offset, indent='    '):
    cap_info = parse_l1subcap(cap_val)
    print(f"{indent}[0x{offset:x}] L1SUBCAP=0x{cap_val:08x}")
    for key, name in CAP_AND_CTL_COMMON_NAMES.items():
        if cap_info[key]:
            print(f"{indent}  {name}: Supported")
    if cap_info['l1_pm_substates']:
        print(f"{indent}  L1SS: Supported")

def pretty_print_l1subctl1(ctl1_val, offset, cap_val=None, indent='    '):
    ctl1_info = parse_l1subctl1(ctl1_val)
    cap_info = parse_l1subcap(cap_val) if cap_val is not None else None
    print(f"{indent}[0x{offset:x}] L1SUBCTL1=0x{ctl1_val:08x}")
    for key in CAP_AND_CTL_COMMON_NAMES.keys():
        state = CAP_AND_CTL_STATE_DESCS[(cap_info and cap_info[key], ctl1_info[key])]
        name = CAP_AND_CTL_COMMON_NAMES[key]
        if state:
            print(f"{indent}  {name}: {state}")

def pretty_print_l1subctl2(ctl2_val, offset, indent='    '):
    ctl2_info = parse_l1subctl2(ctl2_val)
    print(f"{indent}[0x{offset:x}] L1SUBCTL2=0x{ctl2_info['raw']:08x}")
    power_val = ctl2_info['t_power_on_value']
    power_scale = ctl2_info['t_power_on_scale']
    power_time = decode_t_power_on(power_val, power_scale) or '(unknown)'
    print(f"{indent}  Power On Value: {power_val}")
    print(f"{indent}  Power On Scale: {power_scale}")
    print(f"{indent}  => Power On Time: {power_time} us")

def pretty_print_l1ss_lspci(lspci_text, title='L1SS info from lspci -vv', indent='  '):
    # Print textual lines from lspci about the L1Sub fields if present
    print(f'{indent}{title}:')
    lines = lspci_text.splitlines()
    for line in lines:
        if 'L1Sub' in line or 'L1 PM Substates' in line:
            print(f"{indent}  > {line.strip()}")

def read_regs_from_setpci(dev, offset):
    """Read L1SUBCAP, L1SUBCTL1, and L1SUBCTL2 registers using setpci."""
    cap_off = offset + 0x04
    ctl1_off = offset + 0x08
    ctl2_off = offset + 0x0c
    cap = setpci_read(dev, cap_off, 'L')
    ctl1 = setpci_read(dev, ctl1_off, 'L')
    ctl2 = setpci_read(dev, ctl2_off, 'L')
    return {'L1SUBCAP': cap, 'L1SUBCTL1': ctl1, 'L1SUBCTL2': ctl2}

def pretty_print_l1ss_raw(offset, regs, indent='  '):
    """Print L1SUB registers nicely formatted."""
    print(f"{indent}L1SS capability (0x{PCI_EXT_CAP_ID_L1SS:04x}) at 0x{offset:x}:")
    cap_off = offset + 0x04
    ctl1_off = offset + 0x08
    ctl2_off = offset + 0x0c

    if regs:
        cap_val = regs['L1SUBCAP']
        ctl1_val = regs['L1SUBCTL1']
        ctl2_val = regs['L1SUBCTL2']
        pretty_print_l1subcap(cap_val, cap_off)
        pretty_print_l1subctl1(ctl1_val, ctl1_off, cap_val)
        pretty_print_l1subctl2(ctl2_val, ctl2_off)
    else:
        print(f"  L1SUBCAP  @ 0x{cap_off:x}: (unknown)")
        print(f"  L1SUBCTL1 @ 0x{ctl1_off:x}: (unknown)")
        print(f"  L1SUBCTL2 @ 0x{ctl2_off:x}: (unknown)")


def print_l1ss_status(offset, regs):
    cap_info = parse_l1subcap(regs['L1SUBCAP'])
    ctl_info = parse_l1subctl1(regs['L1SUBCTL1'])
    print(f"  L1SS: capability at 0x{offset:x}")
    for key, name in CAP_AND_CTL_COMMON_NAMES.items():
        state = CAP_AND_CTL_STATE_DESCS[(cap_info[key], ctl_info[key])]
        print(f"    {name}: {state or 'Not supported'}")


def backup_register(dev, ctl_off):
    orig = setpci_read(dev, ctl_off, 'L')
    backup = os.path.join(os.getcwd(), f'l1ss-backup-{dev.replace(":","_")}-0x{ctl_off:x}.orig')
    if os.path.exists(backup):
        print(f"Backup file already exists: {backup}")
        print(f"  Original value in backup: {open(backup).read().strip()}")
        print(f"  Current register value: 0x{orig:08x}")
    else:
        with open(backup, 'w') as f:
            f.write(hex(orig) + '\n')
        print(f'Backup written to: {backup}')
    return orig


def compute_new_value(orig, mask, val):
    return (orig & (~mask & 0xffffffff)) | (val & mask)


def perform_write_and_verify(dev, ctl_off, new):
    setpci_write(dev, ctl_off, 'L', new)
    rb = setpci_read(dev, ctl_off, 'L')
    return rb == new, rb


def restore_register(dev, ctl_off, orig):
    setpci_write(dev, ctl_off, 'L', orig)
    return setpci_read(dev, ctl_off, 'L')


def default_l1ss_write_for_level(level):
    """Return the canonical low-nibble mask/value for a requested L1SS level.

    For L1SubCtl1, the control bits are defined as:
      bit 0 = PCI-PM_L1.2
      bit 1 = PCI-PM_L1.1
      bit 2 = ASPM_L1.2
      bit 3 = ASPM_L1.1
    """
    return 0x0F, POLICIES[level]


def list_device_addresses():
    """Return every PCI device address reported by lspci -D."""
    try:
        result = subprocess.run(["lspci", "-D"], check=True, capture_output=True, text=True)
    except FileNotFoundError:
        print("lspci was not found", file=sys.stderr)
        return None
    except subprocess.CalledProcessError as error:
        message = error.stderr.strip() or f"exited with status {error.returncode}"
        print(f"lspci failed: {message}", file=sys.stderr)
        return None

    addresses = []
    for line in result.stdout.splitlines():
        match = re.match(r"^\s*(\S+)\s+", line)
        if match:
            addresses.append(match.group(1))
    return addresses


def inspect_device(busid, decoded_txt, raw_txt, verbose=False, offline_mode=False, continue_on_error=False):
    """Inspect one device and print the same header/status details used for listing."""

    has_cap_list = None
    has_pcie_cap = False
    access_denied = None

    device_line = busid
    for line in decoded_txt.splitlines():
        stripped = line.strip()
        if not line.startswith(("\t", " ")):
            if re.match(r"^[0-9a-fA-F]{4}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-9a-fA-F]\b", stripped):
                device_line = stripped

        line = stripped

        if line.startswith("Status:"):
            if re.search(r"\bCap\+", line):
                has_cap_list = True
            elif re.search(r"\bCap-", line):
                has_cap_list = False

        elif line == "Capabilities: <access denied>":
            access_denied = line

        elif re.match(r"Capabilities: \[[0-9a-fA-F]+\] Express\b", line):
            has_pcie_cap = True
    print(device_line)

    no_hex = None
    if raw_txt:
        for line in raw_txt.splitlines():
            if line.strip().startswith("WARNING: Cannot show hex-dump"):
                no_hex = line.strip().removeprefix("WARNING: ")
                break


    offset = None
    raw_parse_error = None
    try:
        offset = find_l1ss_offset_from_raw(raw_txt)
    except ValueError as e:
        raw_parse_error = f'{e}'

    early_exit_message = ''
    if offset is None:
        if raw_parse_error is None:  # offset is also None
            # Extended capability search completed without finding L1SS
            message = "L1SS: Not supported"
        elif no_hex:
            message = f"L1SS: Unknown -- lspci: {no_hex}"
            # If lspci couldn't read one device in this manner, it won't be able to read any others either.
            early_exit_message = "Stopping device enumeration."
        elif not has_cap_list:
            message = "L1SS: Not applicable (no PCI capabilities)"
        elif access_denied:
            message = f"L1SS: Unknown -- lspci: {access_denied}"
        elif has_cap_list and not has_pcie_cap:
            message = "L1SS: Not applicable (no PCIe capability)"
        else:
            message = f"L1SS: Unknown -- {raw_parse_error}"

        if early_exit_message and continue_on_error:
            print(f'  {message}')
            print(early_exit_message)
            sys.exit(2)
        elif continue_on_error:
            print(f'  {message}')
            return None
        else:
            print(message)
            sys.exit(2)

    if offline_mode:
        regs = read_regs_from_raw(raw_txt, offset)
    else:
        regs = read_regs_from_setpci(busid, offset)
    if regs is None:
        message = f'Could not read L1SS registers for {busid} at 0x{offset:x}.'
        if continue_on_error:
            print(f'  {message}')
            return None
        print(message)
        sys.exit(2)

    print_l1ss_status(offset, regs)

    if verbose:
        print()
        pretty_print_l1ss_lspci(decoded_txt)
        print()
        pretty_print_l1ss_raw(offset, regs=regs)

    return offset, regs



def main():
    parser = argparse.ArgumentParser(description='L1 PM Substates tool')
    parser.add_argument('-d', '--device', help="PCI device (eg 0000:01:00.0 or 01:00.0)")
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument('--write', action='store_true', help='Set the discovered L1SS control register')
    actions.add_argument('--trial', action='store_true', help='Temporarily set L1SS bits then restore after --wait seconds')
    actions.add_argument('--restore', help='Restore L1SS control bits from a backup file')
    parser.add_argument('--force', action='store_true', help='Actually perform a write, trial, or restore')
    parser.add_argument('--wait', type=int, default=5, help='Seconds to wait in --trial mode before restoring (default 5)')
    parser.add_argument('--level', choices=list(POLICIES), help='Which L1 substate(s) to enable up through')
    parser.add_argument('-v', '--verbose', action='store_true', help='Verbose output (show lspci output used)')
    parser.add_argument('--lspci-file', help='Use a saved lspci -vv output file instead of running lspci')
    parser.add_argument('--lspci-raw-file', help='Use a saved lspci -xxxx raw output file instead of running lspci -xxxx')
    args = parser.parse_args()

    has_action = args.write or args.trial or args.restore
    if not args.device:
        if has_action or args.force or args.level or args.lspci_file or args.lspci_raw_file:
            parser.error('--device is required for any action')
        addresses = list_device_addresses()
        if addresses is None:
            sys.exit(1)
        if not addresses:
            print("No PCI devices found.")
            return

        for index, address in enumerate(addresses):
            if index:
                print()
            domain, devaddr = parse_pci_address(address)
            busid = f"{domain}:{devaddr}"
            decoded_txt = run_lspci_vv(busid)
            raw_txt = run_lspci_raw(busid)
            inspect_device(busid, decoded_txt, raw_txt, args.verbose, continue_on_error=True)
        return

    if (args.write or args.trial) and not args.level:
        parser.error('--write and --trial require --level')
    if args.level and not (args.write or args.trial):
        parser.error('--level requires --write or --trial')
    if args.force and not (args.write or args.trial or args.restore):
        parser.error('--force requires --write, --trial, or --restore')
    if args.wait < 0:
        parser.error('--wait must not be negative')

    domain, devaddr = parse_pci_address(args.device)
    busid = f"{domain}:{devaddr}"

    # Allow using saved lspci outputs for reproducible debugging/testing
    offline_mode = False
    decoded_txt = ''
    raw_txt = None
    if args.lspci_file:
        offline_mode = True
        try:
            with open(args.lspci_file, 'r', encoding='utf-8') as f:
                decoded_txt = f.read()
        except OSError as e:
            print(f'Failed to read lspci file: {e}')
            sys.exit(2)
    if args.lspci_raw_file:
        offline_mode = True
        if not args.lspci_file:
            print('If specifying --lspci-raw-file, you must also specify --lspci-file.')
            sys.exit(1)
        try:
            with open(args.lspci_raw_file, 'r', encoding='utf-8') as f:
                raw_txt = f.read()
        except OSError as e:
            print(f'Failed to read lspci raw file: {e}')
            sys.exit(2)
    if not offline_mode:
        decoded_txt = run_lspci_vv(busid)
        raw_txt = run_lspci_raw(busid)

    if offline_mode:
        print('OFFLINE MODE: using saved lspci output; write/trial/restore disabled')

    inspected = inspect_device(
        busid,
        decoded_txt,
        raw_txt,
        args.verbose,
        offline_mode=offline_mode,
    )
    if inspected is None:
        return

    offset, regs = inspected
    ctl1_off = offset + 0x08
    ctl1_val_orig = regs['L1SUBCTL1']

    if args.restore:
        if offline_mode:
            print('Offline mode: cannot restore from backup file. Run on the target machine instead.')
            return
        backup_file = args.restore
        if not os.path.exists(backup_file):
            print(f"Backup file not found: {backup_file}")
            sys.exit(1)
        # read original value from backup
        try:
            with open(backup_file, 'r', encoding='utf-8') as f:
                first = f.readline().strip()
        except OSError as e:
            print(f"Failed to read backup file: {e}")
            sys.exit(2)
        if not first:
            print(f"Backup file {backup_file} is empty")
            sys.exit(1)
        try:
            orig = int(first, 16)
        except ValueError:
            print(f"Cannot parse hex value from backup file: {first}")
            sys.exit(1)
        if not 0 <= orig <= 0xFFFFFFFF:
            print("Backup value is outside the 32-bit register range")
            sys.exit(1)
        write_mask = regs['L1SUBCAP'] & 0x0F
        new_ctl1_val = compute_new_value(ctl1_val_orig, write_mask, orig)
        print(f"Restore L1SS control bits on {busid} from {backup_file}")
        print(f"Planned L1SUBCTL1: 0x{new_ctl1_val:08x} (mask 0x{write_mask:08x})")
        if not args.force:
            print('Dry-run: use --force to actually perform the restore')
            return
        ok, written_val = perform_write_and_verify(busid, ctl1_off, new_ctl1_val)
        if not ok:
            print(f'Write mismatch (read 0x{written_val:08x})')
            sys.exit(1)
        print(f'Restore verified: 0x{written_val:08x}')
        print_l1ss_status(offset, read_regs_from_setpci(busid, offset))
        return

    if args.trial or args.write:
        if offline_mode:
            print('Offline mode: cannot perform write or trial when using --lspci-file. Run on the target machine instead.')
            return
        orig = backup_register(busid, ctl1_off)
        mask, val = default_l1ss_write_for_level(args.level)
        mask &= regs['L1SUBCAP'] & 0x0F
        val &= mask
        new_ctl1_val = compute_new_value(orig, mask, val)
        print(f'Original L1SUBCTL1 @ 0x{ctl1_off:x}: 0x{orig:08x}')
        print(f'Planned new value: 0x{new_ctl1_val:08x} (mask 0x{mask:x}, value 0x{val:x})')
        pretty_print_l1subctl1(new_ctl1_val, ctl1_off, cap_val=regs['L1SUBCAP'])

        action_desc = 'trial write' if args.trial else 'write'
        if not args.force:
            print(f'Dry-run: use --force to actually perform the {action_desc}')
            return

        print(f'Performing {action_desc}...')
        ok, written_val = perform_write_and_verify(busid, ctl1_off, new_ctl1_val)

        if not ok:
            print(f'Write mismatch (read 0x{written_val:08x}), restoring original...')
            restore_register(busid, ctl1_off, orig)
            print('Restored.')
            pretty_print_l1ss_lspci(run_lspci_vv(busid), 'after restore')
            return

        print(f'Write verified: 0x{written_val:08x}')
        print_l1ss_status(offset, read_regs_from_setpci(busid, offset))

        # For trial mode, wait then restore the original value regardless of success
        if args.trial:
            try:
                print(f'Waiting {args.wait} seconds before restoring...')
                time.sleep(args.wait)
            except Exception as e:
                print(f'Error during trial wait: {e}')
            finally:
                print('Restoring original value...')
                restored_val = restore_register(busid, ctl1_off, orig)
                print(f'Readback after restore: 0x{restored_val:08x}')
                print_l1ss_status(offset, read_regs_from_setpci(busid, offset))

if __name__ == '__main__':
    main()
