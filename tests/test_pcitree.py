import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import PurePosixPath
from unittest.mock import patch

from pcitree import (
    main,
    parse_lspci_output,
    read_firmware_node,
    read_of_node,
    render_tree,
    select_tree,
)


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
        Kernel driver in use: mock-eth-driver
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
    def setUp(self):
        self.sysfs_file = patch(
            "pcitree.read_firmware_node",
            return_value=None,
        )
        self.sysfs_file.start()

    def tearDown(self):
        self.sysfs_file.stop()

    def test_blank_line_ends_device_body(self):
        devices = parse_lspci_output(
            """\
0000:00:01.0 Host bridge [0600]: MockVendor MockHostBridge [1234:0001]

        Bus: primary=00, secondary=01, subordinate=01, sec-latency=0
""",
            verbosity=0,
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
                verbosity=0,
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
            verbosity=0,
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

    def test_windows_always_suppresses_prog_if(self):
        with patch("pcitree.platform_name", "win32"):
            devices = parse_lspci_output(SAMPLE, verbosity=2)
            output = render_tree(devices, verbosity=2)

        self.assertNotIn("prog-if", output)

    def test_windows_driver_in_use_line(self):
        devices = parse_lspci_output(
            r"""\
0000:7b:00.0 USB controller: Advanced Micro Devices, Inc. [AMD] Raphael/Granite Ridge USB 2.0 xHCI (prog-if 00 [UHCI])
        Subsystem: ASRock Incorporation Device 15b6
        Region 0: Memory at df400000 (32-bit, non-prefetchable) [size=1M]
        Driver in use: C:\WINDOWS\System32\drivers\USBXHCI.SYS
""",
            verbosity=0,
        )

        self.assertEqual(len(devices), 1)
        self.assertEqual(devices[0].driver, "USBXHCI.SYS")
        self.assertEqual(devices[0].driver_path, r"C:\WINDOWS\System32\drivers\USBXHCI.SYS")
        self.assertNotIn("Driver:", render_tree(devices))
        self.assertIn("Driver: USBXHCI.SYS", render_tree(devices, verbosity=1))
        self.assertIn(r"Driver Path: C:\WINDOWS\System32\drivers\USBXHCI.SYS", render_tree(devices, verbosity=2))

    def test_linux_driver_name_with_spaces(self):
        devices = parse_lspci_output(
            """\
0000:00:0b.0 System peripheral [0880]: Intel Corporation 6300ESB Watchdog Timer [8086:25ab]
        Subsystem: Red Hat, Inc. QEMU Virtual Machine [1af4:1100]
        Kernel driver in use: i6300ESB timer
        Kernel modules: i6300esb
""",
            verbosity=0,
        )

        self.assertEqual(len(devices), 1)
        self.assertEqual(devices[0].driver, "i6300ESB timer")
        self.assertIn("Driver: i6300ESB timer", render_tree(devices, verbosity=1))

    def test_linux_driver_name_with_unusual_punctuation(self):
        devices = parse_lspci_output(
            """\
0000:00:0b.0 System peripheral [0880]: Mock vendor Mock device [1234:0001]
        Kernel driver in use: mock-driver (legacy, rev. 2)
""",
            verbosity=0,
        )

        self.assertEqual(len(devices), 1)
        self.assertEqual(devices[0].driver, "mock-driver (legacy, rev. 2)")

    def test_multiple_domains_and_bus_paths(self):
        devices = parse_lspci_output(SAMPLE, verbosity=0)
        output = render_tree(devices, verbosity=1)

        self.assertIn("[0000]", output)
        self.assertIn("[0001]", output)
        self.assertIn("├─┬00:01.0 PCI bridge", output)
        self.assertIn("│ └──01:00.0 Network controller", output)
        self.assertIn("└──00:02.0 Ethernet controller", output)
        self.assertIn("└──00:02.0 Host bridge", output)
        self.assertNotIn("prog-if", output)
        self.assertNotIn("0000:", output.split("[0000]", 1)[1])
        self.assertNotIn("IOMMU group: 12", output)
        self.assertNotIn("Access denied", output)
        self.assertIsNone(devices[-1].iommu_group)
        self.assertIn("Driver: mock-eth-driver", output)
        self.assertNotIn("Driver: pcieport", output)
        self.assertEqual(devices[2].driver, "mock-eth-driver")

    def test_link_details_are_optional_and_show_current_and_capability(self):
        devices = parse_lspci_output(SAMPLE, verbosity=2)
        output = render_tree(devices, verbosity=2)

        self.assertIn("Link: Gen2 x4 < Cap: Gen4 x8", output)
        self.assertIn("ASPM: L0s-, L1+", output)
        if sys.platform.startswith("linux"):
            self.assertIn("prog-if 00 [Normal decode]", output)
        else:
            self.assertNotIn("prog-if", output)
        self.assertRegex(output, r"(?m)^│ │ +Link: Gen2 x4")
        self.assertRegex(output, r"(?m)^│ │ +ASPM: L0s-, L1\+")
        without_link_info = render_tree(parse_lspci_output(SAMPLE, verbosity=0))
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
            verbosity=2,
        )

        output = render_tree(devices, verbosity=2)

        self.assertIn("│ │   Link: Gen3 x8", output)
        self.assertIn("│   │   Link: Gen2 x4", output)

    def test_verbosity_controls_details_and_orders_them(self):
        devices = parse_lspci_output(DETAILS_SAMPLE, verbosity=2)
        default_output = render_tree(devices)
        with patch(
            "pcitree.read_firmware_node",
            return_value="\\_SB_.TEST0.GPP0.DEV0\n",
        ):
            verbosity_1_output = render_tree(devices, verbosity=1)
            verbosity_2_output = render_tree(devices, verbosity=2)
            verbosity_3_output = render_tree(devices, verbosity=3)

        self.assertNotIn("IOMMU group: 42", default_output)
        self.assertNotIn("Link:", default_output)
        self.assertNotIn("Driver:", default_output)
        self.assertNotIn("IOMMU group: 42", verbosity_1_output)
        self.assertIn("Link:", verbosity_1_output)
        self.assertNotIn("ASPM:", verbosity_1_output)
        self.assertNotIn("ACPI:", verbosity_1_output)
        self.assertIn("Link:", verbosity_2_output)
        self.assertIn("ASPM:", verbosity_2_output)
        self.assertIn("ACPI: GPP0.DEV0", verbosity_2_output)
        self.assertNotIn("\\_SB_.TEST0.GPP0.DEV0", verbosity_2_output)
        self.assertIn("ACPI: \\_SB_.TEST0.GPP0.DEV0", verbosity_3_output)

        details = [
            line.strip()
            for line in verbosity_3_output.splitlines()
            if line.strip().startswith(
                ("ACPI:", "Firmware node:", "Driver:", "IOMMU group:", "Link:", "ASPM:")
            )
        ]
        self.assertEqual(
            details,
            [
                "Driver: test-driver",
                "Link: Gen4 x8",
                "ASPM: L0s-, L1+",
                "IOMMU group: 42",
                "ACPI: \\_SB_.TEST0.GPP0.DEV0",
            ],
        )

    def test_non_acpi_firmware_node_label(self):
        devices = parse_lspci_output(DETAILS_SAMPLE, verbosity=2)

        with patch(
            "pcitree.read_firmware_node",
            return_value="platform/device-123\n",
        ):
            output = render_tree(devices, verbosity=2)

        self.assertIn("Firmware node: platform/device-123", output)
        self.assertNotIn("Firmware Node:", output)

    @unittest.skipUnless(sys.platform.startswith("linux"), "sysfs is only available on Linux")
    def test_firmware_node_reads_sysfs_path(self):
        devices = parse_lspci_output(DETAILS_SAMPLE, verbosity=2)
        with (
            patch("pcitree.platform_name", "linux"),
            patch(
                "pcitree.read_sysfs_file",
                return_value="\\_SB_.TEST0.GPP0.DEV0",
            ) as read_linux_file,
        ):
            self.assertEqual(
                read_firmware_node(devices[0]),
                "\\_SB_.TEST0.GPP0.DEV0",
            )

        read_linux_file.assert_called_once()
        device_arg = read_linux_file.call_args.args[0]
        self.assertEqual(device_arg.domain, "0000")
        self.assertEqual(device_arg.address, "00:03.0")
        expected_path = "/sys/bus/pci/devices/0000:00:03.0/firmware_node/path"
        actual_path = f"/sys/bus/pci/devices/{device_arg.domain}:{device_arg.address}/firmware_node/path"
        self.assertEqual(
            actual_path.replace("\\", "/"),
            expected_path,
        )

    @unittest.skipUnless(sys.platform.startswith("linux"), "sysfs is only available on Linux")
    def test_firmware_node_read_errors_are_ignored(self):
        devices = parse_lspci_output(DETAILS_SAMPLE, verbosity=2)
        with (
            patch("pcitree.platform_name", "linux"),
            patch("pcitree.read_sysfs_file", return_value=None),
        ):
            self.assertIsNone(read_firmware_node(devices[0]))

        output = render_tree(devices, verbosity=2)

        self.assertNotIn("Firmware node:", output)
        self.assertNotIn("ACPI:", output)
        self.assertIn("Link: Gen4 x8", output)

    def test_sysfs_file_is_not_read_on_non_linux_platforms(self):
        devices = parse_lspci_output(DETAILS_SAMPLE, verbosity=2)
        with (
            patch("pcitree.platform_name", "darwin"),
            patch(
                "pcitree.read_sysfs_file",
                side_effect=AssertionError("unexpected sysfs file read attempt"),
            ) as read_sysfs_file,
        ):
            self.assertIsNone(read_firmware_node(devices[0]))

        read_sysfs_file.assert_not_called()

    def test_of_node_is_not_read_on_non_linux_platforms(self):
        devices = parse_lspci_output(DETAILS_SAMPLE, verbosity=2)
        with (
            patch("pcitree.platform_name", "darwin"),
            patch(
                "pcitree.read_sysfs_link",
                side_effect=AssertionError("unexpected sysfs link read attempt"),
            ) as read_link,
        ):
            self.assertIsNone(read_of_node(devices[0]))

        read_link.assert_not_called()

    def test_of_node_returns_relative_devicetree_path(self):
        devices = parse_lspci_output(DETAILS_SAMPLE, verbosity=2)
        with (
            patch("pcitree.platform_name", "linux"),
            patch(
                "pcitree.read_sysfs_link",
                return_value=PurePosixPath("/sys/firmware/devicetree/base/soc/pci@0"),
            ),
        ):
            self.assertEqual(
                read_of_node(devices[0]),
                "/soc/pci@0",
            )

    def test_of_node_discarded_if_outside_devicetree_base(self):
        devices = parse_lspci_output(DETAILS_SAMPLE, verbosity=2)
        with (
            patch("pcitree.platform_name", "linux"),
            patch("pcitree.read_sysfs_link", return_value=None),
        ):
            self.assertIsNone(read_of_node(devices[0]))

        with (
            patch("pcitree.platform_name", "linux"),
            patch(
                "pcitree.read_sysfs_link",
                return_value=PurePosixPath("/sys/firmware/not-devicetree/whatever"),
            ),
        ):
            self.assertIsNone(read_of_node(devices[0]))

        with (
            patch("pcitree.read_firmware_node", return_value=None),
            patch("pcitree.read_of_node", return_value=None),
        ):
            output = render_tree(devices, verbosity=2)
        self.assertNotIn("Devicetree:", output)

    def test_of_node_is_rendered_at_verbose_level(self):
        devices = parse_lspci_output(DETAILS_SAMPLE, verbosity=2)
        with (
            patch("pcitree.read_firmware_node", return_value=None),
            patch("pcitree.read_of_node", return_value="/soc/pci@0/pci@1"),
        ):
            output = render_tree(devices, verbosity=2)

        self.assertIn("Devicetree: /soc/pci@0/pci@1", output)

    def test_verbose_cli_option(self):
        cases = (
            (["-v"], None, True, False),
            (["-vv"], "ACPI: GPP0.DEV0", True, True),
            (["-vvv"], "ACPI: \\_SB_.TEST0.GPP0.DEV0", True, True),
        )

        for argv, expected_acpi, has_link_details, has_very_verbose_details in cases:
            with self.subTest(argv=argv):
                with (
                    patch("pcitree.geteuid", return_value=0),
                    patch("pcitree.subprocess.run") as run,
                    patch(
                        "pcitree.read_firmware_node",
                        return_value="\\_SB_.TEST0.GPP0.DEV0\n",
                    ),
                    patch("builtins.print") as print_output,
                ):
                    run.return_value.stdout = SAMPLE + DETAILS_SAMPLE
                    self.assertEqual(main(argv), 0)

                output = print_output.call_args.args[0]
                self.assertEqual("IOMMU group: 42" in output, has_very_verbose_details)
                if expected_acpi is not None:
                    self.assertIn(expected_acpi, output)
                else:
                    self.assertNotIn("ACPI:", output)
                self.assertEqual("Link: Gen4 x8" in output, has_link_details)

    def test_macos_non_root_requires_elevation_at_every_verbosity(self):
        for argv in ([], ["-v"], ["-vv"], ["-vvv"]):
            with self.subTest(argv=argv):
                stderr = StringIO()
                with (
                    patch("pcitree.platform_name", "darwin"),
                    patch("pcitree.geteuid", return_value=1000),
                    patch("pcitree.subprocess.run") as run,
                    redirect_stderr(stderr),
                ):
                    run.return_value.stdout = SAMPLE
                    self.assertEqual(main(argv), 1)

                self.assertIn("Elevated privileges are required", stderr.getvalue())

    def test_freebsd_non_root_warns_only_for_link_verbosity(self):
        for argv, should_warn in (
            ([], False),
            (["-v"], True),
            (["-vv"], True),
            (["-vvv"], True),
        ):
            with self.subTest(argv=argv):
                stderr = StringIO()
                stdout = StringIO()
                with (
                    patch("pcitree.platform_name", "freebsd"),
                    patch("pcitree.geteuid", return_value=1000),
                    patch("pcitree.subprocess.run") as run,
                    redirect_stderr(stderr),
                    redirect_stdout(stdout),
                ):
                    run.return_value.stdout = SAMPLE
                    self.assertEqual(main(argv), 0)

                warning = "Link and ASPM information may be unavailable"
                self.assertEqual(warning in stderr.getvalue(), should_warn)

    def test_non_root_no_link_warning_at_default_verbosity(self):
        stderr = StringIO()
        stdout = StringIO()
        with (
            patch("pcitree.geteuid", return_value=1000),
            patch("pcitree.subprocess.run") as run,
            redirect_stderr(stderr),
            redirect_stdout(stdout),
        ):
            run.return_value.stdout = SAMPLE
            self.assertEqual(main([]), 0)

        self.assertNotIn("Link and ASPM", stderr.getvalue())

    def test_upstream_selection_includes_parents_without_siblings(self):
        devices = parse_lspci_output(SAMPLE, verbosity=0)
        selected = select_tree(devices, (None, "01:00.0"), upstream=True)
        output = render_tree(selected)

        self.assertNotRegex(output, r"(?m)^…$")
        self.assertRegex(output, r"(?m)^└─┬00:01\.0 PCI bridge")
        self.assertRegex(output, r"(?m)^  └──01:00\.0 Network controller")
        self.assertIn("00:01.0 PCI bridge", output)
        self.assertIn("01:00.0 Network controller", output)
        self.assertNotIn("00:02.0 Ethernet controller", output)

    def test_downstream_selection_includes_children_without_parents_or_siblings(self):
        devices = parse_lspci_output(SAMPLE, verbosity=0)
        selected = select_tree(devices, (None, "00:01.0"), upstream=False)
        output = render_tree(selected)

        self.assertNotRegex(output, r"(?m)^…$")
        self.assertRegex(output, r"(?m)^└─┬00:01\.0 PCI bridge")
        self.assertRegex(output, r"(?m)^  └──01:00\.0 Network controller")
        self.assertIn("00:01.0 PCI bridge", output)
        self.assertIn("01:00.0 Network controller", output)
        self.assertNotIn("00:02.0 Ethernet controller", output)

        selected_endpoint = select_tree(
            devices, (None, "01:00.0"), upstream=False
        )
        endpoint_output = render_tree(selected_endpoint)
        self.assertRegex(
            endpoint_output,
            r"(?m)^… \(1 ancestor omitted\)\n└──01:00\.0 Network controller"
        )
        self.assertIn("01:00.0 Network controller", endpoint_output)
        self.assertNotIn("00:01.0 PCI bridge", endpoint_output)

    def test_downstream_selection_pluralizes_omitted_ancestors(self):
        devices = parse_lspci_output(
            """\
0000:00:01.0 PCI bridge [0604]: MockVendor MockPciBridge [1234:0001]
0000:00:01.0/01:00.0 PCI bridge [0604]: MockVendor MockPciBridge [1234:0002]
0000:00:01.0/01:00.0/02:00.0 Ethernet controller [0200]: MockVendor MockEth [1234:0003]
""",
            verbosity=0,
        )
        selected = select_tree(devices, (None, "02:00.0"), upstream=False)

        self.assertRegex(
            render_tree(selected),
            r"(?m)^… \(2 ancestors omitted\)\n└──02:00\.0 Ethernet controller",
        )

    def test_domainless_selection_requires_unique_match(self):
        devices = parse_lspci_output(SAMPLE, verbosity=0)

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
        self.assertRegex(
            output,
            r"(?m)^\[0000\]\n├──… \(1 other device omitted\)",
        )
        self.assertRegex(output, r"(?m)^└─┬00:01\.0 PCI bridge")
        self.assertRegex(output, r"(?m)^  └──01:00\.0 Network controller")
        self.assertIn("01:00.0 Network controller", output)
        self.assertNotIn("00:02.0 Ethernet controller", output)

    def test_tree_selection_cli_pluralizes_omitted_root_siblings(self):
        extra_root = (
            "0000:00:03.0 Host bridge [0600]: "
            "MockVendor MockHostBridge [1234:0004]\n"
        )
        with patch("pcitree.subprocess.run") as run:
            run.return_value.stdout = SAMPLE + extra_root
            with patch("builtins.print") as print_output:
                self.assertEqual(main(["--downstream", "0000:00:01.0"]), 0)

        output = print_output.call_args.args[0]
        self.assertIn("├──… (2 other devices omitted)", output)


if __name__ == "__main__":
    unittest.main()
