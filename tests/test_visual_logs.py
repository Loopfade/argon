"""Verify temporal correlation without asserting causality."""
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location("analyze", Path(__file__).resolve().parent / "visual/analyze_logs.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class VisualLogTests(unittest.TestCase):
    def test_markers_and_outside_errors(self):
        result = mod.scan([
            "FATAL EXCEPTION outside",
            "ARGON_VISUAL report=r case=A event=BEGIN",
            "ARGON_VISUAL report=r case=A event=STEP step=2",
            "ERR_CERT_AUTHORITY_INVALID",
            "ARGON_VISUAL report=r case=A event=END",
            "ANR in browser",
        ], "r", ["A", "B"])
        a = result["cases"]["A"]
        self.assertEqual(a["coverage"], "COMPLETE")
        self.assertEqual(a["candidates"][0]["step"], 2)
        self.assertIn("TLS", a["candidates"][0]["categories"])
        self.assertEqual(result["cases"]["B"]["coverage"], "NONE")
        self.assertEqual(len(result["unassigned"]), 2)

    def test_truncated_interval(self):
        result = mod.scan(["ARGON_VISUAL report=r case=A event=BEGIN",
                           "Fatal signal 11"], "r", ["A"])
        self.assertEqual(result["cases"]["A"]["coverage"], "PARTIAL")
        self.assertTrue(result["marker_errors"])
