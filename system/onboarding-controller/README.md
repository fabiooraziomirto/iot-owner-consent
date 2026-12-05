# Federated Onboarding Controller

Per-domain service that reads `federated-onboarding-policy.json` and reconciles `Pending`
requests with the double consent already verifiable on-chain. The policy limits the automation; it
cannot approve a board by itself: every transaction goes through `approveViaFederation`, which
re-verifies `matchCrossDomainConsent` in the contract.

The controller is the **consumer** side of the flow. It does not establish Lightning-rod connections and
does not hold board keys. The LR plugin sends the request signed by the board; the controller
can approve it only after the manifest has been relayed and matches the local policy.

An active policy must contain the provider's `remoteDomainId` and the same `stackId`/prefix
as the board manifest. The example files are deliberately empty/disabled: adding a policy
is an explicit administrative decision, not an effect of starting the container.

M27 additionally requires that `version` and the keccak256 of the canonical JSON (sorted keys,
compact separators) be activated with `FederationConsent.activatePolicy`; otherwise the
controller rejects the policy. The file `dispatch-state.json.audit.jsonl` is append-only and
hash-chained; it is a local audit, while authorization remains verified on-chain.
