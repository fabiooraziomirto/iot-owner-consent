# Plugin `federation_consent_manifest` (M16)

IoTronic plugin (extended "hello world" pattern, see `plugin.py` for details) that connects a
real board registered on an IoTronic stack to the two-level consent protocol already
validated in M13-M15 (`chain/contracts/FederationConsent.sol`), by submitting
`declareBoardConsent`/`revokeBoardConsent` directly to the RPC of the domain the board
belongs to, signed with a key that belongs to the board itself (not to the Domain Admin).

No change to the contract or the relayer: the plugin is only the "real board" entry point
for an on-chain function that already existed since M13.

## Prerequisites

- The domain (`deploy/domain-a` or `deploy/domain-b`) must be running: `hardhat-node` must
  be reachable from the board on the network `s4t-bridge-${DOMAIN_ID}` (see
  `deploy/render-domain.sh`, which creates this external network, and the Compose override of the
  corresponding IoTronic stack, which attaches `lightning-rod` to it).
- The address of the domain's `FederationConsent` (`deploy/domain-X/state/deployments/
  federation-consent-localhost.json`, field `address`).
- For the very first declaration of a new board: the private key of the domain's "faucet" account
  (index 4 of the mnemonic, see `chain/scripts/faucet-info.ts`) -- needed only once,
  until the board has a non-zero balance; it must never be persisted on the board.

## Injection and execution (via `iotronic` CLI, `iotronic-ui` container)

Pattern identical to the one documented in M9.1/M9.3 for the hello-world/gRPC plugin:

```bash
# 1. Create the plugin in the IoTronic registry (only once, or after each code change --
#    see M11.4 for the full lifecycle in case of an update).
iotronic plugin-create federation_consent_manifest plugin.py --callable Worker

# 2. Inject the plugin on the target board (must be online).
iotronic plugin-inject <board_name> federation_consent_manifest

# 3. Invoke the plugin with the declaration parameters (see params.example.json).
#    First call for a new board: include faucet_private_key.
iotronic plugin-call <board_name> federation_consent_manifest \
  --params '{
    "rpc_url": "http://hardhat-node:8545",
    "federation_consent_address": "0x...",
    "external_domain_id": "0x...",
    "stack_id": "demo-device-fleet-a",
    "device_id_prefixes": ["device-a-"],
    "action": "declare",
    "faucet_private_key": "0x...",
    "destination_rpc_url": "http://hardhat-node-domain-b:8545"
  }'
```

`destination_rpc_url` is mandatory for `action: "declare"`: the plugin uses it **only** to
read the `block.timestamp` of the destination chain (never to sign or send transactions
there) and to compute the `validUntil` of the resulting `setBoardAuthorization` anchored to that timestamp,
not to the board's local clock -- independent Hardhat chains have already shown
significant mutual drift (see CLAUDE.md sec. 6), and `_verifyBoardAuth` on the destination side
checks `validUntil` against its **own** `block.timestamp`, never that of the source. An
RPC failure towards this URL, or a response without `timestamp`, aborts the declaration
instead of silently falling back to the host clock.

To revoke: same call with `"action": "revoke"` (`device_id_prefixes` and
`faucet_private_key` are not needed, the board by then already has funds).

## Persistence of the board identity

The board's Ethereum key is generated at the first start of the plugin and persisted in
`/var/lib/iotronic/board-identity/eth_key.json`, on the `lr_var` volume (mounted on
`/var/lib/iotronic`, i.e. `CONF.lightningrod_home`) — a path independent of
`lightningrod_home/plugins/<uuid>/`, the only directory touched by the
`plugin-remove`/`plugin-delete`/`plugin-create`/`plugin-inject` cycle. A routine update of the
plugin therefore does not cause the loss of the consent already declared. Full rationale in the M16
plan ("Additional decisions — Persistence of the board key").

## Verification

The declared consent can be read without going through the plugin, with the already existing tool:

```bash
cd chain && npx hardhat run scripts/federation-cli.ts --network docker
# or direct read: contract.matchBoardConsent(board, externalDomainId, deviceId)
```
