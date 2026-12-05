# Experimental mirror scope finding

The existing FederationConsent mirror is keyed by source domain, board and prefix. Its board authorization is addressed to the receiving provider domain. It does not encode the consumer domain whose lease is checked by LeasingRegistry. A lookup of the mirror's board-level result therefore cannot substitute for matchBoardConsent(board, consumer, deviceId).

`SmartcompMirrorScope.test.ts` demonstrates the mismatch with real FederationConsent, OnboardingTrust and signed lease requests: a board-signed remote declaration addressed to the provider enables the experimental mirrored variant even though there is no local consent for the consumer. The helper constructs and signs the import directly; this is a contract-level scope counterexample, not a real relayer integration experiment or a vulnerability claim against the production leasing contract.

The experimental variant is intentionally retained only as a labeled diagnostic counterexample. Do not use it as a comparable baseline or run a performance campaign against it. A valid baseline must replicate a declaration bound to (board, provider, consumer, device scope) and authenticate its version/revocation. Its import, signature and failure semantics must be specified and tested end-to-end before measuring it.
