# Mapping between the Solidity implementation and the Tamarin models

This document defines the verifiable scope of Workstream A. An
entry is **modelled** only if it appears as a state, premise or action in the
indicated Tamarin file; an **assumed** entry is not passed off as a
proven property.

## Remote onboarding (`FederationConsent`)

| Implementation | Concrete effect | Status in the model | Required action |
| --- | --- | --- | --- |
| `submitCrossDomainMessage` / `submitCrossDomainMessageWithBoardAuth`, lines 545-674 | atomic transition: verifies, reserves replay/sequence, applies message | partial in `onboarding.spthy` | keep a single atomic rule in the final model |
| `trustedRemoteSigner`, `_verifyAdminAttestationAndReserveSequence`, 866-894 | EIP-712 signature of the registered admin | modelled | keep admin signature and compromise separate |
| `_verifyBoardAuth`, 807-825 | board signature, board nonce, deadline and destination binding | partial | add board nonce, deadline and chain/contract binding; the current model covers only the signature and tagged content |
| `processedMessages[digest]`, 406 and 878-891 | each administrative digest is accepted at most once | absent | add a linear slot `unprocessed/processed` per digest |
| `lastAppliedSequenceByObject`, 442 and 879-891 | `sequence > high-water mark`, not necessarily consecutive | approximated | replace the consecutive chain with a strict-order model or provide a proven refinement lemma |
| `_objectKey`, 829-851 | BoardConsent per `(board,stack)`, DeviceIdentity per `deviceId` | only simplified BoardConsent | separate both types and reproduce the effective key |
| `_applyCrossDomainMessage`, 899-967 | mirror, revocations, identity replacement and self-healing | partial | add DeviceIdentity and the deactivation of the previous identity |

### Correctness decision for P2

The contract accepts sequence gaps (`>`), while the first Tamarin version
admits only the immediate successor. The latter cannot be called "the complete
model of the implementation". The final model must therefore choose one
of the following two routes:

1. directly model a strict order and the maximum per object key; or
2. keep the consecutive subsystem only as an abstraction and prove a
   refinement: every contract acceptance relevant to P2 projects onto a
   trace of the abstraction without creating replay or rollback.

Route 1 is preferable for the paper's claim. Route 2 is acceptable
only if the refinement lemma and its scope are included in the results.

## Provider-side leasing (`LeasingRegistry`)

| Implementation | Concrete effect | Status in the model | Required action |
| --- | --- | --- | --- |
| `_authorizeLeaseRequest`, 194-223 | atomic verification of op, recipient, clock, policy, nonce and signature | partial in `leasing.spthy` | add op, recipient, policy and nonce; treat the clock as an explicit assumption |
| `usedLeaseNonce`, 84 and 211/220 | per-consumer nonce consumed only once | absent | linear slot for `(consumer,nonce)` |
| `_authorizeGatewayChecks`, 242-253 | device approved, provider relation, device-board binding, board consent | partial | keep all four premises in the final atomic step |
| `matchBoardConsent`, `FederationConsent.sol:338` | consent per stack/prefix that covers the device | simplified to exact device | model a coverage predicate with a correctness assumption on prefix matching |
| `leaseNodeUntilFederated`, 332-356 | create: availability, future expiry, maximum TTL | absent | distinguish authorization claim from lifecycle claim; add these guards for a complete create lemma |
| `renewLeaseUntilFederated`, 364-382 | holder, active lease, expiry and TTL | absent | separate model for renew, if claimed in the paper |
| `releaseNodeFederated`, 389-402 | current holder and release | absent | do not confuse a failed release after revocation with the persistence of a session |

## Unproven assumptions

- correctness of the EVM, `ecrecover`, hashing, and of the `block.timestamp` clock;
- correctness of prefix matching when abstracted by a predicate;
- Gateway RPC towards the remote chain: the contract does not re-verify it;
- relayer liveness/delivery and remote revocation under censorship;
- enforcement of the session on the device after a lease has already been granted.

## Claim criterion for the paper

"Machine-checked" requires a green lemma, the reproducible command, the
Tamarin/Maude version and a row of this table marked `modelled`. Rows marked
`partial` or `absent` require limited or manual formulations in the paper.
