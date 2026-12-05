// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;

/**
 * @title BaselineTokenCapability
 * @dev ACE-OAuth-style (RFC 9200) capability-token baseline for the paper's external-comparison
 * table. ACE-OAuth issues a client a self-contained access token (a CWT) from an authorization
 * server, scoped to a resource and an expiry, that a resource server verifies without contacting
 * the authorization server (the "self-contained token" profile RFC 9200 defines for constrained
 * RS, e.g. via DTLS/OSCORE proof-of-possession) and can invalidate early via a token-identifier
 * blacklist. This contract reproduces that shape on-chain: the domain admin plays the
 * authorization-server role, off-chain-signing an EIP-712 token (deviceId scope, expiry, jti);
 * the contract plays the resource-server role, verifying the signature, expiry, and
 * non-revocation before granting a time-bounded lease -- without any second (board/device-side)
 * signature or cross-domain consent. This is a single-authority delegation baseline, distinct
 * from BaselineACL only in using a delegable bearer token instead of a per-consumer allowlist
 * entry, giving a second, more direct comparison point against the ACE-OAuth citation in
 * Sec. II (rfc9200).
 */
contract BaselineTokenCapability {
    address public immutable admin;

    bytes32 private constant TOKEN_TYPEHASH = keccak256(
        "AccessToken(string deviceId,address consumer,uint256 jti,uint64 issuedAt,uint64 expiresAt)"
    );
    bytes32 private immutable DOMAIN_SEPARATOR;

    // jti => revoked. Mirrors ACE-OAuth's early-revocation-list / introspection-revoked state,
    // the on-chain analogue of the authorization server telling the RS a token is no longer good
    // before its natural expiry.
    mapping(uint256 => bool) public revokedTokens;
    // deviceId => leased-by (address(0) if not leased).
    mapping(bytes32 => address) public leasedBy;

    event TokenRevoked(uint256 indexed jti);
    event Leased(string deviceId, address indexed consumer, uint256 indexed jti);
    event Released(string deviceId);

    error NotAdmin();
    error InvalidSigner();
    error TokenExpired();
    error TokenRevokedError();
    error AlreadyLeased();
    error NotLeaseHolder();
    error ConsumerMismatch();

    modifier onlyAdmin() {
        if (msg.sender != admin) revert NotAdmin();
        _;
    }

    constructor(address admin_) {
        admin = admin_;
        DOMAIN_SEPARATOR = keccak256(
            abi.encode(
                keccak256("EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)"),
                keccak256(bytes("S4TBaselineToken")),
                keccak256(bytes("1")),
                block.chainid,
                address(this)
            )
        );
    }

    struct AccessToken {
        string deviceId;
        address consumer;
        uint256 jti;
        uint64 issuedAt;
        uint64 expiresAt;
    }

    function _digest(AccessToken calldata t) private view returns (bytes32) {
        bytes32 structHash = keccak256(
            abi.encode(TOKEN_TYPEHASH, keccak256(bytes(t.deviceId)), t.consumer, t.jti, t.issuedAt, t.expiresAt)
        );
        return keccak256(abi.encodePacked("\x19\x01", DOMAIN_SEPARATOR, structHash));
    }

    /// @notice Authorization-server-side early revocation, the ACE-OAuth analogue of an
    /// introspection response flipping to "active: false" before the token's exp claim is
    /// reached.
    function revokeToken(uint256 jti) external onlyAdmin {
        revokedTokens[jti] = true;
        emit TokenRevoked(jti);
    }

    /// @notice Resource-server-side self-contained token verification: signature, expiry, and
    /// revocation status are all checked on-chain from the token alone, with no call back to the
    /// admin -- the ACE-OAuth "self-contained token" profile.
    function leaseNode(AccessToken calldata token, uint8 v, bytes32 r, bytes32 s) external {
        if (token.consumer != msg.sender) revert ConsumerMismatch();
        if (block.timestamp > token.expiresAt) revert TokenExpired();
        if (revokedTokens[token.jti]) revert TokenRevokedError();
        address signer = ecrecover(_digest(token), v, r, s);
        if (signer != admin) revert InvalidSigner();

        bytes32 key = keccak256(bytes(token.deviceId));
        if (leasedBy[key] != address(0)) revert AlreadyLeased();
        leasedBy[key] = msg.sender;
        emit Leased(token.deviceId, msg.sender, token.jti);
    }

    function releaseNode(string calldata deviceId) external {
        bytes32 key = keccak256(bytes(deviceId));
        if (leasedBy[key] != msg.sender) revert NotLeaseHolder();
        delete leasedBy[key];
        emit Released(deviceId);
    }
}
