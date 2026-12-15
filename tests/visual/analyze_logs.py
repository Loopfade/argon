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


WORKER_BOUNDARY = re.compile(r"<<< ARGON WORKER worker-[1-4] >>>")


class ScanState:
    def __init__(self, report_id, selected):
        if len(set(selected)) != len(selected):
            raise ValueError("Duplicate case ID")
        self.scopes = {key: {"start": None, "end": None, "steps": [], "candidates": [],
                             "coverage": "NONE"} for key in selected}
        self.out = {"report_id": report_id, "cases": self.scopes, "unassigned": [], "marker_errors": []}
        self.active = self.step = None
        self.invalid = set()

    def error(self, n, reason, *keys):
        self.out["marker_errors"].append({"line": n, "reason": reason})
        self.invalid.update(key for key in keys if key in self.scopes)

    def boundary(self, n):
        if self.active is not None:
            self.error(n, "Missing END before worker boundary", self.active)
        self.active = self.step = None

    def marker(self, n, match):
        rid, key, event, number = match.groups()
        if rid != self.out["report_id"]:
            return
        if key not in self.scopes:
            self.error(n, "Unknown case", self.active)
            return
        row = self.scopes[key]
        if event == "BEGIN":
            if self.active is not None or row["start"] is not None or number:
                self.error(n, "Overlapping/duplicate BEGIN", self.active, key)
                return
            row["start"], self.active, self.step = n, key, None
        elif event == "STEP":
            if self.active != key or not number or int(number) in [x["number"] for x in row["steps"]]:
                self.error(n, "Invalid STEP", self.active, key)
                return
            self.step = int(number)
            row["steps"].append({"number": self.step, "line": n})
        else:
            if self.active != key or number:
                self.error(n, "Unmatched END", self.active, key)
                return
            row["end"], self.active, self.step = n, None, None

    def candidate(self, n, line, categories):
        if "ARGON_VISUAL report=" + self.out["report_id"] + " " in line:
            self.error(n, "Malformed marker", self.active)
            return
        if categories:
            candidate = {"line": n, "step": self.step, "categories": categories,
                         "excerpt": line.rstrip()[:500]}
            if "GAP" in categories and self.active:
                self.invalid.add(self.active)
            (self.scopes[self.active]["candidates"] if self.active else self.out["unassigned"]).append(candidate)

    def finish(self):
        if self.active:
            self.error(None, "Missing END", self.active)
        for key, row in self.scopes.items():
            if row["start"] is not None:
                row["coverage"] = "COMPLETE" if row["end"] is not None and key not in self.invalid else "PARTIAL"
        return self.out


def scan_many(lines, report_ids, selected):
    """Classify a stream once; reset incomplete intervals at every worker boundary."""
    if len(set(report_ids)) != len(report_ids):
        raise ValueError("Duplicate report ID")
    states = {rid: ScanState(rid, selected) for rid in report_ids}
    for n, line in enumerate(lines, 1):
        if WORKER_BOUNDARY.fullmatch(line.rstrip()):
            for state in states.values():
                state.boundary(n)
            continue
        match = MARKER.search(line.rstrip())
        if match:
            state = states.get(match.group(1))
            if state is not None:
                state.marker(n, match)
            continue
        categories = [name for name, rule in RULES if rule.search(line)]
        for state in states.values():
            state.candidate(n, line, categories)
    return {rid: state.finish() for rid, state in states.items()}


def scan(lines, report_id, selected):
    return scan_many(lines, [report_id], selected)[report_id]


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
