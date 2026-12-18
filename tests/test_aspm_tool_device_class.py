import importlib.util
import sys
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path


MODULE_SPEC = importlib.util.spec_from_file_location(
    "aspm_tool",
    Path(__file__).parents[1] / "aspm-tool.py",
)
if MODULE_SPEC is None or MODULE_SPEC.loader is None:
    raise RuntimeError("Could not load aspm-tool.py")
aspm_tool = importlib.util.module_from_spec(MODULE_SPEC)
sys.modules[MODULE_SPEC.name] = aspm_tool
MODULE_SPEC.loader.exec_module(aspm_tool)


class DeviceTests(unittest.TestCase):
    def test_device_is_frozen_and_parser_constructs_normalized_values(self):
        device = aspm_tool.create_device_from_lspci(
            '0000:03:00.0 "Ethernet controller [0200]" '
            '"MockVendor [ABCD]" "Mock device [EF01]"',
            "LnkCap: Speed 16GT/s, ASPM L0s L1, Exit Latency\n"
            "LnkCtl: ASPM L1 Enabled;",
            "0000:00:01.0/01:00.0",
        )

        self.assertEqual(device.class_id, "0200")
        self.assertEqual(device.vendor_id, "abcd")
        self.assertEqual(device.device_id, "ef01")
        self.assertTrue(device.has_lnkcap)
        self.assertEqual(device.cap, aspm_tool.ASPM.L0s_AND_L1)
        self.assertEqual(device.mode, aspm_tool.ASPM.L1)
        self.assertEqual(device.path, "0000:00:01.0/01:00.0")
        with self.assertRaises(FrozenInstanceError):
            device.path = "0000:03:00.0"

    def test_device_rejects_nonlowercase_ids(self):
        with self.assertRaisesRegex(ValueError, "vendor_id must be lowercase"):
            aspm_tool.Device(
                domain="0000",
                address="03:00.0",
                path="0000:03:00.0",
                name="Mock device",
                vendor_id="ABCD",
            )

    def test_capability_parser_tolerates_missing_aspm_fields(self):
        self.assertEqual(
            aspm_tool.parse_capability("LnkCap: Speed 16GT/s, Width x8"),
            (True, aspm_tool.ASPM.ASPM_DISABLED, aspm_tool.ASPM.ASPM_DISABLED),
        )

    def test_capability_parser_supports_disabled_aspm(self):
        self.assertEqual(
            aspm_tool.parse_capability(
                "LnkCap: Speed 16GT/s, Width x8, ASPM Disabled\n"
                "LnkCtl: ASPM Disabled; RCB 64 bytes"
            ),
            (True, aspm_tool.ASPM.ASPM_DISABLED, aspm_tool.ASPM.ASPM_DISABLED),
        )


if __name__ == "__main__":
    unittest.main()
