// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;

/**
 * @title BaselineACL
 * @dev Minimal single-authority access-control baseline for the paper's external-comparison
 * table (Sec. VI, response to the "no quantitative comparison with FairAccess/Zhang et al."
 * review point). This is a standalone contract, deployed and measured on its own -- unlike the
 * existing internal "local" comparison in paired-gas-benchmark.ts, which reuses the same
 * three-contract federated stack (FederationConsent + OnboardingTrust + LeasingRegistry) with
 * only the federated call path skipped. That internal baseline's gas numbers are entangled with
 * shared deployment/storage overhead that has nothing to do with the second (board) consent
 * check; this contract isolates a genuinely independent single-authority ACL, structurally
 * equivalent to FairAccess's grant/delegate/revoke model (Ouaddah et al., 2016) and to Zhang et
 * al.'s single access-control-contract role: one owner per resource decides admission
 * unilaterally, with no second principal and no cross-domain consent.
 *
 * Semantics: the domain admin (deployer) grants or revokes a consumer's access to a device
 * identifier. A granted consumer may lease (mark in-use) and release it. There is no board/device
 * counter-signature and no cross-domain attestation -- this is deliberately the single-consent
 * baseline the review asked for, not a second implementation of the federated protocol.
 */
contract BaselineACL {
    address public immutable admin;

    struct Grant {
        bool active;
        address consumer;
    }

    // deviceId => grant. One active grant per device, mirroring the federated system's one
    // active board/onboarding binding per device (Sec. III).
    mapping(bytes32 => Grant) public grants;
    // deviceId => leased-by (address(0) if not leased).
    mapping(bytes32 => address) public leasedBy;

    event AccessGranted(string deviceId, address indexed consumer);
    event AccessRevoked(string deviceId);
    event Leased(string deviceId, address indexed consumer);
    event Released(string deviceId);

    error NotAdmin();
    error NotGranted();
    error AlreadyLeased();
    error NotLeaseHolder();
    error NoActiveGrant();

    modifier onlyAdmin() {
        if (msg.sender != admin) revert NotAdmin();
        _;
    }

    constructor(address admin_) {
        admin = admin_;
    }

    function _key(string calldata deviceId) private pure returns (bytes32) {
        return keccak256(bytes(deviceId));
    }

    /// @notice Unilaterally grant a consumer access to a device. Single-authority: no consumer
    /// or device-side signature is checked, matching FairAccess/Zhang-et-al.'s grant model.
    function grantAccess(string calldata deviceId, address consumer) external onlyAdmin {
        grants[_key(deviceId)] = Grant({active: true, consumer: consumer});
        emit AccessGranted(deviceId, consumer);
    }

    /// @notice Unilaterally revoke access. Takes effect immediately for any subsequent call;
    /// does not terminate an already-established lease (same limitation the federated system
    /// documents for its own local revocation, Sec. V, P3).
    function revokeAccess(string calldata deviceId) external onlyAdmin {
        delete grants[_key(deviceId)];
        emit AccessRevoked(deviceId);
    }

    function leaseNode(string calldata deviceId) external {
        bytes32 key = _key(deviceId);
        Grant memory g = grants[key];
        if (!g.active || g.consumer != msg.sender) revert NotGranted();
        if (leasedBy[key] != address(0)) revert AlreadyLeased();
        leasedBy[key] = msg.sender;
        emit Leased(deviceId, msg.sender);
    }

    function releaseNode(string calldata deviceId) external {
        bytes32 key = _key(deviceId);
        if (leasedBy[key] != msg.sender) revert NotLeaseHolder();
        delete leasedBy[key];
        emit Released(deviceId);
    }
}
