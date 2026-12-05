#!/usr/bin/env bash
# Bootstrap of the trust relations for the 5-6 domain star topology (Workstream B).
#
# Topology: A is the hub (already provider+consumer towards B and C, see CLAUDE.md section 6). Each new
# domain (D, E, F) declares a BIDIRECTIONAL relation (provider+consumer) only with hub A -- not
# with B/C/each other -- to stay a "star plus any necessary edges" instead of a full
# N^2 mesh (explicit decision of the remediation plan, Workstream B point 2). The existing
# A-B and A-C relations are NOT redeclared by this script.
#
# Precondition: domain-d/e/f already generated (render-extra-domains.sh), their containers started, and
# deploy/verify-runtime-alignment.sh + deploy/verify-onchain-bytecode.sh green on all the domains
# involved -- THIS SCRIPT IS NOT RUN AUTOMATICALLY: it requires explicit confirmation
# from the user before the run, per the constraint in section 7 of CLAUDE.md ("never touch
# deploy/domain-* without confirmation"). It is here as a ready operational plan, not as an action already
# authorized.
#
# If in the future a test scenario also requires a direct edge between two spokes (e.g. D<->E to
# test a non-transitive path with a real fourth/fifth domain, similar to what was already done
# for the A-B-C triangle in M18), add a dedicated call here instead of generalizing to a
# full mesh -- only the relations actually exercised by a scenario, per explicit
# instruction of the remediation plan.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CHAIN_DIR="$SCRIPT_DIR/../chain"
HUB="domain-a"
SPOKES=("domain-d" "domain-e" "domain-f")

declare -A RPC_URL=( [domain-a]="http://localhost:8545" [domain-d]="http://localhost:11545" [domain-e]="http://localhost:12545" [domain-f]="http://localhost:13545" )
declare -A ADMIN_KEY=(
  [domain-a]="0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80"
  [domain-d]="0x1ab42cc412b618bdea3a599e3c9bae199ebf030895b039e9db1e30dafb12b727"
  [domain-e]="0x7af65ba4dd53f23495dcb04995e96f47c243217fc279f10795871b725cd009ae"
  [domain-f]="0x24d2034316d5deb53ff8d6d56c103b3de38d64e867709b3d8c6a295ba6d06c9b"
)

bootstrap_pair() {
  local dom_a="$1" dom_b="$2"
  local dep_a="$SCRIPT_DIR/$dom_a/state/deployments/federation-consent-localhost.json"
  local dep_b="$SCRIPT_DIR/$dom_b/state/deployments/federation-consent-localhost.json"

  echo "--- Bootstrap ${dom_a} <-> ${dom_b} ---"

  # BUGFIX (2026-09-13, 6-domain session): the original version of this function queried
  # show-signer-address against the RPC of the WRONG domain (the caller's, not that of the
  # domain whose admin address was wanted) and then passed the domain NAME (e.g. "domain-d",
  # a string) as EXTERNAL_DOMAIN to register-trusted-signer/declare-domain-relation --
  # but both Solidity functions declare externalDomainId as `address`
  # (chain/contracts/FederationConsent.sol, see declareDomainRelation/registerTrustedRemoteSigner),
  # so ethers tried to resolve "domain-d" as an ENS name ("NotImplementedError:
  # HardhatEthersProvider.resolveName is not implemented") -- never run successfully, discovered by
  # running the script for the first time with the new domains D/E/F, not foreseeable from reading
  # the plan alone. Fix: query the RPC of EACH domain for its own domainAdmin address
  # (via ACTION=show-domain-admin, read directly on-chain, not derived from a
  # signer index that might not match if a domain changed convention in the future),
  # and use that address -- never the domain name -- as EXTERNAL_DOMAIN. Same pattern
  # already in use and working in evaluation/m27/e2e/scenarios/common.sh (DOMAIN_ADMIN_ADDR_A/B).
  local a_admin b_admin
  a_admin="$(cd "$CHAIN_DIR" && RPC_URL="${RPC_URL[$dom_a]}" ACTION=show-domain-admin \
    FEDERATION_DEPLOYMENT="$dep_a" npx hardhat run --network docker scripts/federation-cli.ts | tail -1)"
  b_admin="$(cd "$CHAIN_DIR" && RPC_URL="${RPC_URL[$dom_b]}" ACTION=show-domain-admin \
    FEDERATION_DEPLOYMENT="$dep_b" npx hardhat run --network docker scripts/federation-cli.ts | tail -1)"
  echo "  ${dom_a} domainAdmin=${a_admin}  ${dom_b} domainAdmin=${b_admin}"

  # $dom_a declares $dom_b as a trusted remote signer + bidirectional relation
  (cd "$CHAIN_DIR" && \
    RPC_URL="${RPC_URL[$dom_a]}" ACTION=register-trusted-signer EXTERNAL_DOMAIN="$b_admin" \
    TRUSTED_SIGNER_ADDRESS="$b_admin" FEDERATION_DEPLOYMENT="$dep_a" \
    npx hardhat run --network docker scripts/federation-cli.ts)

  (cd "$CHAIN_DIR" && \
    RPC_URL="${RPC_URL[$dom_a]}" ACTION=declare-domain-relation EXTERNAL_DOMAIN="$b_admin" \
    IS_PROVIDER=true IS_CONSUMER=true FEDERATION_DEPLOYMENT="$dep_a" \
    npx hardhat run --network docker scripts/federation-cli.ts)

  # Symmetric: $dom_b declares $dom_a
  (cd "$CHAIN_DIR" && \
    RPC_URL="${RPC_URL[$dom_b]}" ACTION=register-trusted-signer EXTERNAL_DOMAIN="$a_admin" \
    TRUSTED_SIGNER_ADDRESS="$a_admin" FEDERATION_DEPLOYMENT="$dep_b" \
    npx hardhat run --network docker scripts/federation-cli.ts)

  (cd "$CHAIN_DIR" && \
    RPC_URL="${RPC_URL[$dom_b]}" ACTION=declare-domain-relation EXTERNAL_DOMAIN="$a_admin" \
    IS_PROVIDER=true IS_CONSUMER=true FEDERATION_DEPLOYMENT="$dep_b" \
    npx hardhat run --network docker scripts/federation-cli.ts)

  echo "--- ${dom_a} <-> ${dom_b} OK ---"
}

echo "Plan: hub=${HUB}, spoke=${SPOKES[*]} -- ${#SPOKES[@]} bidirectional edges, no mesh."

for spoke in "${SPOKES[@]}"; do
  bootstrap_pair "$HUB" "$spoke"
done
