// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;

interface IFederationConsent {
    function matchCrossDomainConsent(address remoteDomainId, address board, string calldata deviceId)
        external
        view
        returns (bool matched, string memory stackId, bool domainLevelOk, bool boardLevelOk);
}

/**
 * @title OnboardingTrust
 * @dev Registry of authorization for IoT devices onboarding.
 */
contract OnboardingTrust {
    /// @notice FederationInvalidated (M20) is distinct from Revoked: Revoked is a deliberate
    ///         action by owner/requester via revoke(), FederationInvalidated is the contract
    ///         itself detecting, via reconcileFederatedRequest, that the underlying federated
    ///         consent this request relied on has since decayed. Appended at the end so the
    ///         existing Pending/Approved/Rejected/Revoked ordinal values are unchanged.
    enum Status { Pending, Approved, Rejected, Revoked, FederationInvalidated }

    /// @notice Which authorization path produced an Approved status, for audit (M19) and, in a
    ///         later milestone (M20), to let a federated onboarding be invalidated when the
    ///         underlying federated consent is revoked.
    enum AuthPath { LocalAllowlist, Federation }

    struct Request {
        string deviceId;
        address requester;
        /// @notice For AuthPath.LocalAllowlist: the EOA that must call approve()/reject().
        ///         For AuthPath.Federation: the board's own address, i.e. the same `board`
        ///         address it used to declare its consent in FederationConsent -- not an EOA that
        ///         approves anything itself, matchCrossDomainConsent is what authorizes it.
        address owner;
        Status status;
        AuthPath authPath;
        /// @notice domainAdmin address of the remote domain that authorized this request via
        ///         federation. address(0) unless authPath == Federation.
        address remoteDomainId;
    }

    /// @notice Mapping from requestId to Request details
    mapping(uint256 => Request) public requests;

    /// @notice The ID of the next onboarding request to be created
    uint256 public nextRequestId;

    /// @dev FIX 4 (DoS mitigation): O(1) index from a deviceId's hash to the requestId of its most
    ///      recently created request, maintained in `requestOnboarding` below. Replaces the
    ///      backward linear scan getDeviceStatus/getDeviceAuthInfo used to do over ALL historical
    ///      requests -- semantics are identical (the latest-by-requestId match for that deviceId
    ///      string), only the lookup mechanism changed. Stored as requestId+1 so that 0 can mean
    ///      "this deviceId was never requested" without colliding with the valid requestId 0.
    mapping(bytes32 => uint256) private latestRequestIdPlusOneByDevice;

    /// @notice FederationConsent instance this domain trusts to verify cross-domain dual consent.
    ///         Immutable and set at deploy time: OnboardingTrust has no admin/owner role of its
    ///         own today, so making this configurable would require introducing one purely for
    ///         this purpose -- out of scope for M19 (see CLAUDE.md sez. 7, isolamento rigoroso).
    IFederationConsent public immutable federationConsent;

    event OnboardingRequested(uint256 indexed requestId, string deviceId, address indexed requester, address indexed owner);
    event OnboardingApproved(uint256 indexed requestId, string deviceId, address indexed owner);
    event OnboardingApprovedViaFederation(uint256 indexed requestId, string deviceId, address indexed remoteDomainId, address indexed board, string stackId);
    event OnboardingRejected(uint256 indexed requestId, string deviceId, address indexed owner);
    event OnboardingRevoked(uint256 indexed requestId, string deviceId, address indexed revoker);
    event OnboardingFederationInvalidated(uint256 indexed requestId, string deviceId, address indexed remoteDomainId, address indexed board);

    constructor(address _federationConsent) {
        require(_federationConsent != address(0), "Invalid federation consent address");
        federationConsent = IFederationConsent(_federationConsent);
    }

    /**
     * @dev Create a new onboarding request.
     * @param deviceId Identifier of the device.
     * @param owner Address that will own the device and must approve the request.
     */
    function requestOnboarding(string calldata deviceId, address owner) external returns (uint256) {
        // Post-remediation fix (paper/EXPERIMENTS_RESULTS_2026-09-12.md Experiment D /
        // OnboardingTrustReliableBindingBaseline.test.ts): before this fix, this function
        // unconditionally overwrote the "latest request for this deviceId" index, regardless of
        // the current latest request's status. An attacker who could not touch a genuine,
        // Approved request could still open and self-approve a SECOND, later request for the
        // identical deviceId string, silently hijacking every downstream reader of "the"
        // device's status (getDeviceStatus/getDeviceAuthInfo, LeasingRegistry included) -- a
        // hijack via request succession, not an impersonation of the original request. Requiring
        // the previous request (if any) to NOT be Approved forces an explicit revoke() first --
        // authorized only for that request's own owner or requester -- before anyone else can
        // open a request that supersedes it.
        uint256 previousIdPlusOne = latestRequestIdPlusOneByDevice[keccak256(bytes(deviceId))];
        if (previousIdPlusOne != 0) {
            Request storage previous = requests[previousIdPlusOne - 1];
            // Follow-up fix (2026-09-12, task point 1): the guard above originally only blocked
            // superseding an Approved request. A Pending request for the same deviceId was left
            // unguarded -- an attacker could still open a second Pending request for the same
            // deviceId, immediately becoming the "latest" request that getDeviceStatus/
            // getDeviceAuthInfo resolve to, and self-approve it (approve() only checks
            // req.owner == msg.sender on THAT request, never who created it), hijacking the
            // device even though the legitimate registrar's original Pending request still
            // exists untouched.
            //
            // Approved keeps its original, unconditional guard (an explicit revoke() by
            // owner/requester is still required -- no bypass, preserves the audit trail and the
            // pre-existing revert message/tests). Pending gets a new, narrower guard: a second
            // request for the same deviceId while the latest one is still Pending is allowed only
            // from the SAME requester (e.g. retrying/updating an own not-yet-decided submission
            // with a corrected owner address) -- anyone else must wait for that Pending request to
            // be resolved (approved -> then revoked, or rejected) first.
            require(
                previous.status != Status.Approved,
                "Device has an active approved request; revoke it first"
            );
            if (previous.status == Status.Pending) {
                require(
                    previous.requester == msg.sender,
                    "Device has a pending request from another requester"
                );
            }
        }

        uint256 requestId = nextRequestId++;

        requests[requestId] = Request({
            deviceId: deviceId,
            requester: msg.sender,
            owner: owner,
            status: Status.Pending,
            authPath: AuthPath.LocalAllowlist,
            remoteDomainId: address(0)
        });

        // FIX 4: keep the O(1) lookup index (see declaration above) in sync -- this request is now
        // the latest one for this deviceId string, superseding any earlier request for the same id.
        latestRequestIdPlusOneByDevice[keccak256(bytes(deviceId))] = requestId + 1;

        emit OnboardingRequested(requestId, deviceId, msg.sender, owner);
        return requestId;
    }

    /**
     * @dev Approve a pending request. Only the specified owner can approve.
     * @param requestId ID of the request.
     */
    function approve(uint256 requestId) external {
        Request storage req = requests[requestId];
        require(req.owner == msg.sender, "Not the owner");
        require(req.status == Status.Pending, "Request not pending");

        req.status = Status.Approved;
        req.authPath = AuthPath.LocalAllowlist;
        emit OnboardingApproved(requestId, req.deviceId, msg.sender);
    }

    /**
     * @dev Approve a pending request based on federated dual consent, verified on-chain via
     *      FederationConsent.matchCrossDomainConsent -- no owner signature required. Anyone may
     *      call this: authorization is fully determined by the on-chain match, not by msg.sender,
     *      mirroring the same non-gated-caller pattern already used by
     *      FederationConsent.submitCrossDomainMessage.
     * @param requestId ID of the request.
     * @param remoteDomainId domainAdmin address of the external domain the board belongs to.
     */
    function approveViaFederation(uint256 requestId, address remoteDomainId) external {
        Request storage req = requests[requestId];
        require(req.status == Status.Pending, "Request not pending");

        (bool matched, string memory stackId, , ) =
            federationConsent.matchCrossDomainConsent(remoteDomainId, req.owner, req.deviceId);
        require(matched, "Federation consent not matched");

        req.status = Status.Approved;
        req.authPath = AuthPath.Federation;
        req.remoteDomainId = remoteDomainId;

        emit OnboardingApprovedViaFederation(requestId, req.deviceId, remoteDomainId, req.owner, stackId);
    }

    /**
     * @dev Reject a pending request. Only the specified owner can reject.
     * @param requestId ID of the request.
     */
    function reject(uint256 requestId) external {
        Request storage req = requests[requestId];
        require(req.owner == msg.sender, "Not the owner");
        require(req.status == Status.Pending, "Request not pending");

        req.status = Status.Rejected;
        emit OnboardingRejected(requestId, req.deviceId, msg.sender);
    }

    /**
     * @dev Revoke an approved request. Can be called by owner or the original requester (admin).
     * @param requestId ID of the request.
     */
    function revoke(uint256 requestId) external {
        Request storage req = requests[requestId];
        require(req.owner == msg.sender || req.requester == msg.sender, "Not authorized");
        require(req.status == Status.Approved, "Request not approved");

        req.status = Status.Revoked;
        emit OnboardingRevoked(requestId, req.deviceId, msg.sender);
    }

    /**
     * @dev M20: reconciles a federated request whose underlying dual consent has decayed since
     *      approveViaFederation approved it -- OnboardingTrust has no live link to
     *      FederationConsent otherwise, so an Approved federated request stays Approved forever
     *      unless something explicitly re-checks and transitions it. Permissionless and on-chain,
     *      same shape as approveViaFederation: authorization to call this is irrelevant, only the
     *      re-verified match outcome matters. This produces an explicit, measurable staleness
     *      window between the underlying revocation and whoever calls this -- it does not close
     *      that window by itself (no automatic trigger), consistently with the relayer's own
     *      already-accepted best-effort liveness model (M15/M17): nothing here is a new class of
     *      risk for the protocol.
     * @param requestId ID of a currently Approved, federation-authorized request.
     */
    function reconcileFederatedRequest(uint256 requestId) external {
        Request storage req = requests[requestId];
        require(req.status == Status.Approved, "Request not approved");
        require(req.authPath == AuthPath.Federation, "Not a federated request");

        (bool matched, , , ) =
            federationConsent.matchCrossDomainConsent(req.remoteDomainId, req.owner, req.deviceId);
        require(!matched, "Federation consent still matches");

        req.status = Status.FederationInvalidated;
        emit OnboardingFederationInvalidated(requestId, req.deviceId, req.remoteDomainId, req.owner);
    }

    /**
     * @dev Returns the latest status of a given device via the O(1) index above.
     * @notice FIX 4 (DoS mitigation): this used to iterate backward through ALL historical
     *         requests -- gas grew linearly with the total request count, including requests
     *         belonging to completely unrelated devices, making it a cross-victim DoS vector (an
     *         unrelated flood of requestOnboarding calls inflated this call's cost for everyone).
     *         Now a direct mapping lookup, gas is constant regardless of history size. Return
     *         semantics are unchanged: the status of the most recently created request for this
     *         exact deviceId string, reverting if none was ever created.
     * @param deviceId Identifier of the device.
     * @return Status of the device. Reverts if not found.
     */
    function getDeviceStatus(string calldata deviceId) external view returns (Status) {
        uint256 idPlusOne = latestRequestIdPlusOneByDevice[keccak256(bytes(deviceId))];
        require(idPlusOne != 0, "Device not found");
        return requests[idPlusOne - 1].status;
    }

    /**
     * @dev Returns the latest status of a given device together with which authorization path
     *      produced it, via the same O(1) index as getDeviceStatus (FIX 4 -- same gas fix, same
     *      unchanged return semantics). Needed for audit and, in a later milestone (M20), to let a
     *      federated onboarding be traced back to the (remoteDomainId, board) that authorized it.
     * @param deviceId Identifier of the device.
     * @return status Status of the device.
     * @return authPath Which path produced the current status.
     * @return remoteDomainId The remote domain that authorized it, or address(0) if not federated.
     * @return owner The request's owner field (an EOA for LocalAllowlist, the board's address for Federation).
     */
    function getDeviceAuthInfo(string calldata deviceId)
        external
        view
        returns (Status status, AuthPath authPath, address remoteDomainId, address owner)
    {
        uint256 idPlusOne = latestRequestIdPlusOneByDevice[keccak256(bytes(deviceId))];
        require(idPlusOne != 0, "Device not found");
        Request storage req = requests[idPlusOne - 1];
        return (req.status, req.authPath, req.remoteDomainId, req.owner);
    }
}
