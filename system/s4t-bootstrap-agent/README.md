# S4T bootstrap agent

This is the pre-LR component to bake into a board image. It is deliberately not an IoTronic plugin: before pairing there is no IoTronic control channel through which a plugin could be injected.

The agent needs only an outbound RPC endpoint and the `S4TBootstrapRegistry` ABI/address. It persists the board private key and enrollment nonce locally, sends a bootstrap intent, polls `BootstrapResponsePublished`, decrypts the provider envelope, and only then configures Lightning-rod with the one-time IoTronic registration material.

The contract and protocol are specified in [`docs/s4t-first-bootstrap.md`](../docs/s4t-first-bootstrap.md). The encryption-envelope implementation is intentionally not hard-coded until the board image's crypto library and key format are selected; plaintext registration data is prohibited.
