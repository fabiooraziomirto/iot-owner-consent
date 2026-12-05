#!/usr/bin/env python3
"""Deterministically aggregate M38 raw JSON records.

The input directory is intentionally explicit: historical or diagnostic runs are not
implicitly discovered. Only files named ``raw-*.json`` are included.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from statistics import median


def percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    rank = (len(ordered) - 1) * p
    lo, hi = math.floor(rank), math.ceil(rank)
    if lo == hi:
        return ordered[lo]
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (rank - lo)


def load_records(directory: Path) -> list[dict]:
    records = []
    for path in sorted(directory.glob("raw-*.json")):
        value = json.loads(path.read_text())
        if not isinstance(value, dict):
            raise ValueError(f"{path} is not a JSON object")
        value["_source"] = path.name
        records.append(value)
    return records


def summarize(records: list[dict]) -> str:
    groups: dict[str, list[dict]] = {}
    for record in records:
        groups.setdefault(str(record.get("scenario", "unknown")), []).append(record)
    lines = [
        "# M38 summary (generated from raw records)",
        "",
        "| Scenario | n | success | failure | timeout | median latency (ms) | p95 (ms) | max (ms) | error categories |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for scenario in sorted(groups):
        rows = groups[scenario]
        latencies = [float(r["latency_ms"]) for r in rows if r.get("latency_ms") is not None]
        errors: dict[str, int] = {}
        for row in rows:
            category = str(row.get("error_category", "none"))
            errors[category] = errors.get(category, 0) + 1
        success = sum(r.get("outcome") == "success" for r in rows)
        failure = sum(r.get("outcome") == "failure" for r in rows)
        timeout = sum(r.get("outcome") == "timeout" for r in rows)
        fmt = lambda x: "-" if x is None else f"{x:.2f}"
        lines.append(
            f"| {scenario} | {len(rows)} | {success} | {failure} | {timeout} | "
            f"{fmt(median(latencies) if latencies else None)} | {fmt(percentile(latencies, .95))} | "
            f"{fmt(max(latencies) if latencies else None)} | "
            f"{', '.join(f'{k}={errors[k]}' for k in sorted(errors))} |"
        )
    lines += ["", f"Total records: {len(records)}", ""]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("raw_directory", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.write_text(summarize(load_records(args.raw_directory)))


if __name__ == "__main__":
    main()
