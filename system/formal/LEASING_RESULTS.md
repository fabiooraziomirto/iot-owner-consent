# Workstream A results — provider-side leasing

Model: `leasing.spthy`. Environment: `tamarin-prover 1.10.0`, `maude 3.1`.

The model is separate from `onboarding.spthy` to mirror the real boundary:
`LeasingRegistry` evaluates the board's consent and the provider's relation
in its own local state. It does not model as a security guarantee either the RPC
Gateway towards a remote chain or the termination of an already started session.

## Results obtained

| Lemma | Command | Outcome |
| --- | --- | --- |
| `federated_lease_reachable` | initial campaign, before the fix of the local slot | to be re-run |
| `lease_verification_requires_consumer_signature` | `--prove=lease_verification_requires_consumer_signature --heuristic=C` | verified, 6 steps, 0.42 s |
| `lease_authorization_requires_verified_request` | `--prove=lease_authorization_requires_verified_request --heuristic=C` | verified, 3 steps, 0.35 s |

The two authorization lemmas are compositional: the verified request
requires the consumer's signature on the exact content (barring compromise), and
every authorization consumes a verified request.

## Local revocation (P3)

During formalization a necessary correction of the model emerged:
a restriction that made the *declaration* unique illegitimately prevented
a reactivation after revocation. The model now uses a linear `inactive/active`
slot for each mapping, with uniqueness enforced only on the slot
initialization. The P3 formulas therefore correctly express that
a lease after the revocation requires a new intermediate declaration.

`local_board_withdrawal_blocks_future_leases` and
`local_relation_withdrawal_blocks_future_leases` remain open. Their
content is deliberately narrow: they admit only authorizations
following a new declaration in the same local state; they do not assert remote
delivery or termination of an already existing lease/session.

The automatic proofs with heuristics `C` and `I` did not terminate within 60 s
even though the deconstructions are complete (`12` cases). No counterexample was found
and no restriction encoding the desired result was introduced.
The next step is an inductive/manual guide
on the linear fact `BoardConsentActive` / `ProviderRelationActive`, not a
change to the semantics of the model.
