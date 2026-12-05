"""Run the patched Chromium permission handlers with Android service doubles."""

from pathlib import Path
import subprocess
import tempfile

from android_upstream_regressions import methods


FIXTURE = Path(__file__).resolve().parent / "fixtures/android/pwa_permissions.cc.in"
MEDIA_CONTEXT = Path("chrome/browser/media/webrtc/media_stream_device_permission_context.cc")
PERMISSION_CONTEXT = Path("components/permissions/permission_context_base.cc")


def verify_upstream(src):
    source = FIXTURE.read_text().replace(
        "/* BASE_HANDLER */",
        methods(src, PERMISSION_CONTEXT, "void PermissionContextBase::NotifyPermissionSet("),
    ).replace(
        "/* MEDIA_HANDLERS */",
        methods(
            src, MEDIA_CONTEXT,
            "void MediaStreamDevicePermissionContext::NotifyPermissionSet(",
            "void MediaStreamDevicePermissionContext::OnAndroidPermissionDecided(",
        ),
    )
    with tempfile.TemporaryDirectory(prefix="argon-pwa-permissions-") as temporary:
        path = Path(temporary)
        case = path / "pwa_permissions.cc"
        case.write_text(source)
        binary = path / "pwa_permissions"
        subprocess.run(["c++", "-std=c++20", str(case), "-o", str(binary)], check=True)
        subprocess.run([str(binary)], check=True)
    return "PASS: Android PWA permission decisions before site persistence and after OS prompts"
