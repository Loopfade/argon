import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "visual"))
import select_pr_apk as selector


class SearchBaselineTests(unittest.TestCase):
    def test_preference_and_fallback(self):
        for applicable in (True, False):
            with self.subTest(applicable=applicable), tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / "test.apk"
                candidate = {"build_run_id": 3, "source_sha": "new"}
                runs = [{"id": n, "run_number": n, "conclusion": "success"} for n in (2, 1)]
                def select(pr, run_id, path):
                    path.write_bytes(str(run_id).encode())
                    return {"source_sha": str(run_id), "build_conclusion": "success"}
                def api(path):
                    if path.startswith("actions/"):
                        return {"run_number": 3}
                    return {"status": "ahead", "files": []}
                def index(api, before, after, files):
                    return {"unmapped": [], "changes": [{"after": {"en-US": "New", "ru-RU": "New"}}]
                            if applicable and before == "1" else []}
                with (patch.object(selector, "api", side_effect=api),
                      patch.object(selector, "matching_runs", return_value=runs),
                      patch.object(selector, "search_source_hint", side_effect=lambda pr, run: str(run["id"])),
                      patch.object(selector, "select", side_effect=select) as download,
                      patch("settings_search_index.resolve_search_upgrade", side_effect=index)):
                    result = selector.auto_baseline(111, candidate, output, prefer_search=True)
                expected = "1" if applicable else "2"
                self.assertEqual(result["source_sha"], expected)
                download.assert_called_once_with(111, int(expected), output)
                self.assertEqual(output.read_bytes(), expected.encode())
                self.assertFalse(output.with_name("nearest-baseline.apk").exists())
