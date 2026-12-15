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

    def test_worker_boundary_keeps_unfinished_interval_local(self):
        class Once:
            def __init__(self):
                self.read = False

            def __iter__(self):
                if self.read:
                    raise AssertionError("Repeated read of the log")
                self.read = True
                return iter([
                    "<<< ARGON WORKER worker-1 >>>",
                    "ARGON_VISUAL report=r case=A event=BEGIN",
                    "ARGON_VISUAL report=r-top case=A event=BEGIN",
                    "FATAL EXCEPTION old",
                    "<<< ARGON WORKER worker-2 >>>",
                    "ANR in browser outside",
                    "ARGON_VISUAL report=r case=B event=BEGIN",
                    "ARGON_VISUAL report=r-bottom case=B event=BEGIN",
                    "ERR_CERT_AUTHORITY_INVALID",
                    "ARGON_VISUAL report=r-bottom case=B event=END",
                    "ARGON_VISUAL report=r case=B event=END",
                ])

        reports = mod.scan_many(Once(), ["r", "r-top", "r-bottom"], ["A", "B"])
        for rid in ("r", "r-top"):
            a = reports[rid]["cases"]["A"]
            self.assertEqual(a["coverage"], "PARTIAL")
            self.assertEqual([x["line"] for x in a["candidates"]], [4])
        self.assertEqual(reports["r"]["cases"]["B"]["coverage"], "COMPLETE")
        self.assertEqual(reports["r-bottom"]["cases"]["B"]["coverage"], "COMPLETE")
        self.assertEqual([x["line"] for x in reports["r"]["cases"]["B"]["candidates"]], [9])
        self.assertIn(6, [x["line"] for x in reports["r"]["unassigned"]])
