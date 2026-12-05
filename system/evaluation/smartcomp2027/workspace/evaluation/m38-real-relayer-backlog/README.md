# M38 — Revocation under backlog with real relayer/attestor (objection 1)

Responds to objection 1 of `paper/REVIEW_CURRENT_8PAGES.md`: M37 (`evaluation/m37-revocation-under-backlog/`)
runs in-process, on a single Hardhat network, with a hand-written relay loop — it never exercises
the real relayer (`relayer/app/chain_relayer.py`) or the real attestor (`relayer/attestor/service.py`), nor
the mandatory board authorization end-to-end. M37 is left intact as a historical dataset.

## Topology

Two independent, ephemeral `hardhat node` processes, on ports verified free before use
(never a fixed port presumed free — see `evaluation/incidents/2026-09-12-*.md` for the reason).
Different mnemonics for the two networks (same pattern as `deploy/test-federation-e2e.sh`), to keep
the identities of domains A/B visibly distinct. Deployment via `chain/scripts/deploy.ts` with
`DEPLOYMENTS_DIR` (not the four full Docker Compose contracts — they are not needed for this test).
The real attestor (`relayer/attestor/service.py`) and the real relayer
(`relayer/app/chain_relayer.py::ChainRelayer.poll_events`) are started as separate Python processes,
never an in-process substitute.

## Prerequisite fixed in this milestone (gate 2b)

Direct reading of the code (not just hypotheses) confirmed two real problems before running
any scenario:

1. `_relay_pending_events`/`_flush_outbox` interrupted the entire batch at the first non-terminal
   failure, also blocking independent objects in the same cycle — fixed in
   `relayer/app/chain_relayer.py` (no `break`, each message attempted independently).
2. The `BoardConsentRevoked` branch of `_applyCrossDomainMessage` reverted on a consent that was never
   mirrored/already inactive — fixed in `FederationConsent.sol` (idempotent no-op, event
   `BoardConsentRevokeSuperseded` instead of a revert).

Both fixes are verified with dedicated unit tests (`EXPC_BoardConsentRevokeIdempotent.test.ts`,
Hardhat suite 182/182) *before* being re-verified here end-to-end against the real relayer/attestor.

## Scenario (a) — review priority

Declaration and revocation of the target board's consent, both submitted **before** the
relayer/attestor are even started (backlog guaranteed by construction, not by timing).
Independent "filler" boards declare consent in the same period, to verify that the
head-of-line blocking does not affect them. Only after all this are the real attestor and relayer started
and convergence observed.

**Expected outcome and rationale (derived by reading the code, then verified live)**:
the attestor refuses to sign the target board's declaration (its content no longer matches
the current source state, which is already revoked) — non-terminal, it stays in the queue forever (the
consent is genuinely superseded, there is nothing wrong with refusing it forever). The revocation
of the same board, instead, is correctly signed by the attestor (the source state confirms the
revocation) and is applied at the destination as an idempotent no-op (fix 2), not a revert. The filler boards
converge normally, without being blocked by the permanently blocked message of the
target board (fix 1).

## Files

- `run-scenario-a.sh` — end-to-end orchestrator (setup, daemon startup, convergence check).
- `results/` — output of each run (final state, outbox content, relayer/attestor logs).

## Results of the frozen campaign of 13 September

The `run-campaign.sh 30` campaign completed the eight families A--H,
in sequence and on ephemeral Hardhat nodes. `results/campaign-aggregate.json`
reports 30/30 expected outcomes for each family; D and E contain two
crash/failure sub-variants in the same run. Family G had seven
pre-freeze diagnostic attempts, five of which were timeouts during a host load
spike before the scenario logic started. Those attempts
are preserved and declared in the aggregate, but are not part of the frozen
series, which was re-run with an increased setup timeout and completed 30/30.

In scenario A, with the gate 2b fixes (per-object draining and idempotent
revocation) applied:

- The target board's consent **never converges at the destination** (`remoteBoardConsents`
  stays `{stackId:"", active:false}`) — correct: the content was already superseded when
  the attestor first examined it, and the attestor legitimately refuses to
  sign it forever (verified against the real source state, not a mock).
- Its revocation **does not fail** (before this milestone it would have reverted: "Consent
  never mirrored") — applied as an idempotent no-op, consistent with the absence of state to
  revoke at the destination.
- The two independent "filler" boards **converge correctly and without delay** — they are
  never blocked by the permanently blocked message of the target board.
- In the two historical runs the outbox contained the target declaration, genuinely superseded.
  In the third run (`scenario-a-20260912T204754Z.json`), executed after the explicit
  classification of the attestor's content mismatch as terminal, the final outbox is empty: the
  superseded declare is explicitly discarded instead of being retried indefinitely. In both
  cases the fillers converge and the target remains inactive; the results must not be aggregated as if they
  had the same relayer version.

**Empirical discovery not anticipated by reading the code alone**: the first attempt at this
scenario (before a third fix) showed the filler boards' declarations — already successfully applied
in the first cycle — being repeatedly re-queued at every subsequent cycle, with the error
`"Board authorization nonce already used"`. Cause: `submitCrossDomainMessageWithBoardAuth`
verifies the board nonce (`_verifyBoardAuth`, which consumes it) **before** the
sequence/hash-dedup check (`_verifyAdminAttestationAndReserveSequence`) — a retry of a message already
successfully applied therefore fails with a revert message different from the two that
`_is_terminal_relay_error` recognized as terminal. Fixed by adding this third string
to the set recognized as terminal (`relayer/app/chain_relayer.py`), motivated by the fact that
the atomic semantics of Solidity transactions guarantee that this string can appear only
if a previous submission has already fully succeeded. This bug would not have emerged from a
static analysis of the code alone — only real execution against the real relayer/attestor/contract
made it visible, exactly the reason this milestone exists.

## Declared scope

Besides A, the campaign includes: B (invalidates a federated onboarding after
mirrored revocation), C (immediate local revocation during relay
unavailability), D (relayer crash before and after submission), E (attestor and destination
RPC temporarily unavailable), F (reordering/duplicates across objects
directly at the contract), G (lagging checkpoint and replay), H (corrupted
outbox, with explicit halt). F is deliberately a boundary test of the
contract, not a test of the relayer's ordering. Taken together, the
scenarios show the expected security outcomes for these failures in an
ephemeral testbed; they do not measure an availability or latency SLO nor the termination of
already active leasing sessions.
