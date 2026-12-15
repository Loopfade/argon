"""Independent executions for both Android toolbar positions."""

POSITIONS = ("top", "bottom")
STATES = ("PASS", "FAIL", "NOT_RUN")


def missing_variant(reason="Нет результата отдельной конфигурации панели."):
    return {"status": "NOT_RUN", "actual": reason, "steps": [],
            "failed_expectation": None, "passed_expectations": [],
            "not_run_reason": "MISSING_RESULT", "position_verified": False}


def checked_observation(row, step_count, expectation_count):
    """Keep malformed adapter evidence visible, without inventing a failed assertion."""
    def valid(numbers, limit):
        return isinstance(numbers, (tuple, list)) and all(
            type(n) is int and 1 <= n <= limit for n in numbers)

    status = row.get("status")
    steps = row.get("steps", [])
    passed = row.get("passed_expectations", [])
    failed = row.get("failed_expectation")
    if (status in STATES and valid(steps, step_count) and valid(passed, expectation_count)
            and ((status == "FAIL" and type(failed) is int and 1 <= failed <= expectation_count
                  and failed not in passed)
                 or (status != "FAIL" and failed is None))
            and (status != "PASS" or set(steps) == set(range(1, step_count + 1)))
            and not (status == "NOT_RUN" and set(steps) == set(range(1, step_count + 1))
                     and set(passed) == set(range(1, expectation_count + 1)))):
        return row
    return {**row, "status": "NOT_RUN", "steps": [], "passed_expectations": [],
            "failed_expectation": None, "not_run_reason": "MISSING_RESULT",
            "actual": (f"Некорректные наблюдения адаптера: status={status!r}, steps={steps!r}, "
                       f"passed={passed!r}, failed={failed!r}. Исходное наблюдение: "
                       + str(row.get("actual", "")))}


def aggregate(rows):
    """Missing/unchecked cells cannot become PASS. Never inherit another cell."""
    if set(rows) - set(POSITIONS):
        raise ValueError("Unknown toolbar position")
    variants = {}
    for position in POSITIONS:
        row = dict(rows.get(position) or missing_variant())
        if row.get("status") not in STATES:
            raise ValueError("Invalid toolbar variant status")
        if row["status"] == "PASS" and row.get("position_verified") is not True:
            row = missing_variant("Положение адресной панели не подтверждено.")
        variants[position] = row
    values = list(variants.values())
    failed = next((v for v in values if v["status"] == "FAIL"), None)
    if failed:
        status = "FAIL"
    elif all(v["status"] == "PASS" for v in values):
        status = "PASS"
    else:
        status = "NOT_RUN"
    reason = None
    if status == "NOT_RUN":
        omissions = [v.get("not_run_reason") for v in values if v["status"] == "NOT_RUN"]
        reason = "MISSING_RESULT" if "MISSING_RESULT" in omissions else (
            omissions[0] if omissions and len(set(omissions)) == 1 else "PRECONDITION")
    return {"status": status,
            "actual": "\n".join(f"{p}: {r['status']} — {r['actual']}" for p, r in variants.items()),
            "steps": sorted(set.intersection(*(set(r["steps"]) for r in values))),
            "failed_expectation": (failed.get("failed_expectation") or 1) if failed else None,
            "passed_expectations": sorted(set.intersection(*(set(r["passed_expectations"]) for r in values))),
            "not_run_reason": reason, "toolbar_positions": variants}
