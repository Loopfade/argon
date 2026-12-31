"""Wait for the requested PWA in the foreground before opening the native menu."""

import argparse
import json
import re
from pathlib import Path
import time
from types import SimpleNamespace
from urllib.parse import urlsplit

from android_adapter import Android, Unavailable


INSTALL_LABELS = ("airhorner", "squoosh", "pwa-today")

# Chromium components/webapps/browser/android/webapk/webapk_types.h
INSTALL_HISTOGRAM = "WebApk.Install.InstallResult"
INSTALL_ERRORS = {
    1: "FAILURE", 2: "PROBABLE_FAILURE", 3: "NO_INSTALLER", 4: "SERVER_URL_INVALID",
    5: "SERVER_ERROR", 6: "REQUEST_TIMEOUT", 7: "REQUEST_INVALID",
    8: "NOT_ENOUGH_SPACE", 9: "ICON_HASHER_ERROR", 11: "INSTALL_ALREADY_IN_PROGRESS",
}


def install_snapshot(device):
    # A missing UMA histogram before the first installation means zero samples.
    pid = device.process_id()
    if not pid.isdigit():
        return None
    samples = device.cdp("Browser.getHistograms", {"query": INSTALL_HISTOGRAM})["histograms"]
    if device.process_id() != pid:
        return None
    for sample in samples:
        if sample["name"] == INSTALL_HISTOGRAM:
            return {"pid": pid, "count": sample["count"], "sum": sample["sum"]}
    return {"pid": pid, "count": 0, "sum": 0}


def record_install_failure(run, case, label):
    path = run.dir / case / f"{label}-installability.json"
    device = None
    try:
        evidence = json.loads(path.read_text(encoding="utf-8"))
        before = evidence.get("webapk_before")
        if not before:
            return
        device = Android(run, case)
        after = install_snapshot(device)
        if not after or before["pid"] != after["pid"] or after["count"] != before["count"] + 1:
            return
        # UMA is process-wide. Only attribute a single new sample to this attempt.
        error = INSTALL_ERRORS.get(after["sum"] - before["sum"])
        if error:
            evidence.update(webapk_after=after, webapk_error=error)
            path.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
            return error
    except (Unavailable, ValueError, KeyError, TypeError, OSError):
        # Missing diagnostics must not override the actual Android outcome.
        return
    finally:
        if device is not None:
            device.disconnect_devtools()


def origin(url):
    parsed = urlsplit(url)
    return parsed.scheme, parsed.hostname, parsed.port or 443


def shortcut_diagnostic(folder, url, *, baseline=False):
    """Distinguish a reported WebAPK install failure from a shortcut-only prompt."""
    # Read only this Maestro install attempt. An older worker log may include
    # unrelated sites or the same site under another toolbar configuration.
    message = f"Failed to install WebAPK for '{url}'"
    site = urlsplit(url)
    root_url = site._replace(path="/", query="", fragment="").geturl()
    prefix = "install-*/" if baseline else ""
    for path in folder.glob(prefix + "*/install-pwa/logs/device-logcat.txt"):
        attempt = path.parents[3]
        label = attempt.name.removeprefix("install-") if baseline else attempt.name
        root = folder / "baseline" if baseline else folder.parent
        try:
            evidence = json.loads((root / f"{label}-installability.json").read_text())
        except (OSError, ValueError):
            evidence = {}
        code = evidence.get("webapk_error") if isinstance(evidence, dict) else None
        reason = f" ({code})" if code in INSTALL_ERRORS.values() else ""
        # Chromium may log the manifest start URL with a launch query instead of the entry
        # path. Require the same browser PID, site and a confirmed UMA error.
        after = evidence.get("webapk_after") if isinstance(evidence, dict) else None
        pid = after.get("pid") if isinstance(after, dict) else None
        try:
            with path.open(encoding="utf-8", errors="replace") as log:
                for line in log:
                    if "chromium" not in line or "INFO:CONSOLE" not in line:
                        continue
                    if message not in line:
                        if not (baseline and reason and isinstance(pid, str) and pid.isdigit()
                                and re.search(r"I/chromium\(\s*" + pid + r"\)", line)
                                and re.search(
                                    r"Failed to install WebAPK for '" + re.escape(root_url)
                                    + r"""(?:\?[^'\s]*)?'", source: """ + re.escape(root_url),
                                    line)):
                            continue
                    detail = f"Chromium сообщил об ошибке установки WebAPK для {url}{reason}. Android предложил ярлык."
                    if baseline and code == "SERVER_URL_INVALID":
                        detail += " У базовой сборки нет корректного адреса службы выпуска WebAPK."
                    return detail
        except OSError:
            continue
    return f"Для {url} Android предложил ярлык. Установка WebAPK не подтверждена."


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
        if label in INSTALL_LABELS:
            evidence["webapk_before"] = install_snapshot(device)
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
    parser.add_argument("label", choices=INSTALL_LABELS)
    parser.add_argument("url")
    parser.add_argument("--shortcut", action="store_true")
    args = parser.parse_args()
    run = SimpleNamespace(dir=args.reports)
    if args.shortcut:
        record_install_failure(run, "baseline", args.label)
    else:
        prepare_install(run, "baseline", args.label, args.url)
