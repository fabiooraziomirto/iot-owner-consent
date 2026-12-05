#!/usr/bin/env python3
"""Aggregates the M38 30-repetition campaign: success/attempts, timeout vs terminal
failures (from campaign-summary-*.csv exit codes) and latency percentiles (from the
per-repetition JSON records in results/records/, which are emitted only on a
completed run -- not on a shell-level timeout kill).

Scenario "g" is special-cased: its first campaign-summary CSV (...075650Z.csv) holds
a pre-freeze aborted attempt (7 reps under a 180s scenario timeout that proved too
tight under a transient host-load spike -- see run-campaign.sh's 2026-09-13 comment);
the config was changed (timeout raised to 300s) before the valid 30-repetition run in
...102234Z.csv. Per the freeze rule in CONSOLIDATION_GAP_MATRIX.md, only repetitions
run under one frozen config count toward a scenario's n=30 -- so the aborted attempt
is reported separately, never merged into or silently dropped from the ledger.
"""
import csv
import glob
import json
import os
import statistics
import sys

RESULTS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "results")
RECORDS_DIR = os.path.join(RESULTS_DIR, "records")

# Pre-freeze aborted attempt: scenario g, timeout=180s, superseded before the frozen
# 30-rep run. Excluded from the frozen-campaign ledger, reported separately.
ABORTED_PRE_FREEZE = {
    ("g", "campaign-summary-20260913T075650Z.csv"),
}
# JSON records inherit no CSV/config tag, so the same pre-freeze exclusion is applied by
# runId prefix: the frozen 30-rep run for g started at this runId, anything earlier is the
# aborted 180s-timeout attempt (see ABORTED_PRE_FREEZE above).
FROZEN_RUNID_FLOOR = {"g": "20260913T102234Z"}


def load_csv_rows():
    rows = []  # (scenario, repetition, exit_code, duration_s, source_csv)
    for path in sorted(glob.glob(os.path.join(RESULTS_DIR, "campaign-summary-*.csv"))):
        fname = os.path.basename(path)
        with open(path, newline="") as f:
            for r in csv.DictReader(f):
                rows.append((r["scenario"], int(r["repetition"]), int(r["exit_code"]),
                             int(r["duration_s"]), fname))
    return rows


def classify_exit(code):
    if code == 0:
        return "pass"
    if code == 124:
        return "timeout"  # killed by `timeout`: infra/transient, not a protocol verdict
    return "terminal_error"


def percentile(values, p):
    if not values:
        return None
    values = sorted(values)
    k = (len(values) - 1) * p
    f, c = int(k), min(int(k) + 1, len(values) - 1)
    if f == c:
        return values[f]
    return values[f] + (values[c] - values[f]) * (k - f)


def load_json_records():
    """Returns {scenario_letter: {variant_or_None: [record, ...]}}."""
    by_scenario = {}
    for path in glob.glob(os.path.join(RECORDS_DIR, "M38-*.json")):
        with open(path) as f:
            rec = json.load(f)
        tag = rec["scenario"]  # e.g. "M38-A", "M38-D-after-sign", "M38-E-dest-rpc"
        parts = tag.split("-", 2)
        letter = parts[1].lower()
        variant = parts[2] if len(parts) > 2 else None
        rec["_runId"] = rec.get("runId", "")
        floor = FROZEN_RUNID_FLOOR.get(letter)
        if floor and rec["_runId"] < floor:
            continue
        by_scenario.setdefault(letter, {}).setdefault(variant, []).append(rec)
    return by_scenario


def main():
    csv_rows = load_csv_rows()
    json_records = load_json_records()

    scenarios = sorted(set(r[0] for r in csv_rows))
    report = {}

    for s in scenarios:
        frozen_rows = [r for r in csv_rows if r[0] == s and (s, r[4]) not in ABORTED_PRE_FREEZE]
        aborted_rows = [r for r in csv_rows if r[0] == s and (s, r[4]) in ABORTED_PRE_FREEZE]

        outcomes = [classify_exit(r[2]) for r in frozen_rows]
        n = len(frozen_rows)
        n_pass = outcomes.count("pass")
        n_timeout = outcomes.count("timeout")
        n_terminal = outcomes.count("terminal_error")
        wall_s = [r[3] for r in frozen_rows]

        variants = json_records.get(s, {None: []})
        variant_stats = {}
        for variant, recs in variants.items():
            durations = [rec["durationMs"] for rec in recs]
            attempts = [rec["attempts"] for rec in recs]
            variant_stats[variant] = {
                "n_records": len(recs),
                "duration_ms_median": percentile(durations, 0.5),
                "duration_ms_p95": percentile(durations, 0.95),
                "duration_ms_max": max(durations) if durations else None,
                "attempts_median": percentile(attempts, 0.5),
                "attempts_max": max(attempts) if attempts else None,
            }

        report[s] = {
            "n": n,
            "n_pass": n_pass,
            "n_timeout": n_timeout,
            "n_terminal_error": n_terminal,
            "wall_s_median": percentile(wall_s, 0.5),
            "wall_s_p95": percentile(wall_s, 0.95),
            "wall_s_max": max(wall_s) if wall_s else None,
            "variants": variant_stats,
            "aborted_pre_freeze": {
                "n": len(aborted_rows),
                "n_pass": sum(1 for r in aborted_rows if r[2] == 0),
                "n_timeout": sum(1 for r in aborted_rows if r[2] == 124),
                "note": "pre-freeze diagnostic attempt at scenario_timeout=180s, "
                        "superseded by scenario_timeout=300s before the frozen 30-rep run "
                        "(see run-campaign.sh 2026-09-13 comment)"
                        if aborted_rows else None,
            } if aborted_rows else None,
        }

    return report


def print_report(report):
    print(f"{'scn':<4}{'n':>4}{'pass':>6}{'timeout':>9}{'terminal':>10}"
          f"{'wall_med_s':>12}{'wall_p95_s':>12}{'wall_max_s':>12}")
    for s, r in report.items():
        print(f"{s:<4}{r['n']:>4}{r['n_pass']:>6}{r['n_timeout']:>9}{r['n_terminal_error']:>10}"
              f"{r['wall_s_median']:>12.1f}{r['wall_s_p95']:>12.1f}{r['wall_s_max']:>12.1f}")
        for variant, vs in r["variants"].items():
            label = f"  variant={variant}" if variant else "  (records)"
            if vs["n_records"] == 0:
                continue
            print(f"{label:<28}n={vs['n_records']:<4} "
                  f"latency_ms median={vs['duration_ms_median']:.1f} "
                  f"p95={vs['duration_ms_p95']:.1f} max={vs['duration_ms_max']:.1f} "
                  f"attempts median={vs['attempts_median']:.1f} max={vs['attempts_max']}")
        if r["aborted_pre_freeze"]:
            ap = r["aborted_pre_freeze"]
            print(f"  [excluded, pre-freeze] n={ap['n']} pass={ap['n_pass']} "
                  f"timeout={ap['n_timeout']} -- {ap['note']}")
    total_n = sum(r["n"] for r in report.values())
    total_pass = sum(r["n_pass"] for r in report.values())
    print(f"\nTOTAL frozen-campaign repetitions: {total_n}, pass: {total_pass}, "
          f"fail: {total_n - total_pass}")


if __name__ == "__main__":
    report = main()
    print_report(report)
    out_path = os.path.join(RESULTS_DIR, "campaign-aggregate.json")
    with open(out_path, "w") as f:
        json.dump(report, f, indent=2, sort_keys=True)
    print(f"\nWritten: {out_path}", file=sys.stderr)
