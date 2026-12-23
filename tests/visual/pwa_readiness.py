"""Wait for the requested PWA in the foreground before opening the native menu."""

import argparse
import json
from pathlib import Path
import time
from types import SimpleNamespace
from urllib.parse import urlsplit

from android_adapter import Android, Unavailable


def origin(url):
    parsed = urlsplit(url)
    return parsed.scheme, parsed.hostname, parsed.port or 443


def inspect_site(device, url, evidence):
    expected = origin(url)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        for page in device.tabs():
            if origin(page["url"]) != expected:
                continue
            device.use_tab(page["id"])
            state = device.evaluate("""(() => ({
                visible: document.visibilityState === 'visible',
                complete: document.readyState === 'complete',
                secure: isSecureContext,
                linked: !!document.querySelector('link[rel~=manifest]'),
                worker: !!navigator.serviceWorker?.controller
            }))()""")
            if not state or not state["visible"]:
                continue
            evidence["document"] = state
            if not all(state[key] for key in ("complete", "secure", "linked")):
                break
            manifest = device.cdp("Page.getAppManifest")
            evidence["manifest_loaded"] = bool(manifest.get("data"))
            if evidence["manifest_loaded"]:
                result = device.cdp("Page.getInstallabilityErrors")
                errors = [item["errorId"] for item in result["installabilityErrors"]]
                evidence["installability_errors"] = errors
                if not errors:
                    # First visits can have an active worker but no controller until reload.
                    # Never reload the test page or require a worker for manifest-only PWAs.
                    if state.get("worker") is False and deadline - time.monotonic() >= 3:
                        active = device.evaluate("""(async () => {
                            if (!navigator.serviceWorker) return false;
                            return Promise.race([
                                navigator.serviceWorker.ready.then(r => !!r.active),
                                new Promise(resolve => setTimeout(() => resolve(false), 3000))
                            ]);
                        })()""")
                        evidence["active_registration"] = bool(active)
                    return True
            break
        time.sleep(1)
    return False


def prepare_install(run, case, label, url):
    # The Android package and the native UI remain authoritative. Older builds
    # may not implement the experimental DevTools installability commands.
    device = Android(run, case)
    evidence = {"ready": False}
    try:
        try:
            packages = set(device.shell("pm", "list", "packages", timeout=5).splitlines())
            for package in ("com.google.android.gms", "com.android.vending"):
                evidence[package] = "package:" + package in packages
        except Unavailable:
            evidence["packages_unavailable"] = True
        evidence["ready"] = inspect_site(device, url, evidence)
    except (Unavailable, ValueError, KeyError, TypeError, OSError) as exc:
        evidence["probe_error"] = type(exc).__name__
    finally:
        device.disconnect_devtools()
    path = device.folder / f"{label}-installability.json"
    try:
        path.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
    except OSError:
        print("Не удалось сохранить диагностику установки PWA.", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", type=Path)
    parser.add_argument("label", choices=("airhorner", "pwa-today"))
    parser.add_argument("url")
    args = parser.parse_args()
    prepare_install(SimpleNamespace(dir=args.reports), "baseline", args.label, args.url)
