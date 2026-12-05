# P2: physical Raspberry Pi 4 submits its local-placement transactions to N_p provider chains (2026-12-05 09:51-09:57 UTC)
Unchanged `board_parallel.py worker` on the board (agent as a separate process, plugin logic forward/submit); Hardhat automine chains on the testbed host,
bound to its Tailscale address only; 30 repetitions per (N_p, mode), seed 20261205, order shuffled. Network time is part of the measurement (not subtracted):
Pi -> host ICMP 41.3 ms (before) / 41.4 ms (after), RPC eth_blockNumber median 49.0 / 48.8 ms. Board: temp 28-43 C, `throttled=0x0` at every sample, governor ondemand.
Host load average ~30 on 16 cores at start (chains run there; recorded in the manifest).
| N_p | mode | ok trials | submit median (p95) ms | receipts median (p95) ms |
|---|---|---|---|---|
| 1 | seq | 30/30 | 136.6 (141.1) | 191.2 (195.6) |
| 1 | par | 30/30 | 137.5 (141.2) | 192.4 (196.7) |
| 2 | seq | 30/30 | 325.0 (333.6) | 380.6 (389.2) |
| 2 | par | 30/30 | 174.7 (193.0) | 228.6 (246.0) |
| 5 | seq | 30/30 | 872.4 (903.8) | 928.3 (959.5) |
| 5 | par | 30/30 | 229.7 (304.3) | 283.7 (354.0) |
| 10 | seq | 30/30 | 1770.1 (1865.5) | 1824.6 (1921.3) |
| 10 | par | 30/30 | 357.6 (426.9) | 408.1 (478.1) |
| 20 | seq | 27/30 | 3706.9 (3977.2) | 3761.3 (4080.2) |
| 20 | par | 30/30 | 609.0 (633.6) | 658.8 (685.8) |
Per-provider cost, sequential (median submit / N_p): 137, 163, 175, 177, 185 ms. Parallel speed-up at N_p=20: 6.1x. Peak RSS: worker 47 MB, agent 47 MB.
## Pre-registered rules
1. median `submit_all_ms` of `par` at N_p=20 < 12 000 ms: 609.0 ms -> HOLDS (sequential, 3 707 ms, would also fit in one 12 s block).
2. >= 95 % of trials with every provider ok at N_p=20: the rule does not say whether it pools the two modes. Pooled (60 trials): 57/60 = 95.0 % -> holds at the boundary.
   Per mode: par 30/30 = 100 % holds; seq 27/30 = 90 % does NOT. Over the whole campaign: 297/300 = 99.0 %.
## The three failed trials (all sequential, N_p=20; trials 21, 34, 47 of 60)
Each is one transport error `ConnectionError(RemoteDisconnected)` on one of the first three providers (index 0, 2, 1); the other 19 providers succeeded. No signing or agent error.
No such error at N_p <= 10 or in parallel. Cause NOT established (hypothesis: a reused keep-alive HTTP connection closed by the node after ~3.7 s idle in the sequential round; not tested).
Not re-run, not removed from the denominator.
## Difference from the container result
The container (0.25 CPU, localhost, no network delay) found ~1 s for 20 providers in both modes and concluded that parallelism does not help because the work is CPU-bound.
On the physical board over a 41 ms link the work is latency-bound (about four RPC round trips per provider): parallel is 6.1x faster. The "does not help" statement holds only without network latency.

## Status update (same day, 11:00 UTC)
The cause of the three failed trials was established afterwards: `../diag/RESULT-RemoteDisconnected.md`. A second v1 run (`../parallel-run2/`) and a run with harness v2 (`../parallel-v2/`, Amendment A1) exist; all three are consolidated in `../P2-consolidated-result.md`. The paragraph "Cause NOT established" above is kept as written at the time.
