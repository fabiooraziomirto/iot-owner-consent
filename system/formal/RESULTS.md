# Workstream A results — remote onboarding

Campaign date: 2026-09-13. Environment: `tamarin-prover 1.10.0`,
`maude 3.1`.

## Model

`onboarding.spthy` models the remote onboarding path of Eq. 1:
registration of the remote attestor, signed and domain-separated board consent,
admin attestation, application to the mirror with linear state, and approval
bound to the local relation.

The two previous fixes were diagnosed as modelling defects,
not as defects of the implemented protocol:

1. board and admin signatures without domain separation allowed reusing an admin
   signature as a board signature when the identities were unified;
2. multiple initializations of the same logical slot allowed two independent
   generations with the same sequence.

The file now uses Tamarin's native multiset counter (`'zero'` and `n + '1'`).
In the minimal equivalent subsystem, this encoding verifies non-repetition
in 0.54 s (22 steps). The previous free constructor `s/1` did not reach the
lemma search: partial evaluation endlessly enumerated
`MirrorState(..., s^k('zero'))`.

## Lemma status

| Lemma | Status | Note |
| --- | --- | --- |
| `onboarding_reachable` | verified in the previous campaign | reachability of approval |
| `onboarding_import_requires_board_signature` | verified in the previous campaign with the domain-separated signature model | to be rerun after the counter conversion |
| `onboarding_approval_requires_local_relation` | verified in the previous campaign | to be rerun after the counter conversion |
| `no_double_import_same_sequence` | open in the full model | the equivalent state subsystem verifies; the full model requires further search guidance |
| `cross_stack_independence_exists` | open in the full model | no counterexample found |

A complete verification of P2 must not be cited in the paper until the last two rows
are closed with a reproducible Tamarin output.

## Commands

```bash
cd s4t-trust-hpc-main
tamarin-prover --parse-only formal/onboarding.spthy
tamarin-prover --prove=no_double_import_same_sequence formal/onboarding.spthy
tamarin-prover --prove=cross_stack_independence_exists formal/onboarding.spthy
```

Campaigns that do not terminate must be run with an external timeout and reported
as such, together with the maximum observed memory. They are not evidence of a proof
nor of a counterexample.
