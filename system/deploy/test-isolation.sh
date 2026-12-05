#!/usr/bin/env bash
# M14: isolation proof between Domain A and Domain B.
#
# Assumes both domains are already running (deploy/domain-a and deploy/domain-b,
# see deploy/render-domain.sh + README.md). It does not start/stop the domains: it is an end-to-end
# "no mock" test against the already-live real infrastructure, consistent with CLAUDE.md section 7.
#
# Verifies:
#   1. domainAdmin of FederationConsent is a different address between A and B (genuinely distinct
#      domain identity, not just separate infrastructure).
#   2. An onboarding performed on A (unique device marker) shows up in A's events...
#   3. ...and does NOT show up in any form in B's events (no shared state).
#
# Exit code 0 = isolation confirmed, >0 = failure (see message).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DOMAIN_A_DIR="$SCRIPT_DIR/domain-a"
DOMAIN_B_DIR="$SCRIPT_DIR/domain-b"

fail() { echo "FAIL: $1" >&2; exit 1; }

get_env_var() {
  local file="$1" key="$2"
  grep -E "^${key}=" "$file" | tail -n1 | cut -d'=' -f2-
}

GATEWAY_PORT_A="$(get_env_var "$DOMAIN_A_DIR/.env" GATEWAY_PORT)"
GATEWAY_PORT_B="$(get_env_var "$DOMAIN_B_DIR/.env" GATEWAY_PORT)"

echo "Domain A gateway: http://localhost:${GATEWAY_PORT_A}"
echo "Domain B gateway: http://localhost:${GATEWAY_PORT_B}"

echo ""
echo "--- Check 1: both gateways respond ---"
curl -sf -o /dev/null "http://localhost:${GATEWAY_PORT_A}/openapi.json" \
  || fail "Gateway Domain A unreachable on port ${GATEWAY_PORT_A}"
curl -sf -o /dev/null "http://localhost:${GATEWAY_PORT_B}/openapi.json" \
  || fail "Gateway Domain B unreachable on port ${GATEWAY_PORT_B}"
echo "OK"

echo ""
echo "--- Check 2: domainAdmin (FederationConsent) distinct between A and B ---"
DOMAIN_ADMIN_A="$(python3 -c "import json; print(json.load(open('$DOMAIN_A_DIR/state/deployments/federation-consent-localhost.json'))['domainAdmin'])")"
DOMAIN_ADMIN_B="$(python3 -c "import json; print(json.load(open('$DOMAIN_B_DIR/state/deployments/federation-consent-localhost.json'))['domainAdmin'])")"
echo "domainAdmin A = ${DOMAIN_ADMIN_A}"
echo "domainAdmin B = ${DOMAIN_ADMIN_B}"
[ "$DOMAIN_ADMIN_A" != "$DOMAIN_ADMIN_B" ] \
  || fail "domainAdmin identical between A and B: the two domain identities are not distinct"
echo "OK"

echo ""
echo "--- Check 3: onboarding on A, verify absence on B ---"
MARKER="device-a-isolation-$(date +%s)"
OWNER_ADDRESS_A="0x70997970C51812dc3A010C7d01b50e0d17dc79C8"

echo "Requesting onboarding of '${MARKER}' on Domain A..."
RESPONSE="$(curl -sf -X POST "http://localhost:${GATEWAY_PORT_A}/onboarding-request" \
  -H "Content-Type: application/json" \
  -d "{\"device_id\": \"${MARKER}\", \"owner_address\": \"${OWNER_ADDRESS_A}\"}")" \
  || fail "Onboarding request on Domain A failed"
echo "Response A: ${RESPONSE}"

echo "Waiting for event propagation on A..."
FOUND_ON_A=""
for _ in $(seq 1 10); do
  if curl -sf "http://localhost:${GATEWAY_PORT_A}/events/recent" | grep -q "\"${MARKER}\""; then
    FOUND_ON_A="yes"
    break
  fi
  sleep 1
done
[ "$FOUND_ON_A" = "yes" ] || fail "Marker '${MARKER}' does not appear in Domain A events before the timeout"
echo "OK: '${MARKER}' present in Domain A events"

echo "Checking absence of the marker in Domain B events..."
if curl -sf "http://localhost:${GATEWAY_PORT_B}/events/recent" | grep -q "\"${MARKER}\""; then
  fail "Marker '${MARKER}' onboarded on A is also visible on B: isolation violated"
fi
echo "OK: '${MARKER}' absent from Domain B"

echo ""
echo "=== ISOLATION CONFIRMED: Domain A and Domain B do not share state ==="
