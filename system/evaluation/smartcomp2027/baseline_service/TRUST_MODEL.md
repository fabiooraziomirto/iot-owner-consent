# Signed-request service baseline (no blockchain)

Experimental baseline, not an existing S4T component. It enforces the same predicates as the
provider lease path, in the same order and with the same failure reasons, over a single
transactional store (SQLite, WAL, synchronous=FULL, one BEGIN IMMEDIATE transaction per request;
any failed predicate rolls the whole request back, so a nonce is consumed only by a fully
authorized request, as on-chain).

Trust assumptions that differ from the contract path:
- The service operator is trusted and is the single source of truth for policy, onboarding,
  consent and lease state; there is no public verifiability and no tamper-evident log.
- Board withdrawal takes effect when the signed declaration is applied at the service
  (no relay, no replication); availability and durability are those of the service host.
- Request, board-grant and consumer authentication are the same EIP-712 signatures as on-chain;
  the grant additionally binds a service identifier in place of the destination contract.
