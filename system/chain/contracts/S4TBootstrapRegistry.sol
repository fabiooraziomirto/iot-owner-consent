// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;

/// @notice Discovery mailbox used before a board has an IoTronic/LR session.
/// Registration material is emitted only as ciphertext encrypted to the board key.
contract S4TBootstrapRegistry {
    error InvalidIntent();
    error InvalidExpiryOrKey();
    error IntentOwnedByAnotherBoard();
    error NotBoard();
    error NotProvider();
    error IntentOrResponseExpired();
    error EmptyCiphertext();

    function protocolVersion() external pure returns (uint8) { return 2; }
    struct Intent { address board; address provider; bytes32 keyCommitment; bytes encryptionPublicKey; uint64 expiresAt; bool active; }
    struct Response { bytes32 ciphertextHash; uint64 expiresAt; uint64 sequence; bool active; }
    mapping(bytes32 => Intent) public intents;
    mapping(bytes32 => Response) public responses;

    event BootstrapIntentDeclared(bytes32 indexed enrollmentId, address indexed board, address indexed provider,
                                  bytes32 keyCommitment, bytes encryptionPublicKey, uint64 expiresAt);
    event BootstrapIntentRevoked(bytes32 indexed enrollmentId, address indexed board);
    event BootstrapResponsePublished(bytes32 indexed enrollmentId, address indexed provider,
                                    uint64 sequence, uint64 expiresAt, bytes ciphertext);

    function declareIntent(bytes32 enrollmentId, address provider, bytes32 keyCommitment, bytes calldata encryptionPublicKey, uint64 expiresAt) external {
        if (enrollmentId == bytes32(0) || provider == address(0)) revert InvalidIntent();
        if (keyCommitment != keccak256(encryptionPublicKey) || encryptionPublicKey.length != 32 || expiresAt <= block.timestamp) revert InvalidExpiryOrKey();
        Intent storage prior = intents[enrollmentId];
        if (prior.active && prior.board != msg.sender) revert IntentOwnedByAnotherBoard();
        intents[enrollmentId] = Intent(msg.sender, provider, keyCommitment, encryptionPublicKey, expiresAt, true);
        delete responses[enrollmentId];
        emit BootstrapIntentDeclared(enrollmentId, msg.sender, provider, keyCommitment, encryptionPublicKey, expiresAt);
    }

    function revokeIntent(bytes32 enrollmentId) external {
        Intent storage intent = intents[enrollmentId];
        if (!intent.active || intent.board != msg.sender) revert NotBoard();
        intent.active = false;
        emit BootstrapIntentRevoked(enrollmentId, msg.sender);
    }

    function publishResponse(bytes32 enrollmentId, bytes calldata ciphertext, uint64 expiresAt) external {
        Intent storage intent = intents[enrollmentId];
        if (!intent.active || intent.provider != msg.sender) revert NotProvider();
        if (intent.expiresAt < block.timestamp || expiresAt <= block.timestamp) revert IntentOrResponseExpired();
        if (ciphertext.length == 0) revert EmptyCiphertext();
        Response storage prior = responses[enrollmentId];
        uint64 sequence = prior.sequence + 1;
        responses[enrollmentId] = Response(keccak256(ciphertext), expiresAt, sequence, true);
        emit BootstrapResponsePublished(enrollmentId, msg.sender, sequence, expiresAt, ciphertext);
    }
}
