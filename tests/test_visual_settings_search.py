"""Guard search result discovery against single-pane Chromium settings."""
import re
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests/visual"))
try:
    from android_adapter import Android, APP, ExpectationFailed, Unavailable, bounds
    from android_settings import search_keywords, result_list, search_results_view
finally:
    sys.path.pop(0)


class FixtureAndroid(Android):
    def __init__(self, tree):
        self.root = tree

    def tree(self):
        return self.root

    def swipe(self, *args, **kwargs):
        raise AssertionError("Unexpected swipe in static fixture")


def fixture(title="Web app settings", category="Appearance"):
    # Minimized structure from Android run 49084432440/1, SEARCH-001/002:
    # query hint in accessibility, visible clear action, one detail RecyclerView,
    # direct category TextView and a nested android:id/title row.
    return ET.fromstring(f"""
        <hierarchy>
          <node resource-id="{APP}:id/search_query" class="android.widget.EditText"
                text="Search settings" bounds="[0,0][300,48]"/>
          <node resource-id="{APP}:id/clear_text" bounds="[300,0][348,48]"/>
          <node resource-id="{APP}:id/preferences_detail" bounds="[0,48][360,600]">
            <node resource-id="{APP}:id/recycler_view" class="androidx.recyclerview.widget.RecyclerView"
                  scrollable="false" bounds="[0,48][360,600]">
              <node resource-id="" class="android.widget.TextView" clickable="false"
                    text="{category}" bounds="[16,48][344,80]"/>
              <node class="android.widget.LinearLayout" bounds="[16,90][344,150]">
                <node class="android.widget.RelativeLayout" bounds="[32,100][328,140]">
                  <node resource-id="android:id/title" class="android.widget.TextView"
                        text="{title}" bounds="[32,100][328,140]"/>
                </node>
              </node>
            </node>
          </node>
        </hierarchy>""")


class SearchResultsTests(unittest.TestCase):
    def test_each_localized_keyword_opens_its_destination(self):
        resources = ROOT / "chromium_overlay/titanium/chromium_src/chrome/android/java/res"
        device = Mock()
        with patch("android_settings.locale"), patch("android_settings.start_search"), \
                patch("android_settings.search"), patch("android_settings.result_list", return_value=[]), \
                patch("android_settings.search_result") as lookup:
            search_keywords(device)
        visits = [call for call in lookup.call_args_list if call.kwargs.get("enter")]
        for folder, title in (("values", "Switching to apps"), ("values-ru", "Переходы в приложения")):
            xml = ET.parse(resources / folder / "argon_external_navigation_strings.xml")
            keywords = xml.findtext("string[@name='argon_external_search_keywords']")
            opened = {call.args[1].casefold() for call in visits if call.args[2] == title
                      and call.kwargs.get("destination") == "Link navigation mode|Режим переходов"}
            self.assertFalse({word.strip().casefold() for word in keywords.split(",")} - opened)
        self.assertEqual(len(visits), len({call.kwargs["evidence"] for call in visits}))

    def test_wrong_keyword_destination_stops_search(self):
        def check(device, query, title, **kwargs):
            if query == "phone" and kwargs.get("enter"):
                raise ExpectationFailed(2, "wrong destination")

        with patch("android_settings.locale"), patch("android_settings.start_search"), \
                patch("android_settings.search_result", side_effect=check), \
                patch("android_settings.search"), patch("android_settings.result_list", return_value=[]):
            with self.assertRaisesRegex(ExpectationFailed, "wrong destination"):
                search_keywords(Mock())

    def test_single_pane_results_in_both_languages(self):
        for title, category in (("Web app settings", "Appearance"),
                                ("Переходы в приложения", "Конфиденциальность и безопасность")):
            with self.subTest(title=title):
                device = FixtureAndroid(fixture(title, category))
                self.assertEqual([n.get("text") for n in result_list(device, re.escape(title))], [title])

    def test_single_regular_list_does_not_prove_search_results(self):
        device = FixtureAndroid(fixture())
        view = device.matches(device.root, resource="recycler_view")[0]
        view.remove(view[0])
        self.assertIsNone(search_results_view(device, device.root))
        with patch("android_settings.time.sleep"):
            with self.assertRaises(Unavailable):
                result_list(device, "Web app settings")

    def test_confirmed_result_list_survives_scrolling_past_header(self):
        device = FixtureAndroid(fixture())
        view = search_results_view(device, device.root)
        self.assertIsNotNone(view)
        view.remove(view[0])
        self.assertIs(search_results_view(device, device.root, bounds(view)), view)

    def test_single_list_outside_detail_or_without_active_query_rejected(self):
        for resource in ("preferences_detail", "clear_text"):
            with self.subTest(resource=resource):
                device = FixtureAndroid(fixture())
                device.matches(device.root, resource=resource)[0].set("resource-id", "")
                self.assertIsNone(search_results_view(device, device.root))

    def test_closed_search_is_not_a_pass(self):
        device = FixtureAndroid(fixture())
        device.matches(device.root, resource="search_query")[0].set("resource-id", "")
        with self.assertRaises(Unavailable):
            result_list(device, "Web app settings")

    def test_wrong_title_is_not_a_pass(self):
        device = FixtureAndroid(fixture())
        with patch("android_settings.time.sleep"):
            self.assertEqual(result_list(device, "Missing target"), [])

    def test_legacy_two_pane_list_is_still_supported(self):
        device = FixtureAndroid(fixture())
        expected = device.matches(device.root, resource="recycler_view")[0]
        device.root.insert(0, ET.fromstring(f'<node resource-id="{APP}:id/recycler_view" '
                           'class="androidx.recyclerview.widget.RecyclerView" bounds="[0,48][120,600]"/>'))
        self.assertIs(search_results_view(device, device.root), expected)


if __name__ == "__main__":
    unittest.main()
