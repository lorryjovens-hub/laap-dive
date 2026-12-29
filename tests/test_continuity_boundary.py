"""Regression tests for the opt-in memory boundary and guard failure."""
import os
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import laap_dive_tools as tools


class ContinuityTests(unittest.TestCase):
    def test_guard_failure_never_dispatches(self):
        fake = types.ModuleType("laap_dive_guard")
        def broken(*args):
            raise RuntimeError("test")
        fake.evaluate = broken
        called = []
        def action():
            called.append(True)
            return "bad"
        with patch.dict(sys.modules, {"laap_dive_guard": fake}), patch.dict(tools._DISPATCH, {"test_action": action}):
            self.assertIn("未执行", tools.run_tool("test_action", {}))
        self.assertEqual(called, [])

    def test_configured_authority_does_not_fall_back(self):
        fake = types.ModuleType("laap_brain.continuity")
        def broken(*args):
            raise RuntimeError("offline")
        fake.recall_shared = broken
        with patch.dict(os.environ, {"LAAP_CONTINUITY_BRAIN_ID": "test"}), patch.dict(sys.modules, {"laap_brain.continuity": fake}), patch.object(tools, "_gate_token", side_effect=AssertionError("legacy path")):
            self.assertIn("未切换", tools.memory_recall("query"))
            self.assertIn("未写入", tools.memory_save("note"))

if __name__ == "__main__":
    unittest.main()
