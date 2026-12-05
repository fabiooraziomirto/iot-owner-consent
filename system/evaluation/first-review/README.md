# Curated successful experiments — 2026-09-12/13

This directory is a small, non-duplicating hand-off of the successful,
paper-eligible experiment artifacts from 12--13 September 2026.  Each entry
is a symbolic link to its canonical raw artifact; no result has been copied,
rewritten, or merged here.

## Included evidence

| Link | Canonical result | Verified outcome |
|---|---|---|
| `m17-final.log` | Final 13 September campaign log | All scenarios completed with the expected outcome. |
| `m21-scenario-01-final/` | Dedicated final rerun | Board-level revocation: 30/30 `applied`. |
| `m23-final/` | Final 13 September campaign | 480 expected results without unexpected errors. |
| `m27-final/` | Frozen candidate campaign | Federated leasing: 420/420 expected outcomes. |
| `m33-final/` | Frozen candidate campaign | Bootstrap: 30/30 successful end-to-end attempts. |
| `m34-final/` | Frozen candidate campaign | Cross-domain retrieve: 30/30 successful attempts. |
| `m36/` | 12 September gas sweep | 120 measurements (six K values times 20 trials). |
| `m37/` | 12 September backlog campaign | 80 valid revocation repetitions, with event-level records. |
| `m38-aggregate.json` | 13 September real-relayer campaign aggregate | Eight scenario families, 30/30 expected outcomes each. |
| `m21-results-clean.csv`, `m22-results-clean.csv` | Deterministic extracts from canonical raw CSVs | 90 complete M21 rows and 90 complete M22 rows; see `M21_M22_CLEAN_DATASET.md`. |

## Deliberately excluded

- All smoke, debug, aborted, and superseded `extended/` directories.
- M22 raw artifacts are not linked wholesale: the clean extract retains the
  final complete sequences, while its documented state-growth gas confound
  remains explicitly marked in the extract documentation.
- The full M21 directory from the 14:06 run: scenario 01 had an interruption
  there.  The later dedicated 30/30 rerun is linked instead.
- M17 is linked as the final campaign log rather than its cumulative CSV,
  whose rows include earlier attempts.

The source paths and their limitations remain authoritative.  This index
does not convert exploratory diagnostics into successful experiments.
