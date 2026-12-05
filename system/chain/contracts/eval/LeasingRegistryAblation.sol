// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;

/// @notice Evaluation-only contract (paper/REVIEW_CURRENT_8PAGES.md obiezione 4). Full copy of
/// the production `LeasingRegistry.sol`'s federated-lease logic, with two additional entry
/// points per paired operation (create, release) that each skip EXACTLY ONE predicate, holding
/// TTL/nonce/policy constant -- so the marginal gas cost of that one predicate can be isolated,
/// instead of the paired-gas-benchmark's baseline-vs-fully-federated comparison (which changes
/// several predicates and semantics at once: no TTL/nonce/signature at all on the local side).
///
/// Never deployed via chain/scripts/deploy.ts or wired into any deploy/domain-* config -- only
/// ever deployed by evaluation/paired-gas-benchmark/ablation-gas-benchmark.ts, same convention as
/// LeasingRegistryReactive.sol (M23).
///
/// Scope, stated explicitly rather than silently: only LeasingRegistry admits this clean
/// per-predicate separation. OnboardingTrust.approveViaFederation performs the domain-relation
/// and board-consent checks inside a single, indivisible call to
/// FederationConsent.matchCrossDomainConsent -- there is no analogous "skip only board-consent"
/// variant for onboarding approval without duplicating matchCrossDomainConsent's own internals
/// here, which would no longer be measuring the real production code path. This asymmetry is
/// reported in the paper, not hidden.
///
/// TTL/`issuedAt`/expiry semantics are deliberately NEVER ablated: unbounded-vs-bounded lease
/// duration is a semantics difference already discussed in prose (paired-gas-benchmark's own
/// baseline-vs-federated numbers), not a predicate-cost question this contract is designed to
/// isolate.
interface IOnboardingTrust {
    enum Status { Pending, Approved, Rejected, Revoked, FederationInvalidated }
    enum AuthPath { LocalAllowlist, Federation }
    function getDeviceStatus(string calldata deviceId) external view returns (Status);
    function getDeviceAuthInfo(string calldata deviceId)
        external
        view
        returns (Status status, AuthPath authPath, address remoteDomainId, address owner);
}

interface IFederationConsent {
    function domainAdmin() external view returns (address);
    function trustedRemoteSigner(address remoteDomainId) external view returns (address);
    function activePolicyHash() external view returns (bytes32);
    function activePolicyVersion() external view returns (uint64);
    function getDomainRelation(address externalDomainId)
        external
        view
        returns (bool isProvider, bool isConsumer, bool active);
    function getDeviceIdentity(string calldata deviceId) external view returns (address board, bool active);
    function matchBoardConsent(address board, address externalDomainId, string calldata deviceId)
        external
        view
        returns (bool matched, string memory stackId);
}

contract LeasingRegistryAblation {
    IOnboardingTrust public immutable onboardingTrust;
    IFederationConsent public immutable federationConsent;
    uint64 public maxLeaseTtlSeconds;

    mapping(address => mapping(uint256 => bool)) public usedLeaseNonce;

    enum LeaseOperation { Create, Renew, Release }

    struct FederatedLeaseRequest {
        string deviceId;
        address consumerDomainId;
        address providerDomainId;
        uint256 nonce;
        uint64 issuedAt;
        uint64 expiresAt;
        bytes32 policyHash;
        uint64 policyVersion;
        uint8 operation;
    }

    struct LeaseInfo {
        bool isLeased;
        address leasedBy;
        uint64 expiresAt;
    }

    mapping(string => LeaseInfo) public leases;

    event NodeLeased(string indexed deviceId, address indexed leaser);
    event NodeReleased(string indexed deviceId, address indexed leaser);
    event FederatedLeaseCreated(string indexed deviceId, address indexed consumer, uint64 expiresAt, bytes32 requestHash);
    event LeaseRenewed(string indexed deviceId, address indexed leaser, uint64 expiresAt, bytes32 requestHash);
    event LeaseExpired(string indexed deviceId, address indexed formerLeaser);
    event FederatedLeaseNonceUsed(address indexed consumerDomainId, uint256 nonce, bytes32 requestHash);

    bytes32 private constant EIP712_DOMAIN_TYPEHASH = keccak256(
        "EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)"
    );
    bytes32 private constant LEASE_TYPEHASH = keccak256(
        "FederatedLeaseRequest(string deviceId,address consumerDomainId,address providerDomainId,uint256 nonce,uint64 issuedAt,uint64 expiresAt,bytes32 policyHash,uint64 policyVersion,uint8 operation)"
    );
    bytes32 private immutable DOMAIN_SEPARATOR;

    constructor(address _onboardingTrust, address _federationConsent, uint64 _maxLeaseTtlSeconds) {
        require(_onboardingTrust != address(0), "Invalid trust contract address");
        require(_federationConsent != address(0), "Invalid federation contract address");
        require(_maxLeaseTtlSeconds > 0, "Invalid max TTL");
        onboardingTrust = IOnboardingTrust(_onboardingTrust);
        federationConsent = IFederationConsent(_federationConsent);
        maxLeaseTtlSeconds = _maxLeaseTtlSeconds;

        DOMAIN_SEPARATOR = keccak256(
            abi.encode(
                EIP712_DOMAIN_TYPEHASH,
                keccak256(bytes("S4TFederatedLease")),
                keccak256(bytes("1")),
                block.chainid,
                address(this)
            )
        );
    }

    function hashLeaseRequest(FederatedLeaseRequest calldata request) public view returns (bytes32) {
        bytes32 structHash = keccak256(
            abi.encode(
                LEASE_TYPEHASH,
                keccak256(bytes(request.deviceId)),
                request.consumerDomainId,
                request.providerDomainId,
                request.nonce,
                request.issuedAt,
                request.expiresAt,
                request.policyHash,
                request.policyVersion,
                request.operation
            )
        );
        return keccak256(abi.encodePacked("\x19\x01", DOMAIN_SEPARATOR, structHash));
    }

    /// @dev Shared authorization path for every federated entry point below (full and ablated
    ///      alike) -- identical to production LeasingRegistry._authorizeLeaseRequest, except the
    ///      signature check is guarded by `skipSignature` (ABLATION only: never true for the
    ///      "full" entry points). `v`/`r`/`s` remain calldata parameters even when
    ///      `skipSignature` is true, so calldata size -- and therefore its gas cost -- is
    ///      identical across the full and no-signature variants; only the ecrecover + its
    ///      surrounding require are skipped.
    function _authorizeLeaseRequestAblation(
        FederatedLeaseRequest calldata request,
        LeaseOperation expectedOp,
        uint8 v,
        bytes32 r,
        bytes32 s,
        bool skipSignature,
        bool skipBoardConsent
    ) private returns (bytes32 requestHash) {
        require(request.operation == uint8(expectedOp), "Wrong operation for this call");
        require(request.providerDomainId == federationConsent.domainAdmin(), "Not addressed to this provider");
        require(request.issuedAt <= block.timestamp + 30, "issuedAt too far in the future");
        require(
            request.policyHash == federationConsent.activePolicyHash()
                && request.policyVersion == federationConsent.activePolicyVersion(),
            "Policy is not active"
        );

        requestHash = hashLeaseRequest(request);
        require(!usedLeaseNonce[request.consumerDomainId][request.nonce], "Nonce already used");

        // ABLATION: signature check skipped when skipSignature=true; v/r/s still occupy calldata.
        if (!skipSignature) {
            address signer = federationConsent.trustedRemoteSigner(request.consumerDomainId);
            require(signer != address(0), "Consumer domain not trusted");
            address recovered = ecrecover(requestHash, v, r, s);
            require(recovered != address(0) && recovered == signer, "Invalid signature");
        }

        _authorizeGatewayChecksAblation(request, skipBoardConsent);

        usedLeaseNonce[request.consumerDomainId][request.nonce] = true;
        emit FederatedLeaseNonceUsed(request.consumerDomainId, request.nonce, requestHash);
    }

    /// @dev Identical to production LeasingRegistry._authorizeGatewayChecks, except the final
    ///      matchBoardConsent check is guarded by `skipBoardConsent` (ABLATION only). Onboarding
    ///      status, provider-relation, and device-identity checks are never ablated -- only
    ///      board-consent has a dedicated no-op variant, per this contract's stated scope.
    function _authorizeGatewayChecksAblation(FederatedLeaseRequest calldata request, bool skipBoardConsent) private view {
        require(
            onboardingTrust.getDeviceStatus(request.deviceId) == IOnboardingTrust.Status.Approved,
            "Node not approved"
        );
        (bool relIsProvider, , bool relActive) = federationConsent.getDomainRelation(request.consumerDomainId);
        require(relIsProvider && relActive, "Provider relation toward consumer is inactive");
        (address board, bool identityBound) = federationConsent.getDeviceIdentity(request.deviceId);
        require(identityBound, "Provider board-device identity is not active");
        // ABLATION: board-consent check skipped when skipBoardConsent=true.
        if (!skipBoardConsent) {
            (bool consentOk, ) = federationConsent.matchBoardConsent(board, request.consumerDomainId, request.deviceId);
            require(consentOk, "Provider board consent toward consumer is inactive");
        }
    }

    function _releaseIfExpired(string calldata deviceId) private {
        LeaseInfo storage lease = leases[deviceId];
        if (lease.isLeased && lease.expiresAt != 0 && lease.expiresAt <= block.timestamp) {
            address formerLeaser = lease.leasedBy;
            lease.isLeased = false;
            lease.leasedBy = address(0);
            lease.expiresAt = 0;
            emit LeaseExpired(deviceId, formerLeaser);
        }
    }

    // ------------------------------------------------------------------------------------------
    // Lease creation: full control + two single-predicate ablations
    // ------------------------------------------------------------------------------------------

    /// @notice Full control: identical logic to production LeasingRegistry.leaseNodeUntilFederated,
    ///         redeployed on THIS contract so the "full" measurement is same-bytecode-comparable
    ///         with the ablated variants below (not cross-contract with the production registry).
    function leaseNodeUntilFederated(FederatedLeaseRequest calldata request, uint8 v, bytes32 r, bytes32 s) external {
        _createFederated(request, v, r, s, false, false);
    }

    function leaseNodeUntilFederated_noSignature(FederatedLeaseRequest calldata request, uint8 v, bytes32 r, bytes32 s) external {
        _createFederated(request, v, r, s, true, false);
    }

    function leaseNodeUntilFederated_noBoardConsent(FederatedLeaseRequest calldata request, uint8 v, bytes32 r, bytes32 s) external {
        _createFederated(request, v, r, s, false, true);
    }

    function _createFederated(
        FederatedLeaseRequest calldata request, uint8 v, bytes32 r, bytes32 s,
        bool skipSignature, bool skipBoardConsent
    ) private {
        bytes32 requestHash = _authorizeLeaseRequestAblation(request, LeaseOperation.Create, v, r, s, skipSignature, skipBoardConsent);
        _releaseIfExpired(request.deviceId);
        require(!leases[request.deviceId].isLeased, "Node already leased");
        require(request.expiresAt > block.timestamp, "Lease already expired");
        require(request.expiresAt - block.timestamp <= maxLeaseTtlSeconds, "TTL exceeds protocol cap");
        leases[request.deviceId] = LeaseInfo({
            isLeased: true,
            leasedBy: request.consumerDomainId,
            expiresAt: request.expiresAt
        });
        emit FederatedLeaseCreated(request.deviceId, request.consumerDomainId, request.expiresAt, requestHash);
    }

    // ------------------------------------------------------------------------------------------
    // Lease release: full control + two single-predicate ablations
    // ------------------------------------------------------------------------------------------

    function releaseNodeFederated(FederatedLeaseRequest calldata request, uint8 v, bytes32 r, bytes32 s) external {
        _releaseFederated(request, v, r, s, false, false);
    }

    function releaseNodeFederated_noSignature(FederatedLeaseRequest calldata request, uint8 v, bytes32 r, bytes32 s) external {
        _releaseFederated(request, v, r, s, true, false);
    }

    function releaseNodeFederated_noBoardConsent(FederatedLeaseRequest calldata request, uint8 v, bytes32 r, bytes32 s) external {
        _releaseFederated(request, v, r, s, false, true);
    }

    function _releaseFederated(
        FederatedLeaseRequest calldata request, uint8 v, bytes32 r, bytes32 s,
        bool skipSignature, bool skipBoardConsent
    ) private {
        _authorizeLeaseRequestAblation(request, LeaseOperation.Release, v, r, s, skipSignature, skipBoardConsent);
        LeaseInfo storage lease = leases[request.deviceId];
        require(lease.isLeased, "Node not leased");
        require(lease.leasedBy == request.consumerDomainId, "Not the current leaser");
        lease.isLeased = false;
        lease.leasedBy = address(0);
        lease.expiresAt = 0;
        emit NodeReleased(request.deviceId, request.consumerDomainId);
    }
}
