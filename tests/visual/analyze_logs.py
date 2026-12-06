#!/usr/bin/env python3
"""Find log candidates in marked case intervals; never infer a test verdict."""
import argparse
import json
from pathlib import Path
import re

MARKER = re.compile(r"ARGON_VISUAL report=([\w-]+) case=([\w-]+) event=(BEGIN|STEP|END)(?: step=([1-9]\d*))?\s*$")
RULES = [(name, re.compile(pattern, re.I)) for name, pattern in [
    ("CRASH", r"FATAL EXCEPTION|Fatal signal \d+|Abort message:|Check failed:|SIGSEGV|SIGABRT"),
    ("ANR", r"\bANR in\b|Input dispatching timed out|Application Not Responding"),
    ("RENDERER", r"RenderProcessGone|renderer.*(?:crash|process gone|process died)|SadTab|GPU process.*crash"),
    ("TLS", r"ERR_CERT_|ERR_SSL_|SSLHandshakeException|certificate verify failed"),
    ("MEDIA", r"(?:MediaCodec|AudioTrack|MediaSession|audio focus).*(?:error|failed|denied)"),
    ("WEB", r"Uncaught \w*Error|Unhandled Promise|pageerror|ERR_(?:CONNECTION|NAME_NOT_RESOLVED|INTERNET_DISCONNECTED|TIMED_OUT)"),
    ("EXCEPTION", r"\b[\w.]+(?:Exception|Error)\b"),
    ("GAP", r"logcat.*(?:dropped|unexpected EOF|read failure)|(?:dropped|lost) \d+ (?:log )?messages"),
    ("LEVEL", r"\s[EW]\s+[^:]+:|\b(?:ERROR|WARNING|WARN)\b"),
]]


def scan(lines, report_id, selected):
    if len(set(selected)) != len(selected):
        raise ValueError("Duplicate case ID")
    scopes = {key: {"start": None, "end": None, "steps": [], "candidates": [],
                    "coverage": "NONE"} for key in selected}
    out = {"report_id": report_id, "cases": scopes, "unassigned": [], "marker_errors": []}
    active, step = None, None
    invalid = set()

    def error(n, reason, *keys):
        out["marker_errors"].append({"line": n, "reason": reason})
        invalid.update(key for key in keys if key in scopes)

    for n, line in enumerate(lines, 1):
        m = MARKER.search(line.rstrip())
        if m:
            rid, key, event, number = m.groups()
            if rid != report_id:
                continue
            if key not in scopes:
                error(n, "Unknown case", active)
                continue
            row = scopes[key]
            if event == "BEGIN":
                if active is not None or row["start"] is not None or number:
                    error(n, "Overlapping/duplicate BEGIN", active, key)
                    continue
                row["start"], active, step = n, key, None
            elif event == "STEP":
                if active != key or not number or int(number) in [x["number"] for x in row["steps"]]:
                    error(n, "Invalid STEP", active, key)
                    continue
                step = int(number)
                row["steps"].append({"number": step, "line": n})
            else:
                if active != key or number:
                    error(n, "Unmatched END", active, key)
                    continue
                row["end"], active, step = n, None, None
            continue
        if "ARGON_VISUAL report=" + report_id + " " in line:
            error(n, "Malformed marker", active)
            continue
        categories = [name for name, rule in RULES if rule.search(line)]
        if categories:
            candidate = {"line": n, "step": step, "categories": categories,
                         "excerpt": line.rstrip()[:500]}
            if "GAP" in categories and active:
                invalid.add(active)
            (scopes[active]["candidates"] if active else out["unassigned"]).append(candidate)
    if active:
        error(None, "Missing END", active)
    for key, row in scopes.items():
        if row["start"] is not None:
            row["coverage"] = "COMPLETE" if row["end"] is not None and key not in invalid else "PARTIAL"
    return out


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--log", type=Path, required=True)
    p.add_argument("--report-id", required=True)
    p.add_argument("--case-id", action="append", required=True)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    if a.log.is_file():
        with a.log.open(encoding="utf-8", errors="replace") as stream:
            result = scan(stream, a.report_id, a.case_id)
    else:
        result = scan([], a.report_id, a.case_id)
        result["marker_errors"].append({"line": None, "reason": "Missing log"})
    a.output.parent.mkdir(parents=True, exist_ok=True)
    a.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
