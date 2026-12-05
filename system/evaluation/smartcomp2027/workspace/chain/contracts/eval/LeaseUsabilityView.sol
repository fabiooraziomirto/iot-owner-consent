// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;

/// WS2 (data-plane revocation). Read-only use-time check: may `consumer` still USE `deviceId` now?
/// It re-evaluates, at use time, the standing parts of the lease predicate that can change after a lease
/// was granted: the lease record (holder, expiry), the provider's relation toward the consumer, the active
/// board-device identity, and the board's consent toward the consumer (local declaration, or a replicated
/// grant when `store` is non-zero). No state, no change to the measured registries.
interface ILeasingView {
    function leases(string calldata deviceId) external view returns (bool isLeased, address leasedBy, uint64 expiresAt);
    function federationConsent() external view returns (address);
}

interface IFederationView {
    function getDomainRelation(address externalDomainId) external view returns (bool isProvider, bool isConsumer, bool active);
    function getDeviceIdentity(string calldata deviceId) external view returns (address board, bool active);
    function matchBoardConsent(address board, address externalDomainId, string calldata deviceId)
        external view returns (bool matched, string memory stackId);
}

interface IReplicatedStoreView {
    function matches(address board, address consumer, string calldata deviceId) external view returns (bool);
}

contract LeaseUsabilityView {
    uint8 public constant OK = 0;
    uint8 public constant NOT_HOLDER = 1;        // not leased, or leased by another consumer
    uint8 public constant EXPIRED = 2;
    uint8 public constant RELATION_INACTIVE = 3; // provider withdrew its relation toward the consumer
    uint8 public constant NO_IDENTITY = 4;
    uint8 public constant CONSENT_INACTIVE = 5;  // board withdrew its consent toward the consumer

    function usable(address registry, address store, string calldata deviceId, address consumer)
        external view returns (bool ok, uint8 reason, uint64 expiresAt)
    {
        (bool isLeased, address holder, uint64 exp) = ILeasingView(registry).leases(deviceId);
        if (!isLeased || holder != consumer) return (false, NOT_HOLDER, exp);
        if (exp != 0 && exp <= block.timestamp) return (false, EXPIRED, exp);
        reason = _standing(IFederationView(ILeasingView(registry).federationConsent()), store, deviceId, consumer);
        return (reason == OK, reason, exp);
    }

    function _standing(IFederationView fed, address store, string calldata deviceId, address consumer) private view returns (uint8) {
        (bool isProvider, , bool relActive) = fed.getDomainRelation(consumer);
        if (!relActive || !isProvider) return RELATION_INACTIVE;
        (address board, bool idActive) = fed.getDeviceIdentity(deviceId);
        if (!idActive || board == address(0)) return NO_IDENTITY;
        bool consent;
        if (store == address(0)) (consent, ) = fed.matchBoardConsent(board, consumer, deviceId);
        else consent = IReplicatedStoreView(store).matches(board, consumer, deviceId);
        return consent ? OK : CONSENT_INACTIVE;
    }
}
