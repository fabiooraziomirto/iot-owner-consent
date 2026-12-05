# Protocol v8 (registered 2026-12-02, before the final campaign)

One protocol, one harness version (`campaigns/placement_v8.py`, runner `campaigns/run_v8_campaign.py`), one data tree (`results/v8/`).

## Claims and experiments
| Claim | Experiment | Data |
|---|---|---|
| C1 A sponsored local withdrawal reaches every provider as fast as a board that submits in parallel, with no board transaction and no funded board account on the provider chains. | `main`: N_p in {5,20}, 12 s blocks, arms direct_seq, direct_par, sponsored, light, auth | `results/v8/main` |
| C2 The authenticated replicated path (relayer + attestor + board-signed import) costs more than the light relay by the attestation round trip only; the board still sends one transaction per destination domain on its home chain. | same cells, arms light vs auth; attestor probe | `results/v8/main` |
| C3 Sensitivity: 2 s blocks; a 30 s unavailability of the relayer (light, auth) or of the sponsor, or of the attestor (auth). | `sens2`, `outage`, `outage_att` | `results/v8/{sens2,outage,outage_att}` |
| C4 Active sessions (Table IV): natural expiry vs per-call guard vs event guard, local direct, local sponsored, replicated light, replicated auth (1 h lease). | `campaigns/exposure_v8.py` | `results/v8/exposure` |

## Fixed before the runs
Seed 20261202 (order of repetitions and every block phase through `infra.phase_u`); 10 repetitions per cell; 2 withdrawals per repetition (each followed by an unmeasured re-declaration); relayer and sponsor poll/deliver with the same 1 s period; the board signs with its key directly (the owner agent's signing cost is measured separately, `board_parallel`). Measured quantity: time from the decision to the first observation (newHeads) of the block carrying the effect at the last provider; identical for all arms. Summaries: mean with 95 % bootstrap interval (10 000 resamples) over repetition-level means, medians and p95 over withdrawals, and paired per-repetition differences between arms. No threshold of the paper's model validation is changed; no new validation rule is introduced. Model predictions (sponsored: `T*N/(N+1)` plus the submission time; auth: light + attestation) are reported separately from measurements and never mixed.

## Not claimed
Single-message-per-relayer cells make the sequential and pipelined relayer coincide; the backlog dimension is Table III (unchanged data). Besu, netem and the physical board are not repeated for v8.
