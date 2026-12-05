// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;
import "../LeasingRegistry.sol";
interface IRemoteConsentLookup {
    function matchCrossDomainConsent(address source, address board, string calldata deviceId)
        external view returns (bool, string memory, bool, bool);
}
/// UNSAFE diagnostic counterexample, not an equivalent baseline.
/// The mirrored board authorization targets the destination provider and does
/// not bind the consumer named in a lease. Do not deploy or benchmark as an
/// implementation of the local-consent policy. See SmartcompMirrorScope.test.ts.
contract LeasingRegistryMirroredConsent is LeasingRegistry {
    address public immutable consentSourceDomain;
    constructor(address onboarding, address federation, uint64 maxTtl, address sourceDomain)
        LeasingRegistry(onboarding, federation, maxTtl)
    {
        require(sourceDomain != address(0), "Invalid consent source");
        consentSourceDomain = sourceDomain;
    }
    function _boardConsent(address board, address, string calldata deviceId)
        internal view override returns (bool)
    {
        // Consumer relation is checked by the inherited guard. The mirror is
        // keyed by the source domain, so take its board-consent component only.
        (, , , bool boardOk) = IRemoteConsentLookup(address(federationConsent))
            .matchCrossDomainConsent(consentSourceDomain, board, deviceId);
        return boardOk;
    }
}
