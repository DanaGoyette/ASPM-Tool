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
        with self.assertRaisesRegex(ValueError, "raw PCI config dump is required"):
            l1ss_tool.find_l1ss_offset_from_raw(None)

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
                "  L1 PM Substates @ 0x200",
                "    PCI-PM L1.2: Disabled",
                "    PCI-PM L1.1: Enabled",
                "    ASPM L1.2: Disabled",
                "    ASPM L1.1: Enabled",
            ],
        )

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
        self.assertIn("No L1 PM Substates extended capability", output.getvalue())


if __name__ == "__main__":
    unittest.main()
