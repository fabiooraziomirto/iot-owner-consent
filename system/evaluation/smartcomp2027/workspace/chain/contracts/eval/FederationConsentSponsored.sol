// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;

import "../FederationConsent.sol";

/// EXPERIMENTAL variant: provider-local board consent with SPONSORED withdrawal.
///
/// The board signs a withdrawal off chain (EIP-712, bound to this chain and this contract) and any account (the
/// "submitter") may deliver it to every provider chain and pay the gas. The contract recovers the board key itself:
/// the submitter has no authority over the content, only over the timing of the delivery (it can delay, drop or
/// reorder, never forge, widen or retarget a withdrawal). Everything else is inherited unchanged, in particular the
/// direct path (`revokeBoardConsent`, sent by the board) and the read path (`matchBoardConsent`) that LeasingRegistry
/// and the Gateway guard use, so a sponsored withdrawal produces the same state and the same lease decisions.
///
/// Scope and ordering. A withdrawal names the board, the external (consumer) domain, the stack, a deadline and an
/// `epoch`. The epoch counts the declarations of that (board, domain, stack) on this chain: a withdrawal signed
/// before a later re-declaration (epoch below the current one) is void, so a submitter that holds a signed withdrawal
/// cannot replay it against a newer consent. An epoch at or above the current one is accepted: the board agent counts
/// the declarations it signed, which can run ahead of the chain only if a declaration was never mined, and a
/// withdrawal must not fail closed in that case. A second delivery of the same withdrawal finds the consent already
/// inactive and reverts, so it is idempotent in effect.
contract FederationConsentSponsored is FederationConsent {
    bytes32 private constant REVOCATION_TYPEHASH = keccak256(
        "BoardRevocation(address board,address externalDomainId,string stackId,uint64 epoch,uint64 deadline)"
    );
    // secp256k1 half order: reject the malleable (high-s) twin of a signature
    uint256 private constant HALF_ORDER = 0x7FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF5D576E7357A4501DDFE92F46681B20A0;

    /// @notice board => externalDomainId => stackId => number of declarations on this chain
    mapping(address => mapping(address => mapping(string => uint64))) public consentEpoch;

    event BoardConsentRevokedBySponsor(address indexed board, address indexed externalDomainId, string stackId, uint64 epoch, address indexed submitter);

    constructor(address _domainAdmin) FederationConsent(_domainAdmin) {}

    /// Same body as the base function plus the epoch counter (the base function is `virtual` for this reason).
    function declareBoardConsent(address externalDomainId, string calldata stackId, string[] calldata deviceIdPrefixes)
        external override
    {
        require(externalDomainId != address(0), "Invalid external domain");
        require(bytes(stackId).length > 0, "Empty stackId");
        require(deviceIdPrefixes.length > 0, "Empty prefix list");
        _requireNoEmptyPrefix(deviceIdPrefixes);

        StackConsent storage existing = boardConsents[msg.sender][externalDomainId][stackId];
        bool isNew = bytes(existing.stackId).length == 0;
        if (isNew) {
            boardStackIds[msg.sender][externalDomainId].push(stackId);
        } else if (existing.active) {
            _decrementPrefixIndex(boardPrefixIndex[msg.sender][externalDomainId], existing.deviceIdPrefixes);
        }
        boardConsents[msg.sender][externalDomainId][stackId] = StackConsent(stackId, deviceIdPrefixes, true);
        _incrementPrefixIndex(boardPrefixIndex[msg.sender][externalDomainId], deviceIdPrefixes, stackId);
        consentEpoch[msg.sender][externalDomainId][stackId] += 1;
        emit BoardConsentDeclared(msg.sender, externalDomainId, stackId, _nextOutboundSequence());
    }

    function revocationDigest(address board, address externalDomainId, string calldata stackId, uint64 epoch, uint64 deadline)
        public view returns (bytes32)
    {
        bytes32 structHash = keccak256(abi.encode(REVOCATION_TYPEHASH, board, externalDomainId, keccak256(bytes(stackId)), epoch, deadline));
        return keccak256(abi.encodePacked("\x19\x01", DOMAIN_SEPARATOR, structHash));
    }

    /// Apply a withdrawal signed by `board`; msg.sender is only the submitter that pays for the transaction.
    function revokeBoardConsentSigned(
        address board, address externalDomainId, string calldata stackId, uint64 epoch, uint64 deadline,
        uint8 v, bytes32 r, bytes32 s
    ) external {
        require(block.timestamp <= deadline, "Revocation expired");
        require(uint256(s) <= HALF_ORDER, "Malleable signature");
        address signer = ecrecover(revocationDigest(board, externalDomainId, stackId, epoch, deadline), v, r, s);
        require(signer != address(0) && signer == board, "Invalid board signature");
        require(epoch >= consentEpoch[board][externalDomainId][stackId], "Stale revocation epoch");

        StackConsent storage existing = boardConsents[board][externalDomainId][stackId];
        require(bytes(existing.stackId).length > 0, "Consent never declared");
        require(existing.active, "Consent already revoked");
        existing.active = false;
        _decrementPrefixIndex(boardPrefixIndex[board][externalDomainId], existing.deviceIdPrefixes);
        emit BoardConsentRevoked(board, externalDomainId, stackId, _nextOutboundSequence());
        emit BoardConsentRevokedBySponsor(board, externalDomainId, stackId, epoch, msg.sender);
    }
}
