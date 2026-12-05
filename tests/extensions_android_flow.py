"""Run browser-side Android extension regressions against the patched pinned sources."""

import argparse
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from apply_homepage import method_source


FIXTURES = Path(__file__).resolve().parent / "fixtures" / "android"
DOCUMENT_PATH = Path("base/android/java/src/org/chromium/base/VirtualDocumentPath.java")
SELECT_DIALOG = Path("ui/android/java/src/org/chromium/ui/base/SelectFileDialog.java")
POPUP_DIR = Path("chrome/browser/ui/android/toolbar/java/src/org/chromium/chrome/browser/toolbar")
POPUP = POPUP_DIR / "extensions" / "ExtensionActionPopup.java"
ANCHORED_POPUP = Path("ui/android/java/src/org/chromium/ui/widget/AnchoredPopupWindow.java")
SEARCH_DIR = Path("chrome/browser/search_engines/android/java/src/org/chromium/chrome/browser")
SEARCH_ADAPTER = SEARCH_DIR / "search_engines" / "settings" / "SearchEngineAdapter.java"
NATIVE_SEARCH = Path("components/search_engines/android/template_url_service_android.cc")


def methods(src, path, *signatures):
    source = (src / path).read_text()
    return "\n\n".join(method_source(source, signature) for signature in signatures)


def verify_upstream(src):
    source = (src / SELECT_DIALOG).read_text()
    begin = source.index("        mWindowAndroid = (sWindowAndroidForTesting")
    end = source.index("        if (shouldBlockFilePicker(mWindowAndroid))", begin)
    popup_methods = methods(
        src, POPUP,
        "    public void destroy()",
        "    private void destroyContents()",
        "    private boolean deferPopupLayout()",
        "    private void restorePopupLayout()",
    )
    anchor_methods = methods(
        src, ANCHORED_POPUP, "    public void onRectHidden()", "    private void dismissForLayout()",
    )
    popup_layout = methods(src, ANCHORED_POPUP, "    private void updatePopupLayout()")
    layout_guard, setup, _ = popup_layout.partition("        mPopupWindow.getBackground()")
    if not setup:
        raise ValueError("Pinned AnchoredPopupWindow layout setup changed")
    chooser_methods = methods(
        src, SELECT_DIALOG,
        "    public static boolean isSelectingFile(",
        "    public static boolean deferUntilFileSelectionEnds(",
        "    public static void cancelForDestroyedActivity(",
        "    private void onFileSelectionEnded()",
        "    private void onFileSelectionResult(",
        "    protected void onFileSelected(",
        "    protected void onMultipleFilesSelected(",
        "    protected void onFileNotSelected(",
        "    private void onFileNotSelected()",
        "    private void nativeDestroyed()",
    )
    document_methods = methods(
        src, DOCUMENT_PATH,
        "    ResolveResult resolveDocument()",
        "    private ResolveResult resolveChild(",
        "    private ResolveResult queryDocument(Uri",
        "    private ResolveResult queryDocument(\n",
        "    private static boolean isCursorLoading(",
    )
    adapter_method = methods(src, SEARCH_ADAPTER, "    private String searchEngineSelected(")
    native_method = methods(
        src, NATIVE_SEARCH, "bool TemplateUrlServiceAndroid::SetUserSelectedDefaultSearchProvider(",
    )

    with tempfile.TemporaryDirectory(prefix="argon-extensions-android-") as directory:
        directory = Path(directory)
        java = directory / "ExtensionsAndroidFlow.java"
        java.write_text(
            (FIXTURES / "ExtensionsAndroidFlow.java.in").read_text()
            .replace("/* POPUP_METHODS */", popup_methods)
            .replace("/* ANCHOR_METHODS */", anchor_methods)
            .replace("/* POPUP_LAYOUT_GUARD */", layout_guard)
            .replace("/* SELECT_DIALOG_METHODS */", chooser_methods)
            .replace("/* BEGIN_SELECTION */", source[begin:end])
            .replace("/* DOCUMENT_METHODS */", document_methods)
            .replace("/* ADAPTER_METHOD */", adapter_method)
        )
        subprocess.run(["java", "-ea", str(java)], check=True)
        cxx = directory / "extension_search.cc"
        cxx.write_text(
            (FIXTURES / "extension_search.cc.in").read_text()
            .replace("/* NATIVE_METHOD */", native_method)
        )
        binary = cxx.with_suffix("")
        subprocess.run(["c++", "-std=c++20", str(cxx), "-o", str(binary)], check=True)
        subprocess.run([str(binary)], check=True)
    return "PASS: extension popup picker lifecycle, SAF lookup and Android search selection"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("chromium_src", type=Path)
    print(verify_upstream(parser.parse_args().chromium_src))
