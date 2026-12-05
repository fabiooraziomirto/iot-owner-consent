# Protocol PI: physical board (registered 2026-12-05, approved by the user before any measurement)

One protocol, one harness version (frozen in `freeze/<stamp>-pi/` with sha256 of every script copied to the board), one data tree (`results/pi/`).
Board: Raspberry Pi 4 Model B rev 1.5 ("rasp"), 4 cores, 4 GB, Raspbian 9 (stretch), armv7l, systemd 232, Lightning-Rod 0.4.17
registered at IoTronic domain A (board 5233ed72-…), reached over Tailscale (direct path). Python 3.12.16 (uv standalone, not the
distribution's 3.5), packages pinned to the VM run environment (web3 7.16.0, eth-account 0.14.0, coincurve 21.0.0; native extensions
built on the board with the distribution's gcc 6.3, armv6 target). The ECDSA backend is recorded; a run without CoinCurveECCBackend is invalid.

## Claims and experiments
| Claim | Experiment | Pre-registered rule | Data |
|---|---|---|---|
| P1 On a physical constrained board, signing does not bound withdrawal at 1–12 s blocks (the paper's "the limit slows start-up, not signing"). | `campaigns/board_emul.py` unchanged, `--n 200`, label `pi4`, LR running, no other user load | Holds if p95 of `sign_grant`, `sign_tx` and `agent_op` are each < 1000 ms (the shortest block interval in the paper). Cold start reported, not judged. | `results/pi/emul/` |
| P2 A physical board can submit its local-placement transactions to N_p providers within one 12 s block, so a sequential board is not forced by the hardware (reference = parallel board). | `board_parallel.py worker` unchanged, run on the board; N_p ∈ {1,2,5,10,20}, 30 reps per (N_p, mode), seed 20261205; Hardhat automine chains on the testbed host (one per provider), reached over Tailscale | Holds if, at N_p = 20, the median `submit_all_ms` of `par` is < 12 000 ms and ≥ 95 % of trials have every provider ok. Per-provider CPU cost reported as in the paper (seq median submit / N_p). | `results/pi/parallel/` |
| P3 With Lightning-Rod as an unprivileged user and the owner agent as its own user, code that the hosting domain injects into Lightning-Rod cannot read the board key and can only obtain signatures through the agent's socket. | (a) baseline: stock LR (root) + agent installed → plugin injected through IoTronic domain A tries to read the key; (b) after the configuration change → same plugin; also `sudo -u iotronic` read of the key, socket `address`, socket `sign_digest`; (c) LR still operational as non-root: board online, plugin inject/start/call/remove succeeds | Binary outcomes, all reported. Expected: (a) key readable (stock install does not meet the assumption), (b) PermissionError on read, `address` ok, `sign_digest` refused, (c) all ok. Any other outcome is reported as is. | `results/pi/isolation/` |

## Fixed before the runs
- Order: P1 → P3(a) → configuration change → P3(b,c) → P1 repeated once under non-root LR (descriptive only) → P2.
- RTT board→host recorded before and after P2 (100 `eth_blockNumber` calls + ICMP); network time is part of P2 and stated as such, not subtracted.
- Board state recorded per run: `vcgencmd measure_temp`, `vcgencmd get_throttled`, loadavg, governor/frequency. A run with throttling flag set during measurement is reported and repeated once; both runs kept.
- Code: the v8 workspace agent (`agent.py` sha256 c80b6335…, uncommitted). The container runs of the paper used the committed
  revision f71dc408…; the diff only adds the `sponsored` placement, the `tx`/`grant` paths measured by P1/P2 are unchanged.
  `board_parallel.py` (dc4243aa…) and `lr_plugin_consent_via_agent.py` (e8320534…) are byte-identical to the container runs.
- The paper's container results (Table/text "Constrained board", "Can a constrained board submit in parallel?") are not changed; the physical board is added next to them. No threshold of the existing evaluation is touched.
- Paper edits only in a copy (`main-smartcomp2027-v9.tex`), numbers only via generated macros (`paper/gen5/macros-pi.tex`), environment described as final (no chronology).

## Not claimed
One board model, one OS image, one IoTronic domain, a Tailscale path to the chains (not a production WAN), development chains. No reliability over time. The agent's systemd unit is the systemd-232 variant (directives not supported by 232 are absent) and is reported as such. Root or physical access on the board still breaks board consent (unchanged limitation).

## Amendment A1 (registered 2026-12-05, before the run it governs): P2 harness v2
Reason: in both P2 runs with harness v1 (`board_parallel.py`, unchanged) 3/60 trials at N_p=20 failed with `RemoteDisconnected`. The diagnosis (`results/pi/diag/RESULT-RemoteDisconnected.md`) shows a client-side race: the worker reuses a pooled HTTP connection after ~5.9–6.0 s of idleness, when the test server (Hardhat on Node 22, idle timeout ~6 s) is closing it, and web3's `HTTPProvider` does not retry. It is a property of the harness and trial pacing, not of the board, the network path or the protocol.
Change (new files, v1 untouched): `campaigns/board_parallel_v2.py` differs from v1 only in that each provider's web3 uses an explicit `requests` session whose adapter retries a failed request **once** (urllib3 `Retry(total=1, backoff 0)`), and in that retries are counted per trial (`stale_retries`) and in total (`stale_retries_total`); `campaigns/pi/board_parallel_pi_v2.py` is the v1 wrapper pointing at it. Validation on the board at the idle gap that broke v1 (5.96 s, 120 requests): v1 session 91 failed, v2 session 0 failed with 103 counted retries (`results/pi/diag/validate-v2-retry.txt`).
Run: one run of P2 with harness v2, same parameters as v1 (N_p ∈ {1,2,5,10,20}, 30 reps per mode, seed 20261205, same shuffled order, same board and server host), in `results/pi/parallel-v2/`.
Rule: unchanged (N_p=20: median `submit_all_ms` of `par` < 12 000 ms and ≥ 95 % of trials with every provider ok). No threshold is touched. A retried request counts as ok only if the retry succeeded; the number of retries is reported next to the success rate.
Prediction written before the run: 0 failed trials; retries only at N_p=20 (and possibly N_p=10), a handful per run; medians within the v1 run-to-run spread (v1 runs 1 and 2: `par` 609/612 ms, `seq` 3 707/3 702 ms at N_p=20).
Reporting: the two v1 runs and the v2 run are all kept and all reported (v1: 95.0 % pooled, per-mode `seq` 90 % at N_p=20; v2 as measured). The retry is a harness measure against a test-server artefact; it is not claimed as board behaviour. A real RPC endpoint with a different idle timeout would not show this race at the same pacing.
Runtime: Pi under the same baseline load as before (node-red stopped, LR non-root, owner agent running).
