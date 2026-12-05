# P2 consolidated result: three runs on the physical Raspberry Pi 4 (2026-12-05)

Runs: harness v1 (`board_parallel.py`, unchanged) twice (`parallel/` 09:50 UTC, `parallel-run2/` 10:01 UTC) and harness v2 (`board_parallel_v2.py`, one counted retry on a closed pooled connection; registered as Amendment A1 in `protocol/PROTOCOL_pi.md`) once (`parallel-v2/` 10:19 UTC). Same seed 20261205, same shuffled order, 30 repetitions per mode, same board, same chain host. All three are kept.

| N_p | v1 run 1 ok / seq / par (ms) | v1 run 2 ok / seq / par | v2 ok / seq / par | v2 retries |
|---|---|---|---|---|
| 1 | 60/60 / 137 / 137 | 60/60 / 137 / 137 | 60/60 / 137 / 138 | 0 |
| 2 | 60/60 / 325 / 175 | 60/60 / 324 / 172 | 60/60 / 322 / 173 | 0 |
| 5 | 60/60 / 872 / 230 | 60/60 / 891 / 256 | 60/60 / 840 / 233 | 0 |
| 10 | 60/60 / 1770 / 358 | 60/60 / 1830 / 356 | 60/60 / 1783 / 330 | 0 |
| 20 | 57/60 / 3707 / 609 | 57/60 / 3701 / 612 | 60/60 / 3722 / 575 | 0 |

Pre-registered rules at N_p=20: (1) median `par` submit < 12 000 ms: v1 609 and 612 ms, v2 575 ms, holds in all three. (2) >= 95 % of trials with every provider ok: v1 57/60 (95.0 %) in both runs (per mode: seq 27/30, par 30/30 in run 1; seq 28/30, par 29/30 in run 2), v2 60/60.
v1 failures: `ConnectionError(RemoteDisconnected)` on one provider per failed trial, six trials in two runs, see `diag/RESULT-RemoteDisconnected.md` (idle-connection race with the test server, window 5.90-5.98 s of idleness). v2 recorded 0 retries; the v2 run therefore neither confirms nor refutes the retry's effect, which `diag/validate-v2-retry.txt` shows in isolation (5.96 s idle gap: v1 session 91/120 failed, v2 session 0/120 with 103 retries).
Network: Pi -> chain host ICMP 41-42 ms, RPC `eth_blockNumber` median 49 ms (before and after each run); board 26-46 C, `throttled=0x0` at every sample.
