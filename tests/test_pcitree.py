import unittest
from contextlib import redirect_stderr
from io import StringIO
from unittest.mock import patch

from pcitree import main, parse_lspci_output, render_tree, select_tree


SAMPLE = """\
0000:00:01.0 PCI bridge [0604]: MockVendor MockPciBridge [1234:0001] (prog-if 00 [Normal decode])
\tCapabilities: [40] Express
\t\tLnkCap: Speed 16GT/s, Width x8, ASPM L0s L1, Exit Latency L1 <2us
\t\tLnkCtl: ASPM L1 Enabled; RCB 64 bytes
\t\tLnkSta: Speed 5GT/s (downgraded), Width x4
        Kernel driver in use: pcieport
0000:00:01.0/01:00.0 Network controller [0280]: MockVendor MockNet [1234:0002]
0000:00:02.0 Ethernet controller [0200]: MockVendor MockEth [1234:0003]
        IOMMU group: 12
        Kernel driver in use: xhci-pci-prom21
0001:00:02.0 Host bridge [0600]: MockVendor MockHostBridge [5678:0001]
        IOMMU group: Access denied
        Kernel driver in use: <access denied>
"""

DETAILS_SAMPLE = """\
0000:00:03.0 Ethernet controller [0200]: MockVendor MockEth [1234:0004]
        LnkCap: Speed 16GT/s, Width x8, ASPM L0s L1
        LnkCtl: ASPM L1 Enabled
        LnkSta: Speed 16GT/s, Width x8
        IOMMU group: 42
        Kernel driver in use: test-driver
"""


class PciTreeTests(unittest.TestCase):
    def test_blank_line_ends_device_body(self):
        devices = parse_lspci_output(
            """\
0000:00:01.0 Host bridge [0600]: MockVendor MockHostBridge [1234:0001]

        Bus: primary=00, secondary=01, subordinate=01, sec-latency=0
""",
            include_link_info=False,
        )

        self.assertEqual(len(devices), 1)
        self.assertFalse(devices[0].has_bus_info)

    def test_bus_info_shows_dangling_port(self):
        output = render_tree(
            parse_lspci_output(
                """\
0000:00:01.0 PCI bridge [0604]: MockVendor MockPciBridge [1234:0001]
0000:00:02.0 PCI bridge [0604]: MockVendor MockPciBridge [1234:0002]
        Bus: primary=00, secondary=01, subordinate=01, sec-latency=0
0000:00:03.0 CardBus bridge [0607]: MockVendor MockCardBusBridge [1234:0003]
        Bus: primary=00, secondary=02, subordinate=02, sec-latency=0
0000:00:04.0 Host bridge [0600]: MockVendor MockHostBridge [1234:0004]
0000:00:05.0 Ethernet controller [0200]: MockVendor MockEth [1234:0005]
""",
                include_link_info=False,
            )
        )

        self.assertEqual(
            output.splitlines(),
            [
                "[0000]",
                "├──00:01.0 PCI bridge [0604]: MockVendor MockPciBridge [1234:0001]",
                "│",
                "├─┬00:02.0 PCI bridge [0604]: MockVendor MockPciBridge [1234:0002]",
                "│",
                "├─┬00:03.0 CardBus bridge [0607]: MockVendor MockCardBusBridge [1234:0003]",
                "│",
                "├──00:04.0 Host bridge [0600]: MockVendor MockHostBridge [1234:0004]",
                "└──00:05.0 Ethernet controller [0200]: MockVendor MockEth [1234:0005]",
            ],
        )

    def test_tree_drawing_spacing_expands_at_each_level(self):
        devices = parse_lspci_output(
            """\
0000:00:01.0 PCI bridge [0604]: MockVendor MockPciBridge [1234:0001]
0000:00:01.0/01:00.0 PCI bridge [0604]: MockVendor MockPciBridge [1234:0002]
0000:00:01.0/01:00.0/02:00.0 PCI bridge [0604]: MockVendor MockPciBridge [1234:0003]
0000:00:01.0/01:00.0/02:00.0/03:00.0 PCI bridge [0604]: MockVendor MockPciBridge [1234:0004]
0000:00:01.0/01:00.0/02:00.0/03:00.0/04:00.0 Ethernet controller [0200]: MockVendor MockEth [1234:0005]
0000:00:02.0 Ethernet controller [0200]: MockVendor MockEth [1234:0006]
""",
            include_link_info=False,
        )

        self.assertEqual(
            render_tree(devices).splitlines(),
            [
                "[0000]",
                "├─┬00:01.0 PCI bridge [0604]: MockVendor MockPciBridge [1234:0001]",
                "│ └─┬01:00.0 PCI bridge [0604]: MockVendor MockPciBridge [1234:0002]",
                "│   └─┬02:00.0 PCI bridge [0604]: MockVendor MockPciBridge [1234:0003]",
                "│     └─┬03:00.0 PCI bridge [0604]: MockVendor MockPciBridge [1234:0004]",
                "│       └──04:00.0 Ethernet controller [0200]: MockVendor MockEth [1234:0005]",
                "│",
                "└──00:02.0 Ethernet controller [0200]: MockVendor MockEth [1234:0006]",
            ],
        )

    def test_multiple_domains_and_bus_paths(self):
        devices = parse_lspci_output(SAMPLE, include_link_info=False)
        output = render_tree(devices, verbosity=1)

        self.assertIn("[0000]", output)
        self.assertIn("[0001]", output)
        self.assertIn("├─┬00:01.0 PCI bridge", output)
        self.assertIn("│ └──01:00.0 Network controller", output)
        self.assertIn("└──00:02.0 Ethernet controller", output)
        self.assertIn("└──00:02.0 Host bridge", output)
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
        self.assertRegex(output, r"(?m)^│ │ +Link: Gen2 x4")
        self.assertRegex(output, r"(?m)^│ │ +ASPM: L0s-, L1\+")
        without_link_info = render_tree(parse_lspci_output(SAMPLE, False))
        self.assertNotIn("Link:", without_link_info)
        self.assertNotIn("ASPM:", without_link_info)

    def test_verbose_details_align_with_widened_branch_columns(self):
        devices = parse_lspci_output(
            """\
0000:00:01.0 PCI bridge [0604]: MockVendor MockPciBridge [1234:0001]
        LnkSta: Speed 8GT/s, Width x8
0000:00:01.0/01:00.0 PCI bridge [0604]: MockVendor MockPciBridge [1234:0002]
        LnkSta: Speed 5GT/s, Width x4
0000:00:01.0/01:00.0/02:00.0 Ethernet controller [0200]: MockVendor MockEth [1234:0003]
0000:00:03.0 Ethernet controller [0200]: MockVendor MockEth [1234:0004]
""",
            include_link_info=True,
        )

        output = render_tree(devices, verbosity=2)

        self.assertIn("│ │   Link: Gen3 x8", output)
        self.assertIn("│   │   Link: Gen2 x4", output)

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

    def test_very_verbose_non_root_warns_about_link_and_aspm_info(self):
        stderr = StringIO()
        with (
            patch("pcitree.os.geteuid", return_value=1000),
            patch("pcitree.subprocess.run") as run,
            redirect_stderr(stderr),
        ):
            run.return_value.stdout = SAMPLE
            self.assertEqual(main(["-vv"]), 0)

        self.assertIn("Link and ASPM info won't be available", stderr.getvalue())

    def test_upstream_selection_includes_parents_without_siblings(self):
        devices = parse_lspci_output(SAMPLE, include_link_info=False)
        selected = select_tree(devices, (None, "01:00.0"), upstream=True)
        output = render_tree(selected, omit_root_line_drawing=True)

        self.assertRegex(output, r"(?m)^00:01\.0 PCI bridge")
        self.assertRegex(output, r"(?m)^└──01:00\.0 Network controller")
        self.assertIn("00:01.0 PCI bridge", output)
        self.assertIn("01:00.0 Network controller", output)
        self.assertNotIn("00:02.0 Ethernet controller", output)

    def test_downstream_selection_includes_children_without_parents_or_siblings(self):
        devices = parse_lspci_output(SAMPLE, include_link_info=False)
        selected = select_tree(devices, (None, "00:01.0"), upstream=False)
        output = render_tree(selected, omit_root_line_drawing=True)

        self.assertRegex(output, r"(?m)^00:01\.0 PCI bridge")
        self.assertRegex(output, r"(?m)^└──01:00\.0 Network controller")
        self.assertIn("00:01.0 PCI bridge", output)
        self.assertIn("01:00.0 Network controller", output)
        self.assertNotIn("00:02.0 Ethernet controller", output)

        selected_endpoint = select_tree(
            devices, (None, "01:00.0"), upstream=False
        )
        endpoint_output = render_tree(
            selected_endpoint, omit_root_line_drawing=True
        )
        self.assertRegex(
            endpoint_output, r"(?m)^01:00\.0 Network controller"
        )
        self.assertIn("01:00.0 Network controller", endpoint_output)
        self.assertNotIn("00:01.0 PCI bridge", endpoint_output)

    def test_domainless_selection_requires_unique_match(self):
        devices = parse_lspci_output(SAMPLE, include_link_info=False)

        with self.assertRaisesRegex(ValueError, "multiple domains"):
            select_tree(devices, (None, "00:02.0"), upstream=True)

        selected = select_tree(devices, ("0001", "00:02.0"), upstream=True)
        self.assertEqual([device.domain for device in selected], ["0001"])

    def test_tree_selection_cli(self):
        with patch("pcitree.subprocess.run") as run:
            run.return_value.stdout = SAMPLE
            with patch("builtins.print") as print_output:
                self.assertEqual(main(["--downstream", "0000:00:01.0"]), 0)

        output = print_output.call_args.args[0]
        self.assertRegex(output, r"(?m)^00:01\.0 PCI bridge")
        self.assertRegex(output, r"(?m)^└──01:00\.0 Network controller")
        self.assertIn("01:00.0 Network controller", output)
        self.assertNotIn("00:02.0 Ethernet controller", output)


if __name__ == "__main__":
    unittest.main()
