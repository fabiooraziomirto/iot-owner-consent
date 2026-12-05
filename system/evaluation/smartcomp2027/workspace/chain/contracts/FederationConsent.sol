// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;

/**
 * @title FederationConsent
 * @dev Single-domain building block for the dual-consent federation model: records the local
 *      domain's per-pair Provider/Consumer relationship toward external domains, and the board's
 *      own signed manifest of which (external domain, stack) pairs it accepts. Both sides can
 *      revoke their own consent unilaterally. Cross-chain verification (M15, see the bottom of
 *      this file) lets a relayer submit signed attestations of another domain's board consent,
 *      verified on-chain against an explicitly registered trusted signer.
 */
contract FederationConsent {
    /// @notice Local domain identity, set at deploy time.
    address public immutable domainAdmin;

    struct StackConsent {
        string stackId;
        string[] deviceIdPrefixes;
        bool active;
    }

    struct DomainRelation {
        bool isProvider;
        bool isConsumer;
        bool active;
    }

    /// @dev A board may have exactly one active IoTronic identity at a time.  The mapping is
    /// deliberately keyed by a hash: device identifiers are operational data and must not be
    /// enumerable from a public contract getter by accident.
    struct DeviceIdentity {
        address board;
        bool active;
    }

    /// @dev FIX 4 (DoS mitigation): one entry per distinct literal prefix string ever declared for
    ///      a (board, externalDomainId) pair. A literal prefix is exclusively owned by at most one
    ///      active stack at a time -- declareBoardConsent/the mirrored equivalent below revert if a
    ///      board tries to declare a prefix a DIFFERENT one of its own still-active stacks already
    ///      owns (see `_incrementPrefixIndex`). This is a deliberate, disclosed restriction the old
    ///      linear scan never enforced (it silently allowed two stacks to share an identical
    ///      literal prefix, matching as long as either was active): a reference-counted design
    ///      without this restriction can end up reporting a REVOKED stack's id as the informational
    ///      `stackId` return value once the stack that happened to be the last one indexed for that
    ///      prefix is revoked, even while `matched` correctly stays true because another stack still
    ///      owns it -- a real correctness bug, not just a cosmetic tie-break difference, caught in
    ///      review. Enforcing exclusive ownership at declare time removes the ambiguity entirely:
    ///      `stackId` is always the one and only active owner, never stale.
    struct PrefixIndexEntry {
        bool active;
        string stackId;
    }

    /// @notice board => externalDomainId => stackId => consent declared by that board
    mapping(address => mapping(address => mapping(string => StackConsent))) public boardConsents;

    /// @notice board => externalDomainId => list of stackIds declared (for enumeration/matching)
    mapping(address => mapping(address => string[])) public boardStackIds;

    /// @notice board => externalDomainId => keccak256(prefix) => index entry. O(1) alternative to
    ///         scanning boardStackIds/boardConsents in matchBoardConsent -- see FIX 4 above.
    mapping(address => mapping(address => mapping(bytes32 => PrefixIndexEntry))) internal boardPrefixIndex;

    /// @notice externalDomainId => Provider/Consumer relation declared by the local domainAdmin
    mapping(address => DomainRelation) public domainRelations;
    mapping(bytes32 => DeviceIdentity) private deviceIdentities;
    mapping(address => bytes32) private activeIdentityOfBoard;

    bytes32 public activePolicyHash;
    uint64 public activePolicyVersion;

    /// @notice Enumeration of external domains with a relation ever declared
    address[] public declaredExternalDomains;
    mapping(address => bool) private _externalDomainSeen;

    /// @notice M17 correctional fix: monotonic counter for every locally-originated event that a
    ///         relayer may forward cross-domain (both channels below share it, same tradeoff
    ///         already accepted in M15 for the relayer-assigned sequence it replaces -- a strict
    ///         FIFO order across all of this domain's outbound messages, not just per-board/stack).
    ///         Previously this value was chosen by the relayer itself at forward time
    ///         (chain_relayer.py, self.last_sequence + 1), which meant a checkpoint rewind (e.g.
    ///         the chain-reset handling below in the relayer) could replay a historical event with
    ///         a FRESH, higher sequence than it originally had -- defeating the strictly-increasing
    ///         check on the receiving domain, which has no way to tell "replayed old content" from
    ///         "genuinely new content" once the sequence number itself is not tied to the original
    ///         event. Emitting it here, incremented atomically in the same transaction as the
    ///         state change, makes it immutable history from the relayer's perspective: it can only
    ///         ever transport the value, never assign it.
    uint256 public outboundSequence;

    event DomainRelationDeclared(address indexed externalDomainId, bool isProvider, bool isConsumer, uint256 sequence);
    event DomainRelationRevoked(address indexed externalDomainId, uint256 sequence);
    event BoardConsentDeclared(address indexed board, address indexed externalDomainId, string stackId, uint256 sequence);
    event BoardConsentRevoked(address indexed board, address indexed externalDomainId, string stackId, uint256 sequence);
    event DeviceIdentityDeclared(string deviceId, address indexed boardAddress, uint256 sequence);
    event DeviceIdentityRevoked(string deviceId, address indexed boardAddress, uint256 sequence);
    event PolicyActivated(bytes32 indexed policyHash, uint64 indexed policyVersion);

    /// @notice Post-remediation (objection 1, gate 2b): fired instead of reverting when a mirrored
    ///         BoardConsentRevoked has nothing to revoke (never mirrored, or already inactive) --
    ///         see _applyCrossDomainMessage's BoardConsentRevoked branch.
    event BoardConsentRevokeSuperseded(address indexed board, address indexed sourceDomainId, string stackId);

    function _nextOutboundSequence() internal returns (uint256) {
        outboundSequence += 1;
        return outboundSequence;
    }

    constructor(address _domainAdmin) {
        require(_domainAdmin != address(0), "Invalid domain admin address");
        domainAdmin = _domainAdmin;

        DOMAIN_SEPARATOR = keccak256(
            abi.encode(
                EIP712_DOMAIN_TYPEHASH,
                keccak256(bytes("FederationConsent")),
                keccak256(bytes("1")),
                block.chainid,
                address(this)
            )
        );

        // Deliberately NOT bound to chainId/verifyingContract (unlike DOMAIN_SEPARATOR above):
        // the board's authorization is self-checked on ITS OWN source instance
        // (setBoardAuthorization) and independently re-checked on the destination instance
        // (_verifyBoardAuth) -- two different deployed contracts computing the exact same
        // digest. A domain separator baked to `address(this)`/`block.chainid` would make that
        // impossible by construction. Instance binding for the board's signature instead lives
        // in explicit MESSAGE fields (BoardConsentAuthorizationContent below), each side
        // checking only the half of the binding it is actually in a position to enforce.
        BOARD_AUTH_DOMAIN_SEPARATOR = keccak256(
            abi.encode(
                BOARD_AUTH_DOMAIN_TYPEHASH,
                keccak256(bytes("FederationConsent")),
                keccak256(bytes("1"))
            )
        );
    }

    // --- Domain Admin side ---

    /**
     * @dev Declare (or update in place) this domain's Provider/Consumer relation toward a
     *      specific external domain. Idempotent: re-declaring overwrites the previous flags and
     *      reactivates the relation without requiring a prior revoke.
     */
    function declareDomainRelation(address externalDomainId, bool isProvider, bool isConsumer) external {
        require(msg.sender == domainAdmin, "Not the domain admin");
        require(externalDomainId != address(0), "Invalid external domain");
        require(isProvider || isConsumer, "Must be provider, consumer, or both");

        if (!_externalDomainSeen[externalDomainId]) {
            _externalDomainSeen[externalDomainId] = true;
            declaredExternalDomains.push(externalDomainId);
        }
        domainRelations[externalDomainId] = DomainRelation(isProvider, isConsumer, true);
        emit DomainRelationDeclared(externalDomainId, isProvider, isConsumer, _nextOutboundSequence());
    }

    /**
     * @dev Unilateral revoke: only the domainAdmin, no need for the external domain's agreement.
     *      Historical isProvider/isConsumer flags are kept for audit purposes.
     */
    function revokeDomainRelation(address externalDomainId) external {
        require(msg.sender == domainAdmin, "Not the domain admin");
        DomainRelation storage rel = domainRelations[externalDomainId];
        require(rel.isProvider || rel.isConsumer, "Relation never declared");
        require(rel.active, "Relation already revoked");

        rel.active = false;
        emit DomainRelationRevoked(externalDomainId, _nextOutboundSequence());
    }

    /// @notice Activates the exact, versioned policy that controllers are allowed to enforce.
    /// Off-chain policy text is hashed canonically; the chain is the authority on activation.
    function activatePolicy(bytes32 policyHash, uint64 policyVersion) external {
        require(msg.sender == domainAdmin, "Not the domain admin");
        require(policyHash != bytes32(0), "Invalid policy hash");
        require(policyVersion > activePolicyVersion, "Policy version not increasing");
        activePolicyHash = policyHash;
        activePolicyVersion = policyVersion;
        emit PolicyActivated(policyHash, policyVersion);
    }

    // --- Board side ---

    /**
     * @dev Board declares (or updates in place) which deviceId prefixes of a given stack it
     *      accepts from a given external domain. msg.sender is the board's own key — the tx
     *      signature itself is the "signed manifest" in this single-domain phase.
     */
    function declareBoardConsent(
        address externalDomainId,
        string calldata stackId,
        string[] calldata deviceIdPrefixes
    ) external virtual {
        require(externalDomainId != address(0), "Invalid external domain");
        require(bytes(stackId).length > 0, "Empty stackId");
        require(deviceIdPrefixes.length > 0, "Empty prefix list");
        _requireNoEmptyPrefix(deviceIdPrefixes);

        StackConsent storage existing = boardConsents[msg.sender][externalDomainId][stackId];
        bool isNew = bytes(existing.stackId).length == 0;

        if (isNew) {
            boardStackIds[msg.sender][externalDomainId].push(stackId);
        } else if (existing.active) {
            // Re-declaring in place (FIX 4): release the old prefixes' contribution to the index
            // before the new list takes over, so a stale prefix doesn't keep matching forever.
            _decrementPrefixIndex(boardPrefixIndex[msg.sender][externalDomainId], existing.deviceIdPrefixes);
        }
        boardConsents[msg.sender][externalDomainId][stackId] = StackConsent(stackId, deviceIdPrefixes, true);
        _incrementPrefixIndex(boardPrefixIndex[msg.sender][externalDomainId], deviceIdPrefixes, stackId);
        emit BoardConsentDeclared(msg.sender, externalDomainId, stackId, _nextOutboundSequence());
    }

    /**
     * @dev Unilateral revoke: only the board that declared the consent (msg.sender), no need for
     *      the domain's agreement. There is no delegation of revocation to third parties.
     */
    function revokeBoardConsent(address externalDomainId, string calldata stackId) external {
        StackConsent storage existing = boardConsents[msg.sender][externalDomainId][stackId];
        require(bytes(existing.stackId).length > 0, "Consent never declared");
        require(existing.active, "Consent already revoked");

        existing.active = false;
        _decrementPrefixIndex(boardPrefixIndex[msg.sender][externalDomainId], existing.deviceIdPrefixes);
        emit BoardConsentRevoked(msg.sender, externalDomainId, stackId, _nextOutboundSequence());
    }

    /**
     * @dev FIX 4 helpers: keep a PrefixIndexEntry mapping's active/stackId in sync when a stack's
     *      prefix list is added (declare) or removed (revoke / superseded by a re-declare). Cost is
     *      O(number of prefixes in the ONE stack being touched), paid once at declare/revoke time
     *      -- not O(total prefixes ever declared), which is what made
     *      matchBoardConsent/matchCrossDomainConsent's read cost grow with history before this fix.
     *      Enforces exclusive ownership of a literal prefix string per (board, externalDomainId):
     *      reverts if a DIFFERENT still-active stack already owns it, so `stackId` in the index is
     *      always the single active owner, never ambiguous or stale (see PrefixIndexEntry's
     *      NatSpec for the correctness bug this prevents).
     */
    function _incrementPrefixIndex(
        mapping(bytes32 => PrefixIndexEntry) storage index,
        string[] calldata prefixes,
        string calldata stackId
    ) internal {
        for (uint256 i = 0; i < prefixes.length; i++) {
            PrefixIndexEntry storage entry = index[keccak256(bytes(prefixes[i]))];
            require(
                !entry.active || keccak256(bytes(entry.stackId)) == keccak256(bytes(stackId)),
                "Prefix already active under another stack"
            );
            entry.active = true;
            entry.stackId = stackId;
        }
    }

    function _decrementPrefixIndex(
        mapping(bytes32 => PrefixIndexEntry) storage index,
        string[] storage prefixes
    ) internal {
        uint256 len = prefixes.length;
        for (uint256 i = 0; i < len; i++) {
            index[keccak256(bytes(prefixes[i]))].active = false;
        }
    }

    /// @dev FIX 4 correctness fix: an empty-string prefix used to match EVERY deviceId under the
    ///      old `_hasPrefix`-based scan (an empty prefix is trivially a prefix of anything) -- a
    ///      silent, undeclared "wildcard consent" footgun nothing ever validated against. The new
    ///      index's match loop only ever tries prefix lengths 1..len(deviceId), so it would instead
    ///      silently stop matching an empty-string declaration, a second undeclared behavior change.
    ///      Rejecting an empty literal prefix outright at declare time removes both: no wildcard
    ///      consent was ever a deliberately supported feature, and its removal is now explicit and
    ///      immediate rather than a silently different result.
    function _requireNoEmptyPrefix(string[] calldata prefixes) internal pure {
        for (uint256 i = 0; i < prefixes.length; i++) {
            require(bytes(prefixes[i]).length > 0, "Empty prefix not allowed");
        }
    }

    /// @notice Bind the caller's board key to its currently active IoTronic device id.
    function declareDeviceIdentity(string calldata deviceId) external {
        require(bytes(deviceId).length > 0, "Empty deviceId");
        bytes32 identityHash = keccak256(bytes(deviceId));
        DeviceIdentity storage claimed = deviceIdentities[identityHash];
        require(!claimed.active || claimed.board == msg.sender, "DeviceId bound to another board");

        bytes32 previous = activeIdentityOfBoard[msg.sender];
        require(previous == bytes32(0) || previous == identityHash, "Revoke previous identity first");
        deviceIdentities[identityHash] = DeviceIdentity(msg.sender, true);
        activeIdentityOfBoard[msg.sender] = identityHash;
        emit DeviceIdentityDeclared(deviceId, msg.sender, _nextOutboundSequence());
    }

    function revokeDeviceIdentity(string calldata deviceId) external {
        bytes32 identityHash = keccak256(bytes(deviceId));
        DeviceIdentity storage identity = deviceIdentities[identityHash];
        require(identity.active && identity.board == msg.sender, "Identity not owned by board");
        identity.active = false;
        activeIdentityOfBoard[msg.sender] = bytes32(0);
        emit DeviceIdentityRevoked(deviceId, msg.sender, _nextOutboundSequence());
    }

    function getDeviceIdentity(string calldata deviceId) external view returns (address board, bool active) {
        DeviceIdentity storage identity = deviceIdentities[keccak256(bytes(deviceId))];
        return (identity.board, identity.active);
    }

    // --- Read/match helpers ---

    function getDomainRelation(address externalDomainId)
        external
        view
        returns (bool isProvider, bool isConsumer, bool active)
    {
        DomainRelation storage rel = domainRelations[externalDomainId];
        return (rel.isProvider, rel.isConsumer, rel.active);
    }

    /**
     * @dev Returns whether `deviceId` matches an active stack prefix declared by `board` for
     *      `externalDomainId`. Never reverts, even if the board declared nothing.
     * @notice FIX 4 (DoS mitigation): this used to scan every stackId the board ever declared and,
     *         within each, every declared prefix -- gas grew linearly with the board's own
     *         declaration history (self-DoS scope: only that board's future matches got more
     *         expensive, never an unrelated board's, but still unbounded for that board). Now
     *         checks each of deviceId's own prefixes (there are at most length(deviceId) of them,
     *         a small caller-controlled bound unrelated to declaration history) against the O(1)
     *         index maintained by declareBoardConsent/revokeBoardConsent, which enforces exclusive
     *         prefix ownership (see PrefixIndexEntry's NatSpec) so `stackId` is never ambiguous.
     *         Two disclosed, deliberate semantic changes from the old scan: (1) an empty-string
     *         prefix is now rejected at declare time instead of silently matching every deviceId;
     *         (2) two different stacks can no longer share an identical literal prefix (the old
     *         scan silently allowed it).
     */
    function matchBoardConsent(address board, address externalDomainId, string calldata deviceId)
        external
        view
        returns (bool matched, string memory stackId)
    {
        bytes calldata deviceIdBytes = bytes(deviceId);
        mapping(bytes32 => PrefixIndexEntry) storage index = boardPrefixIndex[board][externalDomainId];

        for (uint256 len = 1; len <= deviceIdBytes.length; len++) {
            PrefixIndexEntry storage entry = index[keccak256(deviceIdBytes[:len])];
            if (entry.active) {
                return (true, entry.stackId);
            }
        }
        return (false, "");
    }

    // ============================================================================================
    // M15: Cross-domain message verification
    //
    // Everything below is new surface area added on top of the M13 model above, which is left
    // untouched. A relayer (off-chain, untrusted for authorization) observes events on a remote
    // domain's FederationConsent instance, has the remote domain's domainAdmin sign an EIP-712
    // attestation of what it observed, and submits it here. This contract verifies the signature
    // against an explicitly registered trusted signer before mirroring any remote state -- the
    // relayer itself never has authority to make anything true.
    // ============================================================================================

    enum CrossDomainMsgType {
        DomainRelationDeclared,
        DomainRelationRevoked,
        BoardConsentDeclared,
        BoardConsentRevoked,
        DeviceIdentityDeclared,
        DeviceIdentityRevoked
    }

    struct CrossDomainMessage {
        CrossDomainMsgType msgType;
        address sourceDomainId;       // domainAdmin of the domain that attests/signs this message
        address destinationDomainId;  // domainAdmin of the intended recipient (must be this contract's)
        address board;                // relevant for BoardConsent* only, address(0) otherwise
        string stackId;               // relevant for BoardConsent* only
        string deviceId;              // relevant for DeviceIdentity* only
        string[] deviceIdPrefixes;    // relevant for BoardConsentDeclared only
        bool isProvider;              // relevant for DomainRelation* only
        bool isConsumer;              // relevant for DomainRelation* only
        uint256 sequence;             // strictly increasing per sourceDomainId, chosen by the sender
    }

    // EIP-712 domain separator, bound to this chain and this contract instance so a signed
    // message cannot be replayed against a different contract or a different chain.
    bytes32 private constant EIP712_DOMAIN_TYPEHASH = keccak256(
        "EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)"
    );
    bytes32 private constant MESSAGE_TYPEHASH = keccak256(
        "CrossDomainMessage(uint8 msgType,address sourceDomainId,address destinationDomainId,address board,string stackId,string deviceId,bytes32 deviceIdPrefixesHash,bool isProvider,bool isConsumer,uint256 sequence)"
    );
    bytes32 internal immutable DOMAIN_SEPARATOR;

    /// @notice remoteDomainId => address trusted to sign attestations claiming to originate from it.
    /// @dev Must be registered explicitly by this domain's admin before any message from that
    ///      remote domain can be accepted -- no implicit trust of any relayer or third party.
    mapping(address => address) public trustedRemoteSigner;

    /// @notice Hash of every message already applied, for replay protection. A message is
    ///         identified by its full EIP-712 digest, so at-least-once relaying is safe: the
    ///         relayer does not need to guarantee exactly-once delivery.
    mapping(bytes32 => bool) public processedMessages;

    /// @notice Highest sequence number ever applied per sourceDomainId, across every object. Kept
    ///         for backward-compatible read access (relayer/CLI/evaluation scripts that only ever
    ///         display "how far has this domain's mirror advanced") -- NOT used to decide
    ///         acceptance any more (see lastAppliedSequenceByObject below). Always equals
    ///         max(lastAppliedSequenceByObject[sourceDomainId][*]).
    mapping(address => uint256) public lastAppliedSequence;

    /// @notice Post-remediation fix (paper/REVIEW_PRE_SUBMISSION.md P0 #4): the actual
    ///         replay/reorder check is now scoped per (sourceDomainId, object), object being
    ///         `message.board` for BoardConsent*/DeviceIdentity* messages and address(0) for
    ///         DomainRelation* messages (one object per source-destination pair). Before this
    ///         fix, a single counter per sourceDomainId was shared by every object: an
    ///         independent event Y (e.g. a different board's declare) delivered at a higher
    ///         sequence than a still-in-flight, lower-sequence event X (e.g. a revoke for an
    ///         unrelated board) permanently rejected X once it arrived -- "Sequence not
    ///         increasing" -- even though X and Y concern entirely unrelated state. Scoping by
    ///         object preserves the anti-replay/anti-reorder guarantee WITHIN one object's own
    ///         history (a stale message for the SAME object is still rejected) while removing the
    ///         false cross-object blocking. See FederationCrossDomainSequenceScoping.test.ts for
    ///         the exact counterexample this closes.
    ///
    /// @dev Second remediation (paper/REVIEW_8PAGES_2026-09-12.md point 4 / EXPC_SameBoardMultiStackSequencing.test.ts):
    ///      the fix above still keyed `object` by `message.board` ALONE for BoardConsent*
    ///      messages -- a board with several stacks shares one counter across all of them. An
    ///      independent declare for stack Y of a board, delivered at a higher sequence, could
    ///      permanently block a still-in-flight revoke for a DIFFERENT stack X of the SAME
    ///      board, with no recovery on retry (X's mirrored state would never converge). The key
    ///      type is now `bytes32`, derived by `_objectKey` below: BoardConsent* messages are now
    ///      keyed by `keccak256(board, stackId)` (isolating stacks of the same board from each
    ///      other), DomainRelation*/DeviceIdentity* messages keep their previous granularity
    ///      (address(0); keccak256(board) respectively -- no behavior change for those, only a
    ///      type change for a uniform key). Safe to change without touching any external
    ///      caller: verified in this session that this mapping is read by no
    ///      script/CLI/relayer -- only the address-keyed aggregate `lastAppliedSequence` below is.
    mapping(address => mapping(bytes32 => uint256)) public lastAppliedSequenceByObject;

    /// @notice Mirrored copy of a remote domain's own DomainRelationDeclared/Revoked state, kept
    ///         for audit/symmetry. NOT used by matchCrossDomainConsent (see below) -- the
    ///         authorization decision uses this domain's own local domainRelations, since that is
    ///         the authoritative statement of this (receiving/hosting) domain's policy.
    mapping(address => DomainRelation) public remoteDomainRelations;

    /// @notice Mirrored copy of a remote board's manifest, as attested by its home domain's admin.
    ///         remoteDomainId => board => stackId => consent
    mapping(address => mapping(address => mapping(string => StackConsent))) public remoteBoardConsents;
    mapping(address => mapping(address => string[])) public remoteBoardStackIds;
    mapping(address => mapping(bytes32 => DeviceIdentity)) private remoteDeviceIdentities;

    /// @notice Post-remediation (paper/REVIEW_CURRENT_8PAGES.md objection 3): mirrors, at the
    ///         destination, the same "one active identity per board" invariant the source chain
    ///         already enforces in declareDeviceIdentity (activeIdentityOfBoard). Populated by
    ///         _applyCrossDomainMessage's DeviceIdentityDeclared branch, which proactively
    ///         deactivates whatever this board's previous mirrored identity was -- this is what
    ///         lets the destination self-heal even if a corresponding DeviceIdentityRevoked is
    ///         reordered, delayed indefinitely, or dropped by the relayer entirely (a relayer can
    ///         censor/delay but never falsify, same trust model as everywhere else in this file).
    ///         remoteDomainId => board => identityHash of the board's currently-active mirrored
    ///         identity, or bytes32(0) if none.
    mapping(address => mapping(address => bytes32)) private remoteActiveIdentityOfBoard;

    /// @notice remoteDomainId => board => keccak256(prefix) => index entry. O(1) alternative to
    ///         scanning remoteBoardStackIds/remoteBoardConsents in matchCrossDomainConsent -- same
    ///         FIX 4 mitigation as boardPrefixIndex above, mirrored side.
    mapping(address => mapping(address => mapping(bytes32 => PrefixIndexEntry))) private remoteBoardPrefixIndex;

    event TrustedRemoteSignerRegistered(address indexed remoteDomainId, address signer);
    event CrossDomainMessageApplied(
        bytes32 indexed msgHash,
        CrossDomainMsgType indexed msgType,
        address indexed sourceDomainId,
        address board,
        uint256 sequence
    );

    /**
     * @dev Returns the full deviceIdPrefixes array for a board's consent. Needed because
     *      Solidity's auto-generated getter for `boardConsents` (a mapping to a struct containing
     *      a dynamic array) silently omits array members -- it only returns (stackId, active).
     *      The relayer needs the actual prefixes to attest to when relaying BoardConsentDeclared.
     */
    function getBoardConsentPrefixes(address board, address externalDomainId, string calldata stackId)
        external
        view
        returns (string[] memory)
    {
        return boardConsents[board][externalDomainId][stackId].deviceIdPrefixes;
    }

    /**
     * @dev Registers (or updates) the address trusted to sign cross-domain messages attesting to
     *      come from `remoteDomainId`. Only this domain's own admin can do this -- explicit,
     *      unilateral trust declaration, symmetric in spirit to declareDomainRelation.
     */
    function registerTrustedRemoteSigner(address remoteDomainId, address signerAddress) external {
        require(msg.sender == domainAdmin, "Not the domain admin");
        require(remoteDomainId != address(0), "Invalid remote domain");
        require(signerAddress != address(0), "Invalid signer address");
        trustedRemoteSigner[remoteDomainId] = signerAddress;
        emit TrustedRemoteSignerRegistered(remoteDomainId, signerAddress);
    }

    /**
     * @dev EIP-712 digest of a CrossDomainMessage. Exposed as `view` so an off-chain relayer/signer
     *      can recompute and verify the exact digest it is about to sign against this contract's
     *      own domain separator, instead of reimplementing the encoding independently.
     */
    function hashCrossDomainMessage(CrossDomainMessage calldata message) public view returns (bytes32) {
        bytes32 structHash = keccak256(
            abi.encode(
                MESSAGE_TYPEHASH,
                message.msgType,
                message.sourceDomainId,
                message.destinationDomainId,
                message.board,
                keccak256(bytes(message.stackId)),
                keccak256(bytes(message.deviceId)),
                _hashPrefixArray(message.deviceIdPrefixes),
                message.isProvider,
                message.isConsumer,
                message.sequence
            )
        );
        return keccak256(abi.encodePacked("\x19\x01", DOMAIN_SEPARATOR, structHash));
    }

    function _hashPrefixArray(string[] calldata prefixes) private pure returns (bytes32) {
        bytes32[] memory hashes = new bytes32[](prefixes.length);
        for (uint256 i = 0; i < prefixes.length; i++) {
            hashes[i] = keccak256(bytes(prefixes[i]));
        }
        return keccak256(abi.encodePacked(hashes));
    }

    /**
     * @dev Verifies a relayed cross-domain message against the registered trusted signer for its
     *      claimed source domain, checks replay protection (hash dedup + strictly increasing
     *      sequence), and applies its effect by mirroring state locally. Reverts on any failure --
     *      unlike matchBoardConsent/matchCrossDomainConsent, which never revert, this is a state
     *      transition, not a query, so a rejected message must not be silently absorbed.
     *      The relayer submitting the tx carries no authorization of its own: msg.sender is not
     *      checked at all, only the ECDSA signature over the message content.
     */
    function submitCrossDomainMessage(
        CrossDomainMessage calldata message,
        uint8 v,
        bytes32 r,
        bytes32 s
    ) external {
        // Post-remediation (paper/EXPERIMENTS_RESULTS_2026-09-12.md Experiment B, full closure):
        // BoardConsentDeclared is now MANDATORY via submitCrossDomainMessageWithBoardAuth --
        // this base path is no longer sufficient for it. Before this, a registered-but-dishonest
        // remote admin could single-handedly fabricate a BoardConsentDeclared with zero real
        // board cooperation (see submitCrossDomainMessageWithBoardAuth's NatSpec for the original
        // gap and its additive, opt-in fix). All other message types are unaffected: a false
        // *Revoked message only removes standing (never grants it), and DomainRelation* messages
        // are the admin's own state, not an impersonation of a third party.
        require(
            message.msgType != CrossDomainMsgType.BoardConsentDeclared,
            "BoardConsentDeclared requires submitCrossDomainMessageWithBoardAuth"
        );
        bytes32 digest = _verifyAdminAttestationAndReserveSequence(message, v, r, s);
        _applyCrossDomainMessage(message);
        emit CrossDomainMessageApplied(digest, message.msgType, message.sourceDomainId, message.board, message.sequence);
    }

    /// @notice board => nonce => already consumed. Anti-replay for
    ///         submitCrossDomainMessageWithBoardAuth's board-signed authorization (see its
    ///         NatSpec) -- independent of processedMessages/lastAppliedSequenceByObject, which
    ///         guard the admin's attestation, not the board's.
    mapping(address => mapping(uint256 => bool)) public usedBoardAuthNonce;

    event BoardConsentAuthorizedByBoard(address indexed board, address indexed destinationDomainId, uint256 nonce);

    /**
     * @dev Post-review remediation (paper/REVIEW_PRE_SUBMISSION.md P0 #2): submitCrossDomainMessage
     *      alone lets a dishonest-but-registered remote admin fabricate a BoardConsentDeclared
     *      message for a board that never actually called declareBoardConsent on the source chain
     *      -- the destination has no independent proof beyond the admin's own signature (Core
     *      Adversarial sc.~2, Table~tab:limits, "Domain Admin as trusted attestor"). This function
     *      closes that specific gap for callers who use it: in addition to the admin's EIP-712
     *      attestation (identical checks to submitCrossDomainMessage), it requires a SEPARATE
     *      signature from the board itself (message.board), over content bound to
     *      (sourceDomainId, destinationDomainId, board, stackId, prefixes, a board-chosen nonce,
     *      and a validity deadline) -- a signature only the real board's private key can produce,
     *      independent of and unforgeable by the admin/relayer. An admin can therefore no longer
     *      single-handedly manufacture board consent toward a destination: doing so now requires
     *      the board's own cooperation (or a compromise of the board's key, a materially different
     *      and already-disclosed threat, see Table~tab:limits' "Board impersonation" scenario).
     *
     *      Post-remediation (paper/REVIEW_CURRENT_8PAGES.md objection 2, "the board's signature does not
     *      identify the protocol instance"): this signature IS now full EIP-712 typed data
     *      (BOARD_AUTH_DOMAIN_SEPARATOR + BoardConsentAuthorizationContent below), and the four
     *      instance-binding fields (sourceChainId, sourceVerifyingContract, destinationChainId,
     *      destinationVerifyingContract) are explicit MESSAGE fields rather than living in a
     *      domain separator -- necessary because this exact signature must be self-checkable on
     *      the board's own SOURCE instance (setBoardAuthorization) and independently re-checked
     *      on the DESTINATION instance (_verifyBoardAuth), two different deployed contracts that
     *      must compute the identical digest; a domain separator baked to `address(this)` would
     *      make that impossible. Each side enforces only the half of the binding it can actually
     *      verify: the destination checks destinationChainId/destinationVerifyingContract against
     *      its own `block.chainid`/`address(this)` in _verifyBoardAuth; the source checks
     *      sourceChainId/sourceVerifyingContract the same way in setBoardAuthorization's
     *      self-check, at publish time. The destination has no independent way to verify the
     *      source fields' truthfulness without a light client (same already-disclosed "Domain
     *      Admin as trusted attestor of its own domain" limitation, CLAUDE.md sec. 5) -- but a
     *      board can no longer even self-publish an authorization ambiguous about which source
     *      instance issued it (e.g. a redeployed source domain reusing the same `domainAdmin`
     *      address). Replay across an unintended destination is further guarded, as before, by
     *      the message's own `destinationDomainId` having to equal `domainAdmin` (checked by
     *      _verifyAdminAttestationAndReserveSequence) for the submission to reach this point.
     *
     *      Scope: only meaningful for BoardConsentDeclared (the only message type this gap
     *      concerns -- a false DomainRelationDeclared is the admin lying about their OWN state,
     *      not impersonating a board; a false *Revoked message only removes standing, it cannot
     *      grant it). Reverts if called with any other msgType.
     *
     *      Post-remediation (paper/EXPERIMENTS_RESULTS_2026-09-12.md Experiment B, full closure):
     *      this path is now MANDATORY for BoardConsentDeclared -- submitCrossDomainMessage
     *      rejects that msgType outright (see its own NatSpec). This function was originally
     *      shipped as an additive, opt-in strengthening (the base path stayed available); it has
     *      since been made the only path for this message type, closing the gap at the system
     *      level, not just for callers who opted in. The relayer (relayer/app/chain_relayer.py)
     *      and the board's plugin (s4t-plugin/federation_consent_manifest/plugin.py) have been
     *      updated accordingly: the board now publishes its own cross-domain authorization via
     *      setBoardAuthorization (below) at declare time, and the relayer reads it from there
     *      instead of building a bare submitCrossDomainMessage for this msgType.
     */
    bytes32 private constant BOARD_AUTH_DOMAIN_TYPEHASH = keccak256(
        "EIP712Domain(string name,string version)"
    );
    bytes32 private constant BOARD_AUTH_TYPEHASH = keccak256(
        "BoardConsentAuthorization(address sourceDomainId,address destinationDomainId,address board,string stackId,bytes32 deviceIdPrefixesHash,uint256 nonce,uint256 validUntil,uint256 sourceChainId,address sourceVerifyingContract,uint256 destinationChainId,address destinationVerifyingContract)"
    );
    bytes32 private immutable BOARD_AUTH_DOMAIN_SEPARATOR;

    /// @dev The content actually signed by the board, excluding (v,r,s) -- kept as its own struct
    ///      so hashBoardConsentAuthorization can be called by an off-chain signer BEFORE a
    ///      signature exists (chicken-and-egg otherwise: v/r/s are the output of signing this).
    struct BoardConsentAuthorizationContent {
        uint256 nonce;
        uint256 validUntil;
        uint256 sourceChainId;
        address sourceVerifyingContract;
        uint256 destinationChainId;
        address destinationVerifyingContract;
    }

    struct BoardAuth {
        uint8 v;
        bytes32 r;
        bytes32 s;
        BoardConsentAuthorizationContent content;
    }

    function submitCrossDomainMessageWithBoardAuth(
        CrossDomainMessage calldata message,
        uint8 v,
        bytes32 r,
        bytes32 s,
        BoardAuth calldata boardAuth
    ) external {
        require(message.msgType == CrossDomainMsgType.BoardConsentDeclared, "Board auth only applies to BoardConsentDeclared");
        _verifyBoardAuth(message, boardAuth);

        bytes32 digest = _verifyAdminAttestationAndReserveSequence(message, v, r, s);
        _applyCrossDomainMessage(message);
        emit CrossDomainMessageApplied(digest, message.msgType, message.sourceDomainId, message.board, message.sequence);
    }

    /// @notice board => externalDomainId (destination) => stackId => the board's own
    ///         self-published cross-domain authorization for that destination/stack, set via
    ///         setBoardAuthorization below. This is what makes submitCrossDomainMessageWithBoardAuth
    ///         mandatory-but-still-liveness-friendly for BoardConsentDeclared: the board publishes
    ///         its signature once, on ITS OWN chain, at declare time -- the relayer reads it back
    ///         from here whenever it later needs to relay this stack to that destination, without
    ///         requiring the board to be online/reachable at relay time.
    struct StoredBoardAuth {
        bool exists;
        uint8 v;
        bytes32 r;
        bytes32 s;
        BoardConsentAuthorizationContent content;
    }
    mapping(address => mapping(address => mapping(string => StoredBoardAuth))) private boardAuthorizations;

    event BoardAuthorizationSet(address indexed board, address indexed destinationDomainId, string stackId, uint256 nonce, uint256 validUntil);

    /**
     * @dev The board itself (msg.sender) publishes a signature authorizing this domain's admin to
     *      relay its CURRENTLY-active declareBoardConsent(destinationDomainId, stackId, ...) to
     *      `destinationDomainId`, over the same digest submitCrossDomainMessageWithBoardAuth's
     *      destination-side _verifyBoardAuth will later check. Verified with ecrecover against
     *      msg.sender here too (self-check): catches a malformed/wrong-key signature immediately,
     *      at declare time, rather than only failing later on the destination chain. Requires an
     *      ACTIVE local consent for (msg.sender, destinationDomainId, stackId) to already exist --
     *      a board cannot pre-authorize a stack it has not itself declared. Also self-checks the
     *      SOURCE half of the instance binding here (sourceChainId/sourceVerifyingContract must
     *      match where this call is actually executing) -- see BoardAuth's NatSpec above for why
     *      this is the only place that half can be enforced at all.
     */
    function setBoardAuthorization(
        address destinationDomainId,
        string calldata stackId,
        BoardAuth calldata boardAuth
    ) external {
        StackConsent storage consent = boardConsents[msg.sender][destinationDomainId][stackId];
        require(consent.active, "No active board consent for this destination/stack");
        require(boardAuth.content.sourceChainId == block.chainid, "Board authorization not for this chain");
        require(boardAuth.content.sourceVerifyingContract == address(this), "Board authorization not for this contract");

        bytes32 digest = _boardAuthDigest(
            domainAdmin, destinationDomainId, msg.sender, stackId, consent.deviceIdPrefixes, boardAuth.content
        );
        address recovered = ecrecover(digest, boardAuth.v, boardAuth.r, boardAuth.s);
        require(recovered != address(0) && recovered == msg.sender, "Board authorization signature invalid");

        boardAuthorizations[msg.sender][destinationDomainId][stackId] =
            StoredBoardAuth(true, boardAuth.v, boardAuth.r, boardAuth.s, boardAuth.content);
        emit BoardAuthorizationSet(msg.sender, destinationDomainId, stackId, boardAuth.content.nonce, boardAuth.content.validUntil);
    }

    /// @notice Read-only accessor for the relayer: returns whether an authorization exists and,
    ///         if so, its signature components, validity window, and instance-binding fields.
    ///         Returns the struct directly (rather than a flat list of named returns, which
    ///         hits "stack too deep" at this field count) -- ABI-wise this is still a plain
    ///         tuple to any off-chain decoder, just nested one level for the `content` fields.
    function getBoardAuthorization(address board, address destinationDomainId, string calldata stackId)
        external
        view
        returns (StoredBoardAuth memory)
    {
        return boardAuthorizations[board][destinationDomainId][stackId];
    }

    /**
     * @dev EIP-712 digest of a board's cross-domain authorization. Exposed as `view` so an
     *      off-chain signer can recompute and verify the exact digest it is about to sign,
     *      instead of reimplementing the encoding independently (same role as
     *      hashCrossDomainMessage above, for the board-auth scheme instead of the admin one).
     *      Deliberately takes `content` (no v/r/s): the digest must exist BEFORE a signature can
     *      be produced over it.
     */
    function hashBoardConsentAuthorization(
        address sourceDomainId,
        address destinationDomainId,
        address board,
        string calldata stackId,
        string[] calldata deviceIdPrefixes,
        BoardConsentAuthorizationContent calldata content
    ) external view returns (bytes32) {
        return _boardAuthDigest(sourceDomainId, destinationDomainId, board, stackId, deviceIdPrefixes, content);
    }

    /// @dev Shared digest construction for the board's cross-domain authorization signature, used
    ///      by hashBoardConsentAuthorization (off-chain-facing), setBoardAuthorization (self-check
    ///      at declare time), and _verifyBoardAuth (destination-side check) -- factored out so the
    ///      three can never accidentally diverge. `stackId`/`deviceIdPrefixes` are `memory` (not
    ///      `calldata`) so this one function serves both a storage-array caller
    ///      (setBoardAuthorization, reading consent.deviceIdPrefixes) and calldata callers
    ///      (message.deviceIdPrefixes, or this external helper's own calldata array) -- Solidity
    ///      copies either into memory automatically at the call site.
    function _boardAuthDigest(
        address sourceDomainId,
        address destinationDomainId,
        address board,
        string memory stackId,
        string[] memory deviceIdPrefixes,
        BoardConsentAuthorizationContent calldata content
    ) private view returns (bytes32) {
        bytes32 structHash = keccak256(
            abi.encode(
                BOARD_AUTH_TYPEHASH,
                sourceDomainId,
                destinationDomainId,
                board,
                keccak256(bytes(stackId)),
                _hashPrefixArrayMemory(deviceIdPrefixes),
                content.nonce,
                content.validUntil,
                content.sourceChainId,
                content.sourceVerifyingContract,
                content.destinationChainId,
                content.destinationVerifyingContract
            )
        );
        return keccak256(abi.encodePacked("\x19\x01", BOARD_AUTH_DOMAIN_SEPARATOR, structHash));
    }

    /// @dev memory-array twin of _hashPrefixArray (which takes calldata) -- needed because
    ///      setBoardAuthorization reads deviceIdPrefixes out of storage (StackConsent), which
    ///      Solidity only allows copying to memory, not re-exposing as calldata.
    function _hashPrefixArrayMemory(string[] memory prefixes) private pure returns (bytes32) {
        bytes32[] memory hashes = new bytes32[](prefixes.length);
        for (uint256 i = 0; i < prefixes.length; i++) {
            hashes[i] = keccak256(bytes(prefixes[i]));
        }
        return keccak256(abi.encodePacked(hashes));
    }

    function _verifyBoardAuth(CrossDomainMessage calldata message, BoardAuth calldata boardAuth) private {
        require(block.timestamp <= boardAuth.content.validUntil, "Board authorization expired");
        require(!usedBoardAuthNonce[message.board][boardAuth.content.nonce], "Board authorization nonce already used");
        require(boardAuth.content.destinationChainId == block.chainid, "Board authorization not for this chain");
        require(boardAuth.content.destinationVerifyingContract == address(this), "Board authorization not for this contract");

        bytes32 digest = _boardAuthDigest(
            message.sourceDomainId,
            message.destinationDomainId,
            message.board,
            message.stackId,
            message.deviceIdPrefixes,
            boardAuth.content
        );
        address boardSigner = ecrecover(digest, boardAuth.v, boardAuth.r, boardAuth.s);
        require(boardSigner != address(0) && boardSigner == message.board, "Board authorization invalid");

        usedBoardAuthNonce[message.board][boardAuth.content.nonce] = true;
        emit BoardConsentAuthorizedByBoard(message.board, message.destinationDomainId, boardAuth.content.nonce);
    }

    /// @dev Derives the per-message "object" key used to scope sequence/replay protection (see
    ///      lastAppliedSequenceByObject's NatSpec above). BoardConsent* messages are keyed by
    ///      (board, stackId) so that different stacks of the same board never contend for the
    ///      same sequence slot; DomainRelation* messages share a single key per source domain
    ///      (there is only one such object per source-destination pair).
    ///
    ///      Post-remediation (paper/REVIEW_CURRENT_8PAGES.md objection 3): DeviceIdentity*
    ///      messages used to be keyed by board ALONE, while the state they actually mutate
    ///      (remoteDeviceIdentities) is indexed by deviceId hash, not board -- a mismatch that
    ///      let an independent declare(Y) for the same board permanently strand an in-flight
    ///      revoke(X) for a DIFFERENT identity of that same board ("Sequence not increasing"
    ///      forever), while X stayed mirrored as "active" with no recovery. Keyed by deviceId
    ///      hash now, matching remoteDeviceIdentities' real key exactly, so revoke(X) and
    ///      declare(Y) never contend for the same sequence slot regardless of delivery order.
    ///      This alone does not guarantee X ever gets deactivated if its revoke is delayed
    ///      indefinitely or dropped by the relayer -- see _applyCrossDomainMessage's
    ///      DeviceIdentityDeclared branch (remoteActiveIdentityOfBoard) for the self-healing half
    ///      of this fix, and EXPC_DeviceIdentitySequencing.test.ts for the exact counterexample.
    function _objectKey(CrossDomainMessage calldata message) private pure returns (bytes32) {
        if (
            message.msgType == CrossDomainMsgType.BoardConsentDeclared ||
            message.msgType == CrossDomainMsgType.BoardConsentRevoked
        ) {
            return keccak256(abi.encodePacked(message.board, message.stackId));
        }
        if (
            message.msgType == CrossDomainMsgType.DeviceIdentityDeclared ||
            message.msgType == CrossDomainMsgType.DeviceIdentityRevoked
        ) {
            return keccak256(bytes(message.deviceId));
        }
        return bytes32(0);
    }

    /// @dev Shared core of submitCrossDomainMessage/submitCrossDomainMessageWithBoardAuth: the
    ///      admin-attestation checks (trusted signer, hash dedup, per-object sequence,
    ///      ecrecover) and the bookkeeping updates, factored out so the stronger variant cannot
    ///      accidentally diverge from the base checks it also requires.
    function _verifyAdminAttestationAndReserveSequence(
        CrossDomainMessage calldata message,
        uint8 v,
        bytes32 r,
        bytes32 s
    ) private returns (bytes32 digest) {
        require(message.destinationDomainId == domainAdmin, "Not addressed to this domain");

        address signer = trustedRemoteSigner[message.sourceDomainId];
        require(signer != address(0), "Source domain not trusted");

        digest = hashCrossDomainMessage(message);
        require(!processedMessages[digest], "Message already processed");
        // Scoped per (sourceDomainId, object) -- see lastAppliedSequenceByObject's NatSpec above
        // and _objectKey's NatSpec for the per-stack granularity fix.
        bytes32 object = _objectKey(message);
        require(
            message.sequence > lastAppliedSequenceByObject[message.sourceDomainId][object],
            "Sequence not increasing"
        );

        address recovered = ecrecover(digest, v, r, s);
        require(recovered != address(0) && recovered == signer, "Invalid signature");

        processedMessages[digest] = true;
        lastAppliedSequenceByObject[message.sourceDomainId][object] = message.sequence;
        if (message.sequence > lastAppliedSequence[message.sourceDomainId]) {
            lastAppliedSequence[message.sourceDomainId] = message.sequence;
        }
    }

    function _applyCrossDomainMessage(CrossDomainMessage calldata message) private {
        if (message.msgType == CrossDomainMsgType.DomainRelationDeclared) {
            require(message.isProvider || message.isConsumer, "Must be provider, consumer, or both");
            remoteDomainRelations[message.sourceDomainId] = DomainRelation(message.isProvider, message.isConsumer, true);
        } else if (message.msgType == CrossDomainMsgType.DomainRelationRevoked) {
            remoteDomainRelations[message.sourceDomainId].active = false;
        } else if (message.msgType == CrossDomainMsgType.BoardConsentDeclared) {
            require(message.board != address(0), "Invalid board");
            require(bytes(message.stackId).length > 0, "Empty stackId");
            require(message.deviceIdPrefixes.length > 0, "Empty prefix list");
            _requireNoEmptyPrefix(message.deviceIdPrefixes);

            StackConsent storage existing = remoteBoardConsents[message.sourceDomainId][message.board][message.stackId];
            bool isNew = bytes(existing.stackId).length == 0;
            if (isNew) {
                remoteBoardStackIds[message.sourceDomainId][message.board].push(message.stackId);
            } else if (existing.active) {
                // Re-mirrored in place (FIX 4): same rationale as declareBoardConsent's local twin.
                _decrementPrefixIndex(remoteBoardPrefixIndex[message.sourceDomainId][message.board], existing.deviceIdPrefixes);
            }
            remoteBoardConsents[message.sourceDomainId][message.board][message.stackId] =
                StackConsent(message.stackId, message.deviceIdPrefixes, true);
            _incrementPrefixIndex(remoteBoardPrefixIndex[message.sourceDomainId][message.board], message.deviceIdPrefixes, message.stackId);
        } else if (message.msgType == CrossDomainMsgType.BoardConsentRevoked) {
            // Post-remediation (paper/REVIEW_CURRENT_8PAGES.md objection 1, gate 2b): a revoke for
            // a consent that was never mirrored (or already inactive) used to hard-revert
            // ("Consent never mirrored"). Under a real relayer/attestor, the corresponding declare
            // can be permanently superseded before it is ever relayed (the attestor refuses to
            // sign stale content once the source has moved on -- see
            // relayer/attestor/service.py's _check_content_matches_source) and never reaches this
            // contract at all -- there is then nothing to revoke, which is a benign, expected
            // outcome, not an error. Reverting it left the relayer with a message it could never
            // successfully apply, feeding the exact head-of-line blocking this fix closes (see
            // chain_relayer.py's per-object outbox draining, same remediation). Idempotent no-op
            // now, tracked via a dedicated event so a caller/harness can distinguish it from an
            // actual revocation.
            StackConsent storage existing = remoteBoardConsents[message.sourceDomainId][message.board][message.stackId];
            if (bytes(existing.stackId).length == 0 || !existing.active) {
                emit BoardConsentRevokeSuperseded(message.board, message.sourceDomainId, message.stackId);
            } else {
                existing.active = false;
                _decrementPrefixIndex(remoteBoardPrefixIndex[message.sourceDomainId][message.board], existing.deviceIdPrefixes);
            }
        } else if (message.msgType == CrossDomainMsgType.DeviceIdentityDeclared) {
            require(message.board != address(0), "Invalid board");
            require(bytes(message.deviceId).length > 0, "Empty deviceId");
            bytes32 identityHash = keccak256(bytes(message.deviceId));
            DeviceIdentity storage existingIdentity = remoteDeviceIdentities[message.sourceDomainId][identityHash];
            require(!existingIdentity.active || existingIdentity.board == message.board, "Remote deviceId conflict");

            // Self-healing half of the objection 3 fix (see _objectKey's NatSpec): mirror the
            // same "one active identity per board" invariant declareDeviceIdentity already
            // enforces on the source chain (activeIdentityOfBoard), so this board's previous
            // mirrored identity is deactivated proactively -- convergence no longer depends on a
            // corresponding DeviceIdentityRevoked for the old identity ever arriving at all.
            bytes32 previousHash = remoteActiveIdentityOfBoard[message.sourceDomainId][message.board];
            if (previousHash != bytes32(0) && previousHash != identityHash) {
                remoteDeviceIdentities[message.sourceDomainId][previousHash].active = false;
            }
            remoteDeviceIdentities[message.sourceDomainId][identityHash] = DeviceIdentity(message.board, true);
            remoteActiveIdentityOfBoard[message.sourceDomainId][message.board] = identityHash;
        } else if (message.msgType == CrossDomainMsgType.DeviceIdentityRevoked) {
            bytes32 identityHash = keccak256(bytes(message.deviceId));
            DeviceIdentity storage existingIdentity = remoteDeviceIdentities[message.sourceDomainId][identityHash];
            // Post-remediation: ownership is still a hard failure (never revoke an identity that
            // was never mirrored, or one owned by a different board), but "already inactive" is
            // now an idempotent no-op rather than a revert -- a revoke that arrives AFTER the
            // proactive deactivation above (declare(Y) already superseded this identity) is a
            // late-but-harmless message, not an error; reverting it would give the relayer
            // nothing useful to do with a message that is, from the destination's point of view,
            // already satisfied.
            require(existingIdentity.board == message.board, "Remote identity not owned by board");
            if (existingIdentity.active) {
                existingIdentity.active = false;
                if (remoteActiveIdentityOfBoard[message.sourceDomainId][message.board] == identityHash) {
                    remoteActiveIdentityOfBoard[message.sourceDomainId][message.board] = bytes32(0);
                }
            }
        }
    }

    function getRemoteDeviceIdentity(address remoteDomainId, string calldata deviceId)
        external view returns (address board, bool active)
    {
        DeviceIdentity storage identity = remoteDeviceIdentities[remoteDomainId][keccak256(bytes(deviceId))];
        return (identity.board, identity.active);
    }

    /**
     * @dev The dual-consent check for a cross-domain onboarding: (a) this (hosting) domain's own
     *      local policy toward the remote domain the board belongs to -- domainRelations, declared
     *      unilaterally by this domain's admin, no relay involved -- AND (b) the remote board's
     *      manifest, mirrored here via submitCrossDomainMessage from the remote domain's admin.
     *      Never reverts, mirroring the read-only style of matchBoardConsent.
     * @notice FIX 4 (DoS mitigation): the board-level check used to scan every stackId ever
     *         mirrored for (remoteDomainId, board) and, within each, every mirrored prefix -- gas
     *         grew linearly with that board's own mirrored declaration history (self-DoS scope,
     *         same as matchBoardConsent's pre-fix behavior). Now checks deviceId's own prefixes
     *         (bounded by its length, not by history) against the O(1) remoteBoardPrefixIndex
     *         maintained by _applyCrossDomainMessage, which enforces exclusive prefix ownership
     *         (see PrefixIndexEntry's NatSpec) so `stackId` is never ambiguous. Two disclosed,
     *         deliberate semantic changes from the old scan: (1) an empty-string prefix is now
     *         rejected at declare/mirror time instead of silently matching every deviceId; (2) two
     *         different stacks can no longer share an identical literal prefix.
     */
    function matchCrossDomainConsent(address remoteDomainId, address board, string calldata deviceId)
        external
        view
        returns (bool matched, string memory stackId, bool domainLevelOk, bool boardLevelOk)
    {
        DomainRelation storage rel = domainRelations[remoteDomainId];
        domainLevelOk = rel.active && (rel.isProvider || rel.isConsumer);

        // NOTE (post-c1029b1 incident, see CLAUDE.md sez. 6): a remote device-identity gate used
        // to sit here, requiring a DeviceIdentityDeclared message mirrored from the source domain
        // before this function would match at all. Nothing calls getRemoteDeviceIdentity or
        // otherwise consumes remoteDeviceIdentities anywhere in this codebase -- the federated
        // lease feature it was meant for uses the local getDeviceIdentity/matchBoardConsent pair
        // instead (see LeasingRegistry.sol / gateway/app/federated_leasing.py). Removed here
        // because it silently added a mandatory precondition to the shared M13-M25 dual-consent
        // match used by classic onboarding, which nothing in that flow ever satisfied.
        bytes calldata deviceIdBytes = bytes(deviceId);
        mapping(bytes32 => PrefixIndexEntry) storage index = remoteBoardPrefixIndex[remoteDomainId][board];

        for (uint256 len = 1; len <= deviceIdBytes.length; len++) {
            PrefixIndexEntry storage entry = index[keccak256(deviceIdBytes[:len])];
            if (entry.active) {
                boardLevelOk = true;
                stackId = entry.stackId;
                break;
            }
        }

        matched = domainLevelOk && boardLevelOk;
    }
}
