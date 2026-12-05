# Results of the P2 remote onboarding core

Model: `onboarding_core.spthy`. Environment: `tamarin-prover 1.10.0`,
`maude 3.1`.

The core uses `builtins: natural-numbers` and the restriction
`GreaterThan(seq,last) ==> last ⊏ seq`. This directly represents the
Solidity guard `message.sequence > lastAppliedSequenceByObject[...]`: the
first message may have any positive natural sequence (the Solidity slot
starts at zero), and gaps are allowed.

The channel is intentionally fully adversarial and the core contains no
signatures. For dedup/monotonicity it is therefore an over-approximation: a
safety result does not depend on the adversary being able to produce valid signatures.

| Lemma | Command | Outcome |
| --- | --- | --- |
| `core_reachable` | `--prove=core_reachable --heuristic=C` | verified, 5 steps, 0.77 s |
| `no_double_import_same_digest` | `--prove=no_double_import_same_digest --heuristic=C` | verified, 140 steps, 1.93 s |
| `every_highwater_update_is_strict` | `--prove=every_highwater_update_is_strict --heuristic=C` | verified, 5 steps, 0.95 s |
| `highwater_predecessor_was_imported` | `--prove=highwater_predecessor_was_imported --heuristic=C` | verified, 20 steps, 1.01 s |
| `cross_object_independence_exists` | `--prove=cross_object_independence_exists --heuristic=C` | verified, 8 steps, 0.97 s |
| `accepted_sequences_strictly_increase` | `--prove=accepted_sequences_strictly_increase` | open: `C` and `I` exceed 30 s without a counterexample |

The open lemma requires the transitive closure of the natural order along an
unbounded chain of transitions. The green atomic lemma already verifies the
exact guard on every update and the provenance lemma links every subsequent
update to a previous import of the same object. Reusing them does not yet
automatically close the global induction within 30 s; the
next step is a targeted proof script/tactic, not a return to the consecutive
semantics.

A diagnostic attempt to replace `In` with a rule that directly generated
arbitrary messages was discarded: unbound `nat` variables
make that rule not well-formed in Tamarin. The current file therefore uses
the standard public channel and all the results reported above are
obtained with green well-formedness checks.

These results do not yet authorize the claim "P2 fully
machine-checked": they attest digest dedup and independence between object keys in the
exact core with respect to sequence gaps.
