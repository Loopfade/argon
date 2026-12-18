"""Regression for phone extension width allocation on the pinned ToolbarPhone."""
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import apply_phone_extension_toolbar as patch


class PhoneExtensionToolbarTests(unittest.TestCase):
    def test_patch_is_idempotent_and_rejects_changed_upstream(self):
        original = "\n".join((patch.IMPORT, patch.FIELD, "    @Override", patch.MEASURE_BEFORE))
        modified = patch.patch_phone(original)
        self.assertEqual(patch.patch_phone(modified), modified)
        self.assertIn("allocateArgonExtensionWidth(MeasureSpec.getSize(widthMeasureSpec));", modified)
        self.assertIn(patch.HELPER, modified)
        with self.assertRaises(ValueError):
            patch.patch_phone(original.replace("if (!mDisableLocationBarRelayout)", "if (true)"))

    @unittest.skipUnless(shutil.which("javac") and shutil.which("java"), "requires JDK")
    def test_width_budget_preserves_controls_and_overflows_pins(self):
        # Compile and execute the exact production helper. Android measurement and
        # Chromium width consumers are represented at their API boundaries.
        harness = r"""
public class PhoneToolbarWidthFlow {
    @interface Override {}
    @interface Nullable {}
    static final int GONE=8;
    static class R { static class id { static final int extensions_toolbar_container=99; } }
    static class MarginLayoutParams { int leftMargin, rightMargin; }
    static class View {
        int id, width, visibility;
        View(int i, int w) { id=i; width=w; }
        int getId(){return id;} int getMeasuredWidth(){return width;}
        int getVisibility(){return visibility;}
        Object getLayoutParams(){return new MarginLayoutParams();}
    }
    static class ViewGroup {
        View[] children={new View(1,104),new View(2,96),new View(3,96),new View(99,960)};
        int getChildCount(){return children.length;} View getChildAt(int i){return children[i];}
        int getPaddingLeft(){return 0;} int getPaddingRight(){return 0;}
    }
    static class Metrics { float density=2f; }
    static class Resources { Metrics getDisplayMetrics(){return new Metrics();} }
    Resources getResources(){return new Resources();}
    int getBoundsAfterAccountingForLeftButton(){return 96;}
    void requestLayout(){}
    ViewGroup mToolbarButtonsContainer=new ViewGroup();
    interface Consumer { int updateVisibility(int available); }
    static class ExtensionsToolbarCoordinator {
        int pins=10, visible, menu, popup, budget;
        Consumer getPoppedOutActionWidthConsumer(){return a->Math.min(popup,a);}
        Consumer getMenuButtonWidthConsumer(){return a->menu=a>=96?96:0;}
        Consumer getRequestAccessButtonWidthConsumer(){return a->0;}
        Consumer getActionListWidthConsumer(){return a->{budget=a;visible=Math.min(pins,a/96);return visible*96;};}
    }
    ExtensionsToolbarCoordinator mArgonExtensionsToolbarCoordinator;
""" + patch.HELPER + r"""
    static void require(boolean value){if(!value)throw new AssertionError();}
    public static void main(String[] args) {
        var phone=new PhoneToolbarWidthFlow();
        var c=new ExtensionsToolbarCoordinator();
        phone.setExtensionsToolbarCoordinator(c);
        phone.allocateArgonExtensionWidth(720);
        require(c.menu==96 && c.visible==0 && c.budget==40 && c.pins==10);
        phone.allocateArgonExtensionWidth(640);
        require(c.menu==0 && c.visible==0 && c.pins==10);
        // The menu keeps priority at the one-icon boundary, even with a popup.
        phone.allocateArgonExtensionWidth(775);
        require(c.menu==96 && c.visible==0 && c.budget==95);
        phone.allocateArgonExtensionWidth(776);
        require(c.visible==1 && c.budget==96);
        c.popup=96;
        phone.allocateArgonExtensionWidth(776);
        require(c.visible==0 && c.menu==96 && c.budget==0 && c.pins==10);
        phone.mToolbarButtonsContainer.children[1].visibility=GONE;
        phone.allocateArgonExtensionWidth(776);
        require(c.visible==1 && c.budget==96);
        phone.mToolbarButtonsContainer.children[1].visibility=0;
        c.popup=0;
        phone.allocateArgonExtensionWidth(824);
        require(c.menu==96 && c.visible==1 && c.pins==10);
        phone.allocateArgonExtensionWidth(320);
        require(c.budget==0 && c.visible==0);
        phone.allocateArgonExtensionWidth(1600);
        require(c.visible>1 && c.pins==10);
        phone.setExtensionsToolbarCoordinator(null);
        phone.allocateArgonExtensionWidth(720);
    }
}
"""
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "PhoneToolbarWidthFlow.java"
            path.write_text(harness, encoding="utf-8")
            subprocess.run(["javac", str(path)], check=True, capture_output=True, text=True)
            subprocess.run(["java", "-cp", temp, "PhoneToolbarWidthFlow"], check=True,
                           capture_output=True, text=True)
