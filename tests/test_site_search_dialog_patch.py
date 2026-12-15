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
        self.coordinator_test = (FIXTURES / "SiteSearchDialogCoordinatorUnitTest.java.in").read_text()

    def test_pinned_shared_dialog_is_scrollable_and_fields_can_grow(self):
        java = patch.patch_coordinator(self.coordinator)
        self.assertEqual(java.count(patch.SCROLL), 1)
        self.assertNotIn("TITLE_SCROLLABLE", java)
        self.assertEqual(java.count(patch.TITLE_BIND), 1)
        self.assertEqual(patch.patch_coordinator(java), java)
        old = "                " + patch.CUSTOM
        for suffix in ("\n                " + patch.SCROLL,
                       "\n                " + patch.SCROLL + "\n                " + patch.TITLE_SCROLL):
            legacy = self.coordinator.replace(old, old + suffix)
            self.assertEqual(patch.patch_coordinator(legacy), java)
        # Removal confirmation is a separate model and must not change.
        remove = "    private PropertyModel createRemoveDialogModel("
        self.assertEqual(java[java.index(remove):], self.coordinator[self.coordinator.index(remove):])
        xml = patch.patch_layout(self.layout)
        self.assertEqual(patch.patch_layout(xml), xml)
        sized = xml.replace('            android:imeOptions="flagNoExtractUi|flagNoFullscreen"\n', '')
        self.assertEqual(patch.patch_layout(sized), xml)
        before, after = ET.fromstring(self.layout), ET.fromstring(xml)
        a = patch.ANDROID
        self.assertEqual(after.get(a + "paddingStart"), "16dp")
        self.assertEqual(after.get(a + "paddingEnd"), "16dp")
        title = after[0]
        self.assertEqual(title.tag, "TextView")
        self.assertEqual(title.get(a + "id"), "@+id/" + patch.TITLE_ID)
        self.assertEqual(title.get(a + "accessibilityHeading"), "true")
        self.assertEqual(title.get(a + "textAppearance"), "@style/TextAppearance.AlertDialogTitleStyle")
        self.assertEqual(title.get(a + "layout_height"), "wrap_content")
        self.assertEqual(len(title), 0)
        self.assertEqual(patch.patch_layout(xml.replace(patch.TITLE_HEADER, "")), xml)
        for old, new in zip(before, list(after)[1:], strict=True):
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

    def test_conflicting_title_scroll_policy_is_rejected(self):
        java = patch.patch_coordinator(self.coordinator)
        for source in (java.replace(patch.TITLE_BIND, ""),
                       java + "\n" + patch.TITLE_SCROLL,
                       self.coordinator + "\n" + patch.TITLE_SCROLL):
            with self.subTest(source=source[-100:]), self.assertRaises(ValueError):
                patch.patch_coordinator(source)

    def test_coordinator_assertions_follow_real_heading(self):
        changed = patch.patch_coordinator_test(self.coordinator_test)
        self.assertEqual(patch.patch_coordinator_test(changed), changed)
        self.assertEqual(changed.count("R.id." + patch.TITLE_ID), 2)
        self.assertEqual(changed.count("ViewCompat.getAccessibilityPaneTitle("), 2)
        self.assertEqual(changed.count("assertNull(dialogModel.get(ModalDialogProperties.TITLE))"), 2)
        self.assertEqual(changed.count("assertTrue(dialogModel.get(ModalDialogProperties.WRAP_CUSTOM_VIEW_IN_SCROLLABLE))"), 2)
        remove = "    public void testRemoveTemplateUrl_DialogNotNeeded()"
        self.assertEqual(changed[changed.index(remove):], self.coordinator_test[self.coordinator_test.index(remove):])
        with self.assertRaises(ValueError):
            patch.patch_coordinator_test(self.coordinator_test.replace("        // Title\n", "", 1))
        with self.assertRaises(ValueError):
            patch.patch_coordinator_test(changed.replace("R.id." + patch.TITLE_ID, "R.id.name_input", 1))

    def test_heading_conflicts_are_rejected(self):
        xml = patch.patch_layout(self.layout)
        for bad in (xml.replace('android:accessibilityHeading="true"', 'android:accessibilityHeading="false"'),
                    xml.replace(patch.TITLE_HEADER, "") + patch.TITLE_HEADER,
                    xml.replace(patch.TITLE_HEADER, patch.TITLE_HEADER * 2)):
            with self.subTest(bad=bad[-100:]), self.assertRaises(ValueError):
                patch.patch_layout(bad)

    def test_changed_upstream_rejected_without_partial_write(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            layout, coordinator = root / patch.LAYOUT, root / patch.COORDINATOR
            layout.parent.mkdir(parents=True)
            coordinator.parent.mkdir(parents=True)
            coordinator_test = root / patch.COORDINATOR_TEST
            coordinator_test.parent.mkdir(parents=True)
            coordinator_test.write_text(self.coordinator_test)
            layout.write_text(self.layout)
            coordinator.write_text(self.coordinator.replace(patch.CUSTOM, "// removed"))
            with self.assertRaises(ValueError):
                patch.apply(root)
            self.assertEqual(layout.read_text(), self.layout)
            coordinator.write_text(self.coordinator)
            coordinator_test.write_text(self.coordinator_test.replace("        // Title\n", "", 1))
            with self.assertRaises(ValueError):
                patch.apply(root)
            self.assertEqual(layout.read_text(), self.layout)
            self.assertEqual(coordinator.read_text(), self.coordinator)
            coordinator_test.write_text(self.coordinator_test)
            patch.apply(root)
            self.assertEqual(layout.read_text(), patch.patch_layout(self.layout))
            self.assertEqual(coordinator.read_text(), patch.patch_coordinator(self.coordinator))
            self.assertEqual(coordinator_test.read_text(), patch.patch_coordinator_test(self.coordinator_test))
            patch.apply(root)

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
