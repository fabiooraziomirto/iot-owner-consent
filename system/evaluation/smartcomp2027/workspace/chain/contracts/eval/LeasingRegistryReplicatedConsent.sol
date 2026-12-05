// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;
import "../LeasingRegistry.sol";
import "./LeaseConsentGrant.sol";

/// EXPERIMENTAL variant. Only the board-consent predicate differs from LeasingRegistry:
/// it reads a replicated, consumer-scoped grant instead of the local declaration.
/// Signature, nonce, policy, TTL, exclusivity and release logic are inherited unchanged.
contract LeasingRegistryReplicatedConsent is LeasingRegistry {
    ReplicatedConsentStore public immutable store;
    constructor(address onboarding, address federation, uint64 maxTtl, address store_)
        LeasingRegistry(onboarding, federation, maxTtl)
    { store = ReplicatedConsentStore(store_); }

    function _boardConsent(address board, address consumer, string calldata deviceId)
        internal view override returns (bool)
    { return store.matches(board, consumer, deviceId); }
}
