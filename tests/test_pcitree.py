import unittest
from unittest.mock import patch

from pcitree import main, parse_lspci_output, render_tree


SAMPLE = """\
0000:00:01.0 PCI bridge [0604]: Vendor [1234:0001] (prog-if 00 [Normal decode])
\tCapabilities: [40] Express
\t\tLnkCap: Speed 16GT/s, Width x8, ASPM L0s L1, Exit Latency L1 <2us
\t\tLnkCtl: ASPM L1 Enabled; RCB 64 bytes
\t\tLnkSta: Speed 5GT/s (downgraded), Width x4
        Kernel driver in use: pcieport
0000:00:01.0/01:00.0 Network controller [0280]: Vendor [1234:0002]
0000:00:02.0 Ethernet controller [0200]: Vendor [1234:0003]
        IOMMU group: 12
        Kernel driver in use: xhci-pci-prom21
0001:00:02.0 Host bridge [0600]: Other vendor [5678:0001]
        IOMMU group: Access denied
        Kernel driver in use: <access denied>
"""

DETAILS_SAMPLE = """\
0000:00:03.0 Ethernet controller [0200]: Vendor [1234:0004]
        LnkCap: Speed 16GT/s, Width x8, ASPM L0s L1
        LnkCtl: ASPM L1 Enabled
        LnkSta: Speed 16GT/s, Width x8
        IOMMU group: 42
        Kernel driver in use: test-driver
"""


class PciTreeTests(unittest.TestCase):
    def test_multiple_domains_and_bus_paths(self):
        devices = parse_lspci_output(SAMPLE, include_link_info=False)
        output = render_tree(devices, verbosity=1)

        self.assertIn("[0000]", output)
        self.assertIn("[0001]", output)
        self.assertIn("├┬00:01.0 PCI bridge", output)
        self.assertIn("│└─01:00.0 Network controller", output)
        self.assertIn("└─00:02.0 Ethernet controller", output)
        self.assertIn("└─00:02.0 Host bridge", output)
        self.assertNotIn("prog-if", output)
        self.assertNotIn("0000:", output.split("[0000]", 1)[1])
        self.assertIn("IOMMU group: 12", output)
        self.assertNotIn("Access denied", output)
        self.assertIsNone(devices[-1].iommu_group)
        self.assertIn("Driver: xhci-pci-prom21", output)
        self.assertNotIn("Driver: pcieport", output)
        self.assertNotIn("access denied", output)
        self.assertEqual(devices[2].driver, "xhci-pci-prom21")
        self.assertIsNone(devices[3].driver)

    def test_link_details_are_optional_and_show_current_and_capability(self):
        devices = parse_lspci_output(SAMPLE, include_link_info=True)
        output = render_tree(devices, verbosity=2)

        self.assertIn("Link: Gen2 x4 < Cap: Gen4 x8", output)
        self.assertIn("ASPM: L0s-, L1+", output)
        self.assertRegex(output, r"(?m)^││ +Link: Gen2 x4")
        self.assertRegex(output, r"(?m)^││ +ASPM: L0s-, L1\+")
        without_link_info = render_tree(parse_lspci_output(SAMPLE, False))
        self.assertNotIn("Link:", without_link_info)
        self.assertNotIn("ASPM:", without_link_info)

    def test_verbosity_controls_details_and_orders_them(self):
        devices = parse_lspci_output(DETAILS_SAMPLE, include_link_info=True)
        default_output = render_tree(devices)
        verbose_output = render_tree(devices, verbosity=1)
        very_verbose_output = render_tree(devices, verbosity=2)

        self.assertNotIn("IOMMU group: 42", default_output)
        self.assertNotIn("Link:", default_output)
        self.assertIn("Driver: test-driver", default_output)
        self.assertIn("IOMMU group: 42", verbose_output)
        self.assertNotIn("Link:", verbose_output)
        self.assertIn("Link:", very_verbose_output)
        self.assertIn("ASPM:", very_verbose_output)

        details = [
            line.strip()
            for line in very_verbose_output.splitlines()
            if line.strip().startswith(
                ("Driver:", "IOMMU group:", "Link:", "ASPM:")
            )
        ]
        self.assertEqual(
            details[-4:],
            [
                "Driver: test-driver",
                "IOMMU group: 42",
                "Link: Gen4 x8",
                "ASPM: L0s-, L1+",
            ],
        )

    def test_verbose_cli_option(self):
        with patch("pcitree.subprocess.run") as run:
            run.return_value.stdout = SAMPLE + DETAILS_SAMPLE
            with patch("builtins.print") as print_output:
                self.assertEqual(main(["--verbose", "-v"]), 0)

        output = print_output.call_args.args[0]
        self.assertIn("IOMMU group: 42", output)
        self.assertIn("Link: Gen4 x8", output)


if __name__ == "__main__":
    unittest.main()
