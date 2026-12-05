# Symbolic models: status (not part of the paper's claims)

The paper states that I1--I3 are manual arguments over contract guards, not a machine-checked proof. The Tamarin
models in this directory are supplementary: they predate the replicated-grant variant, the owner agent and the use-time
guard, and cover the import message and the provider-local lease check only.

Re-run on 2026-11-18 with tamarin-prover 1.10.0 / maude 3.1, one lemma per invocation, heuristic C
(`RERUN_RESULTS.tsv`, 300 s cap; logs in `logs/`): **10 of 16 lemmas verified**, 6 not decided within the cap.
The six were retried with the default heuristic (300 s, `RERUN_DEFAULT.tsv`) and with heuristic C and a 1800 s cap
(`RERUN_LONG.tsv`); none terminated.

| Not decided | Model | Note |
|---|---|---|
| `accepted_sequences_strictly_increase` | onboarding_core | needs transitive closure of the natural-number order along an unbounded chain; the atomic per-update lemmas verify |
| `onboarding_import_requires_board_signature` | onboarding | recorded as verified in an earlier campaign with a different counter encoding; not reproduced in this re-run |
| `no_double_import_same_sequence` | onboarding | the equivalent state subsystem (`onboarding_core`) verifies |
| `cross_stack_independence_exists` | onboarding | no counterexample found |
| `local_board_withdrawal_blocks_future_leases` | leasing | open |
| `local_relation_withdrawal_blocks_future_leases` | leasing | open |

Reproduce: `LANG=C.UTF-8 ./run_all.sh` (UTF-8 locale required: the files contain non-ASCII characters).
