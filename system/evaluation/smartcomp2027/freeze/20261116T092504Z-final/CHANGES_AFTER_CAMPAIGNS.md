Code changes after the post-review freeze (contract bytecode IDENTICAL, see bytecode.json):
- campaigns/infra.py, campaigns/revocation.py, campaigns/latency.py: automine -> 1 s interval switch now uses
  evm_setAutomine/evm_setIntervalMining and fails on RPC error (previous hardhat_* methods are unsupported and were silently ignored,
  so earlier "interval" runs were automine; archived in results/superseded-wrong-mining-method). The main (automine) campaign,
  gas, faults and automine latency never executed this branch.
- baseline_service/app.py + campaigns/latency.py: /admin now requires a shared token (header). Automine latency data were collected
  before this change; /admin is setup-only and outside every timed phase. Re-verified by a 2-cycle run after the change.
- workspace/chain/test/SmartcompReplicatedConsent.test.ts: +2 tests (one-prefix-per-grant semantics; publisher input validation). Suite: 243 passing.
- analysis/make_tables.py, status.sh: reporting only.
Runner retry (run_revocation_campaign.py) re-executed two repetitions whose node failed to start ("node exited early"); the failed
attempts are kept as record.attempt1.json next to the final record.

Revision phase 1 (2026-11-16), analysis/reporting only, no new campaign:
- analysis/revocation_analysis.py: new primary metric import_window_s (first withdrawal confirmation at the source ->
  last withdrawal observed imported by the 20 ms provider poller). The previous stale_window_s (send time of the last
  admitted request) is kept as a lower bound; it is quantized at 1/R, which made B=10 look shorter than B=0 at 1 req/s.
- analysis/make_tables.py: table for import_window_s.
- workspace/chain/scripts/smartcomp-gas.ts: device id / prefix as env parameters (default unchanged). Rerun with the
  14-char prefix of the paired benchmark -> results/gas/gas-prefix14.csv (original gas.csv kept). Consent matching costs
  ~2,609 gas per character of the matched prefix (measured: 130,791 / 156,885 / 162,099 for prefixes of 4 / 14 / 16).

Withdrawal-timing fix (2026-11-16), campaigns re-run:
- campaigns/revocation.py: per-chain block watchers (eth_subscribe newHeads, polling fallback) for the whole repetition;
  withdrawals of the three arms sent concurrently; withdrawal confirmation = first observation of its block; admitted
  leases timed by their block; withdrawal imports timed by GrantImported blocks; K in directory names.
- campaigns/run_revocation_campaign.py: K explicit; new "decouple" grid (R x K at B=10, O in {0,30}).
- campaigns/lag_check.py: chain-anchored validation (no local admission mined after withdrawal; no replicated admission
  mined after import).
- analysis/revocation_analysis.py: late_admitted, chain_window_s, request latency median/p95; grouping by K.
