"""Guard the pinned shared Android site-search dialog patch."""
import sys
import tempfile
import unittest
from pathlib import Path
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
try:
    import apply_site_search_dialog as patch
finally:
    sys.path.pop(0)

FIXTURES = ROOT / "tests/fixtures/site_search"


class SiteSearchDialogPatchTests(unittest.TestCase):
    def setUp(self):
        self.layout = (FIXTURES / "site_search_dialog.xml.in").read_text()
        self.coordinator = (FIXTURES / "SiteSearchDialogCoordinator.java.in").read_text()

    def test_pinned_shared_dialog_is_scrollable_and_fields_can_grow(self):
        java = patch.patch_coordinator(self.coordinator)
        self.assertEqual(java.count(patch.SCROLL), 1)
        self.assertEqual(patch.patch_coordinator(java), java)
        xml = patch.patch_layout(self.layout)
        self.assertEqual(patch.patch_layout(xml), xml)
        sized = xml.replace('            android:imeOptions="flagNoExtractUi|flagNoFullscreen"\n', '')
        self.assertEqual(patch.patch_layout(sized), xml)
        before, after = ET.fromstring(self.layout), ET.fromstring(xml)
        a = patch.ANDROID
        self.assertEqual(after.get(a + "paddingStart"), "16dp")
        self.assertEqual(after.get(a + "paddingEnd"), "16dp")
        for old, new in zip(before, after, strict=True):
            self.assertEqual(old.attrib, new.attrib)
            self.assertEqual(new[0].get(a + "minHeight"), "48dp")
            self.assertEqual(new[0].get(a + "imeOptions"), "flagNoExtractUi|flagNoFullscreen")
            self.assertEqual(new[0].get(a + "layout_height"), "wrap_content")
            self.assertEqual(new[0].get(a + "layout_width"), "match_parent")
            self.assertEqual(new[0].get(a + "inputType"), old[0].get(a + "inputType"))
            self.assertEqual(new[0].get(a + "singleLine"), "true")
            self.assertEqual(new[0].get(a + "hint"), old[0].get(a + "hint"))

    def test_conflicting_upstream_attributes_and_scroll_policy(self):
        for attr in ('minHeight="32dp"', 'imeOptions="flagNoExtractUi|flagNoFullscreen"'):
            with self.subTest(attr=attr), self.assertRaises(ValueError):
                patch.patch_layout(self.layout.replace(
                    "android:singleLine", f"android:{attr} android:singleLine", 1))
        with self.assertRaises(ValueError):
            patch.patch_coordinator(patch.patch_coordinator(self.coordinator).replace(
                patch.SCROLL, patch.SCROLL.replace("true", "false")))

    def test_changed_upstream_rejected_without_partial_write(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            layout, coordinator = root / patch.LAYOUT, root / patch.COORDINATOR
            layout.parent.mkdir(parents=True)
            coordinator.parent.mkdir(parents=True)
            layout.write_text(self.layout)
            coordinator.write_text(self.coordinator.replace(patch.CUSTOM, "// removed"))
            with self.assertRaises(ValueError):
                patch.apply(root)
            self.assertEqual(layout.read_text(), self.layout)

    def test_wrong_sizing_and_ambiguous_scroll_policy_rejected(self):
        with self.assertRaises(ValueError):
            patch.patch_layout(self.layout.replace('android:paddingStart="24dp"', 'android:paddingStart="20dp"'))
        with self.assertRaises(ValueError):
            patch.patch_coordinator(self.coordinator + "\n" + patch.SCROLL)

    def test_prepared_image_inputs_include_patch(self):
        for path in ("patch.sh", "docker/chromium/Dockerfile", ".github/ci/check-prepared-inputs.py"):
            self.assertIn("apply_site_search_dialog.py", (ROOT / path).read_text())


if __name__ == "__main__":
    unittest.main()
