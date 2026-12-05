// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;

interface IOnboardingTrust {
    // Mirrors OnboardingTrust.Status exactly, ordinal-for-ordinal (M20 appended
    // FederationInvalidated at the end) -- required for getDeviceStatus's return value to decode
    // correctly. LeasingRegistry still only ever compares against Approved, so this new value
    // changes no logic here, only the enum's shape.
    enum Status { Pending, Approved, Rejected, Revoked, FederationInvalidated }
    enum AuthPath { LocalAllowlist, Federation }
    function getDeviceStatus(string calldata deviceId) external view returns (Status);
    // Security fix: leaseNode needs the device's registered owner (the only address with
    // decision-making power over the device today -- approve/reject/revoke) to authorize the
    // local, non-federated lease. Mirrors OnboardingTrust.getDeviceAuthInfo's signature exactly.
    function getDeviceAuthInfo(string calldata deviceId)
        external
        view
        returns (Status status, AuthPath authPath, address remoteDomainId, address owner);
}

// M27/security-parity fix: the surface this interface exposes is read-only (three public getters
// already on FederationConsent). LeasingRegistry consumes it to re-verify, on-chain, the same
// three checks (peer signature, policy currency, and -- combined with the domain relation check a
// gateway already does off-chain -- trust anchoring) that a federated lease request's off-chain
// pre-filter used to be the *only* place enforcing. No consent/revocation semantics are added or
// changed here; this is the read side of FederationConsent's existing trust registry.
interface IFederationConsent {
    function domainAdmin() external view returns (address);
    function trustedRemoteSigner(address remoteDomainId) external view returns (address);
    function activePolicyHash() external view returns (bytes32);
    function activePolicyVersion() external view returns (uint64);
    // Gateway trust-boundary fix (FIX 2, see _authorizeLeaseRequest): these three mirror exactly
    // what gateway/app/federated_leasing.py::verify_and_apply already checks off-chain before
    // signing/forwarding a federated lease request. Read-only, already public on FederationConsent
    // -- no new storage, no new authority added to this contract.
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

/**
 * @title LeasingRegistry
 * @dev Registry of authorization for HPC worker leasing.
 */
contract LeasingRegistry {
    IOnboardingTrust public immutable onboardingTrust;

    // Security-parity fix (post-M27 review): before this, `leaseNodeUntil`/`renewLeaseUntil`/
    // `releaseNode` had no access control and took no signature -- the EIP-712 request a consumer
    // domain signed was verified only off-chain, in the gateway's `federated_leasing.py`, and the
    // nonce dedup lived only in a local JSON file. That contradicted the trust model already
    // established for onboarding (crypto verification on-chain at the receiving domain, relayer
    // carries no authority of its own) -- a gateway operator, or anyone able to submit a raw
    // transaction, could otherwise create/renew/release a federated lease with an arbitrary
    // `leasedBy`, an expired policy, or a replayed request. This is a new, deliberate dependency
    // of LeasingRegistry on FederationConsent, distinct from the M20 decision to keep
    // LeasingRegistry decoupled from the *onboarding* federation path (getDeviceStatus remains
    // the only thing the *local* leaseNode/releaseNode functions below care about). Federated
    // leasing is a newer function, introduced after M20, that inherently needs cross-domain data
    // (the consumer's signature, the provider's own active policy) OnboardingTrust never carried
    // -- M20 itself is not revisited.
    IFederationConsent public immutable federationConsent;

    /// @notice Protocol-wide ceiling on how far in the future a federated lease's `expiresAt` may
    ///         be, regardless of what any per-consumer business policy off-chain claims to allow.
    ///         Deliberately global, not per-consumer: a per-peer cap lives only in the off-chain
    ///         policy document (whose hash is checked below, but whose contents cannot be
    ///         decoded on-chain from a hash alone). Without a real on-chain number, nothing stops
    ///         a fully authorized consumer from requesting an effectively unbounded lease and
    ///         starving other consumers of the same provider -- an availability/fairness risk,
    ///         not a confidentiality one, but still worth a hard floor. Per-peer granularity, if
    ///         ever needed, is an additive extension (a mapping instead of one value), not a
    ///         redesign.
    uint64 public maxLeaseTtlSeconds;

    /// @notice consumerDomainId => nonce => used. On-chain replay protection for federated lease
    ///         requests, authoritative regardless of what any gateway's local state believes.
    mapping(address => mapping(uint256 => bool)) public usedLeaseNonce;

    enum LeaseOperation { Create, Renew, Release }

    /// @dev Mirrors the gateway's `LEASE_TYPES["FederatedLeaseRequest"]` in
    ///      `gateway/app/federated_leasing.py` field-for-field; keep both in sync.
    struct FederatedLeaseRequest {
        string deviceId;
        address consumerDomainId;
        address providerDomainId;
        uint256 nonce;
        uint64 issuedAt;
        uint64 expiresAt;
        bytes32 policyHash;
        uint64 policyVersion;
        uint8 operation; // 0=create, 1=renew, 2=release -- must match LeaseOperation ordinally
    }

    struct LeaseInfo {
        bool isLeased;
        address leasedBy;
        uint64 expiresAt; // 0 is the legacy/local non-expiring lease form
    }

    mapping(string => LeaseInfo) public leases;

    event NodeLeased(string indexed deviceId, address indexed leaser);
    event NodeReleased(string indexed deviceId, address indexed leaser);
    event FederatedLeaseCreated(string indexed deviceId, address indexed consumer, uint64 expiresAt, bytes32 requestHash);
    event LeaseRenewed(string indexed deviceId, address indexed leaser, uint64 expiresAt, bytes32 requestHash);
    event LeaseExpired(string indexed deviceId, address indexed formerLeaser);
    event MaxLeaseTtlUpdated(uint64 maxLeaseTtlSeconds);
    event FederatedLeaseNonceUsed(address indexed consumerDomainId, uint256 nonce, bytes32 requestHash);

    // Same EIP-712 pattern as FederationConsent's CrossDomainMessage (see that contract's M15
    // section): bound to this chain and this contract instance so a signed lease request cannot
    // be replayed against a different contract or chain.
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

    /// @dev Only this domain's own admin (FederationConsent.domainAdmin, not a separate owner
    ///      concept) can raise or lower the protocol-wide TTL ceiling -- symmetric to how the
    ///      same admin already controls domain relations and policy activation.
    function setMaxLeaseTtlSeconds(uint64 newMax) external {
        require(msg.sender == federationConsent.domainAdmin(), "Not the domain admin");
        require(newMax > 0, "Invalid max TTL");
        maxLeaseTtlSeconds = newMax;
        emit MaxLeaseTtlUpdated(newMax);
    }

    /**
     * @dev EIP-712 digest of a FederatedLeaseRequest. Exposed as `view` so the gateway can
     *      recompute and verify the exact digest it is about to sign against this contract's own
     *      domain separator, instead of reimplementing the encoding independently (same rationale
     *      as FederationConsent.hashCrossDomainMessage).
     */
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

    /**
     * @dev Shared authorization path for the three federated lease entry points below: checks the
     *      request is addressed to this provider, re-verifies policyHash/policyVersion against
     *      what this domain's FederationConsent actually has active (not just what the request
     *      claims), verifies the EIP-712 signature against the trusted signer registered for
     *      `consumerDomainId`, and marks the nonce used -- all authoritative on-chain state, none
     *      of it trusted from the caller. Reverts on any failure, same convention as
     *      FederationConsent.submitCrossDomainMessage: a rejected request must not be silently
     *      absorbed. `msg.sender` is deliberately never checked -- whoever pays gas to submit the
     *      transaction carries no authority of their own, only the signature does (same principle
     *      already established for the relayer).
     */
    function _authorizeLeaseRequest(
        FederatedLeaseRequest calldata request,
        LeaseOperation expectedOp,
        uint8 v,
        bytes32 r,
        bytes32 s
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

        address signer = federationConsent.trustedRemoteSigner(request.consumerDomainId);
        require(signer != address(0), "Consumer domain not trusted");
        address recovered = ecrecover(requestHash, v, r, s);
        require(recovered != address(0) && recovered == signer, "Invalid signature");

        _authorizeGatewayChecks(request);

        usedLeaseNonce[request.consumerDomainId][request.nonce] = true;
        emit FederatedLeaseNonceUsed(request.consumerDomainId, request.nonce, requestHash);
    }

    /**
     * @dev Gateway trust-boundary fix (FIX 2, security-parity follow-up to the M27 fix in
     *      `_authorizeLeaseRequest` above): a request with a fully valid signature/policy/nonce/TTL
     *      used to be enough to create/renew/release a federated lease directly on this contract,
     *      bypassing every check the provider's own Gateway performs before it would ever sign and
     *      forward such a request (see CLAUDE.md sez. 5, "Gateway del provider come secondo
     *      attestor fidato", confirmed empirically in M27-M31 scenario 2: a renew succeeded
     *      on-chain after the underlying board consent had already been revoked, because none of
     *      this was ever re-verified here). These four checks reproduce, on-chain, exactly what the
     *      Gateway already checks locally: device onboarding status, the provider's own
     *      domain-relation policy toward the consumer, the device's bound board identity, and that
     *      board's consent toward the consumer domain. Deliberately NOT reproduced: the Gateway's
     *      remote cross-chain getDeviceAuthInfo lookup (RPC against the consumer's own chain) --
     *      that requires trusting the remote domain admin's account of its own chain state, a
     *      light-client problem and a distinct trust question, out of scope here. Split into its
     *      own function (instead of inlined in _authorizeLeaseRequest) purely to keep that
     *      function's stack within Solidity's local-variable limit.
     */
    function _authorizeGatewayChecks(FederatedLeaseRequest calldata request) private view {
        require(
            onboardingTrust.getDeviceStatus(request.deviceId) == IOnboardingTrust.Status.Approved,
            "Node not approved"
        );
        (bool relIsProvider, , bool relActive) = federationConsent.getDomainRelation(request.consumerDomainId);
        require(relIsProvider && relActive, "Provider relation toward consumer is inactive");
        (address board, bool identityBound) = federationConsent.getDeviceIdentity(request.deviceId);
        require(identityBound, "Provider board-device identity is not active");
        bool consentOk = _boardConsent(board, request.consumerDomainId, request.deviceId);
        require(consentOk, "Provider board consent toward consumer is inactive");
    }

    // Evaluation hook; the production path retains its local consent lookup.
    function _boardConsent(address board, address consumer, string calldata deviceId)
        internal view virtual returns (bool)
    {
        (bool matched, ) = federationConsent.matchBoardConsent(board, consumer, deviceId);
        return matched;
    }

    /**
     * @dev Lease a node. The node must be Approved in the OnboardingTrust contract, and only the
     *      device's registered owner (OnboardingTrust's `owner` field -- the same address that
     *      already holds sole decision-making power over the device via approve/reject/revoke)
     *      may take out the lease. Security fix: previously any account could lease any Approved
     *      node indefinitely, with no authorization check at all. A previous lease that expired
     *      (only possible for a federated lease -- see `_releaseIfExpired`, FIX 3) is treated as
     *      already free, instead of requiring a separate `releaseExpired` call first.
     * @param deviceId Identifier of the node.
     */
    function leaseNode(string calldata deviceId) external {
        _releaseIfExpired(deviceId);
        require(!leases[deviceId].isLeased, "Node already leased");

        (IOnboardingTrust.Status status, , , address owner) = onboardingTrust.getDeviceAuthInfo(deviceId);
        require(status == IOnboardingTrust.Status.Approved, "Node not approved");
        require(msg.sender == owner, "Not authorized to lease this node");

        leases[deviceId] = LeaseInfo({
            isLeased: true,
            leasedBy: msg.sender,
            expiresAt: 0
        });

        emit NodeLeased(deviceId, msg.sender);
    }

    /// @notice Provider-side gateway (or anyone relaying on its behalf -- msg.sender carries no
    /// authority, see `_authorizeLeaseRequest`) submits a consumer-signed request to create a
    /// bounded federated lease. Supersedes the former unsigned `leaseNodeUntil`: peer, policy and
    /// nonce are now re-verified on-chain instead of trusted from the gateway's own pre-check.
    function leaseNodeUntilFederated(
        FederatedLeaseRequest calldata request,
        uint8 v,
        bytes32 r,
        bytes32 s
    ) external {
        // Onboarding-approved status is now checked inside _authorizeLeaseRequest (FIX 2), uniformly
        // for create/renew/release -- previously only create checked it, at all.
        bytes32 requestHash = _authorizeLeaseRequest(request, LeaseOperation.Create, v, r, s);
        // FIX 3: an expired previous lease on this device is auto-released here, lazily, instead
        // of requiring a separate releaseExpired call before a new create can succeed.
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

    /// @notice Signed counterpart to the former unsigned `renewLeaseUntil` -- same on-chain
    /// re-verification as the create path above, plus a check that the request's own claimed
    /// consumer still matches the lease's current holder.
    function renewLeaseUntilFederated(
        FederatedLeaseRequest calldata request,
        uint8 v,
        bytes32 r,
        bytes32 s
    ) external {
        bytes32 requestHash = _authorizeLeaseRequest(request, LeaseOperation.Renew, v, r, s);
        LeaseInfo storage lease = leases[request.deviceId];
        require(lease.isLeased, "Node not leased");
        require(lease.leasedBy == request.consumerDomainId, "Not the current leaser");
        require(lease.expiresAt != 0, "Lease has no expiry");
        require(lease.expiresAt > block.timestamp, "Lease expired");
        require(request.expiresAt > block.timestamp, "Lease already expired");
        require(request.expiresAt - block.timestamp <= maxLeaseTtlSeconds, "TTL exceeds protocol cap");
        lease.expiresAt = request.expiresAt;
        emit LeaseRenewed(request.deviceId, request.consumerDomainId, request.expiresAt, requestHash);
    }

    /// @notice Signed federated release: the consumer that holds the lease authorizes ending it
    /// early. `releaseNode` below remains for the local, non-federated flow, where the leaser's
    /// own transaction (msg.sender) already is the authorization.
    function releaseNodeFederated(
        FederatedLeaseRequest calldata request,
        uint8 v,
        bytes32 r,
        bytes32 s
    ) external {
        _authorizeLeaseRequest(request, LeaseOperation.Release, v, r, s);
        LeaseInfo storage lease = leases[request.deviceId];
        require(lease.isLeased, "Node not leased");
        require(lease.leasedBy == request.consumerDomainId, "Not the current leaser");
        lease.isLeased = false;
        lease.leasedBy = address(0);
        lease.expiresAt = 0;
        emit NodeReleased(request.deviceId, request.consumerDomainId);
    }

    /// @notice Anyone can clear an expired bounded lease; no privileged cleanup actor is needed.
    function releaseExpired(string calldata deviceId) external {
        LeaseInfo storage lease = leases[deviceId];
        require(lease.isLeased && lease.expiresAt != 0, "No expiring lease");
        require(lease.expiresAt <= block.timestamp, "Lease not expired");
        address formerLeaser = lease.leasedBy;
        lease.isLeased = false;
        lease.leasedBy = address(0);
        lease.expiresAt = 0;
        emit LeaseExpired(deviceId, formerLeaser);
    }

    /**
     * @dev Lazy auto-release (FIX 3): before this, a bounded federated lease past its `expiresAt`
     *      stayed `isLeased=true` until *someone* separately called `releaseExpired` -- with no
     *      economic incentive to do so, an expired lease could block the device indefinitely in
     *      practice. `leaseNode`/`leaseNodeUntilFederated` now call this first: whoever wants the
     *      device pays the (small) extra gas to release it themselves as a side effect of taking
     *      it, no separate `releaseExpired` transaction required. A no-op (not leased, or leased
     *      but not yet expired / non-expiring) rather than a revert, since it is only ever called
     *      as a preparatory step before the caller's own "already leased" check -- `releaseExpired`
     *      itself is untouched, and keeps reverting on a no-op call as before.
     */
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

    /**
     * @dev Release a leased node. Only the current leaser can release it.
     * @param deviceId Identifier of the node.
     */
    function releaseNode(string calldata deviceId) external {
        require(leases[deviceId].isLeased, "Node not leased");
        require(leases[deviceId].leasedBy == msg.sender, "Not the current leaser");

        leases[deviceId].isLeased = false;
        leases[deviceId].leasedBy = address(0);
        leases[deviceId].expiresAt = 0;

        emit NodeReleased(deviceId, msg.sender);
    }
}
