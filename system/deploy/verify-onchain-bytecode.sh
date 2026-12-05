#!/usr/bin/env bash
# Structural safeguard, third level (introduced 2026-09-09, after discovering that domain-a
# was running a FederationConsent with bytecode predating the M17 sequence fix -- see CLAUDE.md
# section 6/7). deploy/verify-runtime-alignment.sh compares host source <-> Docker image (the
# code that *would be* deployed); this script compares host source <-> bytecode *actually
# deployed on-chain* in each domain -- a different and complementary level: an
# updated image does not guarantee that the contract already on the chain was redeployed with it (it may
# have survived a previous deploy, as happened here). Standard precondition from this point
# on before every experimental campaign, exactly like verify-runtime-alignment.sh.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CHAIN_DIR="$ROOT_DIR/chain"

log() { echo "[verify-onchain-bytecode] $*"; }

log "Fresh recompilation of the current source (chain/contracts/*.sol)..."
( cd "$CHAIN_DIR" && npx hardhat compile >/dev/null )

# contract_name:artifact_relpath:deployment_json_filename
CONTRACTS=(
  "OnboardingTrust:artifacts/contracts/OnboardingTrust.sol/OnboardingTrust.json:localhost.json"
  "LeasingRegistry:artifacts/contracts/LeasingRegistry.sol/LeasingRegistry.json:leasing-localhost.json"
  "FederationConsent:artifacts/contracts/FederationConsent.sol/FederationConsent.json:federation-consent-localhost.json"
)

status=0

for domain_dir in "$ROOT_DIR"/deploy/domain-*/; do
  domain="$(basename "$domain_dir")"
  env_file="$domain_dir/.env"
  [ -f "$env_file" ] || continue
  rpc_port="$(grep -E '^RPC_PORT=' "$env_file" | head -1 | cut -d= -f2-)"
  rpc_url="http://localhost:${rpc_port}"

  for entry in "${CONTRACTS[@]}"; do
    IFS=':' read -r cname artifact_rel deploy_file <<< "$entry"
    deploy_path="$domain_dir/state/deployments/$deploy_file"
    artifact_path="$CHAIN_DIR/$artifact_rel"
    if [ ! -f "$deploy_path" ]; then
      log "[$domain/$cname] deployment json not found ($deploy_path), skipping."
      continue
    fi
    address="$(NODE_PATH="$CHAIN_DIR/node_modules" node -pe "require('$deploy_path').address")"
    result="$(NODE_PATH="$CHAIN_DIR/node_modules" node "$ROOT_DIR/deploy/lib/check_onchain_bytecode.js" "$rpc_url" "$address" "$artifact_path")"
    has_code="$(node -pe "JSON.parse(process.argv[1]).hasCode" "$result")"
    match="$(node -pe "JSON.parse(process.argv[1]).match" "$result")"
    actual_len="$(node -pe "JSON.parse(process.argv[1]).actualLength" "$result")"
    expected_len="$(node -pe "JSON.parse(process.argv[1]).expectedLength" "$result")"

    if [ "$has_code" != "true" ]; then
      log "[$domain/$cname] NO BYTECODE at $address -- orphan address or chain reset."
      status=1
    elif [ "$match" == "true" ]; then
      log "[$domain/$cname] OK -- on-chain bytecode aligned with the current source ($address)"
    else
      log "[$domain/$cname] MISALIGNED -- on-chain bytecode of different length from the current source ($address): deployed=${actual_len} expected=${expected_len}. A targeted redeploy of this contract is needed."
      status=1
    fi
  done
done

echo
if [ "$status" -eq 0 ]; then
  log "All verified contracts have on-chain bytecode aligned with the current source."
else
  log "WARNING: one or more on-chain contracts do not match the current source -- do not proceed with tests/campaigns until resolved."
fi
exit $status
