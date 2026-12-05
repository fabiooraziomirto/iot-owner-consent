# S4T-first bootstrap (pre-LR)

## Objective

A board can become visible to Domain A **before** it has an IoTronic registration or a Lightning-rod session. This is discovery and admission, not remote control. Domain A remains the sole future LR provider; B never receives an LR endpoint, registration code, or board credential.

## Protocol

1. A preinstalled `s4t-bootstrap-agent` creates or loads the persistent board signing key plus an X25519 encryption key and derives an opaque `enrollmentId` (never an IoTronic `deviceId`).
2. The agent submits `declareIntent(enrollmentId, providerDomainAdmin, keccak256(x25519PublicKey), x25519PublicKey, expiry)` to `S4TBootstrapRegistry` through an outbound blockchain RPC connection.
3. Gateway/controller A watches `BootstrapIntentDeclared` and exposes it in IoTronic's S4T panel as **Bootstrap intent detected**.
4. A Domain Admin verifies the physical/operational claim and creates an IoTronic board record with a fresh, one-time registration code.
5. A encrypts `{deviceId, wampUrl, registrationCode, expiry, nonce}` to the public key committed by the board and calls `publishResponse`. Only ciphertext is emitted; the contract stores its hash, expiry and monotonic sequence.
6. The board verifies provider address, expiry, sequence and ciphertext hash, decrypts locally, then configures LR. LR opens its normal outbound WAMP session to A.
7. Once LR is online, A can dispatch the existing pairing plugin: `deviceId ↔ board address` binding, local onboarding, then optional federation consent.

## Security properties and limits

- A smart contract is a signed discovery/mailbox channel; it cannot initiate a network connection to a board.
- Registration material must never be plaintext on-chain. Ciphertext visibility and metadata leakage remain inherent to public chains.
- `enrollmentId` is opaque and one-time. A response is bound to the provider selected by the board, has expiry, and carries a sequence for replay detection.
- The registry carries exactly a 32-byte X25519 public key and verifies its commitment. The envelope uses libsodium sealed-box semantics (`PyNaCl` gateway/agent) and must contain a protocol version.
- Approval remains a Domain A decision. Compromise of the board key permits intents/revokes for that board; compromise of A's Domain Admin permits responses within A's perimeter.

## State shown in the UI

`Bootstrap intent detected → Awaiting provider approval → Registration issued → LR online → S4T paired → Federation eligible`.

`LR online` is still the only operational connectivity state. Every later S4T state is authorization/identity metadata and never creates a second LR connection.
