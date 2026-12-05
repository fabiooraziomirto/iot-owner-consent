// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;

/// @notice M23 evaluation-only contract. Implements the "reactive verification" alternative to
/// M20's explicit reconciliation, discussed and rejected in CLAUDE.md's M20 log entry when
/// deciding how LeasingRegistry should learn that a federated onboarding's underlying consent has
/// decayed. Never deployed via chain/scripts/deploy.ts or wired into any deploy/domain-* config
/// -- only ever deployed by evaluation/m23/lib/deploy_reactive.js, for a real, on-chain, gas-based
/// A/B comparison against the production LeasingRegistry (chain/contracts/LeasingRegistry.sol).
///
/// Where LeasingRegistry trusts OnboardingTrust's cached `status` (kept correct only by the
/// relayer calling reconcileFederatedRequest after a revoke has propagated -- see M20/M21, an
/// explicit and measured staleness window), this variant re-derives the federated authorization
/// live on every leaseNode() call by calling FederationConsent.matchCrossDomainConsent() directly,
/// never trusting the cached status for a federated request. This buys a staleness window of
/// zero at the cost of paying matchCrossDomainConsent's O(stackIds declared by that board) gas on
/// every single lease call, not just once per revoke (see evaluation/m23/scenarios and M24 vector
/// 1, which measures how that cost grows with a board's declared stackId count).
interface IFederationConsent {
    function matchCrossDomainConsent(address remoteDomainId, address board, string calldata deviceId)
        external
        view
        returns (bool matched, string memory stackId, bool domainLevelOk, bool boardLevelOk);
}

interface IOnboardingTrustAuth {
    // Mirrors OnboardingTrust.Status/AuthPath exactly, ordinal-for-ordinal -- required for
    // getDeviceAuthInfo's return value to decode correctly.
    enum Status { Pending, Approved, Rejected, Revoked, FederationInvalidated }
    enum AuthPath { LocalAllowlist, Federation }

    function getDeviceAuthInfo(string calldata deviceId)
        external
        view
        returns (Status status, AuthPath authPath, address remoteDomainId, address owner);
}

contract LeasingRegistryReactive {
    IOnboardingTrustAuth public immutable onboardingTrust;
    IFederationConsent public immutable federationConsent;

    struct LeaseInfo {
        bool isLeased;
        address leasedBy;
    }

    mapping(string => LeaseInfo) public leases;

    event NodeLeased(string indexed deviceId, address indexed leaser);
    event NodeReleased(string indexed deviceId, address indexed leaser);

    constructor(address _onboardingTrust, address _federationConsent) {
        require(_onboardingTrust != address(0), "Invalid trust contract address");
        require(_federationConsent != address(0), "Invalid federation consent address");
        onboardingTrust = IOnboardingTrustAuth(_onboardingTrust);
        federationConsent = IFederationConsent(_federationConsent);
    }

    /**
     * @dev Lease a node. For a LocalAllowlist-authorized device, same check as the production
     *      LeasingRegistry (cached status == Approved -- live re-verification is meaningless for
     *      a non-federated device, there is no remote consent to go stale). For a
     *      Federation-authorized device, the cached status is IGNORED entirely: authorization is
     *      re-derived live from matchCrossDomainConsent, so a consent revoked but not yet
     *      reconciled correctly blocks the lease here (unlike the production LeasingRegistry,
     *      which would still see the last-reconciled Approved status).
     */
    function leaseNode(string calldata deviceId) external {
        require(!leases[deviceId].isLeased, "Node already leased");

        (
            IOnboardingTrustAuth.Status status,
            IOnboardingTrustAuth.AuthPath authPath,
            address remoteDomainId,
            address owner
        ) = onboardingTrust.getDeviceAuthInfo(deviceId);

        if (authPath == IOnboardingTrustAuth.AuthPath.Federation) {
            (bool matched, , , ) = federationConsent.matchCrossDomainConsent(remoteDomainId, owner, deviceId);
            require(matched, "Federated consent no longer matches");
        } else {
            require(status == IOnboardingTrustAuth.Status.Approved, "Node not approved");
        }

        leases[deviceId] = LeaseInfo({
            isLeased: true,
            leasedBy: msg.sender
        });

        emit NodeLeased(deviceId, msg.sender);
    }

    /**
     * @dev Release a leased node. Only the current leaser can release it. Identical to the
     *      production LeasingRegistry -- release never re-checks authorization.
     */
    function releaseNode(string calldata deviceId) external {
        require(leases[deviceId].isLeased, "Node not leased");
        require(leases[deviceId].leasedBy == msg.sender, "Not the current leaser");

        leases[deviceId].isLeased = false;
        leases[deviceId].leasedBy = address(0);

        emit NodeReleased(deviceId, msg.sender);
    }
}
