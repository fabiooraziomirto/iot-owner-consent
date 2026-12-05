// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;

/// EXPERIMENTAL replicated-authorization variant (not an existing S4T component).
/// A board-signed grant bound to (board, provider, consumer, device-prefix scope),
/// with a monotone version; a revocation is a higher version with active=false.
library LeaseConsentGrantLib {
    struct Grant {
        address board;
        address provider;
        address consumer;
        string deviceIdPrefix;
        uint64 version;
        bool active;
        uint64 validUntil;
        uint256 srcChainId;
        address srcContract;
        uint256 dstChainId;
        address dstContract;
    }

    bytes32 internal constant DOMAIN_TYPEHASH = keccak256("EIP712Domain(string name,string version)");
    bytes32 internal constant GRANT_TYPEHASH = keccak256(
        "LeaseConsentGrant(address board,address provider,address consumer,string deviceIdPrefix,uint64 version,bool active,uint64 validUntil,uint256 srcChainId,address srcContract,uint256 dstChainId,address dstContract)"
    );

    function digest(Grant memory g) internal pure returns (bytes32) {
        bytes32 domainSep = keccak256(abi.encode(DOMAIN_TYPEHASH, keccak256("S4TLeaseConsentGrant"), keccak256("1")));
        bytes32 structHash = keccak256(abi.encode(
            GRANT_TYPEHASH, g.board, g.provider, g.consumer, keccak256(bytes(g.deviceIdPrefix)),
            g.version, g.active, g.validUntil, g.srcChainId, g.srcContract, g.dstChainId, g.dstContract
        ));
        return keccak256(abi.encodePacked("\x19\x01", domainSep, structHash));
    }

    function signer(Grant memory g, uint8 v, bytes32 r, bytes32 s) internal pure returns (address) {
        return ecrecover(digest(g), v, r, s);
    }

    function key(address board, address consumer, string memory prefix) internal pure returns (bytes32) {
        return keccak256(abi.encode(board, consumer, keccak256(bytes(prefix))));
    }
}

/// Source side (board's domain): validates the board signature, enforces version
/// monotonicity per (board, consumer, prefix) and emits the signed grant for relaying.
contract ConsentPublisher {
    using LeaseConsentGrantLib for LeaseConsentGrantLib.Grant;
    mapping(bytes32 => uint64) public lastVersion;
    event GrantPublished(LeaseConsentGrantLib.Grant grant, uint8 v, bytes32 r, bytes32 s);

    function publish(LeaseConsentGrantLib.Grant calldata g, uint8 v, bytes32 r, bytes32 s) external {
        require(g.srcChainId == block.chainid && g.srcContract == address(this), "Wrong source binding");
        require(bytes(g.deviceIdPrefix).length > 0, "Empty prefix");
        require(g.provider != address(0) && g.consumer != address(0), "Invalid grant");
        require(g.signer(v, r, s) == g.board && g.board != address(0), "Invalid board signature");
        bytes32 k = LeaseConsentGrantLib.key(g.board, g.consumer, g.deviceIdPrefix);
        require(g.version > lastVersion[k], "Stale grant version");
        lastVersion[k] = g.version;
        emit GrantPublished(g, v, r, s);
    }
}

/// Provider side: replicated store. Anyone may import (the board signature is the only authority).
contract ReplicatedConsentStore {
    using LeaseConsentGrantLib for LeaseConsentGrantLib.Grant;
    struct Entry { uint64 version; bool active; uint64 validUntil; }
    address public immutable provider;
    mapping(bytes32 => Entry) public entries;
    event GrantImported(address indexed board, address indexed consumer, bytes32 indexed prefixHash, uint64 version, bool active);

    constructor(address provider_) { provider = provider_; }

    function importGrant(LeaseConsentGrantLib.Grant calldata g, uint8 v, bytes32 r, bytes32 s) external {
        require(g.provider == provider, "Not addressed to this provider");
        require(g.dstChainId == block.chainid && g.dstContract == address(this), "Wrong destination binding");
        require(bytes(g.deviceIdPrefix).length > 0, "Empty prefix");
        require(g.signer(v, r, s) == g.board && g.board != address(0), "Invalid board signature");
        bytes32 k = LeaseConsentGrantLib.key(g.board, g.consumer, g.deviceIdPrefix);
        require(g.version > entries[k].version, "Stale grant version");
        entries[k] = Entry(g.version, g.active, g.validUntil);
        emit GrantImported(g.board, g.consumer, keccak256(bytes(g.deviceIdPrefix)), g.version, g.active);
    }

    /// Consent of `board` toward `consumer` for `deviceId`, by prefix scope.
    function matches(address board, address consumer, string calldata deviceId) external view returns (bool) {
        bytes calldata d = bytes(deviceId);
        for (uint256 i = 1; i <= d.length; i++) {
            Entry storage e = entries[keccak256(abi.encode(board, consumer, keccak256(d[:i])))];
            if (e.active && block.timestamp <= e.validUntil) return true;
        }
        return false;
    }
}
