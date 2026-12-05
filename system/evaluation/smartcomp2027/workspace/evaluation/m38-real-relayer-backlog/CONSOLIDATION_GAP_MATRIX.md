# M38 — consolidation matrix (2026-09-13, updated)

**Status 2026-09-13 (30-repetitions/scenario campaign completed)**: all 8 scenarios were
executed for 30 repetitions each under a frozen configuration (source commit
`2cb7691`, unchanged throughout the campaign) -- **240/240 pass, 0 timeouts, 0 terminal errors**.
Full detail, latencies (median/p95/max) and attempt counts per scenario are in
`results/campaign-aggregate.json`, produced by `aggregate_campaign.py` (new script, it reads
`results/campaign-summary-*.csv` for outcomes/exit codes and `results/records/*.json` for the
detailed latencies). Summary table:

| Scenario | n | pass | timeout | terminal | wall p95 (s) | latency p95 (ms) | max attempts |
|---|---|---|---|---|---|---|---|
| A | 30 | 30 | 0 | 0 | 36.0 | 3.0 | 3 |
| B | 30 | 30 | 0 | 0 | 44.0 | 3.0 | 2 |
| C | 30 | 30 | 0 | 0 | 38.0 | 12072.1 | 2 |
| D (after-sign) | 30 | 30 | 0 | 0 | 44.0 | 10848.3 | 2 |
| D (after-submit) | 30 | 30 | 0 | 0 | 44.0 | 10868.2 | 2 |
| E (attestor) | 30 | 30 | 0 | 0 | 52.0 | 16451.0 | 2 |
| E (dest-rpc) | 30 | 30 | 0 | 0 | 52.0 | 13473.8 | 2 |
| F | 30 | 30 | 0 | 0 | 20.5 | 0.0 | 4 |
| G | 30 | 30 | 0 | 0 | 41.0 | 23545.2 | 2 |
| H | 30 | 30 | 0 | 0 | 14.0 | 1225.2 | 1 |

**Pre-freeze incident, excluded from the denominator for an explicit reason (never silently
discarded)**: the first attempt of scenario G (7 repetitions, `results/campaign-summary-
20260913T075650Z.csv`, rows `g,3`..`g,7`) suffered 5 timeouts on a `scenario_timeout` of 180s,
caused by a host load spike (load average ~552/16 cores) due to orphaned Hardhat processes
accumulated from previously interrupted campaigns -- not a protocol defect (rep1 and
rep2 had passed cleanly; the logs of the timed-out runs show the driver still waiting for the
two fresh Hardhat nodes to become reachable, never reaching the scenario logic).
The timeout was raised to 300s in `run-campaign.sh` (dated comment 2026-09-13 in the script) *before*
relaunching G from scratch with 30 clean repetitions -- those 7 attempts therefore remain a run with a
different configuration (timeout not yet frozen), reported here for transparency but not
mixed into the frozen-campaign denominator of G (`aggregate_campaign.py::ABORTED_PRE_FREEZE`).

**Status 2026-09-12 (extension session, unchanged)**: all 8 scenarios have an
executable driver and were verified with a diagnostic test (n=1) on the current version of the
code -- see `run-scenario-{a..h}.sh`. None of the 8 diagnostic tests required more than one
attempt to pass, with one real exception found by executing (not just reading) the
"corrupted outbox" scenario: `poll_events()` in `relayer/app/chain_relayer.py` swallowed
`RelayerStateCorruptionError` in the generic `except Exception` branch, continuing to retry
forever instead of stopping with an explicit error -- fixed (new dedicated branch,
re-raises the exception, file never overwritten) and re-verified. "Withdrawal" (scenario 3) does not
exist as an ABI function -- mapped to `matchBoardConsent`/`revokeBoardConsent` (immediate local
effect on A) vs `matchCrossDomainConsent`/`remoteBoardConsents` (mirrored state on B,
relayer-dependent) -- see the comment at the top of `run-scenario-c.sh`.

This matrix separates evidence already produced, automated coverage and work still
needed before presenting M38 as a complete campaign. All the scenarios listed here
must use two ephemeral Hardhat nodes, the real Python relayer and attestor,
per-run state directories and mandatory board signatures; they must not point to `deploy/domain-*`.

| Plan scenario | Status as of 2026-09-13 | Current evidence/code | Closing action | Acceptance criterion |
|---|---|---|---|---|
| Declare + revoke before the first polling | **n=30/30 pass, 0 failures** | `run-scenario-a.sh`, standard JSON records, aggregated in `results/campaign-aggregate.json` | Closed | target inactive, fillers active, no silent loss -- verified on 30/30 |
| Revocation after import and approval | **n=30/30 pass, 0 failures** | `run-scenario-b.sh`, standard JSON records | Closed | new approval/renew rejected; persistent state reconciled -- verified on 30/30 |
| Relay unavailable during withdrawal | **n=30/30 pass, 0 failures** | `run-scenario-c.sh` (maps "withdrawal" to local matchBoardConsent vs mirrored matchCrossDomainConsent -- see the comment at the top of the script) | Closed | immediate local rejection independent of the relayer; remote state observed stale before, convergent after -- verified on 30/30 |
| Crash before submission and after commit | **n=30/30 pass on both variants (after-sign, after-submit), 0 failures** | `run-scenario-d.sh` + two test hooks in `chain_relayer.py` (`RELAYER_TEST_CRASH_POINT`, inert by default) | Closed | no loss and no double application -- verified on 30/30 per variant: after_submit converges without duplicating, terminal dedup on retry |
| RPC/attestor temporarily unavailable | **n=30/30 pass on both variants (attestor, dest-rpc), 0 failures** | `run-scenario-e.sh` (SIGSTOP/SIGCONT on the real attestor and on the real node B, never mocks) | Closed | messages persist and converge after restore -- verified on 30/30 per variant |
| Reordering, duplicates, object interleaving | **n=30/30 pass, 0 failures** | `run-scenario-f.sh` (controlled delivery via `evaluation/m17/lib/craft_submit.py`, per-object isolation verified end-to-end) | Closed | no stale reactivation; isolation between objects; duplicate rejected by dedup -- verified on 30/30 |
| Lagging checkpoint | **n=30/30 pass, 0 failures (after one pre-freeze attempt aborted by an infrastructure timeout, see note above)** | `run-scenario-g.sh` (backdated checkpoint, distinct from the reset-to-0 already verified in M17 sc.7) | Closed | safe replay of the history, new event applied, no duplicates -- verified on 30/30 |
| Corrupted outbox | **n=30/30 pass, 0 failures**; real fix applied in the 2026-09-12 session | `run-scenario-h.sh`; `chain_relayer.py::poll_events` now re-raises `RelayerStateCorruptionError` instead of swallowing it (before: silent infinite loop, never an explicit exit) | Closed | explicit error (exit=1), file preserved byte-for-byte, never interpreted as an empty queue -- verified on 30/30 |

## Measurement and freeze rules

- The driver must emit one JSON record per repetition: monotonic source commit,
  attempt/application/remote-restore, outcome, classified errors, attempts and outbox
  size.
- Poll `1 s`; experimental timeout `60 s` after restore. These are testbed parameters.
- First one diagnostic run per scenario; after any fixes, freeze commit, images,
  configuration, bytecode, ABI and dependencies and launch 30 replicas per scenario.
- Failures remain in the CSVs and in the denominator. Terminal and transient errors must be
  distinct columns, not inferred after the fact from the logs.
- **Closed 2026-09-13**: 30-repetitions/scenario campaign executed for all 8 scenarios
  (240 runs in total under frozen config, commit `2cb7691`). Automatic aggregation in
  `aggregate_campaign.py` -> `results/campaign-aggregate.json`. One pre-freeze attempt for
  scenario G (7 runs at timeout=180s, 5 failed due to host overload) was excluded from the
  denominator for an explicit configuration change (not for convenience) -- see the
  dedicated note at the top of this file.

## Inventory to preserve

When this matrix was created, the worktree contains uncommitted changes to domain
configurations, M27/M34 results, relayer, plugin and three untracked `evaluation/extended/*`
directories. They pre-date this consolidation and must not be implicitly included in the
freeze; the release manifest will have to enumerate only the artifacts actually used.
