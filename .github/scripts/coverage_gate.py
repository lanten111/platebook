#!/usr/bin/env python3
"""Fail CI when unit-test coverage drops below the previous recorded run.

Usage: coverage_gate.py CURRENT_COVERAGE_JSON BASELINE_JSON
The baseline file is restored from the GitHub Actions cache before this step
and saved back afterwards (with a new cache key) when coverage did not drop.
"""
import json
import os
import sys


def _summary(line):
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def _total(data):
    totals = data.get("totals") or {}
    value = totals.get("percent_covered")
    if value is None and "percent_covered" in data:
        value = data.get("percent_covered")
    if value is None:
        display = str(totals.get("percent_covered_display") or "").rstrip("%")
        value = display
    return round(float(value), 2), totals


def main():
    if len(sys.argv) != 3:
        print("usage: coverage_gate.py CURRENT.json BASELINE.json", file=sys.stderr)
        return 2
    current_path, baseline_path = sys.argv[1], sys.argv[2]
    with open(current_path, encoding="utf-8") as fh:
        current, totals = _total(json.load(fh))

    previous = None
    if os.path.exists(baseline_path):
        try:
            with open(baseline_path, encoding="utf-8") as fh:
                previous, _ = _total(json.load(fh))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            print(f"Warning: could not read coverage baseline: {exc}")

    print(
        f"Coverage total (statements+branches): {current:.2f}% "
        f"({totals.get('covered_lines', '?')}/{totals.get('num_statements', '?')} statements, "
        f"{totals.get('covered_branches', '?')}/{totals.get('num_branches', '?')} branches)"
    )

    if previous is not None and current < previous:
        delta = current - previous
        message = (
            f"::error::Coverage dropped from {previous:.2f}% to {current:.2f}% "
            f"({delta:+.2f}%)"
        )
        print(message)
        _summary(
            f"- **Coverage gate:** FAILED — {current:.2f}% is lower than previous "
            f"{previous:.2f}% ({delta:+.2f}%)"
        )
        return 1

    if previous is None:
        print(f"Coverage gate: no previous baseline found; recording {current:.2f}% as baseline.")
        message = f"- **Coverage gate:** baseline recorded at {current:.2f}%"
    else:
        delta = current - previous
        print(f"Coverage gate passed: {current:.2f}% (previous {previous:.2f}%, {delta:+.2f}%)")
        message = (
            f"- **Coverage gate:** passed — {current:.2f}% vs previous "
            f"{previous:.2f}% ({delta:+.2f}%)"
        )
    _summary(message)

    baseline = {
        "percent_covered": current,
        "recorded_at": os.environ.get("GITHUB_SHA") or "",
        "run_id": os.environ.get("GITHUB_RUN_ID") or "",
    }
    os.makedirs(os.path.dirname(baseline_path) or ".", exist_ok=True)
    with open(baseline_path, "w", encoding="utf-8") as fh:
        json.dump(baseline, fh)
    return 0


if __name__ == "__main__":
    sys.exit(main())
