#!/usr/bin/env python3
"""Allocate the extension toolbar's width on Chromium phones."""
import argparse
from pathlib import Path

from apply_homepage import replace_once

PHONE = Path("chrome/browser/ui/android/toolbar/java/src/org/chromium/chrome/browser/toolbar/top/ToolbarPhone.java")
IMPORT = "import org.chromium.chrome.browser.toolbar.download_button.DownloadButtonCoordinator;"
FIELD = "    private ViewGroup mToolbarButtonsContainer;"
MEASURE_BEFORE = "    protected void onMeasure(int widthMeasureSpec, int heightMeasureSpec) {\n        // In case the call came from the handler after we destroyed the dependencies, skip the work\n        // that could touch the already destroyed objects.\n        if (mDestroyChecker.isDestroyed()) {\n            super.onMeasure(widthMeasureSpec, heightMeasureSpec);\n            return;\n        }\n        if (!mDisableLocationBarRelayout) {\n            super.onMeasure(widthMeasureSpec, heightMeasureSpec);\n\n            boolean changed =\n                    layoutLocationBarWithoutAnimationExpansion(\n                            MeasureSpec.getSize(widthMeasureSpec));\n            boolean shouldSkipTransition =\n                    !changed\n                            && ChromeFeatureList.sBottomControlsJankImprovement.isEnabled()\n                            && !isLocationBarShownInNtp()\n                            && !mUrlFocusChangeInProgress\n                            && mUrlExpansionFraction == 0f\n                            && !mOptionalButtonAnimationRunning;\n            // Avoid URL expansion while in or transitioning to/from tab switcher.\n            // updateUrlExpansionAnimation() is called for these states via\n            // setTabSwitcherMode()/onTabSwitcherTransitionFinished() ->\n            // updateVisualsForLocationBarState()\n            if (!isInTabSwitcherMode() && !shouldSkipTransition) {\n                invokeTransition();\n            }\n            if (!changed) return;\n        } else {\n            updateUnfocusedLocationBarLayoutParams();\n        }\n\n        super.onMeasure(widthMeasureSpec, heightMeasureSpec);\n    }"
MEASURE_AFTER = MEASURE_BEFORE.replace("            super.onMeasure(widthMeasureSpec, heightMeasureSpec);\n\n            boolean changed =", "            super.onMeasure(widthMeasureSpec, heightMeasureSpec);\n            if (mArgonExtensionsToolbarCoordinator != null) {\n                allocateArgonExtensionWidth(MeasureSpec.getSize(widthMeasureSpec));\n                super.onMeasure(widthMeasureSpec, heightMeasureSpec);\n            }\n\n            boolean changed =", 1).replace(
    "        } else {\n            updateUnfocusedLocationBarLayoutParams();\n        }",
    "        } else {\n"
    "            if (mArgonExtensionsToolbarCoordinator != null) {\n"
    "                super.onMeasure(widthMeasureSpec, heightMeasureSpec);\n"
    "                allocateArgonExtensionWidth(MeasureSpec.getSize(widthMeasureSpec));\n"
    "                super.onMeasure(widthMeasureSpec, heightMeasureSpec);\n"
    "                if (!updateUnfocusedLocationBarLayoutParams()) return;\n"
    "            } else {\n"
    "                updateUnfocusedLocationBarLayoutParams();\n"
    "            }\n"
    "        }", 1)
HELPER = "    @Override\n    public void setExtensionsToolbarCoordinator(\n            @Nullable ExtensionsToolbarCoordinator coordinator) {\n        mArgonExtensionsToolbarCoordinator = coordinator;\n        requestLayout();\n    }\n\n    private void allocateArgonExtensionWidth(int toolbarWidth) {\n        var coordinator = mArgonExtensionsToolbarCoordinator;\n        if (coordinator == null || mToolbarButtonsContainer == null) return;\n\n        int fixedWidth = getBoundsAfterAccountingForLeftButton()\n                + mToolbarButtonsContainer.getPaddingLeft()\n                + mToolbarButtonsContainer.getPaddingRight();\n        for (int i = 0; i < mToolbarButtonsContainer.getChildCount(); i++) {\n            View child = mToolbarButtonsContainer.getChildAt(i);\n            if (child.getVisibility() == GONE || child.getId() == R.id.extensions_toolbar_container) {\n                continue;\n            }\n            fixedWidth += child.getMeasuredWidth();\n            if (child.getLayoutParams() instanceof MarginLayoutParams margins) {\n                fixedWidth += margins.leftMargin + margins.rightMargin;\n            }\n        }\n        // Reserve room for the URL text, the site-status icon and location-bar padding\n        // only while the location bar is actually shown. On Argon Home / NTP at rest\n        // the omnibox is hidden, so reserving 96 dp starves pinned extensions on narrow phones.\n        int reserve = isLocationBarCurrentlyShown()\n                ? Math.round(96f * getResources().getDisplayMetrics().density)\n                : 0;\n        int available = Math.max(0, toolbarWidth - fixedWidth - reserve);\n        // Keep Chromium's popup and menu priority; the action-list consumer places\n        // pinned actions that do not fit in the menu without changing their pin state.\n        available = Math.max(0, available\n                - coordinator.getPoppedOutActionWidthConsumer().updateVisibility(available));\n        available = Math.max(0, available\n                - coordinator.getMenuButtonWidthConsumer().updateVisibility(available));\n        available = Math.max(0, available\n                - coordinator.getRequestAccessButtonWidthConsumer().updateVisibility(available));\n        coordinator.getActionListWidthConsumer().updateVisibility(available);\n    }\n\n"


def patch_phone(source):
    source = replace_once(source, IMPORT, IMPORT + "\nimport org.chromium.chrome.browser.toolbar.extensions.ExtensionsToolbarCoordinator;")
    source = replace_once(source, FIELD, FIELD + "\n    private @Nullable ExtensionsToolbarCoordinator mArgonExtensionsToolbarCoordinator;")
    return replace_once(source, "    @Override\n" + MEASURE_BEFORE, HELPER + "    @Override\n" + MEASURE_AFTER)


def apply(src):
    path = src / PHONE
    path.write_text(patch_phone(path.read_text(encoding="utf-8")), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chromium-src", type=Path, required=True)
    apply(parser.parse_args().chromium_src)
