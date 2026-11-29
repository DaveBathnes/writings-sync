"""Tests for device profile injection into the upstream Remarks renderer."""

import importlib
import sys
import types
import unittest
from unittest.mock import Mock, patch


class RemarksRendererTests(unittest.TestCase):
    """Keep the wrapper's explicit hardware profiles aligned with invocation."""

    def test_device_profiles_match_supported_models_and_are_passed_to_remarks(self):
        profiles = {"RM2": {"width": 1404, "height": 1872, "dpi": 226},
                    "RMPP": {"width": 1620, "height": 2160, "dpi": 229}}
        rmc_module = types.ModuleType("rmc")
        rmc_module.__path__ = []
        exporters_module = types.ModuleType("rmc.exporters")
        exporters_module.__path__ = []
        svg_module = types.ModuleType("rmc.exporters.svg")
        svg_module.DEVICE_PROFILES = profiles
        remarks_module = types.ModuleType("remarks")
        remarks_module.run_remarks = Mock()
        modules = {
            "rmc": rmc_module,
            "rmc.exporters": exporters_module,
            "rmc.exporters.svg": svg_module,
            "remarks": remarks_module,
        }

        with patch.dict(sys.modules, modules):
            renderer = importlib.import_module("scripts.remarks_renderer")
            for device, expected_profile, expected_dimensions in (
                ("PAPER_PRO_MOVE", "RMPPM", (954, 1696, 264)),
                ("PAPER_PURE", "RMPPURE", (1404, 1872, 226)),
            ):
                with patch(
                    "sys.argv",
                    ["remarks_renderer", "/input", "/output", device],
                ):
                    renderer.main()
                actual = profiles[expected_profile]
                self.assertEqual(
                    (actual["width"], actual["height"], actual["dpi"]),
                    expected_dimensions,
                )
                self.assertEqual(
                    remarks_module.run_remarks.call_args.kwargs["device"],
                    expected_profile,
                )


if __name__ == "__main__":
    unittest.main()