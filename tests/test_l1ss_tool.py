import importlib.util
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch


MODULE_SPEC = importlib.util.spec_from_file_location(
    "l1ss_tool",
    Path(__file__).parents[1] / "l1ss-tool.py",
)
if MODULE_SPEC is None or MODULE_SPEC.loader is None:
    raise RuntimeError("Could not load l1ss-tool.py")
l1ss_tool = importlib.util.module_from_spec(MODULE_SPEC)
sys.modules[MODULE_SPEC.name] = l1ss_tool
MODULE_SPEC.loader.exec_module(l1ss_tool)


def raw_dump(config):
    lines = []
    for offset in range(0, len(config), 16):
        values = " ".join(f"{value:02x}" for value in config[offset:offset + 16])
        lines.append(f"{offset:03x}: {values}")
    return "\n".join(lines)


def device_capability_dump():
    config = bytearray(0x210)
    capabilities = [
        (0x100, 0x0001, 0x148),
        (0x148, 0x000E, 0x158),
        (0x158, 0x0019, 0x178),
        (0x178, 0x0026, 0x19C),
        (0x19C, 0x0027, 0x1F4),
        (0x1F4, 0x0018, 0x1FC),
        (0x1FC, 0x001E, 0),
    ]
    for offset, capability_id, next_offset in capabilities:
        header = capability_id | (1 << 16) | (next_offset << 20)
        config[offset:offset + 4] = header.to_bytes(4, "little")
    return raw_dump(config)


class L1SSToolTests(unittest.TestCase):
    def test_finds_l1ss_by_walking_extended_capabilities(self):
        self.assertEqual(
            l1ss_tool.find_l1ss_offset_from_raw(
                device_capability_dump()
            ),
            0x1FC,
        )

    def test_returns_none_when_extended_list_has_no_l1ss(self):
        config = bytearray(0x200)
        config[0x100:0x104] = (0x00010001).to_bytes(4, "little")

        self.assertIsNone(
            l1ss_tool.find_l1ss_offset_from_raw(raw_dump(config))
        )

    def test_rejects_a_cyclic_extended_capability_list(self):
        config = bytearray(0x200)
        config[0x100:0x104] = (0x10010001).to_bytes(4, "little")

        with self.assertRaisesRegex(ValueError, "loops"):
            l1ss_tool.find_l1ss_offset_from_raw(raw_dump(config))

    def test_requires_raw_config_space_for_capability_traversal(self):
        with self.assertRaisesRegex(ValueError, "No PCI config data found"):
            l1ss_tool.find_l1ss_offset_from_raw("")

    def test_status_includes_full_device_address(self):
        output = StringIO()
        regs = {
            "L1SUBCAP": 0x1F,
            "L1SUBCTL1": 0x0A,
            "L1SUBCTL2": 0,
        }

        with redirect_stdout(output):
            l1ss_tool.print_l1ss_status(0x200, regs)

        self.assertEqual(
            output.getvalue().splitlines(),
            [
                "  L1SS: capability at 0x200",
                "    ASPM L1.1: Enabled",
                "    ASPM L1.2: Disabled",
                "    PCI-PM L1.1: Enabled",
                "    PCI-PM L1.2: Disabled",
            ],
        )

    def test_decodes_power_on_time_from_l1subctl2_fields(self):
        ctl2_info = l1ss_tool.parse_l1subctl2(0x000000A8)

        self.assertEqual(ctl2_info["t_power_on_value"], 21)
        self.assertEqual(ctl2_info["t_power_on_scale"], 0)
        self.assertEqual(
            l1ss_tool.decode_t_power_on(
                ctl2_info["t_power_on_value"],
                ctl2_info["t_power_on_scale"],
            ),
            42,
        )

    def test_prints_lspci_matching_power_on_time(self):
        output = StringIO()

        with redirect_stdout(output):
            l1ss_tool.pretty_print_l1subctl2(0x000000A8, 0x208)

        self.assertIn("Power On Value: 21", output.getvalue())
        self.assertIn("Power On Scale: 0", output.getvalue())
        self.assertIn("=> Power On Time: 42 us", output.getvalue())

    def test_cli_rejects_manual_register_offsets(self):
        error = StringIO()
        with patch.object(
            sys,
            "argv",
            ["l1ss-tool.py", "-d", "0000:00:06.0", "--offset", "0x200"],
        ), redirect_stderr(error):
            with self.assertRaises(SystemExit) as exit_info:
                l1ss_tool.main()

        self.assertEqual(exit_info.exception.code, 2)
        self.assertIn("unrecognized arguments: --offset", error.getvalue())

    def test_device_address_is_printed_when_l1ss_is_absent(self):
        output = StringIO()
        device_header = (
            "0000:00:06.0 PCI bridge [0604]: Intel Corporation Mock PCIe Root Port"
        )
        with patch.object(sys, "argv", ["l1ss-tool.py", "-d", "0000:00:06.0"]):
            with patch.object(
                l1ss_tool,
                "run_lspci_vv",
                return_value=f"\n{device_header}\n\tLnkCap: ASPM L1",
            ):
                with patch.object(
                    l1ss_tool,
                    "run_lspci_raw",
                    return_value=raw_dump(bytearray(0x200)),
                ):
                    with redirect_stdout(output):
                        with self.assertRaises(SystemExit) as exit_info:
                            l1ss_tool.main()

        self.assertEqual(exit_info.exception.code, 1)
        self.assertIn(device_header, output.getvalue())
        self.assertNotIn(f"Device: {device_header}", output.getvalue())
        self.assertIn("L1SS: Not supported", output.getvalue())

    def test_reports_windows_lspci_hex_dump_failure(self):
        output = StringIO()
        device_header = (
            "0000:7b:00.0 USB controller: Advanced Micro Devices, Inc. "
            "[AMD] Raphael/Granite Ridge USB 2.0 xHCI (prog-if 00 [UHCI])"
        )
        decoded = f"{device_header}\n"
        raw = (
            "7b:00.0 USB controller [0c03]: Advanced Micro Devices, Inc. "
            "[AMD] Raphael/Granite Ridge USB 2.0 xHCI [1022:15b8]\n"
            "WARNING: Cannot show hex-dump of the config space"
        )

        with redirect_stdout(output):
            with self.assertRaises(SystemExit) as exit_info:
                l1ss_tool.inspect_device("0000:7b:00.0", decoded, raw)

        self.assertEqual(exit_info.exception.code, 1)
        self.assertEqual(
            output.getvalue().splitlines(),
            [
                device_header,
                "L1SS: Unknown -- lspci: Cannot show hex-dump of the config space",
            ],
        )

    def test_reports_linux_lspci_access_denied_failure(self):
        output = StringIO()
        device_header = (
            "0000:6e:00.0 Non-Volatile memory controller: "
            "INNOGRIT Corporation NVMe SSD Controller IG5236 [RainierPC]"
        )
        decoded = (
            f"{device_header}\n"
            "Status: Cap+ 66MHz- UDF- FastB2B- ParErr- DEVSEL=fast\n"
            "Capabilities: <access denied>"
        )

        with redirect_stdout(output):
            with self.assertRaises(SystemExit) as exit_info:
                l1ss_tool.inspect_device("0000:6e:00.0", decoded, "")

        self.assertEqual(exit_info.exception.code, 1)
        self.assertEqual(
            output.getvalue().splitlines(),
            [
                device_header,
                "L1SS: Unknown -- lspci: Capabilities: <access denied>",
            ],
        )

    def test_no_args_lists_all_devices_with_single_device_output(self):
        output = StringIO()
        addresses = ["0000:00:06.0", "0000:01:00.0"]
        headers = {
            "0000:00:06.0": "0000:00:06.0 PCI bridge [0604]: Root Port",
            "0000:01:00.0": "0000:01:00.0 Ethernet controller [0200]: NIC",
        }

        with patch.object(sys, "argv", ["l1ss-tool.py"]):
            with patch.object(
                l1ss_tool,
                "list_device_addresses",
                return_value=addresses,
            ):
                with patch.object(
                    l1ss_tool,
                    "run_lspci_vv",
                    side_effect=lambda address: f"\n{headers[address]}\n",
                ):
                    with patch.object(
                        l1ss_tool,
                        "run_lspci_raw",
                        side_effect=lambda address: raw_dump(bytearray(0x200)),
                    ):
                        with patch.object(
                            l1ss_tool,
                            "inspect_device",
                            return_value=None,
                        ) as inspect:
                            with redirect_stdout(output):
                                l1ss_tool.main()

        self.assertEqual(inspect.call_count, 2)
        inspected_addresses = [call.args[0] for call in inspect.call_args_list]
        self.assertEqual(inspected_addresses, addresses)

    def test_verbose_no_args_passes_verbose_to_all_device_inspection(self):
        output = StringIO()
        with patch.object(sys, "argv", ["l1ss-tool.py", "-v"]):
            with patch.object(
                l1ss_tool,
                "list_device_addresses",
                return_value=["0000:00:06.0"],
            ):
                with patch.object(
                    l1ss_tool,
                    "run_lspci_vv",
                    return_value="0000:00:06.0 PCI bridge",
                ):
                    with patch.object(
                        l1ss_tool,
                        "run_lspci_raw",
                        return_value=raw_dump(bytearray(0x200)),
                    ):
                        with patch.object(
                            l1ss_tool,
                            "inspect_device",
                            return_value=None,
                        ) as inspect:
                            with redirect_stdout(output):
                                l1ss_tool.main()

        self.assertTrue(inspect.call_args.args[3])

    def test_every_command_requires_a_device(self):
        error = StringIO()
        with patch.object(
            sys,
            "argv",
            ["l1ss-tool.py", "--write", "--level", "l1.1"],
        ), redirect_stderr(error):
            with self.assertRaises(SystemExit) as exit_info:
                l1ss_tool.main()

        self.assertEqual(exit_info.exception.code, 2)
        self.assertIn("--device is required for any action", error.getvalue())

    def test_raw_file_requires_decoded_lspci_file(self):
        error = StringIO()
        with patch.object(
            sys,
            "argv",
            ["l1ss-tool.py", "-d", "0000:00:06.0", "--lspci-raw-file", "raw.txt"],
        ), redirect_stderr(error):
            with self.assertRaises(SystemExit) as exit_info:
                l1ss_tool.main()

        self.assertEqual(exit_info.exception.code, 2)
        self.assertIn("--lspci-file", error.getvalue())

    def test_lspci_file_read_failure_is_runtime_error(self):
        output = StringIO()
        with patch.object(
            sys,
            "argv",
            ["l1ss-tool.py", "-d", "0000:00:06.0", "--lspci-file", "missing.txt"],
        ), patch("builtins.open", side_effect=OSError("read failed")):
            with redirect_stdout(output):
                with self.assertRaises(SystemExit) as exit_info:
                    l1ss_tool.main()

        self.assertEqual(exit_info.exception.code, 1)
        self.assertIn("Failed to read lspci file", output.getvalue())


if __name__ == "__main__":
    unittest.main()
